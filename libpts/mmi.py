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
"""Module for mapping MMI IDs to names and parsing MMI descriptions."""

from __future__ import annotations

import importlib.resources
import json

import libpts

# Load MMI IDs from JSON
_MMI_IDS: dict[str, dict[str, str]] = json.loads(
    importlib.resources.files(libpts).joinpath("data", "mmi_ids.json").read_text())


def id_to_mmi(profile: str, mmi_id: int) -> str | None:
    """Maps a profile and numeric MMI ID to the MMI string name."""
    return _MMI_IDS.get(profile, {}).get(str(mmi_id))


def parse(description: str) -> tuple[str, str, str, str] | None:
    """Parses the MMI description header.

  Args:
    description: The MMI description string.

  Returns:
    A tuple of (id, test, profile, description) or None if not matching.
  """
    if not description.startswith("{"):
        return None

    try:
        end_header = description.index("}")
        header = description[1:end_header]
        prompt = description[end_header + 1:]

        parts = header.split(",")
        if len(parts) != 3:
            return None

        mmi_id = parts[0].strip()
        test = parts[1].strip()
        profile = parts[2].strip()

        return mmi_id, test, profile, prompt
    except ValueError:
        return None
