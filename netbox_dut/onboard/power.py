"""Power types exported from labgrid-plugins (pure: no Django/NetBox imports).

The data lives in ``data/power_types.json``; only env var *names* are kept,
never secrets.
"""

import json
import math
import re
from dataclasses import dataclass
from functools import lru_cache
from importlib import resources

from netbox_dut.graph import _natural


@dataclass(frozen=True)
class PowerFieldInfo:
    param: str
    prompt: str
    kind: str
    default: str | None
    choices: tuple[str, ...] | None
    scope: str = "device"  # "device": stored in labgrid_power; "outlet": the NetBox outlet's name


@dataclass(frozen=True)
class PowerTypeInfo:
    key: str
    label: str
    fields: tuple[PowerFieldInfo, ...]
    env: tuple[str, ...]


@lru_cache(maxsize=1)
def load_power_types() -> dict[str, PowerTypeInfo]:
    raw = resources.files("netbox_dut").joinpath("data/power_types.json").read_text("utf-8")
    data = json.loads(raw)
    types = {}
    for t in data["types"]:
        fields = tuple(
            PowerFieldInfo(
                f["param"],
                f["prompt"],
                f["kind"],
                f["default"],
                tuple(f["choices"]) if f["choices"] is not None else None,
                f.get("scope", "device"),
            )
            for f in t["fields"]
        )
        types[t["key"]] = PowerTypeInfo(t["key"], t["label"], fields, tuple(t["env"]))
    return types


def _get(type_key: str) -> PowerTypeInfo:
    try:
        return load_power_types()[type_key]
    except KeyError:
        raise ValueError(f"unknown power type {type_key}") from None


def labgrid_power_value(type_key: str, values: dict) -> dict:
    """Build the ``labgrid_power`` custom-field value: the device-scope answers; blank ones are omitted."""
    info = _get(type_key)
    allowed = {f.param for f in info.fields}
    unknown = sorted(set(values) - allowed)
    if unknown:
        raise ValueError(f"unknown parameter for power type {type_key}: {', '.join(unknown)}")
    out = {"type": type_key}
    for f in info.fields:
        if f.scope == "outlet":
            continue  # recorded as the outlet's name (plug_outlet_name), never in labgrid_power
        v = values.get(f.param)
        if v is None or (isinstance(v, str) and not v.strip()):
            continue
        out[f.param] = v.strip() if isinstance(v, str) else v
    return out


def parse_field_value(f: PowerFieldInfo, text: str):
    """Typed value of a non-blank answer ``text`` for field ``f``; ValueError("<what is wanted>") when it does not fit.

    Kind ``int`` is a whole number; ``float`` a finite number of 0 or more (e.g. seconds); others stay text.
    """
    if f.kind == "int":
        try:
            return int(text)
        except ValueError:
            raise ValueError("a whole number") from None
    if f.kind == "float":
        try:
            value = float(text)
        except ValueError:
            raise ValueError("a number of 0 or more") from None
        if not math.isfinite(value) or value < 0:
            raise ValueError("a number of 0 or more")
        return value
    return text


def required_env(type_key: str) -> list[str]:
    """Names of the environment variables the exporter needs for this type."""
    return list(_get(type_key).env)


# labgrid-plugins' ``client.SINGLE_OUTLET``: the outlet of a device whose type has no outlet field.
SINGLE_OUTLET = "1"
OUTLET_NAME_MAX = 64  # NetBox's PowerOutlet.name max_length


def outlet_field(type_key: str) -> PowerFieldInfo | None:
    """The field that picks the outlet on the device; None for a single switch."""
    return next((f for f in _get(type_key).fields if f.scope == "outlet"), None)


def _names(value) -> list[str]:
    return [v.strip() for v in ("" if value is None else str(value)).split(",") if v.strip()]


def outlet_answer(type_key: str, outlet: str, outlets: int) -> str | None:
    """What ``agent render`` reads as the outlet answer from NetBox outlet ``outlet``.

    Mirrors labgrid-plugins ``client.outlet_answer`` (``outlets`` is how many outlets the
    device has); None when the name does not give an answer.
    """
    field = outlet_field(type_key)
    if field is None:
        return None
    if field.kind == "int":
        return outlet if outlet.isdigit() else None
    if field.default == "" and outlets == 1:
        return ""
    return outlet


