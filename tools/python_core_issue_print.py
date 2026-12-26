# SPDX-License-Identifier: GPL-2.0-or-later
"""Print layout for an authorized issue snapshot in the offline worker."""

from html import escape

STYLE = """
@page { size:A4; margin:17mm 17mm 18mm;
  @bottom-left {content:string(reference);color:#496377;font:8pt sans-serif}
  @bottom-right {content:counter(page) ' / ' counter(pages);color:#496377;font:8pt sans-serif} }
body{margin:0;color:#182e42;font:10pt/1.48 sans-serif;overflow-wrap:anywhere}
header{padding:10pt 13pt;border-left:4pt solid #167267;background:#eff6f6;break-inside:avoid}
.reference{string-set:reference content();color:#105d59;font-weight:bold;letter-spacing:.03em}
h1,h2,h3,h4,.stamp{break-after:avoid}h1{font-size:17pt;line-height:1.25;margin:6pt 0}
h2{font-size:12pt;border-bottom:1pt solid #99b4bd;color:#155e59;margin:13pt 0 5pt;padding-bottom:2pt}
h3{font-size:10pt;margin:7pt 0 2pt}.rich h1,.rich h2{font-size:12pt;border:0;color:#183549}
p,ul,ol{margin:3pt 0 6pt}ul,ol{padding-inline-start:15pt}li{margin-bottom:2pt}
.private{color:#943e14;font-weight:bold}.meta,time,.status{font-size:9pt;color:#466074}
a{color:#165e83;text-decoration:none}del{color:#864331}ins{color:#105d59;text-decoration:none}
table{width:100%;border-collapse:collapse;table-layout:fixed;margin:6pt 0}
td,th{vertical-align:top;padding:4pt 5pt;text-align:start;border-bottom:.5pt solid #cddce2}
th{background:#eff4f6;font-size:9pt;color:#334e62}.facts th{width:20%}
.facts td,.facts th{white-space:pre-wrap}.facts tr,.line{break-inside:avoid}
.line{border-bottom:.5pt solid #dae4e9;padding:3pt 0}
.stamp{border-left:2pt solid #167267;padding-inline-start:6pt;font-weight:bold;margin:8pt 0 3pt}
.changes{font-size:9pt}.plain,pre{white-space:pre-wrap;overflow-wrap:anywhere}
code,pre{font-size:9pt;background:#f2f5f7}pre{padding:6pt}img{max-width:100%;max-height:165mm;height:auto}
blockquote{color:#415869;border-left:2pt solid #b7cbd1;margin:6pt 0;padding-inline-start:9pt}
"""


def _name(user):
    return escape(user.get("name", "Anonymous"))


def _reference(row):
    return (f'{escape(row["tracker"])} #{row["id"]} · {escape(row["subject"])} '
            f'<span class="status">({escape(row["status"])})</span>')


def _facts(fields):
    parts = ['<table class="facts">']
    for start in range(0, len(fields), 2):
        parts.append("<tr>")
        for name, value in fields[start:start + 2]:
            parts.append(f'<th>{escape(name)}</th><td>{escape(value or "—")}</td>')
        if start + 1 == len(fields):
            parts.append('<td colspan="2"></td>')
        parts.append("</tr>")
    return "".join(parts) + "</table>"


def print_layout(report, fragments, limit):
    """Only the isolated markup fragments and escaped history lists contain HTML."""
    labels = {key: escape(text) for key, text in report["headings"].items()}
    ref = f'{escape(report["tracker"])} #{report["id"]}'
    project = escape(report["project"])
    locale = escape(report["locale"])
    direction = "rtl" if locale.split("-")[0] in ("ar", "fa", "he") else "ltr"
    parts = [f'<!doctype html><html lang="{locale}" dir="{direction}"><meta charset="utf-8">',
             f"<title>{project} - {ref}</title><style>{STYLE}</style><body>"]
    for parent in report["parents"]:
        parts.append(f'<div class="meta">{_reference(parent)}</div>')
    badge = f' · <span class="private">{labels["is_private"]}</span>' if report["private"] else ""
    parts.extend(["<header>", f'<div class="reference">{ref}</div>',
                  f'<div class="meta">{project}{badge}</div><h1>{escape(report["subject"])}</h1>',
                  f'<div class="meta">{_name(report["author"])} · {escape(report["created"])}</div></header>',
                  _facts(report["attributes"])])
    if "description" in fragments:
        parts.append(f'<h2>{labels["description"]}</h2><div class="rich">{fragments["description"]}</div>')
    for name, block, value in report["wide"]:
        parts.append(f"<h2>{escape(name)}</h2>")
        if value is None:
            parts.append(f'<div class="rich">{fragments[block]}</div>')
        else:
            parts.append(f'<div class="plain">{escape(value)}</div>')
    if report["children"]:
        parts.append(f'<h2>{labels["subtask_plural"]}</h2>')
        for child in report["children"]:
            indent = child["depth"] * 10
            parts.append(f'<div class="line" style="padding-inline-start:{indent}pt">{_reference(child)}</div>')
    if report["related"]:
        parts.append(f'<h2>{labels["related_issues"]}</h2>')
        for peer in report["related"]:
            project = escape(peer["project"]) + " · " if peer["project"] else ""
            delay = f' ({peer["delay"]:+d}d)' if peer["delay"] else ""
            dates = " – ".join(escape(day) for day in (peer["start"], peer["due"]) if day)
            parts.append(f'<div class="line"><b>{escape(peer["relation"])}{delay}</b> · {project}'
                         f'{_reference(peer)} <time>{dates}</time></div>')
    if report["revisions"]:
        parts.append(f'<h2>{labels["associated_revisions"]}</h2>')
        for rev in report["revisions"]:
            parts.append(f'<h3>{labels["revision"]} {escape(rev["revision"])} · '
                         f'{_name(rev.get("user", {}))} · <time>{escape(rev["committed_on"])}</time></h3>'
                         f'<div class="plain">{escape(rev["comments"] or "")}</div>')
    if report["journals"]:
        parts.append(f'<h2>{labels["history"]}</h2>')
        for note in report["journals"]:
            badge = f' · <span class="private">{labels["private_notes"]}</span>' if note["private"] else ""
            parts.append(f'<div class="stamp" id="note-{note["index"]}">#{note["index"]} · {_name(note["user"])}'
                         f' · <time>{escape(note["date"])}</time>{badge}</div>{note["changes"]}'
                         f'<div class="rich">{fragments.get(note["block"], "")}</div>')
    if report["attachments"]:
        parts.append(f'<h2>{labels["attachment_plural"]}</h2>')
        for file in report["attachments"]:
            parts.append(f'<div class="line">{escape(file["filename"])} <span class="meta">· {file["filesize"]:,} B'
                         f' · {escape(file["created_on"])} · {_name(file.get("author", {}))}</span></div>')
    parts.append("</body></html>")
    markup = "".join(parts)
    if len(markup.encode()) > limit:
        raise ValueError("Excessive issue PDF markup")
    return markup
