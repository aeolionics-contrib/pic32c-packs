# SPDX-FileCopyrightText: 2026 Aeolionics, LLC
#
# SPDX-License-Identifier: MIT OR Apache-2.0

"""Tests on small made-up devices and tables. Run: python3 -m unittest."""

import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from pic32c_packs import atdf, build, check, datasheet, errata, support

ATDF = """<?xml version="1.0" encoding="UTF-8"?>
<avr-tools-device-file>
  <variants>
    <variant ordercode="DEV8-I/XX" package="SOIC8" pinout="P8"/>
  </variants>
  <devices>
    <device name="DEV8" architecture="CORTEX-M0PLUS" family="DEV" series="DEV">
      <peripherals>
        <module name="SERCOM">
          <instance name="SERCOM0">
            <signals>
              <signal group="PAD" index="0" function="C" pad="PA00" ioset="1"/>
              <signal group="PAD" index="1" function="C" pad="PA01" ioset="1"/>
            </signals>
          </instance>
        </module>
        <module name="CAN">
          <instance name="CAN0">
            <signals>
              <signal group="TX" function="G" pad="PA00"/>
            </signals>
          </instance>
        </module>
      </peripherals>
    </device>
  </devices>
  <pinouts>
    <pinout name="P8">
      <pin position="1" pad="PA00"/>
      <pin position="2" pad="PA01"/>
      <pin position="3" pad="GND"/>
      <pin position="4" pad="VDD"/>
    </pinout>
  </pinouts>
</avr-tools-device-file>
"""

# Four columns after the pin: name, mux C, mux G, mux H. Pin 2's mux C cell
# is wrapped over three lines.
TABLE = """
        Table 1-1. 8-Pin Package Pinout

          1        PA00     SERCOM0_PAD0        -        CAN0_TX     -   -   -   -   -
                            SERCOM0_PA
          2        PA01                         -          -         -   -   -   -   -
                                D1
          3        VSS           -              -          -         -   -   -   -   -
          4        VDD           -              -          -         -   -   -   -   -

        Table 1-2. Something Else
"""

FAMILY = check.Family(
    "DEV",
    [{"number": "1-1", "devices": "DEV8", "packages": ["SOIC8"]}],
    [],
    {},
)


class Datasheet(unittest.TestCase):
    def test_rows_and_wrapped_cells(self):
        table = datasheet.parse_tables(TABLE)["1-1"]
        self.assertEqual(list(table.rows), ["1", "2", "3", "4"])
        self.assertEqual(table.rows["2"].cells[:2], ["PA01", "SERCOM0_PAD1"])
        self.assertEqual(table.ragged(), [])

    def test_footnote_marks_are_dropped(self):
        text = TABLE.replace("PA00     ", "PA00 (2) ").replace("PA01     ", "PA01(2)  ")
        table = datasheet.parse_tables(text)["1-1"]
        self.assertEqual(table.rows["1"].cells[0], "PA00")
        self.assertEqual(table.rows["2"].cells[0], "PA01")

    def test_only_the_tables_asked_for(self):
        self.assertEqual(list(datasheet.parse_tables(TABLE, {"1-2"})), [])


    def test_ball_label_split_from_its_row(self):
        text = """
        Table 2-1. 12-Ball Package Array

          A9       PA00     SERCOM0_PAD0        -        CAN0_TX     -   -   -   -   -
          A1
                     -      PA01        -        -          -         -   -   -   -   -
           0
          A11      PA02          -              -          -         -   -   -   -   -
"""
        table = datasheet.parse_tables(text)["2-1"]
        self.assertEqual(list(table.rows), ["A9", "A10", "A11"])
        self.assertEqual(table.rows["A10"].cells[:2], ["-", "PA01"])

    def test_mux_heading(self):
        heading = "                            0x0   0x1   0x2   0x3   0x5   0x6   0x7   0x8\n"
        table = datasheet.parse_tables(TABLE.replace("          1        PA00", heading + "          1        PA00"))["1-1"]
        self.assertEqual(table.mux_values(), [0, 1, 2, 3, 5, 6, 7, 8])
        self.assertEqual(len(table.rows), 4)