def _plain_number(name: str) -> bool:
    """ASCII digits with no leading zero (or just 0): what an unquoted YAML number reads back as itself."""
    return re.fullmatch(r"[0-9]+", name) is not None and str(int(name)) == name


def outlet_reads(type_key: str, outlet: str, outlets: int) -> str | None:
    """The outlet answer labgrid really ends up with from NetBox outlet ``outlet``, or None.

    ``outlet_answer`` (as labgrid-plugins reads it), except that a number-type answer must be a
    plain number: templates render it unquoted, so YAML reads ``010`` as octal 8 and ``08`` as a
    string, i.e. another outlet than the one named.
    """
    value = outlet_answer(type_key, outlet, outlets)
    field = outlet_field(type_key)
    if value is not None and field is not None and field.kind == "int" and not _plain_number(value):
        return None
    return value


def _wanted(type_key: str, value) -> tuple[list[str], str]:
    """The outlet answer as given (or the type's default when blank): (all names, the one wanted)."""
    field = outlet_field(type_key)
    names = _names(value) or _names(field.default if field else None)
    return names, (names[0] if names else "")


def _template_match(type_key: str, wanted: str, templates) -> str | None:
    """The template outlet labgrid reads back as ``wanted`` (with the true outlet count), or None."""
    templates = list(templates)
    count = len(templates)
    if outlet_field(type_key) is None:  # the device is the switch: its only outlet, or the one named 1
        return SINGLE_OUTLET if SINGLE_OUTLET in templates else (templates[0] if count == 1 else None)
    return next((t for t in templates if outlet_reads(type_key, t, count) == wanted), None)


def plug_outlet_name(type_key: str, values: dict, templates=()) -> str:
    """The new plug's outlet the board is cabled to.

    With outlet ``templates`` on the plug's device type: the template outlet the answer names
    (labgrid reads it back with the true outlet count). Without: the one outlet the wizard adds,
    named as ``adi-lg netbox add-hardware`` names it: the outlet answer (labgrid-plugins
    ``client.outlet_names``), or ``1`` when the type has no outlet field or the answer is blank.
    """
    field = outlet_field(type_key)
    _, wanted = _wanted(type_key, values.get(field.param) if field else None)
    name = wanted or SINGLE_OUTLET
    if templates:
        return _template_match(type_key, wanted, templates) or name
    return name


def _words(field: PowerFieldInfo) -> tuple[str, str]:
    """(what one outlet is called, what a blank answer means) for the type's outlet field."""
    prompt = field.prompt.lower()
    if "socket" in prompt:
        return "socket", "the whole strip"
    if "channel" in prompt:
        word = "channel group" if "group" in prompt else "channel"
        return word, f"the default {word}" if "default" in prompt else "the whole device"
    return "outlet", "the whole device"


def _listed(templates) -> str:
    return ", ".join(templates)


def _comes_with(device_type: str, templates) -> str:
    if not templates:
        return ""
    return f" {device_type} comes with outlet{'s' if len(templates) > 1 else ''} {_listed(templates)}."


