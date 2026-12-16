"""One form per wizard step (Board, Support PC, Setup, Wiring)."""

from __future__ import annotations

from .board import BoardStepForm
from .pc import PCStepForm
from .setup import SetupStepForm
from .wiring import WiringStepForm

FORMS = {
    "board": BoardStepForm,
    "pc": PCStepForm,
    "setup": SetupStepForm,
    "wiring": WiringStepForm,
}


def bound_to_draft(step: str, draft: dict, user):
    """The step's form bound to its stored answers, as if submitted again (for re-validation)."""
    cls = FORMS[step]
    return cls(cls.data_from_draft(draft), draft=draft, user=user, acks=draft.get("acks", []))


def validate_all(draft: dict, user):
    """Re-run every step against today's lab.

    Returns ``(None, forms)`` when every step still passes and gives the same answers, else
    ``(step, form)`` for the first step that does not: it has a blocking message, or the lab
    changed what it resolves to (e.g. a port to reuse appeared), so the stored answers are stale.
    """
    forms = {}
    for step in FORMS:
        form = bound_to_draft(step, draft, user)
        if not form.ready() or form.to_draft() != draft.get(step):
            return step, form
        forms[step] = form
    return None, forms


__all__ = ["FORMS", "BoardStepForm", "PCStepForm", "SetupStepForm", "WiringStepForm", "bound_to_draft", "validate_all"]
