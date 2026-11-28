# SPDX-FileCopyrightText: 2026 Aeolionics, LLC
#
# SPDX-License-Identifier: MIT OR Apache-2.0

"""What a silicon errata document says about pads: a clean pack's errata file.

A patch corrects the pack: which pad is on which pin, which signal it
carries. An erratum can leave all of that right and still limit how a pad
may be used: two pads that must not both be analog, pads to keep still
while a peripheral runs. An `errata/*.toml` file holds those limits as
data, entered by hand from the vendor's errata document, so that a
generator that chooses pins can keep to them. `check` validates such a
file and returns what goes into the clean pack as `errata.json`.

Only limits on pads belong here. An erratum about what a peripheral does
(a register, a mode that does not work) is for the driver that uses it.

A file has:

`devices`     the devices it is for (a regular expression).
`document`    the errata document's number, and `revision`, its letter.
`datasheet`   the datasheet revision the document says it goes with.
`silicon`     the silicon revisions the document covers.
`[[limit]]`   one limit:
              `id`          our name for it.
              `item`        the document's item number, and `title`, its
                            module and heading. Cite both: a document's
                            numbers can differ between its summary and
                            its text, and move between revisions.
              `kind`        "not-together": the `pads` must not all be on
                            mux setting `function` at once.
                            "quiet": the `pads` should not switch.
                            "note": something to know about the `pads`.
              `pads`        the pads it is about.
              `when`        the peripheral instances whose use brings the
                            limit into force; none means always.
              `disturbs`    the signals that suffer.
              `effect`      what goes wrong, in our words.
              `workaround`  what the document offers, in our words.
              `silicon`     the revisions it applies to, if not all of
                            the file's.
              `note`        anything else.
"""

import re

_KINDS = ("not-together", "quiet", "note")
_KEYS = {"id", "item", "title", "kind", "pads", "function", "when", "disturbs", "effect", "workaround", "silicon", "note"}
_ITEM = re.compile(r"\d+(\.\d+)+")


class ErrataError(Exception):
    pass


def check(data: dict, devices: list) -> dict:
    """Validate an errata file against the devices it is for.

    `devices` are the patched devices (`atdf.Device`) whose names match the
    file. Every pad, signal, mux setting and peripheral a limit names must
    exist on one of them, and every limit must reach at least one device:
    one that has the pads (all of them for "not-together", any of them
    otherwise) and every peripheral in `when`. Returns the file as it goes
    into the clean pack, each limit with its source and its devices.
    """
    for key in ("devices", "document", "revision", "silicon"):
        if not data.get(key):
            raise ErrataError(f"the errata file needs {key}")
    document = f"{data['document']}{data['revision']}"

    known = []
    for device in devices:
        pads = {pad for pinout in device.pinouts.values() for pad in pinout.values()}
        muxes: dict[str, set[str]] = {}
        for signal in device.signals:
            muxes.setdefault(signal.pad, set()).add(signal.function)
        known.append((device.name, pads, muxes, {s.instance for s in device.signals}, {s.name() for s in device.signals}))
    every_pad = set().union(*(pads for _, pads, _, _, _ in known))
    every_instance = set().union(*(instances for _, _, _, instances, _ in known))
    every_signal = set().union(*(signals for _, _, _, _, signals in known))

    limits = []
    for entry in data.get("limit", []):
        where = f"limit {entry.get('id', '?')}"
        unknown = set(entry) - _KEYS
        missing = [key for key in ("id", "item", "title", "kind", "pads", "effect") if not entry.get(key)]
        if unknown or missing:
            raise ErrataError(
                f"{where}: needs id, item, title, kind, pads and effect"
                + (f"; missing: {', '.join(missing)}" if missing else "")
                + (f"; unknown: {', '.join(sorted(unknown))}" if unknown else "")
            )
        if not _ITEM.fullmatch(entry["item"]):
            raise ErrataError(f"{where}: item {entry['item']!r} is not a number such as 2.20.1")
        kind = entry["kind"]
        if kind not in _KINDS:
            raise ErrataError(f"{where}: kind is one of {', '.join(_KINDS)}")
        for pad in entry["pads"]:
            if pad not in every_pad:
                raise ErrataError(f"{where}: no device has a pad {pad}")
        for instance in entry.get("when", []):
            if instance not in every_instance:
                raise ErrataError(f"{where}: no device has a peripheral {instance}")
        for signal in entry.get("disturbs", []):
            if signal not in every_signal:
                raise ErrataError(f"{where}: no device has a signal {signal}")
        for revision in entry.get("silicon", []):
            if revision not in data["silicon"]:
                raise ErrataError(f"{where}: silicon {revision} is not one of the file's")
        if (kind == "not-together") != ("function" in entry):
            raise ErrataError(f"{where}: function goes with not-together, and only with it")
        if kind == "not-together" and len(entry["pads"]) < 2:
            raise ErrataError(f"{where}: not-together needs two pads or more")
        if kind == "quiet" and not entry.get("when"):
            raise ErrataError(f"{where}: quiet needs when")

        reached = []
        for name, pads, muxes, instances, _ in known:
            if not set(entry.get("when", [])) <= instances:
                continue
            if kind == "not-together":
                # A pack can list a signal on a pad the package leaves out.
                if all(pad in pads and entry["function"] in muxes.get(pad, ()) for pad in entry["pads"]):
                    reached.append(name)
            elif pads & set(entry["pads"]):
                reached.append(name)
        if not reached:
            raise ErrataError(f"{where}: applies to no device")
        limits.append(
            {
                "silicon": data["silicon"],
                **entry,
                "source": f"{document}, {entry['item']} {entry['title']}",
                "devices": sorted(reached),
            }
        )
    ids = [limit["id"] for limit in limits]
    if len(ids) != len(set(ids)):
        raise ErrataError("two limits share an id")

    return {
        "family": data.get("family", ""),
        "devices": data["devices"],
        "document": data["document"],
        "revision": data["revision"],
        "datasheet": data.get("datasheet", ""),
        "silicon": data["silicon"],
        "limit": limits,
    }
