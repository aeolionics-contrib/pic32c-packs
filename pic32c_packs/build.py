# SPDX-FileCopyrightText: 2026 Aeolionics, LLC
#
# SPDX-License-Identifier: MIT OR Apache-2.0

"""Apply patches to a vendor pack and write the clean pack.

A patch is one correction to the pin data, with the reason for it and the
place in the datasheet it rests on. Patches edit the ATDF files line by
line, so that a diff of a clean file against the vendor's shows the
corrections and nothing else. A patch that finds nothing to change is an
error: the vendor may have fixed it, or the patch may be wrong.

Operations (the `op` of a patch):

rename-pad      `from`, `to`; optionally `pinout` and `pins` to limit it.
                Without `pins`, signals on the pad follow it.
set-function    `signal`, `pad`, `function`: move a signal to another mux
                setting.
remove-signal   `signal`, `pad`.
remove-mux      `function`: remove every signal on that mux setting.
add-signal      `signal` as `instance`, `group`, `index`; `pad`, `function`,
                and optionally `ioset`. With `module`, an instance the
                device does not have yet is added under a module of that
                name.
add-pinout      a package the pack lacks: `pinout` (its name), `package`,
                `pins` (a table of pin to pad) and `variants`, each with an
                `ordercode` and the `like` ordering code of an existing
                variant to copy the other attributes from. `{device}` in
                either stands for the device's name.
add-pin         a pin a pinout lacks: `pinout`, `position` and `pad`.
set-ordercode   a variant's ordering code: `package`, `from` and `to`, with
                `{device}` for the device's name. Only the variant of that
                package changes: a pack may give two packages one code.
drop-device     leave the matching devices out of the clean pack, with
                every file of the pack that is named after them.

Every patch also has `id`, `devices` (a regular expression on device
names), `source` and `reason`.

A patch file can also mark devices, each entry with `devices` and `note`:

`[[unverified]]`     devices whose data could not be settled.
`[[not_orderable]]`  devices the vendor does not list, whatever their data.

Both stay in the clean pack and are listed in its `clean-pack.json`. A
generator should refuse the first and not offer the second.
"""

import json
import re
import zipfile
from pathlib import Path

from . import atdf, errata, support

NOTICE = "<!-- Changed from the vendor's file by pic32c-packs. PATCHES.md lists the changes. -->"

_OPS = {"rename-pad", "set-function", "remove-signal", "remove-mux", "add-signal", "add-pinout", "add-pin", "set-ordercode", "drop-device"}
_REQUIRED = {
    "rename-pad": {"from", "to"},
    "set-function": {"signal", "pad", "function"},
    "remove-signal": {"signal", "pad"},
    "remove-mux": {"function"},
    "add-signal": {"instance", "group", "pad", "function"},
    "add-pinout": {"pinout", "package", "pins", "variants"},
    "add-pin": {"pinout", "position", "pad"},
    "set-ordercode": {"package", "from", "to"},
    "drop-device": set(),
}
_ATTR = re.compile(r'([\w:.-]+)="([^"]*)"')
_OPEN = re.compile(r"<([\w:.-]+)\b")


class PatchError(Exception):
    pass


def validate(patch: dict) -> None:
    for key in ("id", "devices", "op", "source", "reason"):
        if not patch.get(key):
            raise PatchError(f"patch {patch.get('id', '?')}: no {key}")
    if patch["op"] not in _OPS:
        raise PatchError(f"patch {patch['id']}: unknown op {patch['op']}")
    missing = _REQUIRED[patch["op"]] - set(patch)
    if missing:
        raise PatchError(f"patch {patch['id']}: {patch['op']} needs {', '.join(sorted(missing))}")


def _set_attr(line: str, name: str, value: str) -> str:
    return re.sub(rf'\b{re.escape(name)}="[^"]*"', f'{name}="{value}"', line, count=1)


