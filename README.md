# libpts: PTS (Profile Tuning Suite) Automation Library

`libpts` is a Python library for controlling the Bluetooth SIG Profile Tuning Suite (PTS) running inside a Wine environment on Linux hosts. It enables end-to-end automated Bluetooth qualification and conformance testing for Android Bluetooth stack and devices.

## Architecture & Features

- **PTS C++ Server (`server/`)**: 32-bit Windows binary (`server.exe`) interfacing directly with the PTS `ETSManager.dll` SDK and coordinating test execution over bidirectional TCP socket IPC.
- **Wine Prefix Management (`libpts.wine`)**: Creates and initializes isolated Wine prefixes with headless display (Wine null driver), ALSA dummy audio capture, and COM port symbolic links.
- **Automated PTS Installer (`libpts.installer`)**: Extracts and configures PTS Windows binaries, VC redistributables, and `server.exe` inside Wine `drive_c`.
- **HCI Bridge & BTSnoop Logger (`libpts.hci`)**: Bridges Linux PTY (mapped to Wine COM ports) to TCP Rootcanal sockets with real-time BTSnoop packet capture (`.log`/`.pcap`).
- **PTS Server IPC (`libpts.pts`)**: Manages the `server.exe` process lifecycle and bidirectional JSON message communication over dynamic TCP sockets.
- **PICS/PIXIT & ETS Parser (`libpts.config_models`, `libpts.ets`)**: Parses PTS `.picsx`, `.pixitx`, and `.ets` XML definition trees to resolve conditional test case execution.
- **MMI Description Parser & Registry (`libpts.mmi`)**: Maps numeric MMI identifiers and parses MMI headers (`{id, test, profile} prompt`) against Bluetooth SIG ATS definitions.
- **MMI Generator (`libpts.script.generate_mmi_ids`)**: Offline parser for extracting and generating `mmi_ids.json` from Bluetooth SIG ATS PDF documentation.

## Directory Structure

```
tools/libpts/
├── Android.bp                  # Soong build definition (python_library_host: libpts)
├── pyproject.toml              # Python package metadata (setuptools / uv / pip)
├── README.md                   # Documentation
├── OWNERS                      # Code owners
├── server/                     # PTS Windows server binary source & build
│   ├── ETSManager.h            # PTS ETSManager SDK header definitions
│   ├── main.cc                 # PTS C++ server implementation (Win32 & TCP IPC)
│   ├── Makefile                # MinGW cross-compilation Makefile
│   └── BUILD                   # Bazel/Blaze build definition
└── libpts/
    ├── __init__.py             # Package exports
    ├── config_models.py        # PICS and PIXIT data models
    ├── ets.py                  # ETS test case tree parser & mapping evaluator
    ├── hci.py                  # PTY-to-TCP HCI bridge with BTSnoop logging
    ├── installer.py            # Wine PTS & server installer
    ├── mmi.py                  # MMI parser and ID lookup
    ├── pts.py                  # PTS server runner & TCP IPC
    ├── runner.py               # Main PTS test execution engine
    ├── wine.py                 # Wine environment & COM port management
    ├── data/
    │   ├── __init__.py         # Package marker
    │   └── mmi_ids.json        # Compiled MMI ID database
    └── script/
        └── generate_mmi_ids.py # ATS PDF to mmi_ids.json extractor
```

## Building the PTS Server (`server.exe`)

The PTS server executable is cross-compiled for 32-bit Windows (`i686-w64-mingw32`) using MinGW:

### Prerequisites

```bash
sudo apt install g++-mingw-w64-i686 binutils-mingw-w64-i686 make
```

### Build Commands

```bash
# Build server.exe
make -C server

# Clean build artifacts
make -C server clean
```

### Build Details

- **Import Library Generation**: Automatically extracts export symbols from `ETSManager.h` to generate `ETSManager.def` and generates `libETSManager.a` via `dlltool`.
- **Lightweight Binary**: Uses native Win32 synchronization (`CreateEventA`, `CRITICAL_SECTION`) and Windows standard C runtime (`msvcrt.dll`), yielding a compact standalone binary (~54 KB) without runtime DLL dependencies.

## Build & Installation

### In Android Platform Tree (Soong)

`libpts` is defined as a host Python library in Soong:

```soong
python_library_host {
    name: "libpts",
    srcs: [
        "libpts/**/*.py",
    ],
    data: [
        "libpts/data/mmi_ids.json",
    ],
}
```

Add `libs: ["libpts"]` to any `python_test_host` or `python_binary_host` module in `Android.bp`.

### Python Development (uv / pip)

Install in editable mode:

```bash
pip install -e .
# or with uv
uv add --editable ../../../../tools/libpts
```

## Basic Usage

```python
from libpts import config_models, ets, installer, pts, runner, wine as wine_lib

# 1. Initialize Wine prefix
with wine_lib.Wine("/tmp/pts-wine-prefix") as wine:
    # 2. Check and install PTS if needed
    if installer.is_pts_installation_needed(wine):
        installer.install_pts(wine, installer_src_path="path/to/PTS_Setup.exe")

    # 3. Create test runner
    pts_config = config_models.PtsConfig.from_dict(config_dict)
    pts_runner = runner.PTS(wine)
    pts_runner.load_config(pts_config, profile_name="A2DP")
    profile = pts_runner.profile("A2DP")

    # 4. Execute test case
    for log_msg in profile.run_test_case(test_case="A2DP/SRC/CC/BV-01-I"):
        print(log_msg)
```
