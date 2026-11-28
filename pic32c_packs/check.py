# SPDX-FileCopyrightText: 2026 Aeolionics, LLC
#
# SPDX-License-Identifier: MIT OR Apache-2.0

"""Compare a pack's pin data with the datasheet's pinout tables.

The result is a list of findings: places where the two disagree, and places
where the datasheet could not be read well enough to tell. Neither source
is taken as right. Each finding is for a person to decide, and where the
pack is the one to change, the decision becomes a patch.
"""

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from .atdf import Device
from .datasheet import Table

# A signal name: an instance, then one or more parts. "SERCOM6_PAD0".
_NAME = re.compile(r"[A-Z][A-Z0-9]*(_[A-Z0-9]+)+")
# The datasheet numbers a logic cell's inputs per cell, the packs across
# cells: LUT3_IN0 is CCL_IN9.
_LUT_IN = re.compile(r"LUT(\d)_IN(\d)")
_LUT_OUT = re.compile(r"LUT(\d)_OUT")

# A port pin with a footnote number run on to it, as pdftotext gives a
# superscript: "PA032".
_PORT_PIN_NOTE = re.compile(r"P[A-Z]\d\d\d")

# Kinds of finding, in report order.
KINDS = {
    "device-not-in-datasheet": "Devices in the pack that no datasheet table covers",
    "package-not-in-pack": "Packages in the datasheet that the pack has no pinout for",
    "pin-not-in-datasheet": "Pins in the pack that the datasheet table does not list",
    "pin-not-in-pack": "Pins in the datasheet table that the pack does not list",
    "pin-shift": "Pinouts the two number from a different pin",
    "pin-name": "Pins the two name differently",
    "mux-heading": "Tables whose mux headings differ from the pack's settings",
    "function-letter": "Signals the two put on different mux settings",
    "signal-only-in-pack": "Signals only the pack gives a pin",
    "signal-only-in-datasheet": "Signals only the datasheet gives a pin",
    "unreadable": "Datasheet cells that could not be read from the text",
}


@dataclass
class Finding:
    kind: str
    table: str  # table number, or "" for a finding about no table
    where: str  # pin, package or device the finding is about
    detail: str
    devices: set[str] = field(default_factory=set)

    def key(self) -> tuple[str, str, str, str]:
        return (self.kind, self.table, self.where, self.detail)


@dataclass
class Family:
    """A family file (families/*.toml), read."""

    name: str
    tables: list[dict]
    absent: list[dict]
    aliases: dict[str, str]

    @classmethod
    def from_toml(cls, data: dict) -> "Family":
        return cls(data["name"], data.get("table", []), data.get("absent", []), data.get("aliases", {}))

    def canonical(self, name: str) -> str:
        """A datasheet name as the pack would write it."""
        lut_in = _LUT_IN.fullmatch(name)
        if lut_in:
            return f"CCL_IN{int(lut_in.group(1)) * 3 + int(lut_in.group(2))}"
        lut_out = _LUT_OUT.fullmatch(name)
        if lut_out:
            return f"CCL_OUT{lut_out.group(1)}"
        return self.aliases.get(name, name)

    def absent_instances(self, device: str) -> set[str]:
        found: set[str] = set()
        for rule in self.absent:
            if re.fullmatch(rule["devices"], device):
                found.update(rule["instances"])
        return found


def _mux_value(function: str) -> int | None:
    """The mux value of a pack function letter: A is 0, N is 13."""
    return ord(function) - ord("A") if len(function) == 1 and "A" <= function <= "P" else None


def _mux_text(function: str) -> str:
    value = _mux_value(function)
    return function if value is None else f"{function} (0x{value:X})"


def _pin_order(pin: str) -> tuple[int, str, int]:
    if pin.isdigit():
        return (0, "", int(pin))
    letters = pin.rstrip("0123456789")
    return (1, letters, int(pin[len(letters) :] or 0))


def _name_column(table: Table, pinouts: list[dict[str, str]]) -> int:
    """The column of the table that holds the pin names.

    It is the column whose cells are most often one of the pack's pads,
    whichever pin they are on: the numbering may not agree yet.
    """
    pads = {pad for pinout in pinouts for pad in pinout.values()}
    votes: Counter[int] = Counter()
    for row in table.rows.values():
        votes.update(index for index, cell in enumerate(row.cells) if cell in pads)
    return votes.most_common(1)[0][0] if votes else 1