def _add_pinout(text: str, patch: dict) -> tuple[str, int]:
    """The ATDF text with a pinout and its variants added."""
    lines = text.split("\n")
    out: list[str] = []
    added = 0
    wanted = {variant["like"]: variant["ordercode"] for variant in patch["variants"]}
    new_variants: list[str] = []
    pin_indent = pinout_indent = None
    for line in lines:
        tag = _OPEN.search(line)
        name = tag.group(1) if tag else None
        attrs = dict(_ATTR.findall(line))
        if name == "variant" and attrs.get("ordercode") in wanted:
            new = line.replace(f'"{attrs["ordercode"]}"', f'"{wanted[attrs["ordercode"]]}"')
            new = _set_attr(_set_attr(new, "package", patch["package"]), "pinout", patch["pinout"])
            new_variants.append(new)
        elif name == "pinout":
            if attrs.get("name") == patch["pinout"]:
                raise PatchError(f"patch {patch['id']}: there is a pinout {patch['pinout']} already")
            pinout_indent = line[: len(line) - len(line.lstrip())]
        elif name == "pin" and pin_indent is None:
            pin_indent = line[: len(line) - len(line.lstrip())]
        if "</variants>" in line:
            if len(new_variants) != len(wanted):
                raise PatchError(f"patch {patch['id']}: not every variant to copy was found")
            out += new_variants
            added += len(new_variants)
        elif "</pinouts>" in line:
            if pinout_indent is None or pin_indent is None:
                raise PatchError(f"patch {patch['id']}: no pinout to model the new one on")
            out.append(f'{pinout_indent}<pinout name="{patch["pinout"]}" caption="{patch["pinout"]}">')
            out += [f'{pin_indent}<pin position="{pin}" pad="{pad}"/>' for pin, pad in patch["pins"].items()]
            out.append(f"{pinout_indent}</pinout>")
            added += 1
        out.append(line)
    return "\n".join(out), added


def apply_patch(text: str, patch: dict) -> tuple[str, int]:
    """The ATDF text with one patch applied, and how many lines it changed."""
    op = patch["op"]
    if op == "add-pinout":
        return _add_pinout(text, patch)
    out: list[str] = []
    changed = 0
    pinout = None
    instance = None
    last_signal = None  # index in `out` of the instance's last signal line
    found_instance = False
    pins = {str(pin) for pin in patch.get("pins", [])}
    positions: set[str | None] = set()  # the pins of the pinout being read
    last_pin = None

    for line in text.split("\n"):
        tag = _OPEN.search(line)
        attrs = dict(_ATTR.findall(line))
        name = tag.group(1) if tag else None
        if name == "pinout":
            pinout = attrs.get("name")
            positions, last_pin = set(), None
        elif name == "pin":
            positions.add(attrs.get("position"))
            last_pin = line
        elif name == "instance":
            instance = attrs.get("name")
            last_signal = None
            found_instance = found_instance or instance == patch.get("instance")

        if "</pinout>" in line and op == "add-pin" and pinout == patch["pinout"]:
            # After the pinout's last pin, laid out as that one is.
            if last_pin is None:
                raise PatchError(f"patch {patch['id']}: pinout {pinout} has no pins to add one after")
            if str(patch["position"]) not in positions:
                indent = last_pin[: len(last_pin) - len(last_pin.lstrip())]
                out.append(f'{indent}<pin position="{patch["position"]}" pad="{patch["pad"]}"/>')
                changed += 1
        if name == "variant" and op == "set-ordercode":
            if attrs.get("package") == patch["package"] and attrs.get("ordercode") == patch["from"]:
                for attr in ("ordercode", "mhc:ordercode"):
                    if attr in attrs:
                        line = _set_attr(line, attr, patch["to"])
                changed += 1
        elif name == "pin" and op == "rename-pad":
            if (
                attrs.get("pad") == patch["from"]
                and patch.get("pinout") in (None, pinout)
                and (not pins or attrs.get("position") in pins)
            ):
                line = _set_attr(line, "pad", patch["to"])
                changed += 1
        elif name == "signal":
            signal = f"{instance}_{attrs.get('group', '')}{attrs.get('index', '')}"
            here = attrs.get("pad") == patch.get("pad") and signal == patch.get("signal")
            if op == "rename-pad" and not pins and attrs.get("pad") == patch["from"]:
                line = _set_attr(line, "pad", patch["to"])
                changed += 1
            elif op == "set-function" and here and attrs.get("function") != patch["function"]:
                line = _set_attr(line, "function", patch["function"])
                changed += 1
            elif op == "remove-signal" and here:
                changed += 1
                continue
            elif op == "remove-mux" and attrs.get("function") == patch["function"]:
                changed += 1
                continue
            last_signal = len(out)
        elif "</instance>" in line and op == "add-signal" and instance == patch["instance"]:
            if last_signal is None:
                raise PatchError(f"patch {patch['id']}: {instance} has no signals to add one beside")
            model = out[last_signal]
            indent = model[: len(model) - len(model.lstrip())]
            fields = [f'group="{patch["group"]}"']
            if patch.get("index") is not None:
                fields.append(f'index="{patch["index"]}"')
            fields += [f'function="{patch["function"]}"', f'pad="{patch["pad"]}"']
            if patch.get("ioset") is not None:
                fields.append(f'ioset="{patch["ioset"]}"')
            out.insert(last_signal + 1, f"{indent}<signal {' '.join(fields)}/>")
            changed += 1
        elif "</peripherals>" in line and op == "add-signal" and not found_instance:
            if not patch.get("module"):
                raise PatchError(f"patch {patch['id']}: no instance {patch['instance']}, and no module given to add it under")
            indent = line[: len(line) - len(line.lstrip())]
            fields = [f'group="{patch["group"]}"']
            if patch.get("index") is not None:
                fields.append(f'index="{patch["index"]}"')
            fields += [f'function="{patch["function"]}"', f'pad="{patch["pad"]}"']
            if patch.get("ioset") is not None:
                fields.append(f'ioset="{patch["ioset"]}"')
            out += [
                f'{indent}  <module name="{patch["module"]}">',
                f'{indent}    <instance name="{patch["instance"]}">',
                f"{indent}      <signals>",
                f"{indent}        <signal {' '.join(fields)}/>",
                f"{indent}      </signals>",
                f"{indent}    </instance>",
                f"{indent}  </module>",
            ]
            found_instance = True
            changed += 1
        if "</instance>" in line:
            instance = None
        out.append(line)
    return "\n".join(out), changed


