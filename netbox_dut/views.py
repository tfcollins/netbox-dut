"""The Connections tab on Device: one diagram of everything cabled to a DUT."""

import json
from datetime import timedelta

from django.apps import apps
from django.contrib import messages
from django.contrib.auth.mixins import PermissionRequiredMixin
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render as render_template
from django.utils import timezone
from django.utils.safestring import mark_safe
from django.utils.text import slugify
from django.views import View

from dcim.models import Device
from netbox.plugins import get_plugin_config
from netbox.views import generic
from utilities.views import ViewTab, register_model_view

from . import filtersets, forms, tables
from .apply import StaleProposal, apply_proposal, dismiss_proposal
from .choices import ApplyStatusChoices, ProposalStatusChoices
from .collect import collect
from .manage import manage_blockers
from .graph import KIND_LABELS, build
from .models import Board, CheckResult, HostScan, ProposedChange, Setup
from .render import KIND_COLORS, render

STALE_AGENT = timedelta(minutes=15)
_SEVERITY = {"pass": 0, "unknown": 1, "drift": 2, "fail": 3}


def is_dut(device) -> bool:
    roles = get_plugin_config("netbox_dut", "roles") or []
    return bool(device.role_id) and device.role.slug in roles


def edge_status(device, diagram) -> dict[tuple[str, str], str]:
    """``(kind, dut_port) -> worst status`` from check items that name one of the DUT's ports."""
    ports = {(e.kind, e.dut_port) for _, e in diagram.edges}
    out: dict[tuple[str, str], str] = {}
    for check in device.dut_checks.all():
        for item in check.items or []:
            key = (item.get("kind"), item.get("item"))
            status = item.get("status")
            if key in ports and status in _SEVERITY and _SEVERITY[status] >= _SEVERITY.get(out.get(key), -1):
                out[key] = status
    return out


@register_model_view(Device, "dut_connections", path="connections")
class DeviceConnectionsView(generic.ObjectView):
    queryset = Device.objects.all()
    template_name = "netbox_dut/connections.html"
    tab = ViewTab(label="Connections", visible=is_dut, weight=450, permission="dcim.view_device")

    def get(self, request, *args, **kwargs):
        if request.GET.get("format") == "svg":
            device = self.get_object(**kwargs)
            diagram = build(*collect(device))
            body = '<?xml version="1.0" encoding="utf-8"?>\n' + render(
                diagram, inline=False, edge_status=edge_status(device, diagram)
            )
            response = HttpResponse(body, content_type="image/svg+xml")
            response["Content-Disposition"] = f'attachment; filename="{slugify(str(device))}-connections.svg"'
            return response
        return super().get(request, *args, **kwargs)

    def get_extra_context(self, request, instance):
        diagram = build(*collect(instance))
        board = Board.objects.select_related("setup", "exporter_host").filter(device=instance).first()
        coordinator = (get_plugin_config("netbox_dut", "coordinator_url") or "").rstrip("/")
        return {
            "board": board,
            "checks": list(instance.dut_checks.all()),
            "open_proposals": ProposedChange.objects.filter(board_name=instance.name, status="open"),
            "coordinator_place_url": f"{coordinator}/places/{instance.name}" if coordinator else "",
            "svg": mark_safe(render(diagram, edge_status=edge_status(instance, diagram))),  # noqa: S308 - svgwrite escapes all text
            "diagram": diagram,
            "is_dut": is_dut(instance),
            "kind_labels": KIND_LABELS,
            "kind_colors": KIND_COLORS,
        }


# --- Setup ---------------------------------------------------------------------------------------


@register_model_view(Setup, "list", path="", detail=False)
class SetupListView(generic.ObjectListView):
    queryset = Setup.objects.all()
    table = tables.SetupTable
    filterset = filtersets.SetupFilterSet
    filterset_form = forms.SetupFilterForm


@register_model_view(Setup)
class SetupView(generic.ObjectView):
    queryset = Setup.objects.all()
    template_name = "netbox_dut/setup.html"

    def get_extra_context(self, request, instance):
        return {"boards": instance.boards.select_related("device")}


