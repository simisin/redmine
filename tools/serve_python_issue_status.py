# SPDX-License-Identifier: GPL-2.0-or-later
"""Serve issue, project and reference reads in Python with a protected Rails peer over HTTPS."""

from __future__ import annotations

import argparse
import ipaddress
import os
from pathlib import Path
import re
import signal
import sys
from contextlib import ExitStack

import uvicorn

from git_host_ingress_gateway import read_private_key, require_private_file
from python_issue_status_supervisor import supervised_issue_status_front
from python_puma_launcher import REFERENCE_JSON_ROUTES, REFERENCE_XML_ROUTES, ROLE_ROUTES
from python_puma_release import ReleasePin


def _options(argv):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("root", "ruby", "database", "socket", "secret-file", "cert-file", "key-file"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--bundle-path", type=Path)
    parser.add_argument("--gem-path", action="append", type=Path, default=[])
    parser.add_argument("--public-host", required=True)
    parser.add_argument("--status-only", action="store_true",
                        help="use the original status JSON service with per-request approvals")
    parser.add_argument("--reference-json", action="store_true",
                        help="also serve anonymous tracker and enumeration JSON")
    parser.add_argument("--roles", action="store_true",
                        help="also serve anonymous role lists and ordinary role details in JSON and XML")
    parser.add_argument("--reference-xml", action="store_true",
                        help="also serve anonymous status, tracker and enumeration XML")
    parser.add_argument("--listen", type=ipaddress.ip_address, default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8443)
    for name in ("release", "gemfile", "lock"):
        parser.add_argument("--" + name + "-sha256", required=True)
    args = parser.parse_args(argv)
    selected = args.reference_json or args.reference_xml or args.roles
    if args.status_only and selected:
        parser.error("--status-only cannot be combined with a reference or role option")
    args.direct = not (selected or args.status_only)
    if args.direct:
        args.reference_json = args.reference_xml = args.roles = True
    if not args.bundle_path and not args.gem_path:
        parser.error("provide --bundle-path or at least one --gem-path")
    if not 1 <= args.port <= 65535:
        parser.error("port outside the permitted range")
    if not all(path.is_file() for path in (args.cert_file, args.key_file, args.secret_file)):
        parser.error("expected regular certificate, key and secret files")
    require_private_file(args.key_file)
    return args


def _server(app, args):
    limits = app.limits
    config = uvicorn.Config(
        app, host=str(args.listen), port=args.port, workers=1,
        ssl_certfile=str(args.cert_file), ssl_keyfile=str(args.key_file),
        proxy_headers=False, forwarded_allow_ips="", access_log=False,
        server_header=False, date_header=False, timeout_keep_alive=5,
        limit_concurrency=2 * (limits.http_connections + limits.websocket_connections),
        ws_max_size=limits.websocket_message_bytes, ws_max_queue=4,
    )
    return uvicorn.Server(config)


def main(argv=None) -> None:
    args = _options(argv)
    secret = read_private_key(str(args.secret_file)).removesuffix(b"\n")
    if not re.fullmatch(rb"[a-fA-F0-9]{128}", secret):
        raise ValueError("Expected a 64-byte hexadecimal Rails secret")
    stopping = False
    server = None

    def stop(signum, frame):
        nonlocal stopping
        stopping = True
        if server is not None:
            server.should_exit = True

    with ExitStack() as stack:
        # Uvicorn replays termination signals after draining requests. Keep
        # the supervisor alive until its child has been stopped and reaped.
        for signum in (signal.SIGINT, signal.SIGTERM):
            stack.callback(signal.signal, signum, signal.signal(signum, stop))
        stack.callback(os.umask, os.umask(0o077))
        app = stack.enter_context(supervised_issue_status_front(
            root=args.root, ruby=args.ruby, database=args.database, socket=args.socket,
            public_host=args.public_host, release_pin=ReleasePin(args.release_sha256),
            gemfile_sha256=args.gemfile_sha256, lock_sha256=args.lock_sha256,
            secret_key_base=secret.decode("ascii"), output=sys.stderr.buffer,
            bundle_path=args.bundle_path, gem_paths=tuple(args.gem_path),
            reference_json=args.reference_json, reference_xml=args.reference_xml, roles=args.roles,
            direct=args.direct,
        ))
        server = _server(app, args)
        if not stopping:
            server.run()
            if not server.started and not stopping:
                raise RuntimeError("HTTPS server failed to start")
        if args.direct:
            print(f"Completed direct Python responses: {app.direct_responses}", file=sys.stderr)
            for name in ("projects_index", "project", "projects_xml", "project_detail_xml",
                         "memberships_index", "membership_detail", "memberships_index_xml", "membership_detail_xml",
                         "issue_index", "issue_index_xml", "project_issue_index", "project_issue_index_xml",
                         "issue_detail", "issue_detail_xml", "issue_relations", "issue_relations_index_xml",
                         "issue_relation_detail", "issue_relation_detail_xml",
                         "time_entry_index", "time_entry_index_xml", "project_time_entry_index",
                         "project_time_entry_index_xml", "time_entry_detail", "time_entry_detail_xml",
                         "queries_index", "queries_xml", "versions", "project_versions_index_xml",
                         "version_detail", "version_detail_xml", "issue_categories", "issue_categories_index_xml",
                         "issue_category_detail", "issue_category_detail_xml", "wiki_index", "wiki_index_xml",
                         "wiki_start", "wiki_start_xml", "wiki_detail", "wiki_detail_xml",
                         "wiki_revision", "wiki_revision_xml"):
                count = getattr(app, f"{name}_owned_responses")
                print(f"Completed Python {name} responses: {count}", file=sys.stderr)
        print(f"Completed Python issue status responses: {app.issue_status_owned_responses}",
              file=sys.stderr)
        for enabled, routes in ((args.reference_json, REFERENCE_JSON_ROUTES),
                                (args.reference_xml, REFERENCE_XML_ROUTES),
                                (args.roles, ROLE_ROUTES)):
            if not enabled:
                continue
            for name in routes:
                count = getattr(app, f"{name}_owned_responses")
                print(f"Completed Python {name} responses: {count}", file=sys.stderr)


if __name__ == "__main__":
    main()
