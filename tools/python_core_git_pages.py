# SPDX-License-Identifier: GPL-2.0-or-later
"""Local sessions for Git host connections and historical change requests."""

import json
import os
import re
from datetime import UTC, datetime
from html import escape
from itertools import islice
from pathlib import Path
from uuid import uuid4
from urllib.parse import urlencode

from python_core_field_forms import revision
from python_core_git_discovery import history
from python_core_git_discovery_html import render as discovery_page
from python_core_git_events import require
from python_core_git_evidence import Refused, connections, manager
from python_core_git_host import _identifier, _management
from python_core_git_links import UUID, command, list_links
from python_core_issue_bulk_form import STYLE, page
from python_core_time_html import _hidden
from python_core_wiki_render import _start
from python_core_workflow_forms import admin_form, confirm, project_form
from python_core_writes import WriteResponse, check_form_request, decode_body, form_action, identifier, unique_fields
from python_git_host_connections_index_shadow import PROVIDERS

GIT_PAGE = re.compile(
    r"/projects/(?P<project>[a-z0-9][a-z0-9_-]{0,99})/(?:"
    r"issues/(?P<issue>[1-9][0-9]{0,18})/git_host_change_requests|"
    r"git_host_connections(?:/(?P<cid>[1-9][0-9]{0,18})(?P<events>/change_requests"
    r"(?:/[1-9][0-9]{0,18}/(?P<detail>observation|reconciliation_evidence)|"
    r"(?P<discovery>/discovery_runs)(?:/(?P<run>[1-9][0-9]{0,18})|"
    r"(?:/(?P<state>open|closed|merged))?(?:/before/(?P<before>[1-9][0-9]{0,18}))?)"
    r")?)?)?)"
)
MAX_CONNECTIONS = 256


def _listing(db, caller, pid, project):
    rows = list(islice(connections(db, pid, project), MAX_CONNECTIONS + 1))
    require(len(rows) <= MAX_CONNECTIONS, 503)
    return rows, revision(None, pid, caller.uid, caller.admin, rows)


def _details(row):
    fields = []
    for name, value in row.items():
        if value is None:
            continue
        text = _details(value) if isinstance(value, dict) else escape(str(value))
        fields.append(f'<div><dt>{escape(name.replace("_", " ").capitalize())}</dt><dd>{text}</dd></div>')
    return "<dl>" + "".join(fields) + "</dl>"


def _index(parts, path, listing, session, admin):
    rows, token = listing
    if not rows:
        parts.append("<p>No connections.</p>")
    for item in rows:
        target = f'{path}/{item["id"]}'
        parts.append(f'<section><h2>{escape(item["provider"])} #{item["id"]}</h2>')
        parts.append(_details({k: v for k, v in item.items() if k not in ("provider", "id", "public_id")}))
        if item["sync_enabled"]:
            parts.append(f'<a href="{target}/change_requests">Change requests</a>')
        if session and (admin or not item["sync_enabled"]):
            parts.extend([admin_form(target, token, session, "delete"),
                          confirm("Delete this connection and its dependent records"),
                          "<button>Delete connection</button></form>"])
        parts.append("</section>")
    if session and len(rows) < MAX_CONNECTIONS:
        parts.extend(["<h2>Add connection</h2>", admin_form(path, token, session),
                      '<label>Provider<select name="provider">'])
        parts.extend(f'<option>{provider}</option>' for provider in sorted(PROVIDERS))
        parts.append('</select></label><label>Webhook secret<input type="password" name="secret" '
                     'autocomplete="new-password" required></label>')
        if admin:
            parts.append('<fieldset><legend>Optional synchronization</legend>'
                         '<label><input type="checkbox" name="sync_enabled" value="1">Enable synchronization '
                         'and restrict this repository to references</label>'
                         '<label>Git repository ID<input name="repository_id" inputmode="numeric"></label>'
                         '<label>Provider instance<input name="provider_instance"></label>'
                         '<label>External repository ID<input name="external_repository_id"></label></fieldset>')
        parts.append("<button>Create connection</button></form>")


