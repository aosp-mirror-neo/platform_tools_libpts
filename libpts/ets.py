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
"""Module for parsing and evaluating ETS XML files."""

from __future__ import annotations

import logging
import pathlib
import re
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

from libpts import installer


@dataclass
class TestCase:
    """Represents a PTS test case with its enabling mapping."""

    name: str
    mapping: str
    description: str

    def is_enabled(self, get_value_fn: Callable[[str], Any]) -> bool:
        """Checks if the test case is enabled based on current config."""
        """Evaluates a PTS Mapping boolean expression safely."""
        if not self.mapping:
            return False  # Align with V1 (Rust evalexpr): empty mapping evaluates to error -> unwrap_or(false)

        expr = self.mapping
        # Replace logical operators with word boundaries
        expr = re.sub(r"\bAND\b", " and ", expr, flags=re.IGNORECASE)
        expr = re.sub(r"\bOR\b", " or ", expr, flags=re.IGNORECASE)
        expr = re.sub(r"\bNOT\b", " not ", expr, flags=re.IGNORECASE)
        expr = re.sub(r"\bTRUE\b", " True ", expr, flags=re.IGNORECASE)
        expr = re.sub(r"\bFALSE\b", " False ", expr, flags=re.IGNORECASE)

        # Find all variables (words that are not Python keywords or constants)
        words = re.findall(r"\b[a-zA-Z_][a-zA-Z0-9_]*\b", expr)
        keywords = {"and", "or", "not", "True", "False"}
        unique_words = set(words) - keywords

        context: dict[str, Any] = {}
        for word in unique_words:
            val = get_value_fn(word)
            if val is None:
                return False  # Align with V1 (Rust evalexpr): missing identifier evaluates to error -> unwrap_or(false)
            if isinstance(val, str):
                val_upper = val.upper()
                if val_upper == "TRUE":
                    context[word] = True
                elif val_upper == "FALSE":
                    context[word] = False
                elif val_upper.isdigit():
                    context[word] = int(val_upper)
                elif val_upper.isdecimal():
                    context[word] = float(val_upper)
                else:
                    context[word] = val
            else:
                context[word] = val

        try:
            # Safe eval with empty builtins
            # pylint: disable=eval-used
            return bool(eval(expr, {"__builtins__": {}}, context))
        except Exception as e:  # pylint: disable=broad-exception-caught
            logging.warning("Failed to evaluate mapping '%s' (expr: '%s') for %s: %s", self.mapping,
                            expr, self.name, e)
            return False


@dataclass
class Group:
    """Represents a group of test cases and subgroups in ETS."""

    name: str
    groups: list[Group] = field(default_factory=list)
    testcases: list[TestCase] = field(default_factory=list)

    def get_all_testcases(self) -> Iterator[TestCase]:
        """Yields all test cases in this group and its subgroups."""
        yield from self.testcases
        for g in self.groups:
            yield from g.get_all_testcases()


class Ets:
    """Represents an ETS XML file containing test cases and groups."""

    def __init__(self, profile_name: str, drive_c: pathlib.Path):
        self.profile_name = profile_name
        xml_path = (drive_c / installer.PTS_PATH / "bin" / "Bluetooth" / "Ets" /
                    f"{profile_name}.xml")
        if not xml_path.exists():
            raise FileNotFoundError(f"ETS XML file not found: {xml_path}")

        # Parse XML
        content = xml_path.read_text(encoding="utf-8-sig")  # Use utf-8-sig to auto-strip BOM

        root = ET.fromstring(content)
        profile_elem = root.find("Profile")
        if profile_elem is None:
            raise ValueError(f"Invalid ETS XML: 'Profile' element not found in {xml_path}")

        self.groups = [
            self._parse_group(group_elem) for group_elem in profile_elem.findall("Group")
        ]

    def _parse_group(self, elem: ET.Element) -> Group:
        """Parses a Group XML element recursively."""
        return Group(
            name=elem.attrib.get("Name", ""),
            groups=[self._parse_group(sub_group_elem) for sub_group_elem in elem.findall("Group")],
            testcases=[
                TestCase(
                    name=tc_elem.attrib.get("Name", ""),
                    mapping=tc_elem.attrib.get("Mapping", ""),
                    description=tc_elem.attrib.get("Description", ""),
                ) for tc_elem in elem.findall("TestCase")
            ])

    def get_all_testcases(self) -> Iterator[TestCase]:
        """Yields all test cases in the ETS profile."""
        for g in self.groups:
            yield from g.get_all_testcases()

    def get_enabled_testcases(self, get_value_fn: Callable[[str], Any]) -> list[str]:
        """Returns list of enabled test case names."""
        return [
            tc.name for tc in self.get_all_testcases() if "HELPER" not in tc.name.upper() and
            (tc.name.endswith("-C") or tc.name.endswith("-I")) and tc.is_enabled(get_value_fn)
        ]
