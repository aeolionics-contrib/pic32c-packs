# SPDX-FileCopyrightText: 2026 Aeolionics, LLC
#
# SPDX-License-Identifier: MIT OR Apache-2.0

"""Read the pinout tables out of a datasheet.

The input is the text `pdftotext -layout` writes for the datasheet PDF. The
PDF itself is the vendor's and is never part of this repository: the check
runs against a copy the user supplies.

A pinout table is a run of rows, one per pin. Each row has the pin number,
then one cell per column. A cell too long for its column is wrapped by the
PDF, and pdftotext puts the pieces on lines above and below the row, at the
cell's column. Next to a page break the pieces can land several lines away,
past the page's header or footer. `parse_tables` puts the pieces back
together, and says which rows it could not put back together cleanly.
"""

import re
import shutil
import subprocess
from collections import Counter
from dataclasses import dataclass, field

# "Table 5-9. 144-Pin TQFP Package Pinout (continued)   rotatethispage90"
_TITLE = re.compile(r"^\s*(Table (\d+-\d+)\.\s+\S.*?)\s*(?:\(continued\))?\s*(?:rotatethispage90)?\s*$")
# A pin number or a BGA ball, alone at the start of the row.
_PIN = re.compile(r"^\s*(\d{1,3}|[A-HJ-NP-Y]{1,2}[1-9]\d?)(?=\s{2,}\S)")
# A row has a cell in most columns on its own line. The wrapped pieces of a
# cell can look like a pin ("D1" under "SERCOM7_PA"), but a line of pieces
# has only a few of them.
_MIN_CELLS = 8
# The heading row of mux values: "0x0  0x1  0x2 ... 0xd".
_MUX_VALUE = re.compile(r"0x[0-9A-Fa-f]")
_MIN_MUX_VALUES = 8
# The first part of a ball label the PDF wrapped: "H1" of "H10".
_BALL_START = re.compile(r"[A-HJ-NP-Y]{1,2}[1-9]")
# A footnote mark after a pin name: "PA03(2)", "PA02 (2)".
_FOOTNOTE = re.compile(r"\(\d+\)")
# A piece of a wrapped cell: part of a signal name. Column headings and page
# furniture mostly have lower case or punctuation and are left out.
_PIECE = re.compile(r"[A-Z0-9_/]+")
# How far from its row a piece may be, in lines.
_REACH = 8

Span = tuple[int, int, str]  # start column, end column, text


@dataclass
class Row:
    """One pin's row: its cells left to right, the pin number left out."""

    pin: str
    cells: list[str]
    line: int  # 1-based line in the text, for reports


@dataclass
class Table:
    number: str  # "5-9"
    title: str
    rows: dict[str, Row] = field(default_factory=dict)
    # Pins that appeared more than once with different cells.
    conflicts: list[tuple[Row, Row]] = field(default_factory=list)
    # The mux values that head the function columns, left to right, as the
    # table's heading gives them: [0, 1, 2, 3, 5, ...]. One entry per
    # different heading found on the table's pages; more than one means the
    # pages disagree.
    headings: list[list[int]] = field(default_factory=list)

    def mux_values(self) -> list[int]:
        """The heading most pages have, or none if the table has no heading."""
        return self.headings[0] if self.headings else []

    def width(self) -> int:
        """The number of cells most rows have."""
        return Counter(len(row.cells) for row in self.rows.values()).most_common(1)[0][0]

    def ragged(self) -> list[Row]:
        """Rows whose cell count differs from the table's: not read cleanly."""
        width = self.width()
        return [row for row in self.rows.values() if len(row.cells) != width]


def pdf_to_text(pdf_path: str) -> str:
    """Run pdftotext on the datasheet. Needs poppler's pdftotext on PATH."""
    exe = shutil.which("pdftotext")
    if exe is None:
        raise SystemExit("pdftotext not found: install poppler")
    done = subprocess.run([exe, "-q", "-layout", pdf_path, "-"], check=True, capture_output=True)
    return done.stdout.decode("utf-8", errors="replace")


def _spans(line: str) -> list[Span]:
    """The words of a line with their columns, footnote marks dropped."""
    spans = []
    for word in re.finditer(r"\S+", line):
        text = _FOOTNOTE.sub("", word.group())
        if text:
            spans.append((word.start(), word.start() + len(text), text))
    return spans


def _overlaps(a: Span, b: Span) -> bool:
    return a[0] < b[1] and b[0] < a[1]


@dataclass
class _RowLine:
    index: int
    pin: str
    main: list[Span]
    above: list[tuple[int, Span]] = field(default_factory=list)  # (line, piece)
    below: list[tuple[int, Span]] = field(default_factory=list)

    def left(self) -> int:
        return self.main[0][0]

    def right(self) -> int:
        return self.main[-1][1]

    def blank_at(self, piece: Span) -> bool:
        return not any(_overlaps(piece, cell) for cell in self.main)

    def cells(self) -> list[str]:
        groups: list[list[tuple[int, Span]]] = [[(self.index, cell)] for cell in self.main]
        for line, piece in sorted(self.above + self.below):
            for group in groups:
                if any(_overlaps(piece, other) for _, other in group):
                    group.append((line, piece))
                    break
            else:
                groups.append([(line, piece)])
        groups.sort(key=lambda group: min(span[0] for _, span in group))
        return ["".join(span[2] for _, span in sorted(group)) for group in groups]


