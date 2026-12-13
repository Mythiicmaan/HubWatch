"""Port allocation for `hubwatch port next`."""

from __future__ import annotations

import logging
import socket
from typing import Iterable

import psutil

log = logging.getLogger(__name__)

PORT_RANGE_START = 8700
PORT_RANGE_END = 8799  # inclusive


def _connect(host: str, port: int, timeout: float) -> socket.socket:
    """Single seam for outbound TCP connects (tests replace it)."""
    return socket.create_connection((host, port), timeout=timeout)


def listening_ports() -> set[int] | None:
    """Local TCP ports in LISTEN state, or None if psutil cannot tell us.

    On Windows this works without admin; PIDs of other users' sockets may be None,
    which is fine because only the port matters here.
    """
    try:
        conns = psutil.net_connections(kind="tcp")
    except (psutil.Error, OSError) as exc:
        log.warning("psutil could not list TCP listeners (%s); falling back to connect probes", exc)
        return None
    ports: set[int] = set()
    for conn in conns:
        if conn.status != psutil.CONN_LISTEN:
            continue
        laddr = conn.laddr
        port = getattr(laddr, "port", None)
        if port is None and isinstance(laddr, tuple) and len(laddr) >= 2:
            port = laddr[1]
        if isinstance(port, int):
            ports.add(port)
    return ports


def is_listening_by_connect(port: int, timeout: float = 0.2) -> bool:
    try:
        sock = _connect("127.0.0.1", port, timeout)
    except OSError:
        return False
    sock.close()
    return True


def next_free_port(
    registered: Iterable[int],
    reserved: Iterable[int] = (),
    start: int = PORT_RANGE_START,
    end: int = PORT_RANGE_END,
) -> int | None:
    """Lowest port in [start, end] that is not registered, not reserved and not listening."""
    taken = set(registered) | set(reserved)
    listening = listening_ports()
    for port in range(start, end + 1):
        if port in taken:
            continue
        if listening is not None:
            if port in listening:
                continue
        elif is_listening_by_connect(port):
            continue
        return port
    return None
