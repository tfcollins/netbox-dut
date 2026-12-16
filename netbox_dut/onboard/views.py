"""The add-board wizard's pages: steps 1-5 and Create."""

from __future__ import annotations

import hashlib
import json
import re

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.contrib.auth.mixins import LoginRequiredMixin, PermissionRequiredMixin
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.html import escape, format_html
from django.utils.safestring import mark_safe
from django.views import View

from dcim.models import DeviceType
from ipam.models import Prefix

from netbox_dut.choices import BoardStateChoices
from netbox_dut.models import Board, CheckResult

from . import draft as drafts
from . import lab
from .execute import PlanError, execute
from .finish import accepted_unknown_notes, can_mark_active, finish_items
from .forms import FORMS, validate_all
from .forms.board import type_ports_message
from .plan import build_plan
from .rules import ERROR, INFO

TITLES = {"board": "Board", "pc": "Support PC", "setup": "Setup", "wiring": "Wiring", "review": "Review"}
INTROS = {
    "board": "The board itself: its name, model and where it sits. Nothing is written to NetBox until Create.",
    "pc": "The support PC the board's USB cables plug into. Its labgrid exporter serves the board.",
    "setup": "How the board is booted and which connections it needs. Step 4 asks only for those.",
    "wiring": "What each of the board's ports is cabled to. Dropdowns come from NetBox and the PC's agent scan.",
    "review": "Everything Create will do, in order. Nothing has been written yet.",
}


def step_url(step: str) -> str:
    return reverse("plugins:netbox_dut:add_board_step", args=[step])


def progress(draft: dict, current: str) -> list[dict]:
    out = []
    for n, step in enumerate(drafts.STEPS, 1):
        if step == current:
            state = "current"
        elif step in draft["stale"]:
            state = "stale"
        elif step in draft["done"]:
            state = "done"
        else:
            state = "todo"
        out.append({
            "n": n,
            "step": step,
            "title": TITLES[step],
            "state": state,
            "url": step_url(step) if drafts.reachable(draft, step) and step != current else "",
        })
    return out


_BOLD = re.compile(r"\*\*(.+?)\*\*")
_CODE = re.compile(r"`(.+?)`")


def plan_html(text: str) -> str:
    """Plan text (markdown **bold** and `code`) as safe HTML."""
    html = _BOLD.sub(r"<strong>\1</strong>", str(escape(text)))
    return mark_safe(_CODE.sub(r"<code>\1</code>", html))  # noqa: S308 - escaped above


def plan_digest(actions) -> str:
    """A fingerprint of the plan, so Create can tell the draft changed since Review was shown."""
    data = [[a.key, a.op, a.text, a.args] for a in actions]
    return hashlib.sha256(json.dumps(data, sort_keys=True, default=repr).encode()).hexdigest()


def problem_text(form) -> str:
    """The blocking problems of a re-validated step, in one line."""
    texts = [m.text for m in form.messages if m.level == ERROR]
    texts += [f"{f}: {'; '.join(e)}" if f != "__all__" else "; ".join(e) for f, e in form.errors.items()
              if not any(t in e for t in texts)]
    texts += [m.text for m in form.warnings() if m.key not in form.acks]
    return " ".join(dict.fromkeys(texts)) or "Something changed in NetBox since this step was saved."


def scan_expired_text(draft: dict, step: str, form) -> str | None:
    """Plain words for the PC's scan turning stale after Wiring used it (lists become typed inputs)."""
    pc = draft.get("pc") or {}
    if pc.get("mode") != "existing" or not pc.get("device"):
        return None
    name = pc["device"]["label"]
    if step == "wiring" and getattr(form, "scan_expired", False):
        return f"{name}'s agent scan is now older than an hour, so the lists below are typed in; pick again."
    if step == "pc" and any(m.key == "stale_scan" and m.key not in form.acks for m in form.warnings()):
        if "wiring" in draft["done"] and "wiring" not in draft["stale"]:
            draft["stale"].append("wiring")
        return (f"{name}'s agent scan is now older than an hour, so Wiring's lists will be typed in: tick the "
                "acknowledgement here, then pick again in Wiring.")
    return None


def revalidation_failed(request, draft: dict, step: str, form):
    return send_back(request, draft, step, scan_expired_text(draft, step, form) or problem_text(form))


def send_back(request, draft: dict, step: str, text: str):
    """Mark ``step`` "check again" and return the user to it with ``text``."""
    if step in draft["done"] and step not in draft["stale"]:
        draft["stale"].append(step)
    drafts.save(request, draft)
    messages.error(request, f"Something changed, so check again: {text}")
    return redirect(step_url(step))


class WizardView(LoginRequiredMixin, View):
    pass