def plug_outlet_problem(type_key: str, value, templates=(), device_type: str = "This device type") -> str | None:
    """Why the new plug's outlet answer would not come back from the outlet it is cabled to, or None.

    The rule: ``outlet_reads(type, outlet name, outlet count) == the answer given (or the
    type's default)``, where the count is the number of ``templates`` on the plug's device type
    (or 1 when it has none, as the wizard then adds just one). With templates the board is
    cabled to the matching template outlet; the wizard never adds one next to them.
    """
    templates = sorted(templates, key=_natural)
    count = len(templates) or 1
    field = outlet_field(type_key)
    names, wanted = _wanted(type_key, value)
    listed = _listed(templates)
    if field is None:
        if templates and _template_match(type_key, "", templates) is None:
            return (f"{device_type} comes with outlets {listed}, but this power type switches the whole device, "
                    f"so the board is cabled to outlet {SINGLE_OUTLET}, which it does not have; pick another "
                    "device type.")
        return None
    if len(names) > 1:
        return (
            f"One board gets one outlet, so give one outlet, not a list ({', '.join(names)}). "
            "For a board fed from several, add the device to NetBox with an outlet for each and cable them by hand."
        )
    if not names and field.default is None:
        return f"{field.prompt} is needed: it names the plug's outlet in NetBox."
    name = wanted or SINGLE_OUTLET
    if len(name) > OUTLET_NAME_MAX:
        return f"Too long for an outlet name in NetBox (at most {OUTLET_NAME_MAX} characters)."
    if templates and _template_match(type_key, wanted, templates) is not None:
        return None
    word, blank = _words(field)
    read_back = outlet_reads(type_key, name, count)
    if read_back != wanted:
        if read_back == "":
            blank = "the whole device" if blank.startswith("the whole") else blank  # a lone outlet: a plug
            return (
                f"labgrid reads the only outlet of a plug as {blank}, not {wanted}. Leave this blank for {blank}; "
                f"to switch one {word}, add the device to NetBox with an outlet for each and choose it under "
                "\"A free outlet already in NetBox\"." + _comes_with(device_type, templates)
            )
        if wanted == "":
            first = SINGLE_OUTLET if SINGLE_OUTLET in templates or not templates else templates[0]
            return (f"This device type has {count} outlets ({listed}), so labgrid would read outlet \"{first}\" as "
                    f"{word} {first}, not {blank}; give the {word}.")
        return ("labgrid cannot read " + wanted + " back from the outlet's name; use a whole number 0 or more."
                + _comes_with(device_type, templates))
    if not templates:
        return None
    zeros = [t for t in templates if re.fullmatch(r"[0-9]+", t) and not _plain_number(t)]
    readable = [t for t in templates if outlet_reads(type_key, t, count) is not None]
    if not readable:
        if field.kind == "int" and zeros:
            return (f"{device_type} comes with outlets {listed}, but labgrid would read those names as different "
                    f"numbers (leading zeros), so none can be chosen; rename the device type's outlet templates in "
                    f"NetBox (e.g. {zeros[0]} to {int(zeros[0])}), or pick another device type.")
        return (f"{device_type} comes with outlets {listed}, and labgrid can't read any of them as "
                f"{_noun(type_key, field)}; rename the device type's outlet templates to numbers in NetBox, or "
                "pick another device type.")
    problem = f"{device_type} comes with outlets {listed}; give the outlet answer that names one of them"
    if field.kind == "int" and zeros:
        them = _listed(zeros)
        return (problem + f" ({them} can't be chosen: labgrid would read {'it' if len(zeros) == 1 else 'them'} "
                f"as a different number).")
    return problem + "."


def _noun(type_key: str, field: PowerFieldInfo) -> str:
    """e.g. "an APC outlet number": the power type's make and the outlet field."""
    brand = _get(type_key).label.split()[0]
    if brand[:1].islower():
        brand = type_key
    noun = f"{brand} {field.prompt.lower()}"
    return f"{_article(noun)} {noun}"


def _article(noun: str) -> str:
    return "an" if noun[:1].lower() in "aeiou" else "a"


def switches_whole_device(type_key: str, outlets: int) -> bool:
    """True when labgrid switches the whole device whichever of its ``outlets`` outlets is used:
    the type has no outlet field, or its blank answer (e.g. a kasa plug) is what a lone outlet reads as
    and blank means the whole device (not, as for sigrok, a default channel group)."""
    field = outlet_field(type_key)
    if field is None:
        return True
    return _words(field)[1].startswith("the whole") and outlet_answer(type_key, SINGLE_OUTLET, outlets) == ""


def missing_settings(type_key: str, settings) -> list[str]:
    """Prompts of the device settings labgrid needs (no default) that ``settings`` lacks or leaves blank.

    labgrid-plugins' ``client.power_answers`` returns None without them, and render then sets up no power.
    """
    settings = settings if isinstance(settings, dict) else {}
    return [
        f.prompt for f in _get(type_key).fields
        if f.scope == "device" and f.default is None
        and (settings.get(f.param) is None or (isinstance(settings[f.param], str) and not settings[f.param].strip()))
    ]