@register_model_view(Setup, "add", detail=False)
@register_model_view(Setup, "edit")
class SetupEditView(generic.ObjectEditView):
    queryset = Setup.objects.all()
    form = forms.SetupForm


@register_model_view(Setup, "delete")
class SetupDeleteView(generic.ObjectDeleteView):
    queryset = Setup.objects.all()


# --- Board ---------------------------------------------------------------------------------------


@register_model_view(Board, "list", path="", detail=False)
class BoardListView(generic.ObjectListView):
    queryset = tables.with_open_proposals(
        Board.objects.select_related("device", "setup", "exporter_host").prefetch_related("device__dut_checks")
    )
    table = tables.BoardTable
    filterset = filtersets.BoardFilterSet
    filterset_form = forms.BoardFilterForm
    template_name = "netbox_dut/board_list.html"


@register_model_view(Board)
class BoardView(generic.ObjectView):
    queryset = Board.objects.select_related("device", "setup", "exporter_host")
    template_name = "netbox_dut/board.html"

    def get_extra_context(self, request, instance):
        coordinator = (get_plugin_config("netbox_dut", "coordinator_url") or "").rstrip("/")
        return {
            "apply_color": ApplyStatusChoices.colors.get(instance.apply_status, "gray"),
            "can_change": request.user.has_perm("netbox_dut.change_board"),
            "checks": list(instance.device.dut_checks.all()),
            "open_proposals": ProposedChange.objects.filter(board_name=instance.device.name, status="open"),
            "coordinator_place_url": f"{coordinator}/places/{instance.device.name}" if coordinator else "",
        }


@register_model_view(Board, "add", detail=False)
@register_model_view(Board, "edit")
class BoardEditView(generic.ObjectEditView):
    queryset = Board.objects.all()
    form = forms.BoardForm


@register_model_view(Board, "delete")
class BoardDeleteView(generic.ObjectDeleteView):
    queryset = Board.objects.all()


def _check_level(device, level: int) -> dict | None:
    check = CheckResult.objects.filter(device=device, level=level).first()
    return {"status": check.status, "items": check.items or []} if check else None


class _BoardSwitch(PermissionRequiredMixin, View):
    """POST only; the changelog entry (user, before/after) comes from NetBox's request-level event tracking."""

    permission_required = "netbox_dut.change_board"
    http_method_names = ["post"]

    def post(self, request, pk):
        board = get_object_or_404(Board.objects.restrict(request.user, "change").select_related("device"), pk=pk)
        board.snapshot()
        self.switch(request, board)
        return redirect(board.get_absolute_url())

    def switch(self, request, board):
        raise NotImplementedError


class BoardManageView(_BoardSwitch):
    def switch(self, request, board):
        blockers = manage_blockers(_check_level(board.device, 1), _check_level(board.device, 2))
        if blockers:
            messages.error(request, "Not managed yet: NetBox and the lab must agree first. " + " | ".join(blockers))
            return
        board.managed = True
        board.apply_status = ApplyStatusChoices.PENDING
        board.apply_message = "waiting for the agent"
        board.save()
        messages.success(request, f"{board.device.name} is now managed: the agent will deploy its exporter config.")


UNMANAGE_WAITING = "waiting for the agent to revert"


class BoardUnmanageView(_BoardSwitch):
    def switch(self, request, board):
        if not board.managed:
            messages.info(request, f"{board.device.name} is not managed.")
            return
        board.managed = False
        if board.applied_hash:
            # The agent applied it, so it holds the board and reports the revert (pending or failed, then
            # not_managed, which also clears the hash). Without an applied hash it holds nothing to wait for.
            board.apply_status = ApplyStatusChoices.PENDING
            board.apply_message = UNMANAGE_WAITING
            board.save()
            messages.success(
                request, f"{board.device.name} is no longer managed: the agent reverts it once its places are free."
            )
            return
        board.apply_status = ApplyStatusChoices.NOT_MANAGED
        board.apply_message = ""
        board.save()
        messages.success(request, f"{board.device.name} is no longer managed.")


