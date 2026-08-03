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
"""Module for interacting with the PTS server."""

from __future__ import annotations

import contextlib
import enum
import json
import select
import socket
import subprocess
from collections.abc import Generator
from typing import Any, Sequence, TextIO

from libpts import installer
from libpts import wine as wine_lib


class PtsError(AssertionError):
    """Base exception for PTS-bot errors."""


class PtsTestFailedError(PtsError):
    """Raised when a PTS test case fails (VERDICT/FAIL or non-zero exit)."""


class PtsTestInconclusiveError(PtsError):
    """Raised when a PTS test case result is inconclusive (VERDICT/INCONC)."""


class PtsInteractError(PtsError):
    """Raised when an MMI/IUT interact callback fails."""


class PtsTimeoutError(PtsError):
    """Raised when waiting for PTS server or message times out."""


class LogType(enum.IntEnum):
    """PTS log message types."""

    GENERAL_TEXT = 0
    START_TEST_CASE = 1
    TEST_CASE_ENDED = 2
    START_DEFAULT = 3
    DEFAULT_ENDED = 4
    FINAL_VERDICT = 5
    PRELIMINARY_VERDICT = 6
    TIMEOUT = 7
    ASSIGNMENT = 8
    START_TIMER = 9
    STOP_TIMER = 10
    CANCEL_TIMER = 11
    READ_TIMER = 12
    ATTACH = 13
    IMPLICIT_SEND = 14
    GOTO = 15
    TIMED_OUT_TIMER = 16
    ERROR = 17
    CREATE = 18
    DONE = 19
    ACTIVATE = 20
    MESSAGE = 21
    LINE_MATCHED = 22
    LINE_NOT_MATCHED = 23
    SEND_EVENT = 24
    RECEIVE_EVENT = 25
    OTHERWISE_EVENT = 26
    RECEIVED_ON_PCO = 27
    MATCH_FAILED = 28
    COORDINATION_MESSAGE = 29


class MMIStyle(enum.IntEnum):
    """PTS MMI style flags."""

    OK_CANCEL1 = 0x11041
    OK_CANCEL2 = 0x11141
    OK = 0x11040
    YES_NO1 = 0x11044
    YES_NO_CANCEL1 = 0x11043
    ABORT_RETRY1 = 0x11042
    EDIT1 = 0x12040
    EDIT2 = 0x12140


class Server:
    """Manages the PTS server process and communication over TCP socket."""
    conn: socket.socket | None = None
    conn_file: TextIO | None = None

    def __init__(
            self,
            wine: wine_lib.Wine,
            com_port: str,
            profile: str,
            test_case: str,
            parameters: Sequence[tuple[str, str, str]] = (),
            audio_output_path: str | None = None,
    ):
        """Initializes the Server and spawns server.exe with TCP socket IPC."""
        self.wine = wine

        # Start dynamic TCP listener for server.exe to connect to
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        tcp_port = listener.getsockname()[1]

        # Construct arguments for server.exe
        args = [com_port.upper(), profile, test_case, "--tcp-port", str(tcp_port)]
        if parameters:
            for key, val_type, val in parameters:
                args += [key, val_type, val]

        bin_dir = wine.drive_c / installer.PTS_PATH / "bin"
        cmd = wine.command("server.exe", with_graphics=True) + args
        env = wine._get_env(audio_output_path)

        self._proc = subprocess.Popen(
            cmd,
            env=env,
            cwd=bin_dir,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )

        # Accept incoming TCP socket connection from server.exe
        listener.settimeout(30.0)
        try:
            self.conn, _ = listener.accept()
            self.conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.conn_file = self.conn.makefile("r", encoding="utf-8")
        except socket.timeout:
            raise PtsTimeoutError(
                "Timed out waiting for server.exe to connect back over TCP socket")
        finally:
            listener.close()

    def read_message(self, timeout: float | None = None) -> dict[str, Any] | None:
        """Reads a single message from the server over TCP socket."""
        if self.conn is None or self.conn_file is None:
            return None

        if timeout is not None:
            rlist, _, _ = select.select([self.conn], [], [], timeout)
            if not rlist:
                raise PtsTimeoutError(
                    f"Timeout after {timeout}s waiting for message from server.exe")

        try:
            line = self.conn_file.readline()
        except (ConnectionError, OSError):
            return None

        if not line:
            return None
        line = line.strip()
        try:
            msg = json.loads(line)
            return msg
        except json.JSONDecodeError:
            return {"type": "raw", "value": line}

    def iter_messages(self, timeout: float | None = None) -> Generator[dict[str, Any], None, None]:
        """Generates parsed messages as they arrive from socket."""
        while True:
            msg = self.read_message(timeout)
            if msg is None:
                break
            yield msg

    def send_answer(self, answer: str) -> None:
        """Writes an answer to the server's socket."""
        if self.conn:
            self.conn.sendall(f"{answer}\n".encode("utf-8"))

    def wait(self, timeout: float | None = None) -> int:
        """Waits for the server process to finish and returns the exit code."""
        return self._proc.wait(timeout=timeout)

    def terminate(self) -> None:
        """Terminates the server process and closes TCP socket."""
        if self.conn_file:
            with contextlib.suppress(Exception):
                self.conn_file.close()
            self.conn_file = None
        if self.conn:
            with contextlib.suppress(Exception):
                self.conn.close()
            self.conn = None
        if self._proc:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._proc.kill()

    def close(self) -> None:
        self.terminate()

    def __del__(self) -> None:
        self.close()
