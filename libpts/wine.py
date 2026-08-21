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
"""Module for managing Wine prefixes and running Windows applications."""

from __future__ import annotations

import contextlib
import logging
import os
import pathlib
import shutil
import subprocess
import time
from typing import Any

EMPTY_FONTCONFIG_FILE = """<?xml version="1.0"?>
<!DOCTYPE fontconfig SYSTEM "fonts.dtd">
<fontconfig>
</fontconfig>"""

ALSA_CONFIG_FILE = """pcm.!default {
    type file
    slave {
        pcm {
            type null
        }
    }
    file {
        @func getenv
        vars [ ALSA_OUTPUT_FILE ]
        default "/dev/null"
    }
    format "wav"
}"""

USER_REG_DEFAULT = """WINE REGISTRY Version 2
;; All keys relative to \\User\\<sid>

[Software\\Wine\\Drivers]
"Graphics"="null"
"""

logger = logging.getLogger(__name__)


def _wineserver_socket_exists(prefix: pathlib.Path) -> bool:
    """Checks if the wineserver socket exists for the given prefix."""
    with contextlib.suppress(OSError):
        stat = os.stat(prefix)
        socket_name = f"server-{stat.st_dev:x}-{stat.st_ino:x}"
        uid = stat.st_uid

        # upstream wine
        if pathlib.Path(f"/tmp/.wine-{uid}/{socket_name}").exists():
            return True

        # Wine on Debian
        if pathlib.Path(f"/run/user/{uid}/wine/{socket_name}").exists():
            return True

        # Wine on ubuntu uses /tmp/wine-${random}/
        tmp_dir = pathlib.Path("/tmp")
        if tmp_dir.exists():
            for p in tmp_dir.iterdir():
                if p.is_dir() and p.name.startswith("wine-"):
                    if (p / socket_name).exists():
                        return True
    return False


def _find_wineserver(wine_path: pathlib.Path | None = None) -> str:
    """Finds the path to the wineserver executable matching the architecture."""
    if wine_path is not None:
        candidates = [
            wine_path / "bin" / "wineserver",
            wine_path / "wineserver",
        ]
        for c in candidates:
            if c.exists() and os.access(c, os.X_OK):
                return str(c)
        raise FileNotFoundError(
            f"Could not find a suitable wineserver executable in wine_path: {wine_path}"
        )

    path = shutil.which("wineserver")
    if path and os.access(path, os.X_OK):
        return path

    # In some Linux distributions, wineserver may not be in PATH, but is located in a standard location. Check common locations.
    paths = [
        "/usr/lib/x86_64-linux-gnu/wine/wineserver",
    ]
    for p in paths:
        if pathlib.Path(p).exists() and os.access(p, os.X_OK):
            return p

    raise RuntimeError("Could not find a suitable wineserver executable")


def _find_wine(wine_path: pathlib.Path | None = None) -> str:
    """Finds the path to the wine executable."""
    if wine_path is not None:
        candidates = [
            wine_path / "bin" / "wine",
            wine_path / "wine",
        ]
        for c in candidates:
            if c.exists() and os.access(c, os.X_OK):
                return str(c)
        raise FileNotFoundError(
            f"Could not find a suitable wine executable in wine_path: {wine_path}"
        )

    path = shutil.which("wine")
    if path and os.access(path, os.X_OK):
        return path

    raise RuntimeError("Could not find wine executable")


