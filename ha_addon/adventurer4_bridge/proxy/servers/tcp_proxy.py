"""Transparent TCP 8899 proxy for Home Assistant's Flashforge integration."""

from __future__ import annotations

import asyncio
import logging

from proxy.config import Settings, settings as default_settings
from proxy.core.session import PrinterSession, session_manager as default_session

logger = logging.getLogger("adventurer4.tcp_proxy")

_WRITE_DRAIN_TIMEOUT = 10.0


async def handle_client(
    client_reader: asyncio.StreamReader,
    client_writer: asyncio.StreamWriter,
    session: PrinterSession = default_session,
) -> None:
    addr = client_writer.get_extra_info("peername")
    logger.info("TCP proxy client connected: %s", addr)

    try:
        while not client_reader.at_eof():
            line = await client_reader.readline()
            if not line:
                break
            cmd = line.decode("utf-8", errors="replace").strip()
            if not cmd:
                continue

            if cmd.upper() == "~M601 S1":
                client_writer.write(b"CMD M601 Received.\r\nControl Success V2.1.\r\nok\r\n")
                await asyncio.wait_for(client_writer.drain(), timeout=_WRITE_DRAIN_TIMEOUT)
                continue
            if cmd.upper() == "~M602":
                client_writer.write(b"CMD M602 Received.\r\nLogout Success.\r\nok\r\n")
                await asyncio.wait_for(client_writer.drain(), timeout=_WRITE_DRAIN_TIMEOUT)
                break

            try:
                response = await session.execute_command(cmd)
                client_writer.write(response.encode("utf-8"))
                await asyncio.wait_for(client_writer.drain(), timeout=_WRITE_DRAIN_TIMEOUT)
            except Exception as exc:
                logger.error("Error proxying TCP command %r: %s", cmd, exc)
                client_writer.write(b"echo:Command execution failed\r\nerror\r\n")
                await asyncio.wait_for(client_writer.drain(), timeout=_WRITE_DRAIN_TIMEOUT)
    except Exception as exc:
        logger.debug("TCP proxy connection closed: %s", exc)
    finally:
        try:
            client_writer.close()
            await asyncio.wait_for(client_writer.wait_closed(), timeout=2.0)
        except Exception:
            pass
        logger.info("TCP proxy client disconnected: %s", addr)


async def start_tcp_proxy(
    cfg: Settings = default_settings,
    session: PrinterSession = default_session,
    host: str = "0.0.0.0",
) -> asyncio.Server:
    server = await asyncio.start_server(
        lambda r, w: handle_client(r, w, session=session),
        host,
        cfg.proxy_tcp_port,
    )
    bound_port = cfg.proxy_tcp_port
    if server.sockets:
        bound_port = int(server.sockets[0].getsockname()[1])
    logger.info("TCP proxy listening on %s:%s", host, bound_port)
    return server
