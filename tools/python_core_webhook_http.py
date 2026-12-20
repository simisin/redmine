# SPDX-License-Identifier: GPL-2.0-or-later
"""One bounded, direct HTTP POST for the standalone POSIX webhook worker."""

from __future__ import annotations

import base64
import hmac
import http.client
import ipaddress
import json
import re
import signal
import socket
import ssl
from contextlib import contextmanager
from urllib.parse import urlsplit

# Keep these ranges and ports aligned with lib/webhook_endpoint_validator.rb.
ALWAYS = tuple(map(ipaddress.ip_network, "0.0.0.0/8 224.0.0.0/4 240.0.0.0/4 ff00::/8".split()))
INTERNAL = tuple(map(ipaddress.ip_network, """
    10.0.0.0/8 100.64.0.0/10 172.16.0.0/12 192.168.0.0/16 192.0.0.0/24 192.0.2.0/24
    192.88.99.0/24 198.18.0.0/15 198.51.100.0/24 203.0.113.0/24 64:ff9b::/96
    64:ff9b:1::/48 100::/64 100:0:0:1::/64 2001::/23 2001:db8::/32 2002::/16
    3fff::/20 5f00::/16 fc00::/7 fec0::/10
""".split()))
BAD_PORTS = {
    1, 7, 9, 11, 13, 15, 17, 19, 20, 21, 22, 23, 25, 37, 42, 43, 53, 69, 77, 79, 87, 95, 101, 102,
    103, 104, 109, 110, 111, 113, 115, 117, 119, 123, 135, 137, 139, 143, 161, 179, 389, 427, 465,
    512, 513, 514, 515, 526, 530, 531, 532, 540, 548, 554, 556, 563, 587, 601, 636, 989, 990, 993,
    995, 1719, 1720, 1723, 2049, 3659, 4045, 4190, 5060, 5061, 6000, 6566, 6665, 6666, 6667, 6668,
    6669, 6679, 6697, 10080,
}


def _parse(url):
    if not isinstance(url, str) or not re.fullmatch(r"[!-~]{1,2000}", url) or "\\" in url:
        raise ValueError("Invalid URL")
    parts = urlsplit(url)
    host = parts.hostname
    port = parts.port if parts.port is not None else (443 if parts.scheme == "https" else 80)
    if (parts.scheme not in ("http", "https") or not host or "%" in host or host.endswith(".")
            or not port or port in BAD_PORTS or parts.netloc.count("@") > 1):
        raise ValueError("Invalid destination")
    return parts, (parts.scheme, host, port)


class Policy:
    @classmethod
    def load(cls, path):
        with path.open("rb") as stream:
            raw = stream.read(65537)
        if len(raw) > 65536:
            raise ValueError("Policy too large")
        config = json.loads(raw)
        if (not isinstance(config, dict) or set(config) != {"origins", "blocklist", "allowed_internal_networks"}
                or any(not isinstance(items, list) or any(not isinstance(x, str) or not x for x in items)
                       for items in config.values())):
            raise ValueError("Invalid policy")
        return cls(**config)

    def __init__(self, origins, blocklist, allowed_internal_networks):
        self.origins = set()
        for value in origins:
            parts, origin = _parse(value)
            if parts.username is not None or parts.path or parts.query or parts.fragment:
                raise ValueError("Expected a bare origin")
            self.origins.add(origin)
        if not self.origins:
            raise ValueError("No approved origins")
        self.internal = [ipaddress.ip_network(value) for value in allowed_internal_networks]
        self.blocked = []
        self.hosts = set()
        for value in blocklist:
            try:
                self.blocked.append(ipaddress.ip_network(value))
            except ValueError:
                if not re.fullmatch(r"(?:\*\.)?[a-zA-Z0-9._-]+", value):
                    raise ValueError("Invalid blocklist entry") from None
                self.hosts.add(value.lower())

    def addresses(self, origin):
        _, host, port = origin
        if origin not in self.origins or host in self.hosts or any(
            value.startswith("*.") and (host == value[2:] or host.endswith(value[1:])) for value in self.hosts
        ):
            raise ValueError("Destination not approved")
        addresses = []
        for family, _, _, _, address in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
            ip = ipaddress.ip_address(address[0])
            if ip.version == 6 and ip.ipv4_mapped:
                ip = ip.ipv4_mapped
            if (ip.is_unspecified or ip.is_link_local or ip.is_loopback or any(ip in net for net in ALWAYS)
                    or any(ip in net for net in self.blocked)
                    or (any(ip in net for net in INTERNAL) and not any(ip in net for net in self.internal))):
                raise ValueError("Destination not approved")
            if len(addresses) < 4 and (family, address) not in addresses:
                addresses.append((family, address))
        return addresses


class Deadline(Exception):
    pass


@contextmanager
def _deadline():
    """Bound DNS, all connection attempts and the response together in a single-use CLI process."""
    def expired(*_):
        raise Deadline

    old = signal.signal(signal.SIGALRM, expired)
    try:
        signal.alarm(30)
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)


def _connect(origin, family, address):
    scheme, host, _ = origin
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        sock.settimeout(5)
        sock.connect(address)
        if scheme == "https":
            sock = ssl.create_default_context().wrap_socket(sock, server_hostname=host)
        sock.settimeout(10)
        return sock
    except BaseException:
        sock.close()
        raise


def post(url, secret, payload, policy):
    """Never retry once any part of the request may have reached the destination."""
    sending = False
    try:
        with _deadline():
            parts, origin = _parse(url)
            scheme, host, port = origin
            authority = f"[{host}]" if ":" in host else host
            if port != (443 if scheme == "https" else 80):
                authority += f":{port}"
            path = (parts.path or "/") + ("?" + parts.query if parts.query else "")
            headers = {"Host": authority, "Accept": "*/*", "Content-Type": "application/json", "User-Agent": "Redmine"}
            if secret and secret.strip():
                digest = hmac.digest(secret.encode(), payload, "sha256").hex()
                headers["X-Redmine-Signature-256"] = "sha256=" + digest
            if parts.username is not None:
                credentials = (parts.username + ":" + (parts.password or "")).encode()
                headers["Authorization"] = "Basic " + base64.b64encode(credentials).decode()
            for family, address in policy.addresses(origin):
                connection = http.client.HTTPConnection(host, port)
                connection.auto_open = False
                try:
                    try:
                        connection.sock = _connect(origin, family, address)
                    except OSError:
                        continue
                    sending = True
                    connection.request("POST", path, body=payload, headers=headers)
                    with connection.getresponse() as response:
                        return "sent" if 200 <= response.status < 300 else "failed"
                finally:
                    connection.close()
    except (Deadline, OSError, ValueError, http.client.HTTPException):
        return "uncertain" if sending else "failed"
    return "failed"
