# SPDX-FileCopyrightText: 2026 Aeolionics, LLC
#
# SPDX-License-Identifier: MIT OR Apache-2.0

"""Read the pin data out of a vendor device pack.

A pack (`.atpack`) is a zip. Its ATDF files, one per device, hold the
pinouts (which pad is on which pin of a package) and the signals (which
peripheral function each pad can carry, and through which mux setting).
"""

import io
import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Signal:
    """One function a pad can carry."""

    pad: str
    instance: str  # peripheral instance, "SERCOM6"
    group: str  # "PAD"
    index: str | None  # "0", or None for a signal with no number
    function: str  # mux setting: "A".."N", or "default" for the port itself
    ioset: str | None

    def name(self) -> str:
        """The signal as datasheets write it: SERCOM6_PAD0, CAN1_TX."""
        return f"{self.instance}_{self.group}{self.index or ''}"


@dataclass
class Variant:
    ordercode: str
    package: str
    pinout: str


@dataclass
class Device:
    name: str
    series: str
    path: str  # the ATDF's path inside the pack
    variants: list[Variant] = field(default_factory=list)
    # pinout name -> {pin position -> pad}
    pinouts: dict[str, dict[str, str]] = field(default_factory=dict)
    signals: list[Signal] = field(default_factory=list)

    def signals_on(self, pad: str) -> list[Signal]:
        return [signal for signal in self.signals if signal.pad == pad]


def read_device(xml_bytes: bytes, path: str = "") -> Device:
    root = ET.parse(io.BytesIO(xml_bytes)).getroot()
    element = root.find("./devices/device")
    if element is None:
        raise ValueError(f"{path}: no device")
    device = Device(element.get("name", ""), element.get("series", ""), path)
    for variant in root.iter("variant"):
        device.variants.append(
            Variant(variant.get("ordercode", ""), variant.get("package", ""), variant.get("pinout", ""))
        )
    for pinout in root.iter("pinout"):
        device.pinouts[pinout.get("name", "")] = {
            pin.get("position", ""): pin.get("pad", "") for pin in pinout.iter("pin")
        }
    seen: set[Signal] = set()
    for module in element.iter("module"):
        for instance in module.iter("instance"):
            for signal in instance.iter("signal"):
                item = Signal(
                    signal.get("pad", ""),
                    instance.get("name", ""),
                    signal.get("group", ""),
                    signal.get("index"),
                    signal.get("function", ""),
                    signal.get("ioset"),
                )
                if item not in seen:
                    seen.add(item)
                    device.signals.append(item)
    return device


def read_pack(pack_path: str, only: str | None = None) -> list[Device]:
    """Every device in the pack, or those whose name matches `only`.

    The pack is a vendor's `.atpack`, or a directory laid out like one.
    """
    pattern = re.compile(only) if only else None
    devices = []

    def wanted(name: str) -> bool:
        stem = name.rsplit("/", 1)[-1][: -len(".atdf")]
        return name.endswith(".atdf") and (pattern is None or bool(pattern.fullmatch(stem)))

    root = Path(pack_path)
    if root.is_dir():
        for path in sorted(root.rglob("*.atdf")):
            name = path.relative_to(root).as_posix()
            if wanted(name):
                devices.append(read_device(path.read_bytes(), name))
        return devices
    with zipfile.ZipFile(pack_path) as pack:
        for name in sorted(pack.namelist()):
            if wanted(name):
                devices.append(read_device(pack.read(name), name))
    return devices