def _whole_device_warning(device: str) -> tuple[str, str]:
    return ("whole_device", f"{device} switches as a whole; anything later plugged into its other outlets will be "
            "cycled with this board.")


def existing_outlet_warning(type_key: str, device: str, outlet: str, outlets: int) -> tuple[str, str] | None:
    """A warning (ack key, text) for existing outlet ``outlet`` of ``device`` that labgrid switches
    together with more than the board, or None. Call it only for outlets ``existing_outlet_problem`` passes."""
    if type_key not in load_power_types():
        return None
    field = outlet_field(type_key)
    if switches_whole_device(type_key, outlets) and outlets > 1:
        return _whole_device_warning(device)
    socket_like = re.fullmatch(r"[0-9]+", outlet) is not None and outlet != SINGLE_OUTLET
    if field is not None and outlets == 1 and socket_like and outlet_answer(type_key, outlet, 1) == "":
        word, blank = _words(field)
        if blank.startswith("the whole"):
            return ("one_outlet", f"{device} has one outlet in NetBox, so labgrid switches the whole device, not "
                    f"{word} {outlet}. If it is a strip, add its other outlets in NetBox first.")
        return ("one_outlet", f"{device} has one outlet in NetBox, so labgrid uses {blank}, not {word} {outlet}. "
                "If the device has more, add its other outlets in NetBox first.")
    return None


def plug_outlet_warning(type_key: str, plug: str, templates) -> tuple[str, str] | None:
    """A warning (ack key, text) for a new plug ``plug`` whose device type comes with several outlets
    (``templates``) that labgrid switches together, or None."""
    if len(templates) > 1 and switches_whole_device(type_key, len(templates)):
        return _whole_device_warning(plug)
    return None


def existing_outlet_problem(
    type_key: str, device: str, outlet: str, outlets: int, *, settings, cabled=()
) -> tuple[str, str] | None:
    """Why a board must not be cabled to existing outlet ``outlet`` of ``device`` (which has
    ``outlets`` outlets, power type ``type_key`` and ``labgrid_power`` value ``settings``), as
    (short reason, message), or None.

    labgrid must be able to switch it: a known power type with its required settings, an outlet
    name it reads back as the outlet answer (as agent render does), and, for a device it switches
    as a whole, no other board on it: ``cabled`` names what the device's other outlets are cabled
    to (one entry per cabled outlet).
    """
    if not type_key:
        return ("no labgrid_power type",
                f"{device} has no labgrid_power type in NetBox, so labgrid would not switch it; set its power type "
                "in NetBox, or pick another outlet.")
    if type_key not in load_power_types():
        return (f"unknown power type {type_key}",
                f"{device}'s labgrid_power type {type_key} is not a power type labgrid knows; fix it in NetBox, or "
                "pick another outlet.")
    if lacking := missing_settings(type_key, settings):
        what = " and ".join(lacking)
        return (f"labgrid power settings lack {what}",
                f"{device}'s labgrid power settings lack {what}; fill them in on the device in NetBox, or pick "
                "another outlet.")
    if switches_whole_device(type_key, outlets) and cabled:
        fed = ", ".join(dict.fromkeys(c for c in cabled if c)) or "another device"
        return (f"switches the whole device, also feeding {fed}",
                f"{device} is {_article(_get(type_key).label)} {_get(type_key).label}, which switches the whole "
                f"device, so power-cycling this board would also cycle {fed}. Pick an outlet on another plug.")
    field = outlet_field(type_key)
    if field is None or outlet_reads(type_key, outlet, outlets) is not None:
        return None
    if field.kind == "int" and re.fullmatch(r"[0-9]+", outlet):
        return ("labgrid would read this name as a different number",
                f'labgrid would read outlet "{outlet}" as a different number; rename it to {int(outlet)} in '
                "NetBox, or pick another outlet.")
    numbers = re.findall(r"\d+", outlet)
    rename = f"rename it to {numbers[0]} in NetBox" if len(numbers) == 1 else "rename it to a number in NetBox"
    return (f"labgrid can't read this name as {_noun(type_key, field)}",
            f'labgrid can\'t read outlet "{outlet}" of {device} as {_noun(type_key, field)}; {rename}, or pick '
            "another outlet.")