def patch_device(text: str, device_name: str, patches: list[dict]) -> tuple[str | None, list[tuple[str, int]]]:
    """One ATDF with every matching patch applied.

    Returns the new text, or None if a patch drops the device, and the
    patches that matched the device with how many lines each changed.
    """
    applied: list[tuple[str, int]] = []
    for patch in patches:
        if not re.fullmatch(patch["devices"], device_name):
            continue
        if patch["op"] == "drop-device":
            return None, [(patch["id"], 1)]
        if patch["op"] == "add-pinout":
            patch = {
                **patch,
                "variants": [
                    {key: value.replace("{device}", device_name) for key, value in variant.items()}
                    for variant in patch["variants"]
                ],
            }
        if patch["op"] == "set-ordercode":
            patch = {**patch, "from": patch["from"].replace("{device}", device_name), "to": patch["to"].replace("{device}", device_name)}
        text, changed = apply_patch(text, patch)
        applied.append((patch["id"], changed))
    if any(changed for _, changed in applied):
        head, newline, rest = text.partition("\n")
        text = f"{head}{newline}{NOTICE}\n{rest}" if head.startswith("<?xml") else f"{NOTICE}\n{text}"
    return text, applied


def build_pack(
    pack_path: str,
    out_dir: str,
    patch_file: dict,
    support_file: dict | None = None,
    errata_file: dict | None = None,
) -> list[str]:
    """Write the clean pack as a directory tree. Returns a line per patch.

    `support_file` is a support file (see `support`): what the devices
    need around them. It is checked against the patched devices and
    written to the clean pack as `support.json`.

    `errata_file` is an errata file (see `errata`): the limits a silicon
    errata document puts on pads. It is checked against the patched
    devices and written to the clean pack as `errata.json`.
    """
    patches = patch_file.get("patch", [])
    for patch in patches:
        validate(patch)
    ids = [patch["id"] for patch in patches]
    if len(ids) != len(set(ids)):
        raise PatchError("two patches share an id")

    unverified_rules = patch_file.get("unverified", [])
    not_orderable_rules = patch_file.get("not_orderable", [])
    for rule in unverified_rules + not_orderable_rules:
        if not rule.get("devices") or not rule.get("note"):
            raise PatchError("an unverified or not_orderable entry needs devices and note")
    unverified: dict[str, str] = {}
    not_orderable: dict[str, str] = {}

    out = Path(out_dir)
    totals: dict[str, list[str]] = {patch["id"]: [] for patch in patches}
    matched: set[str] = set()
    # The pads and signals of the devices the support file is for.
    pads: set[str] = set()
    signals: set[str] = set()
    packages: dict[str, set[str]] = {}
    # The devices the errata file is for.
    limited: list[atdf.Device] = []
    with zipfile.ZipFile(pack_path) as pack:
        # Devices a patch drops: every file named after one stays out.
        dropped: set[str] = set()
        for name in pack.namelist():
            if name.endswith(".atdf"):
                device = name.rsplit("/", 1)[-1][: -len(".atdf")]
                if any(p["op"] == "drop-device" and re.fullmatch(p["devices"], device) for p in patches):
                    dropped.add(device)
        for name in pack.namelist():
            if name.endswith("/"):
                continue
            if not name.endswith(".atdf") and any(device.lower() in name.lower() for device in dropped):
                continue
            data = pack.read(name)
            if name.endswith(".atdf"):
                device = name.rsplit("/", 1)[-1][: -len(".atdf")]
                text, applied = patch_device(data.decode("utf-8"), device, patches)
                for patch_id, changed in applied:
                    matched.add(patch_id)
                    if changed:
                        totals[patch_id].append(device)
                if text is None:
                    continue
                for rule in unverified_rules:
                    if re.fullmatch(rule["devices"], device):
                        unverified[device] = rule["note"]
                for rule in not_orderable_rules:
                    if re.fullmatch(rule["devices"], device):
                        not_orderable[device] = rule["note"]
                read = atdf.read_device(text.encode("utf-8"), name)  # still well formed
                if support_file and re.fullmatch(support_file.get("devices", ""), device):
                    pads.update(pad for pinout in read.pinouts.values() for pad in pinout.values())
                    signals.update(signal.name() for signal in read.signals)
                    for variant in read.variants:
                        packages.setdefault(variant.package, set()).add(variant.ordercode)
                if errata_file and re.fullmatch(errata_file.get("devices", ""), device):
                    limited.append(read)
                data = text.encode("utf-8")
            target = out / name
            if not target.resolve().is_relative_to(out.resolve()):
                raise PatchError(f"{name}: path leaves the output directory")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)

    stale = [patch_id for patch_id in matched if not totals[patch_id]]
    if stale:
        raise PatchError("patches that matched devices but changed nothing: " + ", ".join(sorted(stale)))

    lines = []
    notes = [f"# Changes from {Path(pack_path).name}", ""]
    if not any(totals.values()):
        notes.append("None.")
    for patch in patches:
        devices = totals[patch["id"]]
        if not devices:
            continue
        lines.append(f"{patch['id']}: {len(devices)} devices")
        notes += [
            f"## {patch['id']}",
            "",
            f"- Change: {_describe(patch)}",
            f"- Source: {patch['source']}",
            f"- Reason: {patch['reason']}",
            f"- Devices: {', '.join(sorted(devices))}",
            "",
        ]
    if unverified:
        notes += ["## Unverified devices", "", "Not to be relied on:", ""]
        notes += [f"- {device}: {note}" for device, note in sorted(unverified.items())]
        notes.append("")
    if not_orderable:
        notes += ["## Devices the vendor does not list", ""]
        notes += [f"- {device}: {note}" for device, note in sorted(not_orderable.items())]
    (out / "PATCHES.md").write_text("\n".join(notes).rstrip() + "\n", encoding="utf-8")
    manifest = {
        "source": Path(pack_path).name,
        "patches": {patch["id"]: sorted(totals[patch["id"]]) for patch in patches if totals[patch["id"]]},
        "dropped": sorted(dropped),
        "unverified": dict(sorted(unverified.items())),
        "not_orderable": dict(sorted(not_orderable.items())),
    }
    if support_file:
        if not pads:
            raise PatchError("the support file is for no device of this pack")
        checked = support.check(support_file, pads, signals, packages)
        (out / "support.json").write_text(json.dumps(checked, indent=2) + "\n", encoding="utf-8")
        manifest["support"] = "support.json"
        lines.append(f"support: {len(checked['supply'])} supplies, {len(checked['termination'])} terminations, {len(checked['package'])} packages")
    if errata_file:
        if not limited:
            raise PatchError("the errata file is for no device of this pack")
        checked = errata.check(errata_file, limited)
        (out / "errata.json").write_text(json.dumps(checked, indent=2) + "\n", encoding="utf-8")
        manifest["errata"] = "errata.json"
        lines.append(f"errata: {checked['document']}{checked['revision']}, {len(checked['limit'])} limits")
    (out / "clean-pack.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return lines


def _describe(patch: dict) -> str:
    op = patch["op"]
    if op == "rename-pad":
        where = f", pins {', '.join(str(pin) for pin in patch['pins'])}" if patch.get("pins") else ""
        return f"pad {patch['from']} renamed {patch['to']}{where}"
    if op == "set-function":
        return f"{patch['signal']} on {patch['pad']} moved to mux {patch['function']}"
    if op == "remove-signal":
        return f"{patch['signal']} removed from {patch['pad']}"
    if op == "remove-mux":
        return f"every signal on mux {patch['function']} removed"
    if op == "add-signal":
        return f"{patch['instance']}_{patch['group']}{patch.get('index', '')} added on {patch['pad']}, mux {patch['function']}"
    if op == "add-pinout":
        return f"package {patch['package']} added as pinout {patch['pinout']}, {len(patch['pins'])} pins"
    if op == "add-pin":
        return f"pin {patch['position']} added to pinout {patch['pinout']}, on pad {patch['pad']}"
    if op == "set-ordercode":
        return f"ordering code {patch['from']} of {patch['package']} is {patch['to']}"
    return "device left out, with the pack's files named after it"
