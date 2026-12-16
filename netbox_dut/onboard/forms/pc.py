"""Step 2: the support PC that exports the board (existing, or new)."""

from __future__ import annotations

import re

from django import forms
from django.utils import timezone

from dcim.models import Device, DeviceType, Site

from .. import lab
from ..rules import ERROR, INFO, Message, check_pc_name, scan_age
from ..plan import PC_ROLE
from .base import SoftCharField, SoftChoiceField, SoftModelChoiceField, StepForm, sel

EXISTING, NEW = "existing", "new"


class PCStepForm(StepForm):
    STEP = "pc"
    ACK_KEYS = frozenset({"stale_scan"})

    mode = forms.ChoiceField(
        label="Support PC",
        choices=((EXISTING, "An existing PC"), (NEW, "A new PC")),
        initial=EXISTING,
        widget=forms.RadioSelect,
        help_text="The PC the board's USB cables plug into; its labgrid exporter serves the board.",
    )
    device = SoftChoiceField(
        label="PC",
        choices=(),
        help_text="PCs with role labgrid-console-server, or any device the agent has reported from.",
    )
    name = SoftCharField(
        label="Hostname",
        max_length=64,
        help_text="The output of `hostname -s` on the PC; the agent identifies itself by it.",
    )
    device_type = SoftModelChoiceField(
        queryset=DeviceType.objects.none(), help_text="The PC's model, e.g. a mini PC type."
    )
    site = forms.ModelChoiceField(
        queryset=Site.objects.none(), required=False, help_text="Where the PC sits; defaults to the board's site."
    )

    def build(self):
        visible = set(Device.objects.restrict(self.user, "view").values_list("pk", flat=True))
        self.pcs = {pk: (label, at) for pk, label, at in lab.pc_choices() if pk in visible}
        self.fields["device"].choices = [("", "---------")] + [(pk, label) for pk, (label, _) in self.pcs.items()]
        self.fields["device_type"].queryset = DeviceType.objects.restrict(self.user, "view").order_by(
            "manufacturer__name", "model"
        )
        self.fields["site"].queryset = Site.objects.restrict(self.user, "view").order_by("name")
        board_site = (self.draft.get("board") or {}).get("site")
        if board_site and not self.initial.get("site"):
            self.initial["site"] = board_site["id"]

    @classmethod
    def data_from_draft(cls, draft):
        p = draft.get("pc")
        if not p:
            return {}
        return {
            "mode": p["mode"],
            "device": (p.get("device") or {}).get("id"),
            "name": p.get("name", ""),
            "device_type": (p.get("device_type") or {}).get("id"),
            "site": (p.get("site") or {}).get("id"),
        }

    def clean(self):
        cd = super().clean()
        mode = cd.get("mode")
        board_name = (self.draft.get("board") or {}).get("name", "")
        if mode == EXISTING:
            raw = cd.get("device")
            pk = int(raw) if raw and re.fullmatch(r"\d+", str(raw), re.ASCII) else None
            if pk is None or pk not in self.pcs:
                self.note(Message(ERROR, "Pick the PC from the list."), "device")
                return cd
            device = Device.objects.get(pk=pk)
            if device.name == board_name:
                self.note(Message(ERROR, "The PC needs a different name from the board."), "device")
            cd["device_obj"] = device
            _, scanned_at = lab.pc_scan(pk)
            self.note_all(scan_age(scanned_at, timezone.now()), "device")
        elif mode == NEW:
            name = (cd.get("name") or "").strip()
            cd["name"] = name
            if not name:
                self.note(Message(ERROR, "Type the PC's hostname."), "name")
            else:
                self.note_all(check_pc_name(name, taken=lab.device_name_taken(name), board_name=board_name), "name")
            if not cd.get("device_type"):
                self.note(Message(ERROR, "Pick the PC's device type."), "device_type")
            if not lab.role_exists(PC_ROLE):
                self.note(Message(ERROR, f"Device role '{PC_ROLE}' does not exist in NetBox; an administrator must "
                                  "create it before a new PC can be added."), "mode")
            self.note(
                Message(
                    INFO,
                    "A new PC has no agent report yet, so step 4 asks you to type serial paths and USB serials.",
                )
            )
        return cd

    def to_draft(self):
        cd = self.cleaned_data
        if cd["mode"] == EXISTING:
            return {"mode": EXISTING, "device": sel(cd["device_obj"], cd["device_obj"].name),
                    "name": "", "device_type": None, "site": None}
        site = cd.get("site")
        return {
            "mode": NEW,
            "device": None,
            "name": cd["name"],
            "device_type": sel(cd["device_type"]),
            "site": sel(site) if site else (self.draft.get("board") or {}).get("site"),
        }