class Atdf(unittest.TestCase):
    def test_read_device(self):
        device = atdf.read_device(ATDF.encode())
        self.assertEqual(device.name, "DEV8")
        self.assertEqual(device.pinouts["P8"]["3"], "GND")
        self.assertEqual([s.name() for s in device.signals_on("PA00")], ["SERCOM0_PAD0", "CAN0_TX"])


class Check(unittest.TestCase):
    def findings(self, atdf_text=ATDF, table_text=TABLE):
        device = atdf.read_device(atdf_text.encode())
        tables = datasheet.parse_tables(table_text, {"1-1"})
        return [(f.kind, f.where, f.detail) for f in check.check_family(FAMILY, [device], tables)]

    def test_pin_name(self):
        self.assertEqual(self.findings(), [("pin-name", "3", "pack GND, datasheet VSS")])

    def test_function_letter(self):
        # Two more SERCOM pads on mux C in the pack; the datasheet has the
        # last of them in the mux G column.
        more_atdf = ATDF.replace(
            '<signal group="PAD" index="1" function="C" pad="PA01" ioset="1"/>',
            '<signal group="PAD" index="1" function="C" pad="PA01" ioset="1"/>\n'
            '              <signal group="PAD" index="2" function="C" pad="PA02" ioset="1"/>\n'
            '              <signal group="PAD" index="3" function="C" pad="PA03" ioset="1"/>',
        ).replace(
            '<pin position="4" pad="VDD"/>',
            '<pin position="4" pad="VDD"/>\n      <pin position="5" pad="PA02"/>\n      <pin position="6" pad="PA03"/>',
        )
        more_table = TABLE.replace(
            "\n        Table 1-2.",
            "          5        PA02     SERCOM0_PAD2        -          -         -   -   -   -   -\n"
            "          6        PA03          -              -      SERCOM0_PAD3  -   -   -   -   -\n"
            "\n        Table 1-2.",
        )
        self.assertIn(
            ("function-letter", "6", "PA03: SERCOM0_PAD3 is mux C (0x2) in the pack, in the G column of the datasheet"),
            self.findings(atdf_text=more_atdf, table_text=more_table),
        )

    def test_signal_missing_from_pack(self):
        without = "\n".join(line for line in ATDF.split("\n") if 'index="1"' not in line)
        kinds = [kind for kind, _, _ in self.findings(atdf_text=without)]
        self.assertIn("signal-only-in-datasheet", kinds)

    def test_accepted_difference_is_not_listed_as_open(self):
        device = atdf.read_device(ATDF.encode())
        tables = datasheet.parse_tables(TABLE, {"1-1"})
        found = check.check_family(FAMILY, [device], tables)
        ruling = {"table": "1-1", "pin": "3", "note": "same supply, two names"}
        text = check.report(FAMILY, found, tables, [device], accepted=[ruling])
        self.assertIn("1 devices, 0 findings.", text)
        self.assertIn("same supply, two names (1 findings)", text)

    def test_lut_names(self):
        self.assertEqual(FAMILY.canonical("LUT3_IN0"), "CCL_IN9")
        self.assertEqual(FAMILY.canonical("LUT2_OUT"), "CCL_OUT2")