def _link_form(path, session, item=None):
    key = str(uuid4())
    values = {"command_id": key, "active": "0" if item and item["active"] else "1",
              "expected_version": item["version"] if item else 0}
    if item:
        values.update(connection_id=item["connection_id"], number=item["number"])
    token = revision(None, values)
    html = project_form(path, token, session) + "".join(_hidden(k, v) for k, v in values.items())
    if not item:
        html += ('<label>Connection ID<input name="connection_id" inputmode="numeric" required></label>'
                 '<label>Request number<input name="number" inputmode="numeric" required></label>')
    label = "Unlink" if values["active"] == "0" else "Link request"
    return html + f"<button>{label}</button></form>"


def _read(database, route, session, now):
    with session.snapshot(database) as (db, caller):
        if route["issue"]:
            data, fingerprint = list_links(db, caller, route["project"], _identifier(route["issue"]), now)
        elif route["discovery"]:
            data, fingerprint = history(db, caller, route["project"], _identifier(route["cid"]),
                                        state=route["state"],
                                        before=_identifier(route["before"]) if route["before"] else None,
                                        run_id=_identifier(route["run"]) if route["run"] else None)
        elif route["events"]:
            data, fingerprint = _management(db, caller, route[0].split("/"), now)
        else:
            pid = manager(db, caller, route["project"])
            data, fingerprint = _listing(db, caller, pid, route["project"]), None
        return data, fingerprint, caller.uid, caller.admin


