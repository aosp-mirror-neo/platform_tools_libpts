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
"""Module for running PTS tests."""

from __future__ import annotations

import collections
import concurrent.futures
import json
import logging
import pathlib
import re
from collections.abc import Callable
from typing import BinaryIO

from libpts import config_models, ets, hci, installer, mmi, pts
from libpts import wine as wine_lib

logger = logging.getLogger(__name__)


class PTS:
    """Runner for PTS tests."""

    def __init__(self, wine: wine_lib.Wine | None, drive_c: pathlib.Path | None = None):
        self.wine = wine
        drive_c_var = drive_c or (wine.drive_c if wine else None)
        if not drive_c_var:
            raise ValueError("Either wine or drive_c must be provided")
        self.drive_c: pathlib.Path = drive_c_var
        self.ics: dict[str, bool] = {}
        self.ixit: dict[str, str] = {}
        self.skip: set[str] = set()

    def load_config(self, content: str, profile_name: str) -> None:
        """Loads ICS/IXIT configurations from a JSON file (stripping comments)."""
        # Strip // comments
        content = re.sub(r"//.*", "", content)
        config = json.loads(content)

        for ics, val in config.get("ics", {}).items():
            self.ics[ics.upper()] = val

        ixit_map = config.get("ixit", {})
        # Load default IXIT
        for ixit, val in ixit_map.get("default", {}).items():
            self.ixit[ixit.upper()] = str(val)
        # Load profile specific IXIT
        for ixit, val in ixit_map.get(profile_name, {}).items():
            self.ixit[ixit.upper()] = str(val)

        self.skip.update(config.get("skip", []))

    def profile(self, name: str) -> "Profile":
        return Profile(self, name)


