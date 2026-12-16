"""Step 1: the board device."""

from __future__ import annotations

from django import forms
from django.urls import reverse

from dcim.models import DeviceType, Location, Rack, Site
from netbox.plugins import get_plugin_config

from .. import lab
from ..rules import ERROR, INFO, Message, check_board_name
from .base import StepForm, sel

DEFAULT_ROLE = "dut"


def type_ports_message(device_type_id: int) -> Message:
    """Info listing the ports a device type creates, so step 4's choices are no surprise."""
    ports = lab.type_ports(device_type_id)
    groups = (("powerport", "power ports"), ("consoleport", "console ports"), ("interface", "interfaces"))
    parts = [
        f"{label} {', '.join(p.name for p in ports if p.component == comp)}"
        for comp, label in groups
        if any(p.component == comp for p in ports)
    ]
    if not parts:
        return Message(INFO, "This device type creates no ports; step 4 adds the ones the setup needs.")
    return Message(INFO, "This device type creates " + "; ".join(parts) + ".")


def role_choices() -> list[tuple[str, str]]:
    roles = list(get_plugin_config("netbox_dut", "roles") or [DEFAULT_ROLE])
    if DEFAULT_ROLE in roles:  # the default first, so it is preselected
        roles.remove(DEFAULT_ROLE)
        roles.insert(0, DEFAULT_ROLE)
    return [(r, r) for r in roles]


class BoardStepForm(StepForm):
    STEP = "board"
    ACK_KEYS = frozenset({"place_exists", "adoption"})

    name = forms.CharField(
        max_length=64,
        help_text="Must equal the labgrid place name. CI and people find the board by it, e.g. zcu102-ad9081-b.",
    )
    device_type = forms.ModelChoiceField(
        queryset=DeviceType.objects.none(),
        help_text="The board's model (the carrier). Its ports come with it; step 4 picks among them.",
    )
    carrier = forms.CharField(
        max_length=100,
        help_text="Carrier board, lowercased, e.g. zcu102. Becomes the place's carrier tag and picks "
        "the coordinator catalog entry.",
    )
    chip = forms.CharField(
        label="Chip / daughter board",
        max_length=100,
        required=False,
        help_text="Daughter board or chip, lowercased, e.g. ad9081. Becomes the place's daughter-board tag. "
        "Leave empty for a board without one (e.g. a Raspberry Pi).",
    )
    site = forms.ModelChoiceField(queryset=Site.objects.none(), help_text="Where the board sits.")
    location = forms.ModelChoiceField(
        queryset=Location.objects.none(),
        required=False,
        help_text="Optional room or bench inside the site; becomes the board-location tag.",
    )
    rack = forms.ModelChoiceField(
        queryset=Rack.objects.none(), required=False, help_text="Optional rack inside the site."
    )
    role = forms.ChoiceField(
        choices=(),
        help_text="Device role for boards. Only roles this plugin is configured for get the Connections tab.",
    )
    runner_label = forms.CharField(
        max_length=100,
        required=False,
        help_text="Only if a GitHub runner is tied to this board: the runner's label.",
    )

    def build(self):
        self.fields["device_type"].queryset = DeviceType.objects.restrict(self.user, "view").order_by(
            "manufacturer__name", "model"
        )
        self.fields["site"].queryset = Site.objects.restrict(self.user, "view").order_by("name")
        self.fields["location"].queryset = Location.objects.restrict(self.user, "view").order_by("name")
        self.fields["rack"].queryset = Rack.objects.restrict(self.user, "view").order_by("name")
        self.fields["role"].choices = role_choices()
        configured = [r for r, _ in self.fields["role"].choices]
        self.fields["role"].initial = next((r for r in configured if lab.role_exists(r)), configured[0])
        self.carrier_values = lab.custom_field_values("carrier")
        self.chip_values = lab.custom_field_values("daughter_board")
        self.fields["carrier"].widget.attrs["list"] = "dut-carrier-values"
        self.fields["chip"].widget.attrs["list"] = "dut-chip-values"
        self.fields["device_type"].widget.attrs.update(
            {"hx-get": reverse("plugins:netbox_dut:add_board_type_ports"), "hx-trigger": "change", "hx-target": "#dut-type-ports"}
        )
        missing = lab.missing_permissions(self.user, new_pc=False, new_plug=False, new_mux=False)
        self.missing_permissions = missing

    @classmethod
    def data_from_draft(cls, draft):
        b = draft.get("board")
        if not b:
            return {}
        return {
            "name": b["name"],
            "device_type": b["device_type"]["id"],
            "carrier": b["carrier"],
            "chip": b["chip"],
            "site": b["site"]["id"],
            "location": (b.get("location") or {}).get("id"),
            "rack": (b.get("rack") or {}).get("id"),
            "role": b["role"],
            "runner_label": b.get("runner_label", ""),
        }

    def type_ports_info(self) -> Message | None:
        """Ports of the chosen (or stored) device type, for the info under the dropdown."""
        value = self["device_type"].value()
        try:
            dt = self.fields["device_type"].queryset.filter(pk=int(value)).first() if value else None
        except (TypeError, ValueError):
            dt = None
        return type_ports_message(dt.pk) if dt else None

    def clean(self):
        cd = super().clean()
        if self.missing_permissions:
            self.note(
                Message(
                    ERROR,
                    "You need these NetBox permissions before you can add a board: "
                    + ", ".join(self.missing_permissions)
                    + ". Ask an administrator.",
                )
            )
        name = (cd.get("name") or "").strip()
        if name:
            cd["name"] = name
            self.note_all(
                check_board_name(
                    name,
                    taken=lab.device_name_taken(name),
                    place_exists=lab.place_exists(name),
                    adoption_url=lab.adoption_url(name),
                ),
                "name",
            )
        role = cd.get("role")
        if role and not lab.role_exists(role):
            self.note(
                Message(ERROR, f"Device role '{role}' does not exist in NetBox; an administrator must create it."),
                "role",
            )
        site, location, rack = cd.get("site"), cd.get("location"), cd.get("rack")
        if site and location and location.site_id != site.pk:
            self.note(Message(ERROR, f"Location {location} is not in site {site}."), "location")
        if site and rack and rack.site_id != site.pk:
            self.note(Message(ERROR, f"Rack {rack} is not in site {site}."), "rack")
        if location and rack and rack.location_id and rack.location_id != location.pk:
            self.note(Message(ERROR, f"Rack {rack} is not in location {location}."), "rack")
        for key in ("carrier", "chip"):
            cd[key] = (cd.get(key) or "").strip().lower()
        if not cd["chip"]:
            self.note(Message(INFO, "No chip: the coordinator catalog check will report unknown for this board.",
                              key="no_chip"))
        return cd

    def to_draft(self):
        cd = self.cleaned_data
        return {
            "name": cd["name"],
            "device_type": sel(cd["device_type"]),
            "role": cd["role"],
            "carrier": cd["carrier"],
            "chip": cd["chip"],
            "site": sel(cd["site"]),
            "location": sel(cd["location"]) if cd.get("location") else None,
            "rack": sel(cd["rack"]) if cd.get("rack") else None,
            "runner_label": (cd.get("runner_label") or "").strip(),
        }