class GitPages:
    def __init__(self, mode):
        if mode not in ("read", "read+links", "read+manage", "read+links+manage"):
            raise ValueError("Invalid browser Git host mode")
        self.links = "links" in mode
        self.manage = "manage" in mode
        self.evidence = os.environ.get("REDMINE_GIT_HOST_RECONCILIATION_EVIDENCE") == "1"
        if self.links or self.manage:
            self.locks = Path(os.environ.get("REDMINE_GIT_SYNC_REPOSITORY_LOCK_DIR", ""))
            if os.name != "posix" or not self.locks.is_absolute():
                raise ValueError("Git host writes require a shared repository lock directory")
        if self.manage:
            from git_host_ingress_gateway import read_private_key
            path = Path(os.environ.get("REDMINE_GIT_HOST_SECRET_KEY_FILE", ""))
            if not path.is_absolute():
                raise ValueError("Git host management requires an absolute private key path")
            self.key = read_private_key(path)
            if len(self.key) != 32:
                raise ValueError("Git host management requires a derived 32-byte key")

    def _show(self, database, route, session):
        evidence = route["detail"] == "reconciliation_evidence" or route["discovery"]
        require(not evidence or self.evidence, 404)
        now = datetime.now(UTC)
        result = _read(database, route, session, now)
        data, fingerprint, _, admin = result
        path, project = route[0], route["project"]
        if route["issue"] or evidence:
            require(result == _read(database, route, session, now), 409)
        if route["discovery"]:
            return discovery_page(project, route["cid"], data, older=bool(route["before"]))
        title = "Change requests" if route["events"] or route["issue"] else "Git hosts"
        parts = [_start(title, STYLE), f'<a href="/projects/{project}">{project}</a>', f"<h1>{title}</h1>"]
        if route["events"] or route["issue"]:
            parts.append("<p>Historical observations. The provider may have changed since the last update.</p>")
        if route["issue"]:
            writable = self.links and fingerprint[1]
            parts.append(f'<h2>Issue #{route["issue"]}</h2>')
            if not data["links"]:
                parts.append("<p>No linked requests.</p>")
            for item in data["links"]:
                parts.append(_details(item))
                if writable:
                    parts.append(_link_form(path, session, item))
            if writable:
                parts.extend(["<h2>Link a new request</h2>", _link_form(path, session)])
        elif route["events"]:
            parts.append(f'<a href="/projects/{project}/git_host_connections">Git hosts</a>')
            if self.evidence and not route["detail"]:
                parts.append(f' · <a href="{path}/discovery_runs">Discovery history</a>')
            if route["detail"]:
                parts.append(_details(data))
            elif not data:
                parts.append("<p>No events recorded.</p>")
            else:
                for event in data:
                    url = f'{path}/{event["number"]}'
                    parts.extend([f'<h2><a href="{url}/observation">Request #{event["number"]}</a></h2>',
                                  _details(event)])
                    if self.evidence:
                        parts.append(f'<a href="{url}/reconciliation_evidence">Reconciliation evidence</a>')
        else:
            _index(parts, path, data, session if self.manage else None, admin)
        return page(parts)

    def _associate(self, database, route, session, fields, token):
        require(fields.keys() == {"connection_id", "number", "expected_version", "active", "command_id"})
        require(UUID.fullmatch(fields["command_id"]) and fields["active"] in ("0", "1"))
        version = 0 if fields["expected_version"] == "0" else identifier(fields["expected_version"])
        cid, number = identifier(fields["connection_id"]), identifier(fields["number"])
        signed = dict(command_id=fields["command_id"], active=fields["active"], expected_version=version)
        if version:
            signed.update(connection_id=cid, number=number)
        require(token == revision(None, signed), 403)
        data = dict(signed, connection_id=cid, number=number, active=fields["active"] == "1")
        command(database, None, route["project"], _identifier(route["issue"]), json.dumps(data).encode(),
                self.locks, session=session)
        return WriteResponse(302, location=route[0].encode())

    def _mutate(self, database, route, session, headers, body, attempts):
        require(self.links if route["issue"] else self.manage, 403)
        check_form_request(headers, session.host)
        fields = decode_body(headers, body, json_fields=None, xml_fields=None, form_fields=unique_fields, max_form_fields=12)
        token = fields.pop("revision", "")
        method = "delete" if route["cid"] else "post"
        session.check_form_token(form_action(route[0], method, token), fields.pop("authenticity_token", ""))
        if route["issue"]:
            return self._associate(database, route, session, fields, token)

        # Keep the optional encryption dependency out of the standard-library reader.
        from python_core_git_connections import FIELDS, create, destroy

        project = route["project"]
        password = fields.pop("sudo_password", "")
        require(0 < len(password) <= 1024, 403)

        def verify(db, caller, pid):
            rows, expected = _listing(db, caller, pid, project)
            require(token == expected, 409)
            require(route["cid"] or len(rows) < MAX_CONNECTIONS, 409)
            status = attempts.verify(caller.user["login"], password, caller.user)
            require(status == 200, 429 if status == 429 else 403)

        if route["cid"]:
            require(fields == {"_method": "delete", "confirm": "1"})
            destroy(database, None, project, _identifier(route["cid"]), self.locks, session=session, verify=verify)
        else:
            require(fields.keys() <= FIELDS)
            payload = urlencode({f"connection[{name}]": value for name, value in fields.items()}).encode()
            create(database, None, project, payload, b"application/x-www-form-urlencoded", self.key, self.locks,
                   session=session, verify=verify)
        return WriteResponse(302, location=f"/projects/{project}/git_host_connections".encode())

    def handle(self, database, route, method, session, query, headers, body, attempts):
        try:
            require(not query)
            if method == "POST":
                return self._mutate(database, route, session, headers, body, attempts)
            return self._show(database, route, session)
        except Refused as error:
            message = {409: "State changed or unavailable. Refresh before retrying.",
                       422: "Check the provider and repository settings.",
                       429: "Try again later."}.get(error.status, "Git host request unavailable.")
            return page([_start("Git hosts", STYLE), f'<p role="alert">{message}</p>'], error.status)