class AddBoardStartView(WizardView):
    """Start, or offer to continue an unfinished board (Start over clears it)."""

    def get(self, request):
        draft = drafts.load(request)
        step = drafts.next_step(draft)
        name = (draft.get("board") or {}).get("name")
        if not name:
            return redirect(step_url(step))
        return render(request, "netbox_dut/onboard/resume.html", {
            "name": name,
            "number": drafts.STEPS.index(step) + 1,
            "title": TITLES[step],
            "continue_url": step_url(step),
        })


class AddBoardResetView(WizardView):
    http_method_names = ["post"]

    def post(self, request):
        drafts.clear(request)
        messages.info(request, "Started over: the draft was cleared.")
        return redirect(step_url("board"))


class AddBoardStepView(WizardView):
    def dispatch(self, request, *args, step=None, **kwargs):
        if step not in drafts.STEPS:
            raise Http404("No such step")
        return super().dispatch(request, *args, step=step, **kwargs)

    def guard(self, request, draft, step):
        if not drafts.reachable(draft, step):
            first = drafts.next_step(draft)
            messages.info(request, f"Finish the {TITLES[first]} step first.")
            return redirect(step_url(first))
        return None

    def render_step(self, request, draft, step, form, status=200):
        context = {
            "step": step,
            "number": drafts.STEPS.index(step) + 1,
            "title": TITLES[step],
            "intro": INTROS[step],
            "progress": progress(draft, step),
            "form": form,
            "stale": step in draft["stale"],
            "back_url": step_url(drafts.STEPS[drafts.STEPS.index(step) - 1]) if step != "board" else "",
            "draft": draft,
        }
        if step == "board":
            context["type_ports"] = form.type_ports_info()
        return render(request, "netbox_dut/onboard/step.html", context, status=status)

    def get(self, request, step):
        draft = drafts.load(request)
        if step == "review":
            return self.review(request, draft)
        if response := self.guard(request, draft, step):
            return response
        form = FORMS[step](draft=draft, user=request.user)
        return self.render_step(request, draft, step, form)

    def post(self, request, step):
        if step == "review":
            return redirect(step_url("review"))
        draft = drafts.load(request)
        if response := self.guard(request, draft, step):
            return response
        form = FORMS[step](request.POST, draft=draft, user=request.user)
        if not form.ready():
            return self.render_step(request, draft, step, form)
        drafts.store_step(draft, step, form.to_draft(), form.current_acks(), set(form.ACK_KEYS))
        drafts.save(request, draft)
        later = drafts.STEPS[drafts.STEPS.index(step) + 1 :]
        stale = [s for s in later if s in draft["stale"]]
        return redirect(step_url(stale[0] if stale else drafts.next_step(draft) if step == "wiring" else later[0]))

    def review(self, request, draft):
        first = drafts.next_step(draft)
        if first != "review":
            if first in draft["stale"]:
                messages.warning(request, f"An earlier change may affect the {TITLES[first]} step: check again.")
            else:
                messages.info(request, f"Finish the {TITLES[first]} step first.")
            return redirect(step_url(first))
        failed, result = validate_all(draft, request.user)
        if failed:
            # The lab changed since the step was saved: only then does showing Review write to the draft
            # (marking that step "check again"), so the user is not shown a plan Create would refuse.
            return revalidation_failed(request, draft, failed, result)
        acked = [m for form in result.values() for m in form.acked_warnings()]
        notes = [m for form in result.values() for m in form.messages if m.level == INFO and m.key]
        plan = build_plan(draft)
        context = {
            "step": "review",
            "title": TITLES["review"],
            "intro": INTROS["review"],
            "progress": progress(draft, "review"),
            "actions": [plan_html(a.text) for a in plan],
            "digest": plan_digest(plan),
            "acked": acked,
            "notes": notes,
            "back_url": step_url("wiring"),
            "draft": draft,
        }
        return render(request, "netbox_dut/onboard/review.html", context)


class AddBoardCreateView(WizardView):
    http_method_names = ["post"]

    def post(self, request):
        draft = drafts.load(request)
        first = drafts.next_step(draft)
        if first != "review":
            messages.warning(request, f"Check the {TITLES[first]} step before creating.")
            return redirect(step_url(first))
        if request.POST.get("digest") != plan_digest(build_plan(draft)):
            # e.g. another tab started over and completed a different board: never create what was not shown
            messages.warning(request, "The draft changed since you opened this page (another tab?). "
                             "Check the plan again.")
            return redirect(step_url("review"))
        failed, result = validate_all(draft, request.user)
        if failed:
            return revalidation_failed(request, draft, failed, result)
        try:
            board = execute(build_plan(draft), request)
        except PlanError as e:
            return send_back(request, draft, e.step if e.step in TITLES else "wiring", e.message)
        drafts.clear(request)
        messages.success(request, format_html("Created board {}. Finish the setup on the PC next.", board))
        return redirect(reverse("plugins:netbox_dut:board_finish", args=[board.pk]))


