"""Shared machinery for the wizard's step forms."""

from __future__ import annotations

from django import forms

from ..rules import ERROR, WARNING, Message, blocking

CREATE = "__create__"  # board-side port choice: add the conventional port


def sel(obj, label: str | None = None) -> dict:
    """A draft Selection: the object's id and its display name now."""
    return {"id": obj.pk, "label": label if label is not None else str(obj)}


class OptionSelect(forms.Select):
    """A <select> whose listed options can be disabled (shown greyed, with the reason in the label)."""

    def __init__(self, *args, disabled=(), marked=(), mark="", **kwargs):
        super().__init__(*args, **kwargs)
        self.disabled = set(disabled)
        self.marked = set(marked)  # options that get the ``mark`` attribute, for CSS :has() rules
        self.mark = mark

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        key = str(value)
        if key in self.disabled:
            option["attrs"]["disabled"] = True
        if self.mark and key in self.marked:
            option["attrs"][self.mark] = True
        return option


class OpenChoiceField(forms.ChoiceField):
    """A dropdown whose value ``clean()`` checks itself, with a plain-words message
    (e.g. "that outlet is no longer free") instead of Django's "select a valid choice"."""

    def valid_value(self, value):
        return True


class SoftRequired:
    """Shown as required (the red asterisk) but only checked in ``clean()``, because it is
    needed only when its section or choice applies (e.g. a new plug's fields)."""

    def validate(self, value):
        if value in self.empty_values:
            return
        super().validate(value)


class SoftCharField(SoftRequired, forms.CharField):
    pass


class SoftChoiceField(SoftRequired, OpenChoiceField):
    pass


class SoftModelChoiceField(SoftRequired, forms.ModelChoiceField):
    pass


def style(field: forms.Field) -> None:
    """Bootstrap classes, as NetBox's own forms render them."""
    widget = field.widget
    css = widget.attrs.get("class", "")
    if isinstance(widget, (forms.RadioSelect, forms.CheckboxInput)):
        return
    if isinstance(widget, forms.Select):
        add = "form-select"
    else:
        add = "form-control"
    if add not in css.split():
        widget.attrs["class"] = f"{css} {add}".strip()


class StepForm(forms.Form):
    """One wizard step. ``clean()`` collects ``rules.Message``s on ``self.notes``.

    Errors also become form errors (so the field shows them); warnings need the
    acknowledgement checkbox ``ack_<key>``; the step only saves when nothing blocks.
    """

    STEP = ""
    ACK_KEYS: frozenset[str] = frozenset()
    power_type_keys: tuple[str, ...] = ()  # wiring: power types whose fields show per choice

    def __init__(self, data=None, *, draft: dict, user, acks=None, **kwargs):
        self.draft = draft
        self.user = user
        if data is None:
            kwargs.setdefault("initial", self.data_from_draft(draft))
            self.acks = list(acks if acks is not None else draft.get("acks", []))
        else:
            self.acks = list(acks) if acks is not None else [k for k in self.ACK_KEYS if data.get(f"ack_{k}")]
        super().__init__(data, **kwargs)
        self.notes: list[tuple[str | None, Message]] = []
        self.build()
        for field in self.fields.values():
            style(field)

    # -- subclass hooks ------------------------------------------------------------------

    def build(self) -> None:
        """Add dynamic fields; called after ``__init__`` sets ``draft`` and ``user``."""

    @classmethod
    def data_from_draft(cls, draft: dict) -> dict:
        """Field values (as a POST would carry them) for this step's stored answers."""
        return {}

    def to_draft(self) -> dict:
        """This step's draft section from ``cleaned_data``."""
        raise NotImplementedError

    # -- messages ------------------------------------------------------------------------

    def note(self, message: Message, field: str | None = None) -> None:
        self.notes.append((field, message))
        if message.level == ERROR:
            self.add_error(field if field in self.fields else None, message.text)

    def note_all(self, messages, field: str | None = None) -> None:
        for m in messages:
            self.note(m, field)

    @property
    def messages(self) -> list[Message]:
        return [m for _, m in self.notes]

    @property
    def general_messages(self) -> list[Message]:
        """Warnings and infos, plus errors not tied to a field, for the message list."""
        return [m for f, m in self.notes if m.level != ERROR or f not in self.fields]

    def warnings(self) -> list[Message]:
        return [m for m in self.messages if m.level == WARNING]

    def acked_warnings(self) -> list[Message]:
        return [m for m in self.warnings() if m.key in self.acks]

    def ready(self) -> bool:
        """Valid, and every warning acknowledged."""
        return self.is_valid() and not blocking(self.messages, self.acks)

    def current_acks(self) -> list[str]:
        live = {m.key for m in self.warnings()}
        return [a for a in self.acks if a in live]

