# SPDX-FileCopyrightText: 2026 Aeolionics, LLC
#
# SPDX-License-Identifier: MIT OR Apache-2.0

"""What a device needs around it: the support file of a clean pack.

A device pack says which pad is which. It does not say that every VDDIO
pin wants two capacitors, or that the reset pin wants a pull-up. That is
in the datasheet, as a figure, and a `support/*.toml` file holds it as
data so that generators can draw it. `check` validates such a file and
returns what goes into the clean pack as `support.json`.

A file has:

`devices`            the devices it is for (a regular expression).
`source`             where in the datasheet it comes from; an entry may
                     carry its own.
`[[supply]]`         `name`, `pads`, `ground`; `kind`, "digital" (the
                     default) or "analog"; `each_pin`, the capacitor at
                     every pin; `second`, the second capacitor a datasheet
                     draws beside it for high-frequency noise; `rail`, the
                     capacitors once for the supply; `ferrite`, the bead
                     feeding it; `needed_for` and `otherwise = "ground"`
                     for a supply that is tied off when the design does
                     not use what it powers.

The file records what the datasheet shows. Which of it a design fits (the
second capacitors, a ferrite on a digital supply) is for the generator
and the designer: `kind` and `second` are there so they can tell.
`[[package]]`        a package by the pack's `name` for it: the ordering
                     `code`, a `description`, whether it has an
                     `exposed_pad`, and the vendor's drawings of its
                     `outline` and `land_pattern`, which a footprint is
                     made from.
`[[termination]]`    one pin, named by `pad` or by `signal`: `series`
                     resistor, then `pull` resistor `to` a supply's name
                     or "ground", and `capacitor` to ground. `use` limits
                     it to designs where the pin does that job.
"""

import re

_VALUE = re.compile(r"\d+(\.\d+)?[pnumkM]?|\d+R(\d+)?")
_SUPPLY_KEYS = {"name", "pads", "ground", "kind", "voltage", "each_pin", "second", "rail", "ferrite", "needed_for", "otherwise", "source", "note"}
_PACKAGE_KEYS = {"name", "code", "description", "exposed_pad", "outline", "land_pattern", "source", "note"}
_TERMINATION_KEYS = {"pad", "signal", "use", "series", "pull", "to", "capacitor", "tolerance", "source", "note"}


class SupportError(Exception):
    pass


def _values(entry: dict, keys: tuple[str, ...], where: str) -> None:
    for key in keys:
        found = entry.get(key, [])
        for value in found if isinstance(found, list) else [found]:
            if not _VALUE.fullmatch(value):
                raise SupportError(f"{where}: {key} {value!r} is not a value such as 100n, 33u, 22R or 1k")


def check(data: dict, pads: set[str], signals: set[str], packages: dict[str, set[str]] | None = None) -> dict:
    """Validate a support file against the pack it goes with.

    `pads` and `signals` are every pad and signal name of the devices it
    is for, and `packages` their packages with the ordering codes of each,
    so that a misspelt name or a code the pack does not have is caught
    here. Returns the file as it goes into the clean pack, each entry with
    its source.
    """
    for key in ("devices", "source"):
        if not data.get(key):
            raise SupportError(f"the support file needs {key}")
    supplies = []
    for entry in data.get("supply", []):
        where = f"supply {entry.get('name', '?')}"
        unknown = set(entry) - _SUPPLY_KEYS
        if unknown or not entry.get("name") or not entry.get("pads") or not entry.get("ground"):
            raise SupportError(f"{where}: needs name, pads and ground" + (f"; unknown: {', '.join(sorted(unknown))}" if unknown else ""))
        for pad in [*entry["pads"], entry["ground"]]:
            if pad not in pads:
                raise SupportError(f"{where}: no device has a pad {pad}")
        _values(entry, ("each_pin", "second", "rail"), where)
        if entry.get("kind", "digital") not in ("digital", "analog"):
            raise SupportError(f'{where}: kind is "digital" or "analog"')
        if entry.get("otherwise", "ground") != "ground" or ("otherwise" in entry) != ("needed_for" in entry):
            raise SupportError(f'{where}: needed_for goes with otherwise = "ground"')
        supplies.append({"source": data["source"], "kind": "digital", **entry})
    names = {entry["name"] for entry in supplies}
    if len(names) < len(supplies):
        raise SupportError("two supplies share a name")

    terminations = []
    for entry in data.get("termination", []):
        where = f"termination {entry.get('pad') or entry.get('signal') or '?'}"
        unknown = set(entry) - _TERMINATION_KEYS
        if unknown or ("pad" in entry) == ("signal" in entry):
            raise SupportError(f"{where}: needs a pad or a signal, not both" + (f"; unknown: {', '.join(sorted(unknown))}" if unknown else ""))
        if "pad" in entry and entry["pad"] not in pads:
            raise SupportError(f"{where}: no device has that pad")
        if "signal" in entry and entry["signal"] not in signals:
            raise SupportError(f"{where}: no device has that signal")
        if not any(key in entry for key in ("series", "pull", "capacitor")):
            raise SupportError(f"{where}: needs a series, pull or capacitor")
        _values(entry, ("series", "pull", "capacitor"), where)
        if ("pull" in entry) != ("to" in entry):
            raise SupportError(f"{where}: pull goes with to")
        if "to" in entry and entry["to"] != "ground" and entry["to"] not in names:
            raise SupportError(f"{where}: to {entry['to']!r} is neither ground nor a supply's name")
        terminations.append({"source": data["source"], **entry})

    described = []
    for entry in data.get("package", []):
        where = f"package {entry.get('name', '?')}"
        unknown = set(entry) - _PACKAGE_KEYS
        if unknown or not entry.get("name") or not entry.get("code"):
            raise SupportError(f"{where}: needs name and code" + (f"; unknown: {', '.join(sorted(unknown))}" if unknown else ""))
        if packages is not None:
            if entry["name"] not in packages:
                raise SupportError(f"{where}: no device has that package")
            if not any(code.endswith("/" + entry["code"]) for code in packages[entry["name"]]):
                raise SupportError(f"{where}: no ordering code of it ends in {entry['code']}")
        described.append({"source": data["source"], **entry})

    return {
        "family": data.get("family", ""),
        "devices": data["devices"],
        "source": data["source"],
        "supply": supplies,
        "termination": terminations,
        "package": described,
    }
