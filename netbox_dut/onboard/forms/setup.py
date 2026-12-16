"""Step 3: which Setup (exporter template and boot strategy) the board uses."""

from __future__ import annotations

import json
import re

from django import forms

from ...models import BOOT_FILE_FIELDS, Setup
from .. import lab
from ..rules import ERROR, INFO, TEMPLATE_VAR_HINTS, WARNING, Message, setup_fit, template_var_keys
from .base import OpenChoiceField, StepForm, sel

BOOT_FILE_HELP = {
    "kuiper_release": "Kuiper release to boot from, e.g. 2023_R2. Leave empty to use the setup's default.",
    "kuiper_bootbin": "BOOT.BIN path inside the Kuiper release, if the board needs a specific one.",
    "kuiper_devicetree": "Devicetree file inside the Kuiper release, if the board needs a specific one.",
    "kuiper_kernel": "Kernel image inside the Kuiper release, if the board needs a specific one.",
}


def tv_field(setup_pk: int, key: str) -> str:
    return f"tv__{setup_pk}__{key}"


def parse_value(value: str):
    """Template var values that are whole numbers (optionally negative) are stored as numbers."""
    value = value.strip()
    return int(value) if re.fullmatch(r"-?\d+", value) else value


class SetupStepForm(StepForm):
    STEP = "setup"
    ACK_KEYS = frozenset({"setup_fit"})

    setup = OpenChoiceField(
        choices=(),
        required=False,
        widget=forms.RadioSelect,
        help_text="Which exporter template and boot strategy the board uses; it decides what step 4 wires.",
    )

    def build(self):
        self.setups = list(Setup.objects.restrict(self.user, "view").order_by("name"))
        self.fields["setup"].choices = [(str(s.pk), s.name) for s in self.setups]
        pc = self.draft.get("pc") or {}
        self.hardware = lab.pc_scan(pc["device"]["id"])[0] if pc.get("mode") == "existing" and pc.get("device") else None
        stored = (self.draft.get("setup") or {})
        stored_vars = stored.get("template_vars") or {}
        stored_pk = (stored.get("setup") or {}).get("id")
        self.cards = []
        for s in self.setups:
            fit, reason = setup_fit(list(s.host_needs), self.hardware)
            names = []
            for key in template_var_keys(list(s.required), dict(s.defaults)):
                hint_default, hint = TEMPLATE_VAR_HINTS.get(key, ("", ""))
                name = tv_field(s.pk, key)
                attrs = {}
                if key in s.defaults:
                    # The Setup's default applies when the board leaves this empty, so it is shown, not stored:
                    # a later change to the Setup's default then reaches this board too.
                    shown = json.dumps(s.defaults[key]) if not isinstance(s.defaults[key], str) else s.defaults[key]
                    attrs["placeholder"] = f"Setup default: {shown}"
                    prefill = ""
                    help_text = (hint + ". " if hint else "") + "Leave empty to use the Setup's default."
                else:
                    prefill = hint_default
                    help_text = hint or "Template variable for the exporter template."
                self.fields[name] = forms.CharField(
                    label=key,
                    required=False,
                    initial=stored_vars.get(key, "") if s.pk == stored_pk else prefill,
                    widget=forms.TextInput(attrs=attrs),
                    help_text=help_text,
                )
                names.append(name)
            self.cards.append({"setup": s, "fit": fit, "reason": reason, "fields": names})
        for key in BOOT_FILE_FIELDS:
            self.fields[key] = forms.CharField(
                label=key.replace("_", " ").capitalize(), max_length=200, required=False, help_text=BOOT_FILE_HELP[key]
            )

    def card_fields(self):
        """Cards with bound fields, for the template."""
        return [dict(c, bound=[self[n] for n in c["fields"]], value=str(c["setup"].pk)) for c in self.cards]

    def boot_fields(self):
        return [self[k] for k in BOOT_FILE_FIELDS]

    @classmethod
    def data_from_draft(cls, draft):
        s = draft.get("setup")
        if not s:
            return {}
        data = {"setup": str(s["setup"]["id"])}
        for key, value in (s.get("template_vars") or {}).items():
            data[tv_field(s["setup"]["id"], key)] = str(value)
        data.update(s.get("boot_files") or {})
        return data

    def clean(self):
        cd = super().clean()
        raw = cd.get("setup")
        card = next((c for c in self.cards if str(c["setup"].pk) == raw), None)
        if card is None:
            self.note(Message(ERROR, "Pick one of the setups." if not raw else
                              "That setup is no longer available; pick another."), "setup")
            return cd
        cd["setup_obj"] = card["setup"]
        cd["card"] = card
        if card["fit"] is None:
            self.note(Message(INFO, "Can't check this PC yet (no agent report), so any setup can be picked."))
        elif card["fit"] is False:
            self.note(
                Message(
                    WARNING,
                    f"{card['setup'].name} needs hardware this PC's scan did not find: {card['reason']}. "
                    "Tick if you will plug it in before finishing.",
                    key="setup_fit",
                )
            )
        return cd

    def to_draft(self):
        cd = self.cleaned_data
        setup, card = cd["setup_obj"], cd["card"]
        tvars = {}
        for name in card["fields"]:
            value = (cd.get(name) or "").strip()
            if value:
                tvars[self.fields[name].label] = parse_value(value)
        boot = {k: cd[k].strip() for k in BOOT_FILE_FIELDS if (cd.get(k) or "").strip()}
        return {
            "setup": sel(setup),
            "required": list(setup.required),
            "optional": [k for k in setup.optional if k not in setup.required],
            "template_vars": tvars,
            "boot_files": boot,
        }