class Build(unittest.TestCase):
    RENAME = {"id": "vss", "devices": "DEV8", "op": "rename-pad", "from": "GND", "to": "VSS", "source": "Table 1-1", "reason": "name"}

    def test_rename_pad_changes_one_line(self):
        text, changed = build.apply_patch(ATDF, self.RENAME)
        self.assertEqual(changed, 1)
        differing = [(a, b) for a, b in zip(ATDF.split("\n"), text.split("\n")) if a != b]
        self.assertEqual(differing, [('      <pin position="3" pad="GND"/>', '      <pin position="3" pad="VSS"/>')])

    def test_set_function_and_remove_and_add(self):
        common = {"devices": "DEV8", "source": "s", "reason": "r"}
        text, changed = build.apply_patch(ATDF, {**common, "id": "a", "op": "set-function", "signal": "CAN0_TX", "pad": "PA00", "function": "H"})
        self.assertEqual(changed, 1)
        text, changed = build.apply_patch(text, {**common, "id": "b", "op": "remove-signal", "signal": "SERCOM0_PAD1", "pad": "PA01"})
        self.assertEqual(changed, 1)
        text, changed = build.apply_patch(text, {**common, "id": "c", "op": "add-signal", "instance": "CAN0", "group": "RX", "pad": "PA01", "function": "H"})
        self.assertEqual(changed, 1)
        device = atdf.read_device(text.encode())
        self.assertEqual(sorted((s.name(), s.function) for s in device.signals), [("CAN0_RX", "H"), ("CAN0_TX", "H"), ("SERCOM0_PAD0", "C")])

    def pack(self, folder):
        path = Path(folder) / "Vendor.DEV_DFP.1.0.0.atpack"
        with zipfile.ZipFile(path, "w") as pack:
            pack.writestr("atdf/DEV8.atdf", ATDF)
            pack.writestr("LICENSE.txt", "licence")
        return str(path)

    def test_build_writes_notice_and_change_list(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "out"
            lines = build.build_pack(self.pack(folder), str(out), {"patch": [self.RENAME]})
            self.assertEqual(lines, ["vss: 1 devices"])
            clean = (out / "atdf/DEV8.atdf").read_text()
            self.assertEqual(clean.split("\n")[1], build.NOTICE)
            self.assertIn("pad GND renamed VSS", (out / "PATCHES.md").read_text())
            self.assertEqual((out / "LICENSE.txt").read_text(), "licence")

    def test_add_signal_under_a_new_instance(self):
        patch = {"id": "t", "devices": "DEV8", "op": "add-signal", "module": "CPU0", "instance": "CPU0", "group": "SWO", "pad": "PA01", "function": "H", "source": "s", "reason": "r"}
        text, changed = build.apply_patch(ATDF, patch)
        self.assertEqual(changed, 1)
        again, changed = build.apply_patch(text, {**patch, "group": "TRACEDATA", "index": "0", "pad": "PA00"})
        self.assertEqual(changed, 1)
        device = atdf.read_device(again.encode())
        self.assertEqual([(s.name(), s.pad) for s in device.signals if s.instance == "CPU0"], [("CPU0_SWO", "PA01"), ("CPU0_TRACEDATA0", "PA00")])
        with self.assertRaises(build.PatchError):
            build.apply_patch(ATDF, {k: v for k, v in patch.items() if k != "module"})

    def test_add_pinout_with_a_variant(self):
        patch = {
            "id": "b", "devices": "DEV8", "op": "add-pinout", "pinout": "B4", "package": "BGA4",
            "pins": {"A1": "PA00", "A2": "PA01", "B1": "GND", "B2": "VDD"},
            "variants": [{"ordercode": "{device}-I/BG", "like": "{device}-I/XX"}],
            "source": "s", "reason": "r",
        }
        text, applied = build.patch_device(ATDF, "DEV8", [patch])
        self.assertEqual(applied, [("b", 2)])
        device = atdf.read_device(text.encode())
        self.assertEqual(device.pinouts["B4"], patch["pins"])
        self.assertEqual([(v.ordercode, v.package, v.pinout) for v in device.variants], [("DEV8-I/XX", "SOIC8", "P8"), ("DEV8-I/BG", "BGA4", "B4")])
        with self.assertRaises(build.PatchError):
            build.patch_device(ATDF, "DEV8", [{**patch, "variants": [{"ordercode": "x", "like": "nothing"}]}])

    def test_drop_device_drops_its_other_files(self):
        drop = {"id": "d", "devices": "DEV8", "op": "drop-device", "source": "s", "reason": "r"}
        with tempfile.TemporaryDirectory() as folder:
            path = self.pack(folder)
            with zipfile.ZipFile(path, "a") as pack:
                pack.writestr("gcc/dev8_flash.ld", "x")
                pack.writestr("atdf/DEV9.atdf", ATDF.replace("DEV8", "DEV9"))
            out = Path(folder) / "out"
            build.build_pack(path, str(out), {"patch": [drop]})
            self.assertFalse((out / "atdf/DEV8.atdf").exists())
            self.assertFalse((out / "gcc/dev8_flash.ld").exists())
            self.assertTrue((out / "atdf/DEV9.atdf").exists())
            self.assertEqual(json.loads((out / "clean-pack.json").read_text())["dropped"], ["DEV8"])

    def test_add_pin_goes_after_the_pinouts_last(self):
        patch = {"id": "pad", "devices": "DEV8", "op": "add-pin", "pinout": "P8", "position": "9", "pad": "VSS", "source": "s", "reason": "r"}
        text, changed = build.apply_patch(ATDF, patch)
        self.assertEqual(changed, 1)
        self.assertEqual(atdf.read_device(text.encode()).pinouts["P8"]["9"], "VSS")
        self.assertIn('<pin position="9" pad="VSS"/>\n    </pinout>', text)
        # Already there: nothing to do, which the build reports as a stale patch.
        self.assertEqual(build.apply_patch(text, patch)[1], 0)

    def test_set_ordercode_changes_one_packages_code(self):
        # Two packages share a placeholder code; only the one named changes.
        both = '  <variant ordercode="DEV8-I/AA" package="QFN8" pinout="P8"/>\n    <variant ordercode="DEV8-I/AA" package="TQFP8" pinout="P8"/>\n  </variants>'
        two = ATDF.replace("</variants>", both)
        patch = {"id": "code", "devices": "DEV8", "op": "set-ordercode", "package": "QFN8", "from": "{device}-I/AA", "to": "{device}-I/XYZ", "source": "s", "reason": "r"}
        text, applied = build.patch_device(two, "DEV8", [patch])
        self.assertEqual(applied, [("code", 1)])
        codes = sorted((variant.ordercode, variant.package) for variant in atdf.read_device(text.encode()).variants)
        self.assertEqual(codes, [("DEV8-I/AA", "TQFP8"), ("DEV8-I/XX", "SOIC8"), ("DEV8-I/XYZ", "QFN8")])

    def test_remove_mux(self):
        patch = {"id": "m", "devices": "DEV8", "op": "remove-mux", "function": "C", "source": "s", "reason": "r"}
        text, changed = build.apply_patch(ATDF, patch)
        self.assertEqual(changed, 2)
        self.assertEqual([s.name() for s in atdf.read_device(text.encode()).signals], ["CAN0_TX"])

    def test_unverified_devices_are_listed(self):
        rule = {"devices": "DEV8", "note": "not orderable"}
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "out"
            build.build_pack(self.pack(folder), str(out), {"patch": [self.RENAME], "unverified": [rule], "not_orderable": [rule]})
            manifest = json.loads((out / "clean-pack.json").read_text())
            self.assertEqual(manifest["unverified"], {"DEV8": "not orderable"})
            self.assertEqual(manifest["not_orderable"], {"DEV8": "not orderable"})
            self.assertEqual(manifest["patches"], {"vss": ["DEV8"]})
            self.assertEqual([d.name for d in atdf.read_pack(str(out))], ["DEV8"])

    SUPPORT = {
        "devices": "DEV8",
        "source": "datasheet, checklist",
        "supply": [{"name": "VDD", "pads": ["VDD"], "ground": "VSS", "each_pin": ["100n"], "rail": ["10u"]}],
        "termination": [{"signal": "CAN0_TX", "use": "can", "series": "22R", "pull": "33k", "to": "VDD"}],
        "package": [{"name": "SOIC8", "code": "XX", "description": "8-lead SOIC", "exposed_pad": False, "outline": "C04-1", "land_pattern": "C04-2"}],
    }

    def test_support_file_goes_into_the_clean_pack(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "out"
            lines = build.build_pack(self.pack(folder), str(out), {"patch": [self.RENAME]}, self.SUPPORT)
            self.assertEqual(lines[-1], "support: 1 supplies, 1 terminations, 1 packages")
            self.assertEqual(json.loads((out / "support.json").read_text())["package"][0]["outline"], "C04-1")
            self.assertEqual(json.loads((out / "clean-pack.json").read_text())["support"], "support.json")
            written = json.loads((out / "support.json").read_text())
            self.assertEqual(written["supply"][0]["source"], "datasheet, checklist")
            self.assertEqual(written["supply"][0]["kind"], "digital")  # unless the file says analog
            self.assertEqual(written["termination"][0]["series"], "22R")

    def test_support_file_is_checked_against_the_pack(self):
        pads, signals = {"VDD", "VSS", "PA00"}, {"CAN0_TX"}
        bad = [
            {"supply": [{"name": "VDD", "pads": ["VDDX"], "ground": "VSS"}]},  # no such pad
            {"supply": [{"name": "VDD", "pads": ["VDD"], "ground": "VSS", "each_pin": ["0.1 uF"]}]},  # not a value
            {"supply": [{"name": "VDD", "pads": ["VDD"], "ground": "VSS", "kind": "noisy"}]},  # digital or analog
            {"supply": [{"name": "VDD", "pads": ["VDD"], "ground": "VSS", "second": ["small"]}]},  # not a value
            {"termination": [{"signal": "CAN9_TX", "series": "22R"}]},  # no such signal
            {"termination": [{"pad": "PA00", "pull": "33k"}]},  # pulled to what?
            {"termination": [{"pad": "PA00", "pull": "33k", "to": "VBAT"}]},  # not a supply here
        ]
        for change in bad:
            with self.assertRaises(support.SupportError):
                support.check({**self.SUPPORT, **change}, pads, signals)
        # A package the pack does not have, and a code none of its ordering codes ends in.
        packages = {"SOIC8": {"DEV8-I/XX"}}
        support.check(self.SUPPORT, pads, signals, packages)
        for change in ({"name": "SOIC9"}, {"code": "YY"}):
            with self.assertRaises(support.SupportError):
                support.check({**self.SUPPORT, "package": [{**self.SUPPORT["package"][0], **change}]}, pads, signals, packages)

    ERRATA = {
        "devices": "DEV8",
        "document": "DS9",
        "revision": "B",
        "silicon": ["A0"],
        "limit": [
            {"id": "pair", "item": "2.1.2", "title": "CAN: Short", "kind": "not-together", "pads": ["PA00", "PA01"], "function": "C", "effect": "a short"},
            {"id": "still", "item": "2.2.1", "title": "CAN: Noise", "kind": "quiet", "pads": ["PA01", "PB09"], "when": ["CAN0"], "disturbs": ["CAN0_TX"], "effect": "noise"},
        ],
    }

    def test_errata_file_goes_into_the_clean_pack(self):
        with tempfile.TemporaryDirectory() as folder:
            path = self.pack(folder)
            # A second device with one more pad and no CAN: the quiet limit names a pad only it has.
            other = ATDF.replace("DEV8", "DEV9").replace('<pin position="4"', '<pin position="5" pad="PB09"/>\n      <pin position="4"')
            other = other.replace('<module name="CAN">', '<module name="NONE">').replace('name="CAN0"', 'name="NONE0"')
            with zipfile.ZipFile(path, "a") as pack:
                pack.writestr("atdf/DEV9.atdf", other)
            out = Path(folder) / "out"
            lines = build.build_pack(path, str(out), {"patch": [self.RENAME]}, None, {**self.ERRATA, "devices": "DEV[89]"})
            self.assertEqual(lines[-1], "errata: DS9B, 2 limits")
            self.assertEqual(json.loads((out / "clean-pack.json").read_text())["errata"], "errata.json")
            pair, still = json.loads((out / "errata.json").read_text())["limit"]
            self.assertEqual(pair["source"], "DS9B, 2.1.2 CAN: Short")
            self.assertEqual(pair["silicon"], ["A0"])
            self.assertEqual(pair["devices"], ["DEV8", "DEV9"])
            self.assertEqual(still["devices"], ["DEV8"])  # DEV9 has the pads but no CAN0

    def test_not_together_needs_the_pads_in_the_package(self):
        # A device whose package leaves PA01 out, though its signals still name it.
        fewer = atdf.read_device(ATDF.replace("DEV8", "DEV7").replace('      <pin position="2" pad="PA01"/>\n', "").encode())
        pair = self.ERRATA["limit"][0]
        checked = errata.check({**self.ERRATA, "devices": "DEV[78]", "limit": [pair]}, [fewer, atdf.read_device(ATDF.encode())])
        self.assertEqual(checked["limit"][0]["devices"], ["DEV8"])

    def test_errata_file_is_checked_against_the_devices(self):
        devices = [atdf.read_device(ATDF.encode())]
        pair, still = self.ERRATA["limit"]
        with self.assertRaises(errata.ErrataError):
            errata.check(self.ERRATA, devices)  # PB09 is on no device here
        still = {**still, "pads": ["PA01"]}
        errata.check({**self.ERRATA, "limit": [pair, still]}, devices)
        bad = [
            {**pair, "pads": ["PA00", "PA09"]},  # no such pad
            {**pair, "function": "G"},  # PA01 has nothing on mux G, so it reaches no device
            {**pair, "pads": ["PA00"]},  # together with what?
            {k: v for k, v in pair.items() if k != "function"},  # on which mux setting?
            {**pair, "item": "two"},  # not an item number
            {**pair, "silicon": ["B0"]},  # not a revision of the file's
            {**still, "when": ["CAN9"]},  # no such peripheral
            {**still, "disturbs": ["CAN0_RX"]},  # no such signal
            {k: v for k, v in still.items() if k != "when"},  # quiet while what runs?
            {**still, "kind": "loud"},
            {**still, "severity": "high"},  # unknown key
            {k: v for k, v in still.items() if k != "effect"},
        ]
        for limit in bad:
            with self.assertRaises(errata.ErrataError, msg=limit):
                errata.check({**self.ERRATA, "limit": [limit]}, devices)
        with self.assertRaises(errata.ErrataError):
            errata.check({**self.ERRATA, "limit": [pair, pair]}, devices)  # two share an id
        with self.assertRaises(errata.ErrataError):
            errata.check({k: v for k, v in self.ERRATA.items() if k != "revision"}, devices)

    def test_errata_file_for_no_device_is_an_error(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(build.PatchError):
                build.build_pack(self.pack(folder), str(Path(folder) / "out"), {"patch": [self.RENAME]}, None, {**self.ERRATA, "devices": "OTHER"})

    def test_patch_that_changes_nothing_is_an_error(self):
        stale = {**self.RENAME, "from": "GROUND"}
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(build.PatchError):
                build.build_pack(self.pack(folder), str(Path(folder) / "out"), {"patch": [stale]})

    def test_patch_needs_source_and_reason(self):
        with self.assertRaises(build.PatchError):
            build.validate({k: v for k, v in self.RENAME.items() if k != "reason"})


if __name__ == "__main__":
    unittest.main()
