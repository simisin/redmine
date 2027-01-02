# SPDX-License-Identifier: GPL-2.0-or-later
"""Check the actual HTTP stream before any request bytes leave the front."""

import asyncio
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import httpcore
import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
from python_puma_transport import SupervisedPumaTransport  # noqa: E402


_LISTENER = r"""
import os, socket, sys
os.umask(0o077)
with socket.socket(socket.AF_UNIX) as server:
    server.bind(sys.argv[1])
    server.listen()
    print("ready", flush=True)
    with server.accept()[0] as client:
        data = b""
        while b"\r\n\r\n" not in data:
            part = client.recv(4096)
            if not part:
                break
            data += part
        print(len(data), flush=True)
        if data:
            client.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
    # Remain alive while another process owns the same socket path.
    sys.stdin.read()
"""


@unittest.skipUnless(sys.platform == "linux", "Linux listener credentials required")
class SupervisedPumaTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "puma.sock"

    async def listener(self):
        child = subprocess.Popen(
            [sys.executable, "-I", "-c", _LISTENER, str(self.path)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        )
        self.addCleanup(self.stop, child)
        self.assertEqual(await self.line(child), "ready")
        return child

    @staticmethod
    def stop(child):
        if child.poll() is None:
            child.kill()
        child.communicate(timeout=5)

    @staticmethod
    async def line(child):
        return (await asyncio.wait_for(asyncio.to_thread(child.stdout.readline), 5)).strip()

    async def test_reconnect_to_replacement_listener_sends_no_bytes(self):
        child = await self.listener()
        transport = SupervisedPumaTransport(self.path, child)
        async with httpx.AsyncClient(transport=transport) as client:
            response = await client.get("http://redmine.example/issues")
            self.assertEqual(response.content, b"ok")
            self.assertGreater(int(await self.line(child)), 0)
            self.path.unlink()
            replacement = await self.listener()
            with self.assertRaises(httpx.ConnectError):
                await client.post("http://redmine.example/issues", content=b"fixture")
            self.assertIsNone(child.poll())
            self.assertEqual(await self.line(replacement), "0")

    async def test_unverified_stream_closes_before_use(self):
        child = await self.listener()
        transport = SupervisedPumaTransport(self.path, child)
        peer = mock.Mock(family=socket.AF_UNIX)
        peer.getsockopt.return_value = struct.pack("=iII", child.pid, os.geteuid() ^ 1, 0)
        async with httpx.AsyncClient(transport=transport) as client:
            for candidate in (None, peer):
                stream = mock.Mock()
                stream.get_extra_info.return_value = candidate
                stream.aclose = mock.AsyncMock()
                with mock.patch.object(httpcore.AnyIOBackend, "connect_unix_socket",
                                       return_value=stream):
                    with self.assertRaises(httpx.ConnectError):
                        await client.get("http://redmine.example/")
                stream.aclose.assert_awaited_once()

    async def test_exited_child_cannot_authorize_even_a_matching_pid(self):
        child = await self.listener()
        child.terminate()
        child.wait(timeout=5)
        peer = mock.Mock(family=socket.AF_UNIX)
        peer.getsockopt.return_value = struct.pack("=iII", child.pid, os.geteuid(), 0)
        stream = mock.Mock()
        stream.get_extra_info.return_value = peer
        stream.aclose = mock.AsyncMock()
        transport = SupervisedPumaTransport(self.path, child)
        with mock.patch.object(httpcore.AnyIOBackend, "connect_unix_socket", return_value=stream):
            async with httpx.AsyncClient(transport=transport) as client:
                with self.assertRaises(httpx.ConnectError):
                    await client.get("http://redmine.example/")
        stream.aclose.assert_awaited_once()

    async def test_no_pid_only_or_unsupported_platform_fallback(self):
        with self.assertRaises(OSError):
            SupervisedPumaTransport(self.path, os.getpid())
        child = await self.listener()
        with mock.patch.object(sys, "platform", "unsupported"):
            with self.assertRaises(OSError):
                SupervisedPumaTransport(self.path, child)