def _shift(table: Table, pinout: dict[str, str], name_column: int) -> int:
    """How many pins the pack's numbering is ahead of the datasheet's.

    0 if they agree. Only a pinout that mostly disagrees as it stands, and
    mostly agrees when turned by a pin or two, counts as shifted.
    """
    if not all(pin.isdigit() for pin in pinout):
        return 0
    count = len(pinout)

    def agree(shift: int) -> int:
        total = 0
        for pin, pad in pinout.items():
            row = table.rows.get(str((int(pin) - 1 - shift) % count + 1))
            total += bool(row) and len(row.cells) > name_column and row.cells[name_column] == pad
        return total

    if agree(0) * 2 >= count:
        return 0
    best = max((-2, -1, 1, 2), key=agree)
    return best if agree(best) * 2 >= count else 0


def _cell_names(family: Family, cell: str) -> list[str]:
    return [family.canonical(part) for part in cell.split("/") if part and part != "-"]


def check_family(family: Family, devices: list[Device], tables: dict[str, Table]) -> list[Finding]:
    """Every finding for the family's devices against its datasheet tables."""
    found: dict[tuple[str, str, str, str], Finding] = {}

    def add(kind: str, table: str, where: str, detail: str, device: str) -> None:
        finding = Finding(kind, table, where, detail)
        found.setdefault(finding.key(), finding).devices.add(device)

    covered: set[str] = set()
    for spec in family.tables:
        number = spec["number"]
        table = tables.get(number)
        matching = [device for device in devices if re.fullmatch(spec["devices"], device.name)]
        covered.update(device.name for device in matching)
        if table is None:
            for device in matching:
                add("unreadable", number, "table", "the table was not found in the datasheet text", device.name)
            continue

        # (device, pinout) pairs this table describes.
        pairs: list[tuple[Device, dict[str, str]]] = []
        for package in spec["packages"]:
            for device in matching:
                names = {variant.pinout for variant in device.variants if variant.package == package}
                if not names:
                    add("package-not-in-pack", number, package, table.title, device.name)
                pairs += [(device, device.pinouts[name]) for name in sorted(names) if name in device.pinouts]
        if not pairs:
            continue

        name_column = _name_column(table, [pinout for _, pinout in pairs])
        ragged = {row.pin for row in table.ragged()}

        def as_datasheet(pinout: dict[str, str]) -> dict[str, str]:
            shift = _shift(table, pinout, name_column)
            count = len(pinout)
            return {str((int(pin) - 1 - shift) % count + 1): pad for pin, pad in pinout.items()} if shift else pinout

        def placed(row_cells: list[str], report=None) -> dict[str, set[int]]:
            """Each signal name in a row, with the columns it is in."""
            columns: dict[str, set[int]] = defaultdict(set)
            for index, cell in enumerate(row_cells):
                if index == name_column:
                    continue
                for signal_name in _cell_names(family, cell):
                    if _NAME.fullmatch(signal_name):
                        columns[signal_name].add(index)
                    elif report:
                        report(index, signal_name)
            return columns

        # Which column carries which mux setting: the one most signals agree
        # on. Only a signal that both sources place once on the pin votes.
        votes: dict[str, Counter[int]] = defaultdict(Counter)
        peripherals: dict[int, Counter[str]] = defaultdict(Counter)  # what each column mostly holds
        for device, pinout in pairs:
            for pin, pad in as_datasheet(pinout).items():
                row = table.rows.get(pin)
                if row is None or pin in ragged:
                    continue
                columns = placed(row.cells)
                functions: dict[str, set[str]] = defaultdict(set)
                for signal in device.signals_on(pad):
                    if signal.function != "default":
                        functions[signal.name()].add(signal.function)
                for signal_name, where in functions.items():
                    if len(where) == 1 and len(columns.get(signal_name, ())) == 1:
                        column = next(iter(columns[signal_name]))
                        votes[next(iter(where))][column] += 1
                        peripherals[column][signal_name.split("_")[0].rstrip("0123456789")] += 1
        column_of = {function: counts.most_common(1)[0][0] for function, counts in votes.items()}
        # Fixed functions share a column (the oscillator pins, say), so a
        # column can stand for several of the pack's function names.
        functions_at: dict[int, set[str]] = defaultdict(set)
        for function, column in column_of.items():
            functions_at[column].add(function)

        # The mux value the datasheet heads each function column with.
        heading_of = {name_column + 1 + offset: value for offset, value in enumerate(table.mux_values())}
        if len(table.headings) > 1:
            for device, _ in pairs:
                add("unreadable", number, "heading", "the table's pages head the mux columns differently: " + "; ".join(" ".join(f"0x{v:X}" for v in h) for h in table.headings), device.name)
        differing = []
        for column, value in sorted(heading_of.items()):
            letters = {f for f in functions_at.get(column, ()) if _mux_value(f) is not None}
            if len(letters) == 1:
                letter = next(iter(letters))
                if _mux_value(letter) != value:
                    what = peripherals[column].most_common(1)[0][0]
                    differing.append(f"{what} column: datasheet 0x{value:X}, pack {letter} (0x{_mux_value(letter):X})")
        if differing:
            for device, _ in pairs:
                add("mux-heading", number, "headings", "; ".join(differing), device.name)

        def column_text(columns: set[int]) -> str:
            """The columns as the datasheet heads them."""
            names = []
            for column in sorted(columns):
                if column in heading_of:
                    names.append(f"0x{heading_of[column]:X}")
                else:
                    names.append("/".join(sorted(functions_at.get(column, ()))) or f"number {column + 1}")
            return ", ".join(names)

        def muxes(columns: set[int], prefer: set[str] = frozenset()) -> set[str]:
            """The columns as the pack's function names."""
            names: set[str] = set()
            for column in columns:
                here = functions_at.get(column)
                if not here:
                    names.add(f"column {column + 1}")
                elif len(here) == 1 or not here & prefer:
                    names.add("/".join(sorted(here)))
                else:
                    names.update(here & prefer)
            return names

        for device, pinout in pairs:
            absent = family.absent_instances(device.name)
            shift = _shift(table, pinout, name_column)
            if shift:
                count = len(pinout)
                first = pinout.get("1")
                there = next((pin for pin, row in table.rows.items() if row.cells[name_column] == first), "?")
                add("pin-shift", number, f"{count} pins", f"pin 1 is {first} in the pack; the datasheet has {first} at pin {there}. The findings below compare each pad with its datasheet row", device.name)
                # Renumber the pack's pinout the datasheet's way for the rest.
                pinout = {str((int(pin) - 1 - shift) % count + 1): pad for pin, pad in pinout.items()}
            partial_reads = 0
            for pin in sorted(set(pinout) | set(table.rows), key=_pin_order):
                row = table.rows.get(pin)
                pad = pinout.get(pin)
                if row is None:
                    add("pin-not-in-datasheet", number, pin, f"pack: {pad}", device.name)
                    continue
                if pad is None:
                    add("pin-not-in-pack", number, pin, f"datasheet: {row.cells[name_column]}", device.name)
                    continue
                if pin in ragged:
                    add("unreadable", number, pin, f"row has {len(row.cells)} cells, not {table.width()}: {' | '.join(row.cells)}", device.name)
                    continue
                name = family.canonical(row.cells[name_column])
                if _PORT_PIN_NOTE.fullmatch(name):
                    name = name[:4]  # "PA032": PA03 with footnote 2 run on
                others = [cell for index, cell in enumerate(row.cells) if index != name_column and cell != "-"]
                if name == "-" and others == [pad]:
                    continue  # a dedicated pin the datasheet names in a function column
                if name != pad:
                    add("pin-name", number, pin, f"pack {pad}, datasheet {name}", device.name)

                fragments: list[tuple[int, str]] = []
                in_datasheet = placed(row.cells, lambda index, text: fragments.append((index, text)))
                in_pack: dict[str, set[str]] = defaultdict(set)
                for signal in device.signals_on(pad):
                    if signal.function != "default":
                        in_pack[signal.name()].add(signal.function)

                # A cell the text gives only part of ("SDCMD" for
                # SDMMC0_SDCMD) stands for the pack's signal if the pack has
                # exactly one in that column whose name contains the part.
                read_in_part: set[str] = set()
                unmatched = [(index, name, True) for name, columns in in_datasheet.items() if name not in in_pack for index in columns]
                for index, text, whole in unmatched + [(index, text, False) for index, text in fragments]:
                    part = text.strip("_")
                    hits = [
                        name
                        for name, functions in in_pack.items()
                        if name not in in_datasheet
                        and name not in read_in_part
                        and len(part) >= 4
                        and part in name
                        and any(column_of.get(function, index) == index for function in functions)
                    ]
                    if len(hits) == 1:
                        read_in_part.add(hits[0])
                        partial_reads += 1
                        if whole:
                            del in_datasheet[text]
                    elif not whole:
                        add("unreadable", number, pin, f"{pad}: cell reads '{text}'", device.name)
                for name in read_in_part:
                    del in_pack[name]

                for signal_name, functions in sorted(in_pack.items()):
                    here = ", ".join(_mux_text(function) for function in sorted(functions))
                    if signal_name not in in_datasheet:
                        add("signal-only-in-pack", number, pin, f"{pad}: {signal_name} (mux {here})", device.name)
                        continue
                    there = muxes(in_datasheet[signal_name], functions)
                    if there != functions:
                        add("function-letter", number, pin, f"{pad}: {signal_name} is mux {here} in the pack, in the {column_text(in_datasheet[signal_name])} column of the datasheet", device.name)
                for signal_name, columns in sorted(in_datasheet.items()):
                    if signal_name in in_pack or signal_name.split("_")[0] in absent:
                        continue
                    add("signal-only-in-datasheet", number, pin, f"{pad}: {signal_name} ({column_text(columns)} column)", device.name)
            if partial_reads:
                add("unreadable", number, "cells", f"{partial_reads} cells were read only in part; each matches the one signal the pack has in that column of that pin", device.name)

    for device in devices:
        if device.name not in covered:
            add("device-not-in-datasheet", "", device.name, ", ".join(sorted({v.package for v in device.variants})), device.name)

    order = list(KINDS)
    return sorted(found.values(), key=lambda f: (order.index(f.kind), f.table, _pin_order(f.where) if f.table else (0, f.where, 0), f.detail))