# --- ProposedChange --------------------------------------------------------------------------------


def _target_name(model_label, pk) -> str:
    """'bench2' for a device, 'console-pc / bench2-uart' for a port; '<model> #<id>' when gone."""
    try:
        model = apps.get_model(model_label)
        obj = model.objects.filter(pk=pk).first()
    except (LookupError, ValueError, TypeError):
        obj = None
    if obj is None:
        return f"{str(model_label).split('.')[-1]} #{pk}"
    device = getattr(obj, "device", None)
    return f"{device} / {obj}" if device is not None and device != obj else str(obj)


def describe_op(op: dict) -> str:
    """One op in plain words."""
    kind = op.get("op")
    if kind == "set_board":
        parts = ", ".join(f"{k} = {_short(v)}" for k, v in op.get("fields", {}).items())
        return f"On board {op.get('board')}: set {parts}"
    if kind == "set_custom_field":
        target = _target_name(op.get("model", ""), op.get("id"))
        return f"Set {op.get('field')} on {target} to {_short(op.get('after'))} (now {_short(op.get('before'))})"
    if kind == "set_primary_ip":
        target = _target_name("dcim.device", op.get("id"))
        return f"Set primary IP on {target} to {op.get('after')} (now {_short(op.get('before'))})"
    return f"Unknown op {kind!r}"


def _short(value) -> str:
    return "unset" if value in (None, "", {}, []) else (value if isinstance(value, str) else json.dumps(value, sort_keys=True))


@register_model_view(ProposedChange, "list", path="", detail=False)
class ProposedChangeListView(generic.ObjectListView):
    queryset = ProposedChange.objects.all()
    table = tables.ProposedChangeTable
    filterset = filtersets.ProposedChangeFilterSet
    filterset_form = forms.ProposedChangeFilterForm
    actions = {}  # read-only: proposals come from agent reports


@register_model_view(ProposedChange)
class ProposedChangeView(generic.ObjectView):
    queryset = ProposedChange.objects.all()
    template_name = "netbox_dut/proposedchange.html"

    def get_extra_context(self, request, instance):
        return {
            "op_lines": [describe_op(op) for op in instance.ops],
            "found_json": json.dumps(instance.found, indent=2, sort_keys=True),
            "netbox_json": json.dumps(instance.netbox, indent=2, sort_keys=True),
            "can_resolve": request.user.has_perm("netbox_dut.change_proposedchange"),
            "is_open": instance.status == ProposalStatusChoices.OPEN,
        }


class _ProposalAction(PermissionRequiredMixin, View):
    permission_required = "netbox_dut.change_proposedchange"
    http_method_names = ["post"]

    def act(self, request, proposal):
        raise NotImplementedError

    def post(self, request, pk):
        proposal = get_object_or_404(ProposedChange, pk=pk)
        try:
            self.act(request, proposal)
        except StaleProposal as exc:
            messages.warning(request, f"Not applied, a value changed since the report: {exc}. The proposal is now stale.")
        except ValueError as exc:
            messages.error(request, f"Not applied: {exc}")
        return redirect(proposal.get_absolute_url())


class ProposalApplyView(_ProposalAction):
    def act(self, request, proposal):
        apply_proposal(proposal, request.user)
        messages.success(request, "Applied.")


class ProposalDismissView(_ProposalAction):
    def act(self, request, proposal):
        dismiss_proposal(proposal, request.user)
        messages.success(request, "Dismissed.")


# --- Hosts -----------------------------------------------------------------------------------------


class HostsView(PermissionRequiredMixin, View):
    permission_required = "netbox_dut.view_hostscan"

    def get(self, request):
        cutoff = timezone.now() - STALE_AGENT
        hosts = [{"scan": h, "stale": h.scanned_at < cutoff} for h in HostScan.objects.select_related("device")]
        return render_template(request, "netbox_dut/hosts.html", {"hosts": hosts})