class AddBoardNextFreeView(WizardView):
    """htmx: the address input, filled with the prefix's first free address."""

    def get(self, request, prefix_id):
        value, note = "", ""
        if prefix_id:
            prefix = get_object_or_404(Prefix.objects.restrict(request.user, "view"), pk=prefix_id)
            value = lab.next_free(prefix.pk) or ""
            if not value:
                note = f"{prefix.prefix} has no free address."
        else:
            note = "Pick a prefix first."
        html = format_html(
            '<input type="text" name="ethernet_address" value="{}" maxlength="64" class="form-control" '
            'id="id_ethernet_address" aria-describedby="id_ethernet_address_helptext">',
            value,
        )
        if note:
            html += format_html('<div class="form-text text-danger">{}</div>', note)
        return HttpResponse(html)


class AddBoardTypePortsView(WizardView):
    """htmx: the info line listing the chosen device type's ports."""

    def get(self, request):
        raw = request.GET.get("device_type", "")
        dt = DeviceType.objects.restrict(request.user, "view").filter(pk=int(raw)).first() if re.fullmatch(r"\d+", raw, re.ASCII) else None
        if dt is None:
            return HttpResponse("")
        message = type_ports_message(dt.pk)
        return HttpResponse(format_html('<div class="alert alert-info mb-0">{}</div>', message.text))


AGENT_DOCS_URL = "https://tfcollins.github.io/netbox-dut/agent-and-api/#installing-the-agent-on-a-support-pc"


def _level(device, level: int) -> dict | None:
    check = CheckResult.objects.filter(device=device, level=level).first()
    return {"status": check.status, "items": check.items or []} if check else None


def _has_chip(board: Board) -> bool:
    return bool((board.device.custom_field_data or {}).get("daughter_board"))


class BoardFinishMixin(LoginRequiredMixin):
    def board(self, request, pk) -> Board:
        return get_object_or_404(
            Board.objects.restrict(request.user, "view").select_related("device", "exporter_host"), pk=pk
        )

    def context(self, board: Board, user) -> dict:
        pc = board.exporter_host
        has_scan = bool(pc) and lab.pc_scan(pc.pk)[1] is not None
        l1, l2 = _level(board.device, 1), _level(board.device, 2)
        chip = _has_chip(board)
        checks = list(board.device.dut_checks.filter(level__in=[1, 2]).order_by("level"))
        return {
            "object": board,
            "items": finish_items(
                board=board.device.name, pc=pc.name if pc else "the support PC", pc_has_scan=has_scan,
                level1=l1, level2=l2, has_chip=chip,
                managed=board.managed, apply_status=board.apply_status, apply_message=board.apply_message,
            ),
            "checks": checks,
            "can_activate": can_mark_active(l1, l2, has_chip=chip),
            "unknown_notes": accepted_unknown_notes(l1, l2, has_chip=chip),
            "can_change": user.has_perm("netbox_dut.change_board"),
            "agent_docs_url": AGENT_DOCS_URL,
        }


class BoardFinishView(BoardFinishMixin, View):
    def get(self, request, pk):
        board = self.board(request, pk)
        if board.state != BoardStateChoices.ONBOARDING:
            return redirect(board.get_absolute_url())
        return render(request, "netbox_dut/onboard/finish.html", self.context(board, request.user))


class BoardFinishItemsView(BoardFinishMixin, View):
    """htmx: the checklist, refreshed every 30 s."""

    def get(self, request, pk):
        board = self.board(request, pk)
        return render(request, "netbox_dut/onboard/_finish_items.html", self.context(board, request.user))


class BoardActivateView(PermissionRequiredMixin, BoardFinishMixin, View):
    http_method_names = ["post"]
    permission_required = "netbox_dut.change_board"

    def post(self, request, pk):
        board = get_object_or_404(
            Board.objects.restrict(request.user, "change").select_related("device"), pk=pk
        )
        if board.state != BoardStateChoices.ONBOARDING:
            messages.info(request, f"{board.device.name} is already {board.get_state_display().lower()}.")
            return redirect(board.get_absolute_url())
        if not can_mark_active(_level(board.device, 1), _level(board.device, 2), has_chip=_has_chip(board)):
            messages.error(request, "Not yet: every item of checks 1 and 2 must pass before the board can be marked active "
                           "(only power, and the catalog for a board with no chip, may stay unknown).")
            return redirect(reverse("plugins:netbox_dut:board_finish", args=[board.pk]))
        board.snapshot()
        board.state = BoardStateChoices.ACTIVE
        try:
            board.full_clean()
        except ValidationError as e:
            messages.error(request, f"Could not mark the board active: {'; '.join(e.messages)}")
            return redirect(reverse("plugins:netbox_dut:board_finish", args=[board.pk]))
        board.save()
        messages.success(request, format_html("{} is now active.", board.device.name))
        return redirect(board.get_absolute_url())
