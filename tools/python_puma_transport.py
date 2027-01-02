# SPDX-License-Identifier: GPL-2.0-or-later
"""Bind ordinary HTTP requests to a supervised single-process Puma listener."""

from __future__ import annotations

import os
import socket
import struct
import subprocess
import sys
from pathlib import Path

import httpcore
import httpx


class _PumaBackend(httpcore.AsyncNetworkBackend):
    def __init__(self, child: subprocess.Popen):
        self.child = child

    async def connect_tcp(self, *args, **kwargs):
        raise httpcore.ConnectError("Puma requires a private Unix socket")

    async def connect_unix_socket(self, path, timeout=None, socket_options=None):
        stream = await httpcore.AnyIOBackend().connect_unix_socket(
            path, timeout=timeout, socket_options=socket_options,
        )
        try:
            peer = stream.get_extra_info("socket")
            if peer is None or peer.family != socket.AF_UNIX:
                raise httpcore.ConnectError("Missing Puma socket identity")
            credentials = peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            pid, uid, _ = struct.unpack("=iII", credentials)
            # Poll after reading credentials. A reaped child can no longer
            # vouch for a listener, even if its numeric PID has been reused.
            if (pid != self.child.pid or uid != os.geteuid()
                    or self.child.poll() is not None):
                raise httpcore.ConnectError("Unexpected Puma listener")
            return stream
        except BaseException:
            await stream.aclose()
            raise


class SupervisedPumaTransport(httpx.AsyncHTTPTransport):
    """Use HTTPX's pinned streaming adapter with only a checked UDS pool."""

    def __init__(self, path: Path, child: subprocess.Popen):
        if (sys.platform != "linux" or not hasattr(socket, "SO_PEERCRED")
                or not isinstance(child, subprocess.Popen)):
            raise OSError("Supervised Puma requires a Linux child process")
        # HTTPX 0.29.0 accepts a custom transport but exposes no backend
        # argument. Supply its sole pool directly, with no unchecked fallback.
        self._pool = httpcore.AsyncConnectionPool(
            uds=str(path),
            network_backend=_PumaBackend(child),
            max_keepalive_connections=0,
        )