def report(
    family: Family,
    findings: list[Finding],
    tables: dict[str, Table],
    devices: list[Device],
    unverified: list[dict] | None = None,
    accepted: list[dict] | None = None,
) -> str:
    """The findings as Markdown.

    `unverified` are rules (`devices`, `note`) for devices not to be relied
    on: findings that concern only those are listed apart, after the rest.
    `accepted` are rulings that a difference stands with no patch (`table`,
    `pin`, `note`, and optionally `kinds`): the findings they cover are
    listed under the ruling instead of as open.
    """
    rules = unverified or []
    rulings = accepted or []

    def ruling_for(finding: Finding) -> dict | None:
        for ruling in rulings:
            if (
                str(ruling["table"]) == finding.table
                and str(ruling["pin"]) == finding.where
                and finding.kind in ruling.get("kinds", [finding.kind])
            ):
                return ruling
        return None

    settled: dict[int, list[Finding]] = defaultdict(list)
    still_open = []
    for finding in findings:
        ruling = ruling_for(finding)
        if ruling is None:
            still_open.append(finding)
        else:
            settled[rulings.index(ruling)].append(finding)
    findings = still_open

    def set_aside(finding: Finding) -> bool:
        return bool(rules) and all(any(re.fullmatch(rule["devices"], name) for rule in rules) for name in finding.devices)

    main = [finding for finding in findings if not set_aside(finding)]
    aside = [finding for finding in findings if set_aside(finding)]
    in_table: dict[str, set[str]] = defaultdict(set)
    for spec in family.tables:
        in_table[spec["number"]].update(d.name for d in devices if re.fullmatch(spec["devices"], d.name))

    def section(chosen_from: list[Finding], level: str) -> list[str]:
        out: list[str] = []
        for kind, heading in KINDS.items():
            chosen = [finding for finding in chosen_from if finding.kind == kind]
            if not chosen:
                continue
            out += ["", f"{level} {heading}", ""]
            table_now = None
            for finding in chosen:
                if finding.table != table_now and finding.table:
                    table_now = finding.table
                    title = tables[table_now].title if table_now in tables else f"Table {table_now}"
                    out += ["", f"{level}# {title}", ""]
                everyone = in_table.get(finding.table, set())
                if not finding.table or finding.devices >= everyone:
                    who = ""
                elif len(finding.devices) <= 4:
                    who = f" ({', '.join(sorted(finding.devices))})"
                else:
                    who = f" ({len(finding.devices)} of {len(everyone)} devices)"
                label = f"pin {finding.where}" if finding.table and finding.where.isdigit() else finding.where
                out.append(f"- {label}: {finding.detail}{who}")
        return out

    lines = [f"# {family.name}: pack against datasheet", ""]
    lines.append(f"{len(devices)} devices, {len(main)} findings" + (f", and {len(aside)} more on unverified devices." if aside else "."))
    lines.append("")
    counts = Counter(finding.kind for finding in main)
    for kind, heading in KINDS.items():
        if counts[kind]:
            lines.append(f"- {heading}: {counts[kind]}")
    lines += section(main, "##")
    if settled:
        lines += ["", "## Accepted differences", "", "Kept as they are, with no patch.", ""]
        for index, covered in sorted(settled.items()):
            ruling = rulings[index]
            lines.append(f"- Table {ruling['table']}, pin {ruling['pin']}: {ruling['note']} ({len(covered)} findings)")
    unused = [ruling for index, ruling in enumerate(rulings) if index not in settled]
    if unused:
        lines += ["", "## Accepted differences that no longer occur", ""]
        lines += [f"- Table {ruling['table']}, pin {ruling['pin']}: {ruling['note']}" for ruling in unused]
    if aside:
        lines += ["", "## Findings on unverified devices", ""]
        for rule in rules:
            lines.append(f"- `{rule['devices']}`: {rule['note']}")
        lines += section(aside, "###")
    return "\n".join(lines) + "\n"