class Profile:
    """Represents a PTS profile configuration and test runner."""

    def __init__(self, pts_instance: PTS, name: str) -> None:
        self.pts = pts_instance
        self.name = name

        config_name = "MCS" if name == "GMCS" else name
        self.ets = ets.Ets(config_name, pts_instance.drive_c)
        self.pics = config_models.Pics(config_name, pts_instance.drive_c)
        self.pixit = config_models.Pixit(config_name, pts_instance.drive_c)

    def get_tests(self, prefix: str) -> list[str]:
        """Lists all enabled tests matching the prefix."""

        def get_value(var_name: str) -> bool | None:
            if (val := self.pts.ics.get(var_name.upper())) is not None:
                return val
            for row in self.pics.rows:
                if row.name.upper() == var_name.upper():
                    return row.value
            return None

        all_tests = self.ets.get_enabled_testcases(get_value)
        return [
            t for t in all_tests
            if (t == prefix or t.startswith(prefix + "/")) and t not in self.pts.skip
        ]

    def run_test(
        self,
        test_case: str,
        iut_addr: str,
        hci_port: int,
        interact_fn: Callable[[bytes, str, str, str, str, str], str],
        audio_output_path: str | None = None,
        inactivity_timeout: int = 60,
        btsnoop_file: BinaryIO | None = None,
    ) -> None:
        """Runs a single test case, coordinating between server.exe and interact_fn.

        Raises:
            PtsTestFailedError: If test verdict is FAIL or exit code is non-zero.
            PtsTestInconclusiveError: If test verdict is INCONCLUSIVE.
            PtsInteractError: If MMI interact callback fails.
            PtsTimeoutError: If inactivity timeout is reached waiting for messages.
        """

        # 1. Bind PTY to Wine COM port and start HCI bridge with BTSnoop logger
        logger.info("Binding HCI to port %d...", hci_port)
        assert self.pts.wine is not None

        snooper = hci.BtsnoopLogger(file=btsnoop_file) if btsnoop_file else None
        bridge, com_port = hci.bind_hci(self.pts.wine, hci_port, snooper=snooper)
        bridge.start()

        recent_logs: collections.deque[str] = collections.deque(maxlen=5)
        last_mmi_action: str = "None"
        verdict: str | None = None
        mmi_exception: Exception | None = None

        try:
            # 2. Prepare parameters for server.exe
            parameters = []

            # Add PICS
            for pics_row in self.pics.rows:
                pics_val = self.pts.ics.get(pics_row.name.upper(), pics_row.value)
                val_str = "TRUE" if pics_val else "FALSE"
                parameters.append((pics_row.name, "BOOLEAN", val_str))

            # Add PIXIT
            octet_addr = iut_addr.replace(":", "").upper()
            for pixit_row in self.pixit.rows:
                if pixit_row.name == "TSPX_bd_addr_iut":
                    parameters.append(("TSPX_bd_addr_iut", "OCTETSTRING", octet_addr))
                elif pixit_row.name == "TSPX_delete_link_key":
                    parameters.append(("TSPX_delete_link_key", "BOOLEAN", "TRUE"))
                else:
                    pixit_val = self.pts.ixit.get(pixit_row.name.upper(), pixit_row.value)
                    val_type = pixit_row.value_type[0] if pixit_row.value_type else "STRING"
                    parameters.append((pixit_row.name, val_type, pixit_val))

            # 3. Spawn server.exe
            logger.info(
                "Spawning server.exe on COM port %s for test %s...",
                com_port,
                test_case,
            )
            server = pts.Server(
                self.pts.wine,
                com_port,
                self.name,
                test_case,
                parameters,
                audio_output_path,
            )

            # 4. Test execution loop
            mmi_executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)

            def run_mmi(pts_addr_bytes: bytes, mmi_name: str, prompt: str, style: pts.MMIStyle,
                        profile: str, test_case_name: str) -> None:
                try:
                    answer = interact_fn(
                        pts_addr_bytes or b"\x00" * 6,
                        profile,
                        test_case_name,
                        mmi_name,
                        prompt,
                        style.name,
                    )
                    if style in (pts.MMIStyle.YES_NO1,
                                 pts.MMIStyle.YES_NO_CANCEL1) and answer == "OK":
                        answer = "Yes"

                    if style == pts.MMIStyle.OK_CANCEL2:
                        logger.info("Skip answer for OK_CANCEL2")
                    else:
                        logger.info("Sending MMI answer: %s", answer)
                        server.send_answer(answer)
                except Exception as e:
                    logger.error("MMI execution error in %s: %s", mmi_name, e)
                    nonlocal mmi_exception
                    mmi_exception = e

            pts_addr_bytes = b''
            for msg in server.iter_messages(timeout=inactivity_timeout):
                msg_type = msg.get("type")

                if msg_type == "addr":
                    # Capture PTS dongle address
                    addr_str = msg.get("value")
                    if isinstance(addr_str, str):
                        # Convert hex string back to bytes
                        pts_addr_bytes = bytes.fromhex(addr_str)
                        logger.info("PTS Dongle Address: %s", addr_str)
                    else:
                        logger.warning("Invalid address message from server: %s", msg)

                    if pts_addr_bytes:
                        logger.info("Triggering test_started interaction for %s...", test_case)
                        interact_fn(pts_addr_bytes, self.name, test_case, "test_started", "", "Ok")

                elif msg_type == "implicit_send":
                    description = msg.get("description", "")
                    style = pts.MMIStyle(msg.get("style", 0x11040))

                    logger.info(
                        "MMI Prompt (ImplicitSend): %s (Style: %r)",
                        description,
                        style,
                    )

                    # Parse header {id,test,profile}
                    parsed = mmi.parse(description)
                    if parsed:
                        raw_id, parsed_test, parsed_profile, prompt = parsed
                        # Fallback to current test_case if parsed_test is unformatted '%s' or empty
                        target_test_name = (test_case if parsed_test == "%s" or not parsed_test else
                                            parsed_test)
                        # Map numeric ID to MMI string
                        if raw_id.isdigit():
                            mmi_name = mmi.id_to_mmi(parsed_profile, int(raw_id)) or raw_id
                        else:
                            mmi_name = raw_id

                        logger.info("Mapped MMI: %s for %s", mmi_name, parsed_profile)
                        last_mmi_action = f"{mmi_name}: {prompt or description}"

                        if style == pts.MMIStyle.OK_CANCEL2:
                            logger.info("Non-blocking MMI (OK_CANCEL2): Sending immediate OK answer to server")
                            server.send_answer("OK")

                        # Call the Mobly interaction handler
                        mmi_executor.submit(run_mmi, pts_addr_bytes, mmi_name, prompt, style,
                                            parsed_profile, target_test_name)
                    else:
                        logger.warning("Failed to parse ImplicitSend description: %s", description)
                        last_mmi_action = f"ImplicitSend: {description}"
                        server.send_answer("OK")  # Default fallback

                elif msg_type == "log":
                    msg_content = msg.get("message", "")
                    log_type = msg.get("logtype", 0)
                    log_type_name = pts.LogType(log_type).name

                    logger.info("PTS Log [%s]: %s", log_type_name, msg_content)
                    recent_logs.append(f"[{log_type_name}] {msg_content}")

                    if isinstance(msg_content, str) and "VERDICT/" in msg_content:
                        if "VERDICT/PASS" in msg_content:
                            verdict = "PASS"
                        elif "VERDICT/FAIL" in msg_content:
                            verdict = "FAIL"
                        elif "VERDICT/INCONC" in msg_content:
                            verdict = "INCONC"
                        else:
                            verdict = msg_content

                elif msg_type == "raw":
                    raw_val = msg.get("value", "")
                    logger.info("PTS Raw Output: %s", raw_val)
                    recent_logs.append(f"[RAW] {raw_val}")

                    if isinstance(raw_val, str) and "VERDICT/" in raw_val:
                        if "VERDICT/PASS" in raw_val:
                            verdict = "PASS"
                        elif "VERDICT/FAIL" in raw_val:
                            verdict = "FAIL"
                        elif "VERDICT/INCONC" in raw_val:
                            verdict = "INCONC"
                        else:
                            verdict = raw_val

            # Shutdown MMI worker cleanly before waiting for server.exe to exit
            mmi_executor.shutdown(wait=False)

            # 5. Wait for process to exit
            exit_code = server.wait(timeout=inactivity_timeout)
            logger.info("server.exe exited with code %s", exit_code)

            # Construct failure details
            logs_formatted = "\n  ".join(recent_logs) if recent_logs else "  (No PTS logs recorded)"
            failure_details = (f"Last MMI Action: {last_mmi_action}\n"
                                f"Recent PTS Logs:\n  {logs_formatted}")

            if mmi_exception:
                raise pts.PtsInteractError(
                    f"MMI interaction error in {last_mmi_action}: {mmi_exception}\n{failure_details}"
                ) from mmi_exception

            if verdict == "INCONC":
                raise pts.PtsTestInconclusiveError(
                    f"PTS test {test_case} was INCONCLUSIVE.\n{failure_details}")

            if verdict == "FAIL":
                raise pts.PtsTestFailedError(f"PTS test {test_case} FAILED.\n{failure_details}")

            if verdict != "PASS":
                raise pts.PtsTestFailedError(
                    f"PTS test {test_case} ended without PASS verdict (verdict={verdict}).\n{failure_details}"
                )

            if exit_code != 0:
                logger.info("Test %s passed, but exit with %d", test_case, exit_code)

        finally:
            server.close()
            bridge.stop()
            try:
                self.pts.wine.unbind_com_port(com_port)
            except Exception as e:  # pylint: disable=broad-exception-caught
                logger.warning("Failed to unbind COM port %s: %s", com_port, e)

            # Delete link_key.txt from drive_c/pts/bin/link_key.txt
            link_key_path = (self.pts.wine.drive_c / installer.PTS_PATH / "bin" / "link_key.txt")
            link_key_path.unlink(True)
