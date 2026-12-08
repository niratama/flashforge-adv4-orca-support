"""Asyncio mock server emulating Flashforge Adventurer 4 (TCP 8899) real behavior."""

from __future__ import annotations

import asyncio
import re
import struct


class MockAdventurer4Printer:
    def __init__(self, host: str = "127.0.0.1", port: int = 0) -> None:
        self.host = host
        self.port = port
        self.server: asyncio.Server | None = None
        self.led_on = False
        self.machine_status = "READY"
        self.move_mode = "READY"
        self.current_file = ""
        self.nozzle_temp = 205.2
        self.nozzle_target = 210.0
        self.bed_temp = 59.8
        self.bed_target = 60.0
        self.bytes_printed = 2500
        self.bytes_total = 10000
        self.received_commands: list[str] = []
        self.uploaded_files: dict[str, bytes] = {}
        self.started_files: list[str] = []

    async def start(self) -> int:
        self.server = await asyncio.start_server(self.handle_client, self.host, self.port)
        sock = self.server.sockets[0]
        self.port = int(sock.getsockname()[1])
        return self.port

    async def stop(self) -> None:
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()
            self.server = None

    async def handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            while not reader.at_eof():
                line = await reader.readline()
                if not line:
                    break
                cmd = line.decode("utf-8", errors="replace").strip()
                if not cmd:
                    continue
                self.received_commands.append(cmd)

                if cmd == "~M601 S1":
                    writer.write(b"CMD M601 Received.\r\nControl Success V2.1.\r\nok\r\n")
                elif cmd == "~M602":
                    writer.write(b"CMD M602 Received.\r\nLogout Success.\r\nok\r\n")
                elif cmd == "~M115":
                    writer.write(
                        b"CMD M115 Received.\r\n"
                        b"Machine Type: Flashforge Adventurer 4 Series\r\n"
                        b"Firmware: v2.2.3\r\n"
                        b"ok\r\n"
                    )
                elif cmd == "~M119":
                    led_val = 1 if self.led_on else 0
                    resp = (
                        "CMD M119 Received.\r\n"
                        "Endstop: X-max:0 Y-max:0 Z-max:0\r\n"
                        f"MachineStatus: {self.machine_status}\r\n"
                        f"MoveMode: {self.move_mode}\r\n"
                        f"LED: {led_val}\r\n"
                        f"CurrentFile: {self.current_file}\r\n"
                        "ok\r\n"
                    )
                    writer.write(resp.encode("utf-8"))
                elif cmd == "~M105":
                    resp = (
                        f"CMD M105 Received.\r\n"
                        f"T0:{self.nozzle_temp} /{self.nozzle_target} "
                        f"B:{self.bed_temp} /{self.bed_target}\r\n"
                        f"ok\r\n"
                    )
                    writer.write(resp.encode("utf-8"))
                elif cmd == "~M27":
                    resp = (
                        f"CMD M27 Received.\r\n"
                        f"SD printing byte {self.bytes_printed}/{self.bytes_total}\r\n"
                        f"Layer: 5/20\r\nok\r\n"
                    )
                    writer.write(resp.encode("utf-8"))
                elif cmd == "~M114":
                    writer.write(
                        b"CMD M114 Received.\r\nX:10.00 Y:20.50 Z:5.20 A:0.00 B:0.00\r\nok\r\n"
                    )
                elif cmd.startswith("~M146 "):
                    self.led_on = "r255" in cmd
                    writer.write(b"CMD M146 Received.\r\nok\r\n")
                elif cmd.startswith("~M28 "):
                    m = re.match(r"~M28\s+(\d+)\s+(\S+)", cmd)
                    assert m is not None
                    size = int(m.group(1))
                    remote_path = m.group(2)
                    writer.write(f"CMD M28 Received.\r\nWriting to file: {remote_path}\r\nok\r\n".encode("utf-8"))
                    await writer.drain()
                    payload = await reader.readexactly(size)
                    self.uploaded_files[remote_path] = payload
                    continue
                elif cmd == "~M29":
                    writer.write(b"CMD M29 Received.\r\nDone saving file.\r\nok\r\n")
                elif cmd.startswith("~M23 "):
                    target = cmd[5:].strip()
                    self.started_files.append(target)
                    self.current_file = target.rsplit("/", 1)[-1]
                    self.machine_status = "BUILDING_FROM_SD"
                    self.move_mode = "MOVING"
                    writer.write(b"CMD M23 Received.\r\nFile selected\r\nok\r\n")
                elif cmd == "~M661":
                    writer.write(b"CMD M661 Received.\r\nok\r\n")
                    entries = [b"/data/test_cube.gx", b"/data/benchy.gx"]
                    writer.write(struct.pack(">4sI", b"D\xaa\xaaD", len(entries)))
                    for entry in entries:
                        writer.write(struct.pack(">4sI", b"::\xa3\xa3", len(entry)) + entry)
                elif cmd.startswith("~M662 "):
                    bmp = b"BM" + b"\x00" * 64
                    writer.write(b"CMD M662 Received.\r\nok\r\n")
                    writer.write(struct.pack(">4sI", b"**\xa2\xa2", len(bmp)) + bmp)
                else:
                    writer.write(b"ok\r\n")
                await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()
