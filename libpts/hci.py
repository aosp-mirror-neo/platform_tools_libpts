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
"""Module for managing HCI bridge connections to Wine COM ports."""

from __future__ import annotations

import contextlib
import io
import logging
import os
import pathlib
import select
import socket
import struct
import threading
import time
from typing import BinaryIO

from libpts import wine as wine_lib


class BtsnoopLogger:
    """Logs HCI packets in standard BTSnoop format (H4 / Datalink 1002) directly to BinaryIO stream."""

    # BTSnoop Epoch offset from 0001-01-01 to 1970-01-01 in microseconds
    BTSNOOP_EPOCH_DELTA = 0x00DCDDB30F2F8000

    def __init__(self, file: BinaryIO | None = None) -> None:
        self.file: BinaryIO = file if file is not None else io.BytesIO()
        self._lock = threading.Lock()
        self._pty_stream = bytearray()
        self._sock_stream = bytearray()

        # Write 16-byte BTSnoop Header: "btsnoop\x00", Version=1, Datalink=1002 (H4)
        with self._lock:
            if self.file.tell() == 0:
                self.file.write(b"btsnoop\x00\x00\x00\x00\x01\x00\x00\x03\xea")
                self.file.flush()

    def log_packet(self, packet_data: bytes, is_received: bool) -> None:
        """Logs a single complete H4 HCI packet directly to the underlying file stream."""
        if not packet_data:
            return
        pkt_type = packet_data[0]
        # Direction flag: 1 = Controller to Host (Received), 0 = Host to Controller (Sent)
        flags = 0x01 if is_received else 0x00
        if pkt_type in (0x01, 0x04):  # Command or Event
            flags |= 0x02

        now_us = int(time.time() * 1_000_000) + self.BTSNOOP_EPOCH_DELTA
        length = len(packet_data)

        # 24-byte record header + packet_data
        rec_hdr = struct.pack(">IIIIQ", length, length, flags, 0, now_us)
        with self._lock:
            self.file.write(rec_hdr)
            self.file.write(packet_data)
            self.file.flush()

    def feed_bytes(self, data: bytes, is_received: bool) -> None:
        """Streams chunk data, parsing complete H4 HCI packets."""
        stream = self._sock_stream if is_received else self._pty_stream
        stream.extend(data)
        while True:
            pkt_len = self._parse_h4_len(stream)
            if pkt_len is None or len(stream) < pkt_len:
                break
            packet = bytes(stream[:pkt_len])
            del stream[:pkt_len]
            self.log_packet(packet, is_received)

    @staticmethod
    def _parse_h4_len(buf: bytearray) -> int | None:
        if not buf:
            return None
        pkt_type = buf[0]
        if pkt_type == 0x01:  # Command
            if len(buf) < 4:
                return None
            param_len = buf[3]
            return 4 + param_len
        elif pkt_type == 0x02:  # ACL Data
            if len(buf) < 5:
                return None
            data_len = buf[3] | (buf[4] << 8)
            return 5 + data_len
        elif pkt_type == 0x03:  # SCO Data
            if len(buf) < 4:
                return None
            param_len = buf[3]
            return 4 + param_len
        elif pkt_type == 0x04:  # Event
            if len(buf) < 3:
                return None
            param_len = buf[2]
            return 3 + param_len
        elif pkt_type == 0x05:  # ISO Data
            if len(buf) < 5:
                return None
            data_len = buf[3] | (buf[4] << 8)
            return 5 + data_len
        else:
            # Unknown packet type header; discard 1 byte to recover sync
            del buf[0]
            return None