def _attach(lines: list[str], rows: list[_RowLine]) -> None:
    """Give every piece between two rows to the row it belongs to."""
    row_lines = {row.index for row in rows}

    def in_reach(row: _RowLine | None, i: int, piece: Span) -> bool:
        return (
            row is not None
            and abs(i - row.index) <= _REACH
            and row.left() - 2 <= piece[0]
            and piece[1] <= row.right() + 2
        )

    def has(pieces: list[tuple[int, Span]], piece: Span) -> bool:
        return any(_overlaps(piece, other) for _, other in pieces)

    gaps = list(zip([None] + rows, rows + [None]))

    # First the lines that touch a row: no blank line between them and it.
    floating: list[tuple[_RowLine | None, _RowLine | None, int]] = []
    for before, after in gaps:
        first = before.index + 1 if before else max(0, after.index - _REACH)
        last = after.index if after else min(len(lines), before.index + _REACH + 1)
        between = [i for i in range(first, last) if i not in row_lines]
        blank = [i for i in between if not lines[i].strip()]
        for i in between:
            if i in blank:
                continue
            touches_before = before is not None and not any(before.index < b < i for b in blank)
            touches_after = after is not None and not any(i < b < after.index for b in blank)
            if not touches_before and not touches_after:
                floating.append((before, after, i))
                continue
            for piece in _spans(lines[i]):
                if not _PIECE.fullmatch(piece[2]):
                    continue
                if touches_before and touches_after:
                    # One run of lines joins the two rows. The piece is the
                    # bottom of a cell of the row before if that cell has a
                    # top, or if only the row after has a cell there already.
                    if in_reach(before, i, piece) and (has(before.above, piece) or not after.blank_at(piece) or not in_reach(after, i, piece)):
                        before.below.append((i, piece))
                    elif in_reach(after, i, piece):
                        after.above.append((i, piece))
                elif touches_before and in_reach(before, i, piece):
                    before.below.append((i, piece))
                elif touches_after and in_reach(after, i, piece):
                    after.above.append((i, piece))

    # Then the pieces cut off from their row by blank lines, as happens at
    # a page break. One goes to the row before it if that row has a gap
    # there with a top and no bottom yet, or to the row after it likewise;
    # if both could take it, to the nearer one.
    for before, after, i in floating:
        for piece in _spans(lines[i]):
            if not _PIECE.fullmatch(piece[2]):
                continue
            fits_before = (
                in_reach(before, i, piece)
                and before.blank_at(piece)
                and not has(before.below, piece)
                and has(before.above, piece)
            )
            fits_after = (
                in_reach(after, i, piece)
                and after.blank_at(piece)
                and not has(after.above, piece)
                and has(after.below, piece)
            )
            if fits_before and fits_after:
                fits_after = after.index - i < i - before.index
                fits_before = not fits_after
            if fits_before:
                before.below.append((i, piece))
            elif fits_after:
                after.above.append((i, piece))


def _split_label(lines: list[str], index: int) -> str | None:
    """The pin of a row whose label the PDF wrapped away from it.

    A long ball label ("H10") can be split in two, the first part some lines
    above the row and the last digit just below, both left of the row's
    first cell. Returns the label, or None if this is not such a row.
    """
    spans = _spans(lines[index])
    if len(spans) < _MIN_CELLS or spans[0][2] != "-":
        return None
    edge = spans[0][0]
    digit = None
    for i in range(index + 1, min(len(lines), index + 4)):
        first = _spans(lines[i])[:1]
        if first and first[0][1] <= edge and first[0][2].isdigit() and len(first[0][2]) == 1:
            digit = first[0]
            break
    if digit is None:
        return None
    for i in range(index - 1, max(-1, index - _REACH - 1), -1):
        first = _spans(lines[i])[:1]
        if first and first[0][1] <= edge and _BALL_START.fullmatch(first[0][2]) and abs(first[0][0] - digit[0]) <= 3:
            return first[0][2] + digit[2]
    return None


def parse_tables(text: str, numbers: set[str] | None = None) -> dict[str, Table]:
    """Every pinout table in the text, by table number ("5-9").

    With `numbers`, only those tables. A table runs from its title, through
    its "(continued)" pages, to the next title of any other table.
    """
    lines = text.replace("\f", "").split("\n")
    by_table: dict[str, list[_RowLine]] = {}
    titles: dict[str, str] = {}
    headings: dict[str, Counter[tuple[int, ...]]] = {}
    current: str | None = None
    for index, line in enumerate(lines):
        title = _TITLE.match(line)
        if title:
            number = title.group(2)
            current = number if numbers is None or number in numbers else None
            if current:
                titles.setdefault(number, title.group(1))
            continue
        words = line.split()
        if current and len(words) >= _MIN_MUX_VALUES and all(_MUX_VALUE.fullmatch(word) for word in words):
            headings.setdefault(current, Counter())[tuple(int(word, 16) for word in words)] += 1
            continue
        if current is None:
            continue
        pin = _PIN.match(line)
        if not pin:
            label = _split_label(lines, index)
            if label:
                by_table.setdefault(current, []).append(_RowLine(index, label, _spans(line)))
            continue
        main = [span for span in _spans(line) if span[0] >= pin.end()]
        if len(main) < _MIN_CELLS:
            continue
        by_table.setdefault(current, []).append(_RowLine(index, pin.group(1), main))

    tables: dict[str, Table] = {}
    for number, rows in by_table.items():
        _attach(lines, rows)
        table = tables[number] = Table(number, titles[number])
        table.headings = [list(values) for values, _ in headings.get(number, Counter()).most_common()]
        for row_line in rows:
            row = Row(row_line.pin, row_line.cells(), row_line.index + 1)
            earlier = table.rows.get(row.pin)
            if earlier is None:
                table.rows[row.pin] = row
            elif earlier.cells != row.cells:
                table.conflicts.append((earlier, row))
    return tables
