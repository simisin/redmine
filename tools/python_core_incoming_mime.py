# SPDX-License-Identifier: GPL-2.0-or-later
"""Isolated MIME decoder. No application imports, database access or credentials."""

from base64 import b64decode, b64encode
from email import policy
from email.parser import BytesParser
from html.parser import HTMLParser
import json
import re
import resource
import sys


class Plain(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head"):
            self.hidden += 1
        elif tag in ("br", "p", "div", "li", "tr", "blockquote"):
            self.handle_data("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head"):
            self.hidden = max(0, self.hidden - 1)
        elif tag in ("p", "div", "li", "tr", "blockquote"):
            self.handle_data("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def target(message, subject):
    for name in ("In-Reply-To", "References"):
        for value in message.get_all(name, []):
            for token in reversed(str(value).split()):
                if token.lower().rstrip(">").endswith("@redmine.local") and not token.lstrip("<").startswith("redmine."):
                    if not re.fullmatch(r"<?[0-9.]+@redmine\.local>?", token):
                        raise ValueError
                    return "queued", "<" + token.strip("<>") + ">"
                if re.match(r"<?redmine\.", token, re.I):
                    match = re.fullmatch(r"<?redmine\.(issue|journal|message|news|comment)-([1-9]\d{0,18})"
                                         r"\.(\d+)(?:\.([a-f0-9]+))?@[^<>\s]+>?", token, re.ASCII)
                    if not match:
                        raise ValueError
                    kind, rid, stamp, recipient = match.groups()
                    if kind in ("issue", "journal") and len(stamp) == 14 and recipient and recipient.isdecimal():
                        return "queued", "<" + token.strip("<>") + ">"
                    return kind, rid
    for kind, pattern in (("issue", r"\[(?:[^\]]*\s+)?#(\d+)\]"), ("message", r"\[[^\]]*msg(\d+)\]")):
        if found := re.search(pattern, subject):
            return kind, found[1]
    return "new", None


def addresses(message, name):
    return [a.addr_spec for header in message.get_all(name, []) for a in header.addresses if a.domain]


def clean(text, settings):
    text = "\n".join(text.splitlines())
    end = len(text)
    for delimiter in settings["body_delimiters"].splitlines():
        if not (value := delimiter.strip()):
            continue
        if settings["enable_regex_delimiters"] == "1":
            pattern = re.compile(value, re.MULTILINE)
        else:
            literal = r"[\s>]+".join(re.escape(word) for word in value.split())
            pattern = re.compile(r"^[> \t]*" + literal + r"[ \t]*$", re.MULTILINE)
        if match := pattern.search(text):
            end = min(end, match.start())
    return re.sub(r"^ +(?![*#])", "", text[:end], flags=re.MULTILINE).strip()


def decode(raw, settings):
    message = BytesParser(policy=policy.default).parsebytes(raw)
    sender = message["From"]
    if (message.defects or len(message.get_all("From", [])) != 1 or sender.defects
            or len(sender.addresses) != 1 or not sender.addresses[0].domain or not sender.addresses[0].username
            or len(message.get_all("Subject", [])) > 1 or message.get_all("Resent-From")
            or any(str(v).split(";")[0].strip().lower() != "no" for v in message.get_all("Auto-Submitted", []))
            or any(str(v).strip().lower() == "yes" for v in message.get_all("X-Autoreply", []))):
        raise ValueError
    subject = str(message["Subject"] or "").strip()[:255] or "(No subject)"
    recipients = addresses(message, "To") + addresses(message, "Cc")
    blind = addresses(message, "Bcc")
    if len(recipients) + len(blind) > 100:
        raise ValueError
    exclusions = [re.compile(name if settings["enable_regex_excluded_filenames"] == "1"
                             else re.escape(name).replace(r"\*", ".*"), re.I)
                  for item in settings["excluded_filenames"].split(",") if (name := item.strip())]
    parts = {"plain": [], "html": []}
    files = []
    for index, part in enumerate(message.walk()):
        media = part.get_content_type()
        name = part.get_filename()
        if index >= 100 or part.defects or media.startswith("message/"):
            raise ValueError
        if part.is_multipart():
            if name or part.is_attachment():
                raise ValueError
            continue
        if name or part.is_attachment():
            if not name or len(files) >= 20:
                raise ValueError
            if not any(pattern.fullmatch(name) for pattern in exclusions):
                data = part.get_payload(decode=True)
                if part.defects:
                    raise ValueError
                files.append((name, media, b64encode(data).decode("ascii")))
        elif media in ("text/plain", "text/html"):
            text = part.get_content(errors="strict")
            if part.defects:
                raise ValueError
            if media == "text/html":
                parser = Plain()
                parser.feed(text)
                parser.close()
                text = "".join(parser.parts)
            parts[part.get_content_subtype()].append(text)
        else:
            raise ValueError
    order = ("html", "plain") if settings["preferred_body_part"] == "html" else ("plain", "html")
    body = next((text for kind in order if (text := "\n".join(parts[kind]).strip())), "")
    route = target(message, subject)
    chain = {}
    for name in ("In-Reply-To", "References"):
        headers = message.get_all(name, [])
        if len(headers) > 1 or headers and len(str(headers[0])) > 8192:
            chain = None
            break
        chain[name] = ["<" + token.strip("<>") + ">" for token in str(message.get(name, "")).split()]
    return dict(sender=sender.addresses[0].addr_spec, recipients=recipients, blind=blind, chain=chain,
                subject=subject, target=route, body=clean(body, settings), files=files)


if __name__ == "__main__":
    resource.setrlimit(resource.RLIMIT_AS, (256 << 20, 256 << 20))
    resource.setrlimit(resource.RLIMIT_CPU, (4, 4))
    raw, settings = json.load(sys.stdin)
    print(json.dumps(decode(b64decode(raw, validate=True), settings)))
