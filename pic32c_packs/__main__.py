# SPDX-FileCopyrightText: 2026 Aeolionics, LLC
#
# SPDX-License-Identifier: MIT OR Apache-2.0

"""Command line: `python3 -m pic32c_packs check|build ...`."""

import argparse
import sys
import tomllib
from pathlib import Path

from . import atdf, build, check, datasheet


def _family(path: str) -> tuple[dict, check.Family]:
    data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    return data, check.Family.from_toml(data)


def _check(args: argparse.Namespace) -> int:
    data, family = _family(args.family)
    devices = [device for pack in args.pack for device in atdf.read_pack(pack)]
    if args.datasheet.endswith(".txt"):
        text = Path(args.datasheet).read_text(encoding="utf-8", errors="replace")
    else:
        text = datasheet.pdf_to_text(args.datasheet)
    tables = datasheet.parse_tables(text, {spec["number"] for spec in family.tables})
    findings = check.check_family(family, devices, tables)
    rulings: dict = {}
    if args.patches:
        rulings = tomllib.loads(Path(args.patches).read_text(encoding="utf-8"))
    text_out = check.report(family, findings, tables, devices, rulings.get("unverified"), rulings.get("accepted"))
    if args.report:
        Path(args.report).write_text(text_out, encoding="utf-8")
        print(f"{len(findings)} findings, written to {args.report}")
    else:
        sys.stdout.write(text_out)
    return 1 if findings else 0


def _build(args: argparse.Namespace) -> int:
    patches = tomllib.loads(Path(args.patches).read_text(encoding="utf-8"))
    needs = tomllib.loads(Path(args.support).read_text(encoding="utf-8")) if args.support else None
    limits = tomllib.loads(Path(args.errata).read_text(encoding="utf-8")) if args.errata else None
    applied = build.build_pack(args.pack, args.out, patches, needs, limits)
    for line in applied:
        print(line)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pic32c_packs", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    checker = commands.add_parser("check", help="compare packs with the datasheet's pinout tables")
    checker.add_argument("--family", required=True, help="family file, families/*.toml")
    checker.add_argument("--pack", required=True, action="append", help="vendor pack (.atpack), or a clean pack's directory; may be repeated")
    checker.add_argument("--datasheet", required=True, help="the datasheet PDF, or pdftotext -layout output (.txt)")
    checker.add_argument("--patches", help="patch file: its accepted differences and unverified devices are listed apart from the open findings")
    checker.add_argument("--report", help="write the findings here instead of to the terminal")
    checker.set_defaults(run=_check)

    builder = commands.add_parser("build", help="apply patches to a pack and write the clean pack")
    builder.add_argument("--pack", required=True, help="vendor pack (.atpack)")
    builder.add_argument("--patches", required=True, help="patch file, patches/*.toml")
    builder.add_argument("--support", help="support file, support/*.toml: what the devices need around them")
    builder.add_argument("--errata", help="errata file, errata/*.toml: the limits the silicon errata puts on pads")
    builder.add_argument("--out", required=True, help="directory to write the clean pack to")
    builder.set_defaults(run=_build)

    args = parser.parse_args(argv)
    return args.run(args)


if __name__ == "__main__":
    raise SystemExit(main())
