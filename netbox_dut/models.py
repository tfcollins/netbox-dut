from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.urls import reverse
from netbox.models import NetBoxModel

from . import spec
from .choices import ApplyStatusChoices, BoardStateChoices, CheckStatusChoices, ProposalStatusChoices
from .graph import ETHERNET, JTAG, POWER, SD, UART

CONNECTION_KINDS = (POWER, UART, JTAG, SD, ETHERNET)
HOST_NEEDS = ("jtag", "sdmux", "vivado")
BOOT_FILE_FIELDS = spec.BOOT_FILE_FIELDS


def _check_members(label: str, value, allowed) -> None:
    if not isinstance(value, list):
        raise ValidationError({label: "must be a list"})
    bad = [v for v in value if v not in allowed]
    if bad:
        raise ValidationError({label: f"unknown entries {bad}; allowed: {', '.join(allowed)}"})


class Setup(NetBoxModel):
    """A reusable board setup: which exporter template and boot strategy, and what it needs cabled."""

    name = models.CharField(max_length=100, unique=True)
    slug = models.SlugField(max_length=100, unique=True)
    description = models.CharField(max_length=200, blank=True)
    template = models.CharField(max_length=100, help_text="exporter_configs/templates stem")
    boot_strategy = models.CharField(max_length=100)
    required = models.JSONField(default=list, blank=True)
    optional = models.JSONField(default=list, blank=True)
    host_needs = models.JSONField(default=list, blank=True)
    defaults = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ("name",)

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("plugins:netbox_dut:setup", args=[self.pk])

    def clean(self):
        super().clean()
        _check_members("required", self.required, CONNECTION_KINDS)
        _check_members("optional", self.optional, CONNECTION_KINDS)
        _check_members("host_needs", self.host_needs, HOST_NEEDS)

    def fields(self) -> spec.SetupFields:
        return spec.SetupFields(
            slug=self.slug,
            template=self.template,
            boot_strategy=self.boot_strategy,
            required=list(self.required),
            defaults=dict(self.defaults),
        )


class Board(NetBoxModel):
    """Intent for one DUT device: its setup, which host exports it, and lifecycle state."""

    device = models.OneToOneField("dcim.Device", on_delete=models.CASCADE, related_name="dut_board")
    setup = models.ForeignKey(Setup, on_delete=models.PROTECT, null=True, blank=True, related_name="boards")
    exporter_host = models.ForeignKey(
        "dcim.Device", on_delete=models.SET_NULL, null=True, blank=True, related_name="dut_hosted_boards"
    )
    state = models.CharField(max_length=20, choices=BoardStateChoices, default=BoardStateChoices.UNMANAGED)
    extra_tags = models.JSONField(default=dict, blank=True)
    template_vars = models.JSONField(default=dict, blank=True)
    kuiper_release = models.CharField(max_length=200, blank=True)
    kuiper_bootbin = models.CharField(max_length=200, blank=True)
    kuiper_devicetree = models.CharField(max_length=200, blank=True)
    kuiper_kernel = models.CharField(max_length=200, blank=True)
    managed = models.BooleanField(default=False)
    # Set only by the agent's report, never by hand.
    apply_status = models.CharField(max_length=20, choices=ApplyStatusChoices, default=ApplyStatusChoices.NOT_MANAGED)
    apply_message = models.CharField(max_length=200, blank=True)
    applied_hash = models.CharField(max_length=100, blank=True)
    applied_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("device__name",)

    def __str__(self):
        return self.device.name

    def get_absolute_url(self):
        return reverse("plugins:netbox_dut:board", args=[self.pk])

    def fields(self) -> spec.BoardFields:
        return spec.BoardFields(
            setup=self.setup.fields() if self.setup else None,
            exporter_host=self.exporter_host.name if self.exporter_host else None,
            state=self.state,
            managed=self.managed,
            extra_tags=dict(self.extra_tags),
            template_vars=dict(self.template_vars),
            boot_files={k: getattr(self, k) for k in BOOT_FILE_FIELDS if getattr(self, k)},
        )


class CheckResult(models.Model):
    """Latest check result per (device, level). Keyed by device so a report never creates a Board."""

    device = models.ForeignKey("dcim.Device", on_delete=models.CASCADE, related_name="dut_checks")
    level = models.PositiveSmallIntegerField(validators=[MinValueValidator(1), MaxValueValidator(3)])
    status = models.CharField(max_length=20, choices=CheckStatusChoices)
    items = models.JSONField(default=list, blank=True)  # [{kind, item, status, message}]
    checked_at = models.DateTimeField()

    class Meta:
        unique_together = (("device", "level"),)
        ordering = ("device__name", "level")

    def __str__(self):
        return f"{self.device} L{self.level}: {self.status}"


class HostScan(models.Model):
    """What an agent found on one host: hardware and exporter config names (never secrets)."""

    host = models.CharField(max_length=200, unique=True)
    device = models.ForeignKey("dcim.Device", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    agent_version = models.CharField(max_length=50, blank=True)
    scanned_at = models.DateTimeField()
    hardware = models.JSONField(default=dict, blank=True)
    configs = models.JSONField(default=list, blank=True)  # [{path, exporter, groups}]

    class Meta:
        ordering = ("host",)
        permissions = [("report", "Agent may post reports")]

    def __str__(self):
        return self.host


class ProposedChange(NetBoxModel):
    """A change the agent suggests for NetBox, one row per (board_name, fingerprint)."""

    board_name = models.CharField(max_length=200)
    device = models.ForeignKey("dcim.Device", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    host = models.CharField(max_length=200, blank=True)
    kind = models.CharField(max_length=50, blank=True)
    fingerprint = models.CharField(max_length=100)
    summary = models.CharField(max_length=500, blank=True)
    found = models.JSONField(default=dict, blank=True)
    netbox = models.JSONField(default=dict, blank=True)
    ops = models.JSONField(default=list, blank=True)
    applicable = models.BooleanField(default=False)
    status = models.CharField(max_length=20, choices=ProposalStatusChoices, default=ProposalStatusChoices.OPEN)
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        unique_together = (("board_name", "fingerprint"),)
        ordering = ("-created", "board_name")

    def __str__(self):
        return f"{self.board_name}: {self.summary or self.fingerprint}"

    def get_absolute_url(self):
        return reverse("plugins:netbox_dut:proposedchange", args=[self.pk])
