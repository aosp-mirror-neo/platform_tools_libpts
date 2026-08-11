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
"""Module for installing PTS and server.exe in Wine."""

from __future__ import annotations

import importlib.resources
import os
import pathlib
import re
import shutil

import libpts
from libpts import wine as wine_lib

PTS_PATH = "pts"


def get_pts_setup_version(exe_path: os.PathLike) -> str:
    """Extracts ProductVersion directly from binary using pure Python UTF-16LE pattern matching."""
    try:
        with open(exe_path, "rb") as f:
            content = f.read()
        target = re.escape("ProductVersion".encode("utf-16-le"))
        pattern = re.compile(
            target +
            rb".{0,100}?(([0-9]\x00)+\.\x00([0-9]\x00)+\.\x00([0-9]\x00)+\.\x00([0-9]\x00)+)",
            re.DOTALL,
        )
        match = pattern.search(content)
        return match.group(1).decode("utf-16-le", errors="ignore") if match else "Unknown"
    except (OSError, re.error):
        return "Unknown"


def install_pts(
    wine: wine_lib.Wine,
    installer_src_path: pathlib.Path,
    vcredist_path: pathlib.Path | None = None,
) -> None:
    """Extracts and installs PTS into Wine drive_c."""
    drive_c = wine.drive_c
    installer_dst = drive_c / "installer.exe"
    tmp_dir = drive_c / "tmp"
    system32 = drive_c / "windows" / "system32"
    pts_dir = drive_c / PTS_PATH

    # Copy installer to drive_c
    shutil.copy(installer_src_path, installer_dst)

    # Recreate tmp dir
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir)
    tmp_dir.mkdir()

    # Run installer with /extract
    boot_proc = wine.run_command("installer.exe", ["/extract", r"C:\tmp"], with_graphics=True)
    boot_proc.wait()
    if boot_proc.returncode != 0:
        raise RuntimeError(f"PTS installer extraction failed with code {boot_proc.returncode}")

    # Find the extracted directory [0-9A-F]{7}
    extracted_dir_name = None
    for p in tmp_dir.iterdir():
        if (p.is_dir() and len(p.name) == 7 and
                all(c in "0123456789ABCDEF" for c in p.name.upper())):
            extracted_dir_name = p.name
            break

    if not extracted_dir_name:
        raise RuntimeError("Failed to find the installer extract dir matching [0-9A-F]{7}")

    # Extract vcredist or install external vcredist for PTS >= 8.10
    internal_vcredist_path = "Visual C++ 2008 Redistributable/vcredist_x86.exe"
    if (tmp_dir / internal_vcredist_path).exists():
        vcredist_win_path = rf"C:\tmp\{internal_vcredist_path}".replace("/", "\\")
        extract_proc1 = wine.run_command(
            vcredist_win_path,
            ["/q", "/c", r"/t:C:\tmp"],
            with_graphics=True,
        )
        extract_proc1.wait()
        if extract_proc1.returncode != 0:
            raise RuntimeError("vcredist extraction failed")

        extract_proc2 = wine.run_command(
            "extrac32.exe",  # NOTYPO
            ["/y", "/e", "/l", r"C:\tmp", r"C:\tmp\vc_red.cab"],
            with_graphics=True,
        )
        extract_proc2.wait()
        if extract_proc2.returncode != 0:
            raise RuntimeError("extrac32 vc_red.cab failed")  # NOTYPO

        # Move and copy all VC90 / MFC90 DLLs (`nosxs_*`) to system32 and into the extracted PTS bin folder
        pts_tmp_bin = tmp_dir / extracted_dir_name / "bin"
        pts_tmp_bin.mkdir(parents=True, exist_ok=True)
        for dll_name in [
                "mfc90.dll", "mfc90u.dll", "mfcm90.dll", "mfcm90u.dll", "msvcr90.dll",
                "msvcp90.dll", "msvcm90.dll"
        ]:
            nosxs_file = tmp_dir / f"nosxs_{dll_name}"
            if nosxs_file.exists():
                shutil.copy(nosxs_file, system32 / dll_name)
                shutil.copy(nosxs_file, pts_tmp_bin / dll_name)
    else:
        if not vcredist_path or not vcredist_path.exists():
            raise RuntimeError("Internal vcredist not found (PTS >= 8.10), and external vcredist"
                               f" binary at '{vcredist_path}' is missing or not provided.")
        external_vcredist_dst = tmp_dir / "VC_redist.x86.exe"
        shutil.copy(vcredist_path, external_vcredist_dst)
        vcredist_proc = wine.run_command(r"C:\tmp\VC_redist.x86.exe", ["/q"], with_graphics=True)
        vcredist_proc.wait()
        if vcredist_proc.returncode != 0:
            raise RuntimeError("External vcredist installation failed with code"
                               f" {vcredist_proc.returncode}")

    # Move extracted PTS dir to C:\pts
    shutil.move(tmp_dir / extracted_dir_name, pts_dir)

    # Cleanup tmp
    shutil.rmtree(tmp_dir)
    installer_dst.unlink()

    # Lowercase extensions in PIXITX and PICSX
    pixitx_dir = pts_dir / "bin" / "Bluetooth" / "PIXITX"
    picsx_dir = pts_dir / "bin" / "Bluetooth" / "PICSX"

    for directory in [pixitx_dir, picsx_dir]:
        if directory.exists():
            for p in directory.iterdir():
                if p.is_file() and p.suffix:
                    new_path = p.with_suffix(p.suffix.lower())
                    if p != new_path:
                        p.rename(new_path)


def is_pts_installation_needed(wine: wine_lib.Wine) -> bool:
    """Checks if PTS needs to be installed."""
    return not (wine.drive_c / PTS_PATH).exists()


def is_server_installation_needed(wine: wine_lib.Wine) -> bool:
    """Checks if server.exe needs to be installed."""
    return not (wine.drive_c / PTS_PATH / "bin" / "server.exe").exists()


def install_server(wine: wine_lib.Wine, server_data: bytes | None = None) -> None:
    """Installs the server binary (server.exe) into Wine."""
    server_path = wine.drive_c / PTS_PATH / "bin" / "server.exe"

    if server_data is None:
        server_data = importlib.resources.files(libpts).joinpath("data", "server.exe").read_bytes()

    if not server_data:
        raise RuntimeError("Server script data is empty")

    server_path.parent.mkdir(parents=True, exist_ok=True)
    with open(server_path, "wb") as f:
        f.write(server_data)
