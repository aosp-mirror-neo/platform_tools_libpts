#  Copyright 2026 Google LLC
#
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#  You may obtain a copy of the License at
#
#       http://www.apache.org/licenses/LICENSE-2.0
#
#  Unless required by applicable law or agreed to in writing, software
#  distributed under the License is distributed on an "AS IS" BASIS,
#  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.
"""Models for PICS and PIXIT configuration files."""

from __future__ import annotations

import dataclasses
import logging
import pathlib
from typing import Any
import xml.etree.ElementTree as ET

from libpts import installer


@dataclasses.dataclass
class PtsConfig:
    """Represents ICS/IXIT/Skip configurations for PTS tests."""

    ics: dict[str, bool] = dataclasses.field(default_factory=dict)
    ixit: dict[str, dict[str, Any]] = dataclasses.field(default_factory=dict)
    skip: set[str] = dataclasses.field(default_factory=set)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PtsConfig:
        """Creates a PtsConfig instance from a dictionary."""
        ics = {str(k): bool(v) for k, v in data.get("ics", {}).items()}
        ixit = {
            str(k): {str(ik): iv for ik, iv in v.items()}
            for k, v in data.get("ixit", {}).items()
            if isinstance(v, dict)
        }
        skip_raw = data.get("skip", [])
        skip = set(skip_raw) if isinstance(skip_raw, (list, set, tuple)) else set()
        return cls(ics=ics, ixit=ixit, skip=skip)


@dataclasses.dataclass
class PicsRow:
    """Represents a single row in PICS configuration."""

    name: str
    description: str
    value: bool
    mandatory: bool


class Pics:
    """Represents PICS configuration loaded from file."""

    def __init__(self, profile_name: str, drive_c: pathlib.Path):
        self.rows: list[PicsRow] = []
        xml_path = (drive_c / installer.PTS_PATH / "bin" / "Bluetooth" / "PICSX" /
                    f"{profile_name}.picsx")

        if not xml_path.exists():
            # Some profiles might not have PICSX, return empty
            logging.warning("PICSX file not found: %s", xml_path)
            return

        content = xml_path.read_text(encoding="utf-8-sig")

        root = ET.fromstring(content)
        rows_elem = root.find("Rows")
        if rows_elem is not None:
            for row_elem in rows_elem.findall("Row"):
                name_elem = row_elem.find("Name")
                name = (name_elem.text.strip()
                        if name_elem is not None and name_elem.text is not None else "")

                desc_elem = row_elem.find("Description")
                desc = (desc_elem.text.strip()
                        if desc_elem is not None and desc_elem.text is not None else "")

                val_elem = row_elem.find("Value")
                val_str = (val_elem.text.strip().upper()
                           if val_elem is not None and val_elem.text is not None else "FALSE")

                mand_elem = row_elem.find("Mandatory")
                mand_str = (mand_elem.text.strip().upper()
                            if mand_elem is not None and mand_elem.text is not None else "FALSE")

                self.rows.append(
                    PicsRow(
                        name=name,
                        description=desc,
                        value=(val_str == "TRUE"),
                        mandatory=(mand_str == "TRUE"),
                    ))


@dataclasses.dataclass
class PixitRow:
    """Represents a single row in PIXIT configuration."""

    name: str
    description: str
    value_type: list[str]
    value: str


class Pixit:
    """Represents PIXIT configuration loaded from file."""

    def __init__(self, profile_name: str, drive_c: pathlib.Path):
        self.rows: list[PixitRow] = []
        xml_path = (drive_c / installer.PTS_PATH / "bin" / "Bluetooth" / "PIXITX" /
                    f"{profile_name}.pixitx")

        if not xml_path.exists():
            logging.warning("PIXITX file not found: %s", xml_path)
            return

        content = xml_path.read_text(encoding="utf-8-sig")

        root = ET.fromstring(content)
        rows_elem = root.find("Rows")
        if rows_elem is None:
            return
        for row_elem in rows_elem.findall("Row"):
            name_elem = row_elem.find("Name")
            name = (name_elem.text.strip()
                    if name_elem is not None and name_elem.text is not None else "")

            desc_elem = row_elem.find("Description")
            desc = (desc_elem.text.strip()
                    if desc_elem is not None and desc_elem.text is not None else "")

            # Handle duplicate <Type> elements
            val_types = [
                val_elem.text.strip() for val_elem in row_elem.findall("Type") if val_elem.text
            ]

            val_elem = row_elem.find("Value")
            val = (val_elem.text.strip()
                   if val_elem is not None and val_elem.text is not None else "")

            self.rows.append(PixitRow(name=name, description=desc, value_type=val_types, value=val))
