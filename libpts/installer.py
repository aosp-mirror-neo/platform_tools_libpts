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
import logging
import os
import pathlib
import re
import shutil

import libpts
from libpts import wine as wine_lib

PTS_PATH = "pts"
logger = logging.getLogger(__name__)


def _extract_embedded_vc90_dlls(
    wine: wine_lib.Wine,
    installer_src_path: pathlib.Path,
    target_dirs: list[pathlib.Path],
) -> bool:
    """Extracts VC90 runtime DLLs from embedded CAB in PTS setup binary using Wine extrac32.exe."""  # NOTYPO
    try:
        with open(installer_src_path, "rb") as f:
            data = f.read()
    except OSError:
        return False

    tmp_dir = wine.drive_c / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)

    for m in re.finditer(b"MSCF", data):
        off = m.start()
        total_len = int.from_bytes(data[off + 8:off + 12], "little")
        if total_len <= 0 or off + total_len > len(data):
            continue
        cab_file = tmp_dir / f"embedded_{off}.cab"
        try:
            cab_file.write_bytes(data[off:off + total_len])
            wine.run_command("extrac32.exe", ["/y", "/e", "/l", r"C:\tmp", rf"C:\tmp\embedded_{off}.cab"]).wait()  # NOTYPO
            vc_red = tmp_dir / "vc_red.cab"
            if vc_red.exists():
                wine.run_command("extrac32.exe", ["/y", "/e", "/l", r"C:\tmp", r"C:\tmp\vc_red.cab"]).wait()  # NOTYPO
                found = False
                for dll_name in [
                        "mfc90.dll", "mfc90u.dll", "mfcm90.dll", "mfcm90u.dll",
                        "msvcr90.dll", "msvcp90.dll", "msvcm90.dll"
                ]:
                    nosxs = tmp_dir / f"nosxs_{dll_name}"
                    if nosxs.exists():
                        found = True
                        for target in target_dirs:
                            shutil.copy(nosxs, target / dll_name)
                if found:
                    return True
        except Exception as e:
            logger.debug("CAB extract attempt failed for offset %d: %s", off, e)
    return False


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

    # Run installer with /extractlzma (headless direct decompression) or /extract fallback
    boot_proc = wine.run_command("installer.exe", ["/extractlzma"])
    boot_proc.wait()
    if boot_proc.returncode != 0:
        logger.warning("installer.exe /extractlzma failed with %d, trying /extract", boot_proc.returncode)
        boot_proc = wine.run_command("installer.exe", ["/extract", r"C:\tmp"])
        boot_proc.wait()
        if boot_proc.returncode != 0:
            raise RuntimeError(f"PTS installer extraction failed with code {boot_proc.returncode}")

    # Find the extracted directory [0-9A-F]{7} in tmp or AppData install dir
    extracted_dir = None
    search_dirs: list[pathlib.Path] = []
    if tmp_dir.exists():
        search_dirs.extend(tmp_dir.iterdir())
    users_dir = drive_c / "users"
    if users_dir.exists():
        search_dirs.extend(users_dir.glob("**/install/*"))

    for p in search_dirs:
        if (p.is_dir() and len(p.name) == 7 and
                all(c in "0123456789ABCDEF" for c in p.name.upper())):
            extracted_dir = p
            break

    if not extracted_dir:
        raise RuntimeError("Failed to find the installer extract dir matching [0-9A-F]{7}")

    # Extract vcredist or install external vcredist for PTS >= 8.10
    pts_tmp_bin = extracted_dir / "bin"
    pts_tmp_bin.mkdir(parents=True, exist_ok=True)
    extracted_parent = extracted_dir.parent
    internal_vcredist_path = "Visual C++ 2008 Redistributable/vcredist_x86.exe"
    vcredist_candidate = (
        (tmp_dir / internal_vcredist_path) if (tmp_dir / internal_vcredist_path).exists()
        else (extracted_parent / internal_vcredist_path) if (extracted_parent / internal_vcredist_path).exists()
        else None
    )

    vc90_extracted = _extract_embedded_vc90_dlls(wine, installer_src_path, [system32, pts_tmp_bin])
    if not vc90_extracted:
        if vcredist_candidate and vcredist_candidate.exists():
            vcredist_win_path = str(vcredist_candidate.relative_to(drive_c)).replace("/", "\\")
            vcredist_win_path = f"C:\\{vcredist_win_path}"
            extract_proc1 = wine.run_command(
                vcredist_win_path,
                ["/q", "/c", r"/t:C:\tmp"],
            )
            extract_proc1.wait()
            if extract_proc1.returncode != 0:
                raise RuntimeError("vcredist extraction failed")

            extract_proc2 = wine.run_command(
                "extrac32.exe",  # NOTYPO
                ["/y", "/e", "/l", r"C:\tmp", r"C:\tmp\vc_red.cab"],
            )
            extract_proc2.wait()
            if extract_proc2.returncode != 0:
                raise RuntimeError("extrac32 vc_red.cab failed")  # NOTYPO

            for dll_name in [
                    "mfc90.dll", "mfc90u.dll", "mfcm90.dll", "mfcm90u.dll", "msvcr90.dll",
                    "msvcp90.dll", "msvcm90.dll"
            ]:
                nosxs_file = tmp_dir / f"nosxs_{dll_name}"
                if nosxs_file.exists():
                    shutil.copy(nosxs_file, system32 / dll_name)
                    shutil.copy(nosxs_file, pts_tmp_bin / dll_name)
        elif vcredist_path and vcredist_path.exists():
            external_vcredist_dst = tmp_dir / "VC_redist.x86.exe"
            shutil.copy(vcredist_path, external_vcredist_dst)
            vcredist_proc = wine.run_command(r"C:\tmp\VC_redist.x86.exe", ["/q"])
            vcredist_proc.wait()
            if vcredist_proc.returncode != 0:
                raise RuntimeError("External vcredist installation failed with code"
                                   f" {vcredist_proc.returncode}")

    # Move extracted PTS dir to C:\pts
    shutil.move(extracted_dir, pts_dir)

    # Cleanup tmp and install dir
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir, ignore_errors=True)
    if extracted_parent.exists() and extracted_parent.name == "install":
        shutil.rmtree(extracted_parent, ignore_errors=True)
    installer_dst.unlink(missing_ok=True)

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