class Wine:
    """Manages a Wine prefix environment."""

    def __init__(
        self,
        prefix: pathlib.Path,
        wine_path: os.PathLike | str | None = None,
    ):
        """Initializes the Wine prefix, creating it if it doesn't exist."""
        self.prefix = pathlib.Path(prefix).absolute()
        self.wine_path: pathlib.Path | None = pathlib.Path(wine_path).absolute() if wine_path else None
        if self.wine_path is not None and not self.wine_path.exists():
            raise FileNotFoundError(f"Specified wine_path does not exist: {self.wine_path}")

        self.wine_bin = _find_wine(self.wine_path)
        self.wineserver_bin = _find_wineserver(self.wine_path)
        self._server_proc: subprocess.Popen[bytes] | None = None

        create_prefix = not self.prefix.exists()

        if create_prefix:
            try:
                self.prefix.mkdir(parents=True, exist_ok=True)
                (self.prefix / "drive_c").mkdir(exist_ok=True)
                (self.prefix / "dosdevices").mkdir(exist_ok=True)
                # Create symlink c: -> ../drive_c
                c_link = self.prefix / "dosdevices" / "c:"
                if not c_link.exists():
                    c_link.symlink_to("../drive_c")

                with open(self.prefix / "fonts.conf", "w") as f:
                    f.write(EMPTY_FONTCONFIG_FILE)
                with open(self.prefix / "alsa.conf", "w") as f:
                    f.write(ALSA_CONFIG_FILE)
                with open(self.prefix / "user.reg", "w") as f:
                    f.write(USER_REG_DEFAULT)
            except Exception as e:
                # Cleanup on failure
                if self.prefix.exists():
                    shutil.rmtree(self.prefix, ignore_errors=True)
                raise RuntimeError("Prefix creation failed") from e

        # Spawn wineserver
        server_env = os.environ.copy()
        server_env.pop("DISPLAY", None)
        server_env.pop("WAYLAND_DISPLAY", None)
        server_env["WINEPREFIX"] = str(self.prefix)
        if self.wine_path:
            bin_dir = self.wine_path / "bin"
            if bin_dir.exists():
                cur_path = server_env.get("PATH", "")
                server_env["PATH"] = f"{bin_dir}:{cur_path}" if cur_path else str(bin_dir)

        # Launch wineserver in foreground and persistent mode
        logger.info("Using wineserver path: %s", self.wineserver_bin)
        self._server_proc = subprocess.Popen(
            [self.wineserver_bin, "--foreground", "--persistent"],
            env=server_env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        # Wait for socket
        start_time = time.time()
        while not _wineserver_socket_exists(self.prefix):
            if time.time() - start_time > 10:
                self.close()
                raise RuntimeError("Timeout waiting for wineserver socket")
            time.sleep(0.1)

        # Run wineboot.exe (redirecting to file to avoid pipe deadlock from inherited FDs)
        boot_log_path = self.prefix / "wineboot.log"
        boot_cmd = self.command("wineboot.exe")
        boot_env = self._get_env()
        # Override mscoree and mshtml during wineboot to prevent interactive GUI install dialogs
        boot_env["WINEDLLOVERRIDES"] = f"mscoree,mshtml=;{boot_env.get('WINEDLLOVERRIDES', '')}"
        with open(boot_log_path, "w+") as boot_log:
            boot_proc = subprocess.Popen(
                boot_cmd,
                env=boot_env,
                cwd=self.drive_c,
                stdout=boot_log,
                stderr=subprocess.STDOUT,
            )
            boot_proc.wait()

            if boot_proc.returncode != 0:
                boot_log.seek(0)
                err_msg = boot_log.read().strip()
                logger.error("wineboot.exe failed log: %s", err_msg)
                self.close()
                raise RuntimeError(
                    f"wineboot.exe failed with code {boot_proc.returncode}: {err_msg}")

    def close(self) -> None:
        if self._server_proc:
            self._server_proc.terminate()
            try:
                self._server_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._server_proc.kill()
            self._server_proc = None

    def __del__(self) -> None:
        self.close()

    def __enter__(self) -> Wine:
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    @property
    def drive_c(self) -> pathlib.Path:
        return self.prefix / "drive_c"

    def _get_env(self, audio_output_path: str | None = None) -> dict[str, str]:
        """Returns the environment variables for running Wine commands."""
        env = os.environ.copy()
        env.pop("DISPLAY", None)
        env.pop("WAYLAND_DISPLAY", None)
        env["WINEDLLOVERRIDES"] = "winebus.sys,wineusb.sys,winepulse.drv,winegstreamer="
        env["CUPS_SERVERROOT"] = "/dev/null"
        env["FONTCONFIG_FILE"] = str(self.prefix / "fonts.conf")
        env["ALSA_CONFIG_PATH"] = str(self.prefix / "alsa.conf")
        env["WINEDEBUG"] = os.environ.get("WINEDEBUG", "-all")
        env["WINEPREFIX"] = str(self.prefix)
        env["USER"] = "pts"

        if self.wine_path:
            bin_dir = self.wine_path / "bin"
            if bin_dir.exists():
                cur_path = env.get("PATH", "")
                env["PATH"] = f"{bin_dir}:{cur_path}" if cur_path else str(bin_dir)

            env["WINELOADER"] = self.wine_bin
            env["WINESERVER"] = self.wineserver_bin

        if audio_output_path:
            env["ALSA_OUTPUT_FILE"] = audio_output_path
        return env

    def command(
        self,
        program: str,
        args: list[str] | None = None,
    ) -> list[str]:
        """Returns the command list to run the program in Wine."""
        if args is None:
            args = []
        return [self.wine_bin, program] + args

    def run_command(
        self,
        program: str,
        args: list[str] | None = None,
        audio_output_path: str | None = None,
        stdout=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ) -> subprocess.Popen[bytes]:
        """Runs a command in the Wine prefix."""
        cmd = self.command(program, args=args)
        return subprocess.Popen(
            cmd,
            env=self._get_env(audio_output_path),
            cwd=self.drive_c,
            stdout=stdout,
            stdin=stdin,
            stderr=stderr,
        )

    def devices(self) -> list[str]:
        dosdevices = self.prefix / "dosdevices"
        if not dosdevices.exists():
            return []
        return [p.name for p in dosdevices.iterdir()]

    def first_available_com_port(self) -> str:
        devs = self.devices()
        for n in range(1, 256):
            port = f"com{n}"
            if port not in devs:
                return port
        raise RuntimeError("No available COM port")

    def bind_com_port(self, path: pathlib.Path) -> str:
        port = self.first_available_com_port()
        port_link = self.prefix / "dosdevices" / port
        logger.info("Binding COM port %s", port_link)
        port_link.symlink_to(pathlib.Path(path).absolute())
        return port

    def unbind_com_port(self, port: str) -> None:
        port_link = self.prefix / "dosdevices" / port
        logger.info("Unbinding COM port %s", port_link)
        port_link.unlink(True)
