# pic32c-packs

Checks the pin data in Microchip's PIC32C device packs against the
datasheets, and builds a corrected copy of a pack from reviewed patches.

A device pack says which pad is on which pin of each package, and which
peripheral signals each pad can carry through which mux setting. Tools that
generate from it (register crates, board support, schematic symbols) are
only as right as that data. The datasheet is the other source for the same
facts, and the two do not always agree.

This is an early, local project. Nothing is published yet, and there are no
patches yet: see Status.

## What it does

- `check` compares one family's packs with the pinout tables of its
  datasheet and lists every disagreement: pins named differently, signals
  one source has and the other lacks, signals on different mux settings,
  packages and devices only one of them knows. It also lists the datasheet
  cells it could not read. Neither source is taken as right.
- Each finding needs a ruling by a person. A ruling that the pack is wrong
  becomes a patch in `patches/`, with the datasheet table it rests on and
  the reason.
- `build` applies the patches to the vendor's pack and writes the clean
  pack: the same files in the same layout, the patched ATDF files changed
  line by line and marked as changed, a `PATCHES.md` listing each change,
  and a `clean-pack.json` for generators, which names the patches applied
  and the devices marked unverified. A patch that finds nothing to change
  stops the build, so a new pack version that fixes something is noticed.
- A device whose data cannot be settled is marked unverified in the patch
  file, with the reason. It stays in the clean pack; a generator should
  refuse to use it.

- A pack says which pad is which, not what a pad needs. `support/*.toml`
  holds that for a family, entered by hand from the datasheet's schematic
  checklist: the capacitors at each supply pin and for each supply, the
  ferrite feeding it, and the resistors and capacitor at the reset, debug
  and USB bias pins, each with its source. `build --support` checks it
  against the patched pack (every pad and signal it names must exist) and
  writes it to the clean pack as `support.json`, for generators that draw
  the circuit around the device. It records what the datasheet shows, and
  says of each supply whether it is digital or analog and which capacitor
  is the second one the datasheet adds for high-frequency noise, so that a
  generator can fit less than the checklist's worst case and say what it
  left out.

What belongs in a patch is a correction that brings the pack in line with
the datasheet, or with an erratum. What one generator needs to cope with
correct data (a rename to avoid a clash in generated code, say) belongs
with that generator.

## Use

Needs Python 3.11 or later and, to read a PDF, poppler's `pdftotext`.
Nothing else.

```sh
python3 -m pic32c_packs check \
    --family families/pic32ck.toml \
    --pack Microchip.PIC32CK-SG_DFP.1.11.288.atpack \
    --pack Microchip.PIC32CK-GC_DFP.1.5.239.atpack \
    --datasheet PIC32CK-SG01-SG00-GC01-GC00-Family-Data-Sheet-DS60001795.pdf \
    --report findings.md

python3 -m pic32c_packs build \
    --pack Microchip.PIC32CK-SG_DFP.1.11.288.atpack \
    --patches patches/pic32ck.toml \
    --support support/pic32ck.toml \
    --out out/PIC32CK-SG

python3 -m unittest
```

The packs come from <https://packs.download.microchip.com/>. The datasheet
is Microchip's and is not part of this repository: `check` reads the copy
you give it. `--datasheet` also takes the text `pdftotext -layout` wrote,
which saves converting a 2,000-page PDF on every run.

## Layout

- `pic32c_packs/atdf.py`: reads pinouts and signals from a pack.
- `pic32c_packs/datasheet.py`: reads pinout tables from the datasheet's
  text, joining cells the PDF wrapped over several lines.
- `pic32c_packs/check.py`: the comparison and its report.
- `pic32c_packs/build.py`: the patch operations and the clean pack.
- `families/*.toml`: per family, which table describes which devices and
  packages, and the names the datasheet writes in more than one way.
- `patches/*.toml`: the corrections.
- `pic32c_packs/support.py` and `support/*.toml`: what a device needs
  around it, and the check of that file.

## Status

- PIC32CK SG01/SG00/GC01/GC00 only, against DS60001795 revision H. The
  check reads all seven pinout tables. Two rows and a few cells do not read
  cleanly and are reported as such.
- The rulings are in `patches/pic32ck.toml`: the patches, the differences
  accepted with no patch, and the PIC32CK1012 devices marked unverified.
  Every finding on the PIC32CK1025 and PIC32CK2051 has one. The findings
  on the PIC32CK1012 are on hold with the devices.
- `check --patches` lists accepted differences and the findings on
  unverified devices apart from the open ones. `check --pack` also takes a
  clean pack's directory, to see what the patches leave.
- `build` cannot yet correct the pack's ordering codes, which do not match
  the datasheet's package codes. It leaves the pack's description file
  (`.pdsc`) as it is, so that file still lists devices a patch dropped.
- The clean pack still carries the vendor's pack name and description
  file. It must get a name of its own before it is published anywhere.
- Only pin data is checked. Registers (the SVD files) are not.
- The support file for the PIC32CK has the supplies, reset, SWD and the
  USB bias resistor from the checklist figure. It does not yet have the
  crystals, the JTAG and trace resistors, the ADC reference or the QFN's
  exposed pad. Nothing checks it against the datasheet: the figure is a
  drawing, so it is read by a person.

## Licence

The code here is licensed under either of Apache License, Version 2.0
(`LICENSE-APACHE`) or the MIT license (`LICENSE-MIT`), at your option.

Microchip's packs are Apache-2.0. A clean pack is a modified copy of one:
it keeps the pack's `LICENSE.txt`, and each changed file says that it was
changed.