class HciBridge:
    """PTY to TCP bridge for HCI connection with optional BTSnoop logger."""

    def __init__(
        self,
        master_fd: int,
        slave_fd: int,
        tcp_port: int,
        snooper: BtsnoopLogger | None = None,
    ) -> None:
        self.master_fd = master_fd
        self.slave_fd = slave_fd
        self.tcp_port = tcp_port
        self.snooper = snooper
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._stop_event = threading.Event()
        self._threads: list[threading.Thread] = []
        self._reset_pending = False
        self.logger = logging.getLogger(__name__)

    def _drain_stale_buffers(self) -> None:
        """Drains any residual bytes from Rootcanal TCP socket or PTY buffer before bridging."""
        # Drain Rootcanal TCP socket
        self.sock.setblocking(False)
        try:
            while True:
                data = self.sock.recv(4096)
                if not data:
                    break
                self.logger.info("Drained %d stale bytes from Rootcanal TCP socket: %s", len(data),
                                 data.hex())
        except (BlockingIOError, OSError):
            pass
        finally:
            self.sock.setblocking(True)

        # Drain PTY master_fd
        with contextlib.suppress(OSError, ValueError):
            while True:
                rlist, _, _ = select.select([self.master_fd], [], [], 0.05)
                if not rlist:
                    break
                stale_pty = os.read(self.master_fd, 4096)
                if not stale_pty:
                    break
                self.logger.info("Drained %d stale bytes from PTY master_fd: %s", len(stale_pty),
                                 stale_pty.hex())

    def start(self) -> None:
        """Starts the bridge threads."""
        # Connect to Rootcanal
        self.sock.connect(("127.0.0.1", self.tcp_port))
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

        # Drain any residual stale bytes from socket and PTY before forwarding
        self._drain_stale_buffers()

        # Start bidirectional copy threads
        t1 = threading.Thread(target=self._copy_pty_to_sock,
                              name="HciBridge_PTY_to_Sock",
                              daemon=True)
        t2 = threading.Thread(target=self._copy_sock_to_pty,
                              name="HciBridge_Sock_to_PTY",
                              daemon=True)
        self._threads = [t1, t2]
        for t in self._threads:
            t.start()

    def stop(self) -> None:
        """Stops the bridge and closes sockets/files."""
        self._stop_event.set()
        with contextlib.suppress(OSError):
            self.sock.shutdown(socket.SHUT_RDWR)
            self.sock.close()
        with contextlib.suppress(OSError):
            os.close(self.master_fd)
        with contextlib.suppress(OSError):
            os.close(self.slave_fd)
        for t in self._threads:
            t.join(timeout=1)

    def _copy_pty_to_sock(self) -> None:
        """Copies data from PTY master to TCP socket and logs to snooper."""
        while not self._stop_event.is_set():
            try:
                data = os.read(self.master_fd, 4096)
                if not data:
                    break
                self.logger.debug(
                    "HciBridge: PTY -> Sock: %d bytes: %s",
                    len(data),
                    data.hex(),
                )
                if self.snooper:
                    self.snooper.feed_bytes(data, is_received=False)

                # Check if PTS sent HCI_Reset command (01 03 0c 00)
                if b"\x01\x03\x0c\x00" in data:
                    self.logger.warning(
                        "HciBridge: HCI_Reset command (0x0c03) sent by PTS! Filtering pre-reset stale events."
                    )
                    self._reset_pending = True

                self.sock.sendall(data)
            except Exception as e:  # pylint: disable=broad-exception-caught
                if not self._stop_event.is_set():
                    self.logger.error("HciBridge PTY->Sock error: %s", e)
                break

    def _copy_sock_to_pty(self) -> None:
        """Copies data from TCP socket to PTY master and logs to snooper."""
        while not self._stop_event.is_set():
            try:
                data = self.sock.recv(4096)
                if not data:
                    break
                self.logger.debug(
                    "HciBridge: Sock -> PTY: %d bytes: %s",
                    len(data),
                    data.hex(),
                )
                if self.snooper:
                    self.snooper.feed_bytes(data, is_received=True)

                if self._reset_pending:
                    # Parse if this packet is Command Complete for HCI_Reset (0x0c03)
                    # H4 Event format: 04 0e <len> <num_cmd_pkts> <opcode_lsb> <opcode_msb>
                    if len(data) >= 6 and data[0] == 0x04 and data[1] == 0x0e:
                        opcode = data[4] | (data[5] << 8)
                        if opcode == 0x0c03:  # HCI_Reset
                            self.logger.info(
                                "HciBridge: Received HCI_Reset Command Complete (0x0c03)! Resyncing HCI stream."
                            )
                            self._reset_pending = False
                        else:
                            self.logger.warning(
                                "HciBridge: Dropping stale pre-reset event (opcode 0x%04x) received while waiting for HCI_Reset Command Complete!",
                                opcode,
                            )
                            continue
                    else:
                        self.logger.warning(
                            "HciBridge: Dropping stale pre-reset packet (%s) while waiting for HCI_Reset Command Complete!",
                            data.hex())
                        continue

                os.write(self.master_fd, data)
            except Exception as e:  # pylint: disable=broad-exception-caught
                if not self._stop_event.is_set():
                    self.logger.error("HciBridge Sock->PTY error: %s", e)
                break


def bind_hci(
    wine: wine_lib.Wine,
    hci_port: int,
    snooper: BtsnoopLogger | None = None,
) -> tuple[HciBridge, str]:
    """Binds a virtual COM port in Wine to a TCP port (HCI controller) using a PTY bridge."""
    master_fd, slave_fd = os.openpty()
    slave_path = os.ttyname(slave_fd)

    # Bind slave PTY to Wine COM port
    com_port = wine.bind_com_port(pathlib.Path(slave_path))

    bridge = HciBridge(master_fd, slave_fd, hci_port, snooper=snooper)
    return bridge, com_port
