"""Run a plan from ``plan.build_plan`` in one transaction (Django/NetBox).

Everything the Review step lists is written here or nothing is: any problem raises
``PlanError`` (naming the object and the wizard step to return to) and the transaction
rolls back. Change logging is active, so ObjectChange rows name the requesting user.
"""

from __future__ import annotations

from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from netbox.context_managers import event_tracking

from ..models import BOOT_FILE_FIELDS, Board
from .plan import Action, Ref

# Where the user goes to fix a problem with the object an action writes.
_STEP = {"pc": "pc", "board_device": "board", "board": "setup"}


class PlanError(Exception):
    def __init__(self, step: str, message: str):
        super().__init__(message)
        self.step = step
        self.message = message


def _step(action: Action) -> str:
    return _STEP.get(action.key, "wiring")


def _label(obj) -> str:
    dev = getattr(obj, "device", None)
    if dev is not None and hasattr(obj, "name") and type(obj).__name__ != "Device":
        return f"{dev.name} / {obj.name}"
    if type(obj).__name__ == "Board":
        return f"Board {obj.device.name}"
    return str(obj)


def _model(name: str):
    app_label, model_name = name.split(".")
    return apps.get_model(app_label, model_name)


class _Run:
    def __init__(self, request):
        self.request = request
        self.user = request.user
        self.made: dict[str, object] = {}
        self.action: Action | None = None

    def fail(self, message: str, step: str | None = None):
        raise PlanError(step or _step(self.action), message)

    def resolve(self, ref: Ref | None, step: str | None = None):
        if ref is None:
            return None
        if ref.key is not None:
            return self.made[ref.key]
        model = _model(ref.model)
        try:
            return model.objects.get(pk=ref.pk)
        except model.DoesNotExist:
            self.fail(f"{model._meta.verbose_name} #{ref.pk} no longer exists; choose it again", step)

    def save(self, obj, label=None, step=None, perm="add"):
        """full_clean, save, then check the user holds ``perm`` on it (a failure rolls everything back)."""
        label = label or _label(obj)
        try:
            with transaction.atomic():
                obj.full_clean()
                obj.save()
        except ValidationError as e:
            msgs = [m for ms in e.message_dict.values() for m in ms] if hasattr(e, "error_dict") else e.messages
            self.fail(f"{label}: " + "; ".join(msgs), step)
        except IntegrityError:
            self.fail(f"{label} could not be saved: another object already uses this name or address.", step)
        if not type(obj).objects.restrict(self.user, perm).filter(pk=obj.pk).exists():
            self.fail(f"You do not have permission to {perm} {label}", step)
        return obj

    # -- ops ---------------------------------------------------------------

    def op_device(self, a):
        from dcim.models import DeviceRole, Device

        role = DeviceRole.objects.filter(slug=a["role"]).first()
        if role is None:
            self.fail(f"Device role '{a['role']}' does not exist; create it in NetBox first")
        dev = Device(
            name=a["name"],
            role=role,
            device_type=self.resolve(a["device_type"]),
            site=self.resolve(a["site"]),
            location=self.resolve(a.get("location")),
            rack=self.resolve(a.get("rack")),
            serial=a.get("serial") or "",
        )
        dev.custom_field_data.update(a.get("custom_fields") or {})
        return self.save(dev, a["name"])

    def op_port(self, a):
        pc_step = "pc" if self.action.key.startswith("pc_port:") else None
        device = self.resolve(a["device"], pc_step)
        model = _model(a["model"])
        existing = model.objects.filter(device=device, name=a["name"]).first()
        if a.get("plug_outlet"):
            self.check_plug_outlet(a, device, model, existing)
        if not a["create"]:
            if existing is None:
                self.fail(f"{device.name} has no port named {a['name']}; pick another port or choose Add",
                          step="wiring")
            return existing
        # A new device's type already instantiated its templates, so the port may exist: fill it in.
        port = existing if existing and a["device"].key is not None else None
        if port is None:
            port = model(device=device, name=a["name"])
            if model._meta.model_name == "interface":
                port.type = "other"
        if a.get("description"):
            port.description = a["description"]
        port.custom_field_data.update(a.get("custom_fields") or {})
        return self.save(port, step=pc_step)

    def check_plug_outlet(self, a, device, model, existing):
        """A new plug's outlet is one its device type came with, or the only one: never one next to others."""
        if a["plug_outlet"] == "type":
            if existing is None:
                self.fail(f"{device.name}'s device type no longer comes with outlet {a['name']}; check the "
                          "plug in Wiring again.", step="wiring")
            return
        others = sorted(model.objects.filter(device=device).values_list("name", flat=True))
        if others:
            self.fail(f"{device.name}'s device type now comes with outlets {', '.join(others)}, so the wizard "
                      "will not add one next to them; check the plug in Wiring again.", step="wiring")

    def op_cable(self, a):
        from dcim.models import Cable

        ends = [self.resolve(a["a"]), self.resolve(a["b"])]
        for end in ends:
            if type(end).objects.filter(pk=end.pk, cable__isnull=False).exists():
                self.fail(f"{_label(end)} is already cabled", step="wiring")
        cable = Cable(a_terminations=[ends[0]], b_terminations=[ends[1]])
        return self.save(cable, f"Cable {_label(ends[0])} - {_label(ends[1])}")

    def op_ip(self, a):
        from ipam.models import IPAddress

        iface = self.resolve(a["interface"])
        if a.get("existing"):
            ip = self.resolve(a["existing"])
            if ip.assigned_object_id and ip.assigned_object != iface:
                self.fail(f"{ip.address} is already assigned to {ip.assigned_object}", step="wiring")
            ip.assigned_object = iface
            self.save(ip, str(ip.address), perm="change")
        else:
            ip = IPAddress(address=a["address"], status="active", assigned_object=iface)
            self.save(ip, a["address"])
        device = self.resolve(a["primary_of"])
        setattr(device, f"primary_ip{ip.address.version}", ip)
        # "add", not "change": the board device was created earlier in this same run (plan.build_plan
        # always creates it), so the user's add constraints are what must hold for it.
        self.save(device, device.name, perm="add")
        return ip

    def op_board(self, a):
        board = Board(
            device=self.resolve(a["device"]),
            setup=self.resolve(a["setup"]),
            exporter_host=self.resolve(a["exporter_host"], "pc"),
            state="onboarding",
            managed=True,
            apply_status="pending",
            apply_message="waiting for the agent",
            template_vars=a.get("template_vars") or {},
        )
        for key, value in (a.get("boot_files") or {}).items():
            if key not in BOOT_FILE_FIELDS:
                self.fail(f"Unknown boot file field {key}")
            setattr(board, key, value)
        return self.save(board)


def execute(actions: list[Action], request) -> Board:
    """Write everything ``actions`` describe, or nothing. Returns the new Board."""
    run = _Run(request)
    board = None
    with event_tracking(request), transaction.atomic():
        for action in actions:
            run.action = action
            obj = getattr(run, f"op_{action.op}")(action.args)
            run.made[action.key] = obj
            if action.op == "board":
                board = obj
    return board
