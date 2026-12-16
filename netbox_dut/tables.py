import django_tables2 as tables
from django.db.models import Count, OuterRef, Subquery
from django.utils.html import format_html
from django.utils.timesince import timesince
from netbox.tables import NetBoxTable, columns

from .choices import ApplyStatusChoices, CheckStatusChoices
from .models import Board, ProposedChange, Setup


def status_badge(status):
    if not status:
        return "—"
    color = CheckStatusChoices.colors.get(status, "gray")
    label = dict((v, l) for v, l, *_ in CheckStatusChoices.CHOICES).get(status, status)
    return format_html('<span class="badge text-bg-{}">{}</span>', color, label)


def with_open_proposals(queryset):
    """Annotate each Board with how many open proposals name its device."""
    open_count = (
        ProposedChange.objects.filter(board_name=OuterRef("device__name"), status="open")
        .order_by()
        .values("board_name")
        .annotate(c=Count("pk"))
        .values("c")
    )
    return queryset.annotate(open_proposals=Subquery(open_count))


class SetupTable(NetBoxTable):
    name = tables.Column(linkify=True)
    required = tables.Column(orderable=False)
    tags = columns.TagColumn(url_name="plugins:netbox_dut:setup_list")

    class Meta(NetBoxTable.Meta):
        model = Setup
        fields = ("pk", "id", "name", "slug", "template", "boot_strategy", "required", "description", "tags")
        default_columns = ("name", "template", "boot_strategy", "required")


class BoardTable(NetBoxTable):
    device = tables.Column(linkify=True)
    setup = tables.Column(linkify=True)
    exporter_host = tables.Column(linkify=True, verbose_name="Exporter host")
    state = columns.ChoiceFieldColumn()
    check_1 = tables.Column(empty_values=(), orderable=False, verbose_name="Check 1")
    check_2 = tables.Column(empty_values=(), orderable=False, verbose_name="Check 2")
    last_checked = tables.Column(empty_values=(), orderable=False, verbose_name="Last checked")
    apply_status = tables.Column(verbose_name="Apply")
    open_proposals = tables.Column(verbose_name="Open proposals", orderable=False, default=0)
    tags = columns.TagColumn(url_name="plugins:netbox_dut:board_list")

    class Meta(NetBoxTable.Meta):
        model = Board
        fields = (
            "pk", "id", "device", "setup", "exporter_host", "state",
            "check_1", "check_2", "last_checked", "apply_status", "open_proposals", "tags",
        )
        default_columns = (
            "device", "setup", "exporter_host", "state", "check_1", "check_2", "last_checked", "apply_status",
            "open_proposals",
        )

    @staticmethod
    def _check(record, level):
        return next((c for c in record.device.dut_checks.all() if c.level == level), None)

    def render_check_1(self, record):
        c = self._check(record, 1)
        return status_badge(c.status if c else None)

    def render_check_2(self, record):
        c = self._check(record, 2)
        return status_badge(c.status if c else None)

    def render_last_checked(self, record):
        times = [c.checked_at for c in record.device.dut_checks.all()]
        return f"{timesince(max(times))} ago" if times else "—"

    def render_apply_status(self, record):
        value = record.apply_status  # the column's own value is the display label
        color = ApplyStatusChoices.colors.get(value, "gray")
        label = dict((v, l) for v, l, *_ in ApplyStatusChoices.CHOICES).get(value, value)
        return format_html('<span class="badge text-bg-{}">{}</span>', color, label)

    def render_open_proposals(self, value, record):
        if not value:
            return "0"
        from django.urls import reverse

        url = f"{reverse('plugins:netbox_dut:proposedchange_list')}?board_name={record.device.name}&status=open"
        return format_html('<a href="{}">{}</a>', url, value)


class ProposedChangeTable(NetBoxTable):
    summary = tables.Column(linkify=True)
    board_name = tables.Column(verbose_name="Board")
    status = columns.ChoiceFieldColumn()
    applicable = columns.BooleanColumn()
    actions = columns.ActionsColumn(actions=("changelog",))  # no edit/delete: resolved by Apply/Dismiss

    class Meta(NetBoxTable.Meta):
        model = ProposedChange
        fields = ("pk", "id", "summary", "board_name", "host", "kind", "status", "applicable", "created", "resolved_by", "resolved_at")
        default_columns = ("summary", "board_name", "host", "kind", "status", "applicable", "created")
