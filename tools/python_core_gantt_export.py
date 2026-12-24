# SPDX-License-Identifier: GPL-2.0-or-later
"""Gantt documents drawn exclusively from an authorized snapshot in the isolated worker."""

import io
from datetime import date
from html import escape

from python_gantt_window_shadow import calendar_grid

BLUE = "#8bb5db"
GREEN = "#117265"
ORANGE = "#cf6925"
PURPLE = "#943fa6"
INK = "#18324a"
MAX_PIXELS = 32_000_000
LABEL_WIDTH = 390
ROW_HEIGHT = 40
TOP = 140
LEGEND = (("Completed", GREEN), ("Late", ORANGE), ("Remaining", BLUE), ("Today", PURPLE))


def schedule_label(line):
    start, end = line["start"], line["end"]
    if start and end:
        dates = f"{start} – {end}"
    elif start:
        dates = f"From {start}"
    else:
        dates = f"Due {end}" if end else ""
    progress = f'{line["ratio"]}% complete' if line["ratio"] is not None else ""
    return " · ".join(value for value in (dates, progress) if value)


def _labels(line):
    if line["kind"] != "issue":
        return line["label"], schedule_label(line)
    label = f'#{line["id"]}  {line["label"]}'
    detail = (f'{line["start"] or "No start"} – {line["end"] or "No due date"}'
              f'    {line["ratio"]}%    {line["status"]}')
    return label, detail


def _segments(line):
    coords = line.get("coords")
    if coords:
        left, right = coords["bar_start"], coords["bar_end"]
        yield left, right, {"project": "#564e91", "version": "#506c86"}.get(line["kind"], BLUE)
        for key, color in (("bar_late_end", ORANGE), ("bar_progress_end", GREEN)):
            edge = min(coords.get(key, left), right)
            if edge > left:
                yield left, edge, color


def _axis(first, last, today, months, width, units, *, compact=False):
    # Generate a full calendar once. Thin labels according to the space available in the output.
    grid = calendar_grid(first=first, last=last, today=today, months=months, scale=16)
    day = width / ((last - first).days + 1)
    bands = [[(left // 16, (size + 1) // 16, f"{year}-{month:02}" if day >= 2 else f"{year % 100:02}/{month:02}")
              for left, size, year, month in grid["months"]]]
    if compact:
        years = {}
        for left, size, year, _ in grid["months"]:
            offset, days = years.get(year, (left // 16, 0))
            years[year] = offset, days + (size + 1) // 16
        bands = [[(left, days, str(year) if days * day >= 36 else f"{year % 100:02}")
                  for year, (left, days) in years.items()],
                 [(left // 16, (size + 1) // 16, f"{month:02}") for left, size, _, month in grid["months"]]]
    if day * 7 >= 20:
        bands.append([(left // 16, (size + 1) // 16, str(week) if week and (size + 1) * day / 16 >= 15 else "")
                      for left, size, week in grid["weeks"]])
    if day >= 9:
        bands.append([(left // 16, 1, str(number) if day >= 15 else "MTWTFSS"[weekday - 1])
                      for left, number, weekday in grid["days"]])
    return [[(left * units, size * units, text) for left, size, text in row] for row in bands]


PDF_STYLE = """
@page{size:A4 landscape;margin:12mm;@bottom-right{content:counter(page) " / " counter(pages);font-size:8pt}}
body{font:9pt sans-serif;color:#18324a;margin:0}
h1{font-size:15pt;margin:0 0 4pt}p{margin:0 0 8pt}
table{width:100%;table-layout:fixed;border-collapse:collapse}
th,td{padding:0;text-align:left;border-bottom:.5pt solid #d1dce5}
th{background:#e3edf6}tr{break-inside:avoid}tr.project{background:#daeee9;font-weight:bold}
tr.version{background:#eef4f9;font-weight:bold}
.label{overflow-wrap:anywhere;padding:4pt 6pt}small{display:block;color:#415870;font-size:7pt}
.axis,.track{position:relative;height:13pt;overflow:hidden}
.axis span{position:absolute;text-align:center;font-size:7pt;line-height:13pt;white-space:nowrap;
box-sizing:border-box;border-left:.4pt solid #b8cadb}
.track i{position:absolute;min-width:1pt;top:2pt;height:9pt}.track b{position:absolute;height:100%;width:1pt}
"""


def _pdf(title, summary, lines, bands, span, marker):
    def percent(value):
        return f"{value * 100 / span:.5f}%"

    parts = ['<!doctype html><meta charset="utf-8"><style>', PDF_STYLE, '</style>',
             f'<title>{escape(title)}</title><h1>{escape(title)}</h1><p>{summary}</p><p>']
    for label, color in LEGEND:
        parts.append(f'<span style="color:{color}">■</span> {label} &nbsp; ')
    parts.append('</p><table><colgroup><col style="width:34%"><col></colgroup>'
                 '<thead><tr><th><div class="label">Issue and progress</div></th><th>')
    for band in bands:
        parts.append('<div class="axis">')
        for left, size, label in band:
            parts.append(f'<span style="left:{percent(left)};width:{percent(size)}">{label}</span>')
        parts.append("</div>")
    parts.append("</th></tr></thead><tbody>")
    for line in lines:
        label, detail = _labels(line)
        indent = 6 + line.get("depth", 0) * 9
        parts.append(f'<tr class="{line["kind"]}"><td><div class="label" style="padding-left:{indent}pt">'
                     f'{escape(label)}<small>{escape(detail)}</small></div></td><td><div class="track">')
        if marker is not None:
            parts.append(f'<b style="background:{PURPLE};left:{percent(marker)}"></b>')
        for left, right, color in _segments(line):
            parts.append(f'<i style="background:{color};left:{percent(left)};width:{percent(right - left)}"></i>')
        parts.append("</div></td></tr>")
    parts.append("</tbody></table>")
    return "".join(parts)


def _font(size):
    from PIL import ImageFont

    for path in ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
                 "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def _fit(font, raw, width):
    text = " ".join(raw.split())
    if font.getlength(text) <= width:
        return text
    low, high = 0, len(text)
    while low + 1 < high:
        mid = (low + high) // 2
        if font.getlength(text[:mid] + "…") <= width:
            low = mid
        else:
            high = mid
    return text[:low] + "…"


def _png(title, summary, lines, bands, span, marker, width, height):
    from PIL import Image, ImageDraw

    def x(pos):
        return LABEL_WIDTH + round(width * pos / span)

    right = x(span)
    image = Image.new("RGB", (right, height), "white")
    draw = ImageDraw.Draw(image)
    heading, normal, small, tick = map(_font, (19, 14, 12, 10))
    draw.text((14, 4), _fit(heading, title, right - 28), fill=INK, font=heading)
    draw.text((14, 35), summary, fill=INK, font=normal)
    for index, (label, color) in enumerate(LEGEND):
        left = 14 + index * 114
        draw.rectangle((left, 66, left + 10, 76), fill=color)
        draw.text((left + 16, 60), label, fill=INK, font=small)
    draw.rectangle((0, 86, right, TOP - 1), fill="#e3edf6")
    draw.text((14, 102), "Issue and progress", fill=INK, font=normal)
    for i, band in enumerate(bands):
        top = 86 + i * 18
        for left, size, label in band:
            a, b = x(left), x(left + size)
            draw.line((a, top, a, top + 17), fill="#b8cadb")
            draw.text(((a + b) // 2, top + 9), label, fill=INK, font=tick, anchor="mm")
    for index, line in enumerate(lines):
        top = TOP + index * ROW_HEIGHT
        shade = {"project": "#daeee9", "version": "#eef4f9"}.get(line["kind"])
        if shade:
            draw.rectangle((0, top, right, top + ROW_HEIGHT - 1), fill=shade)
        draw.line((0, top, right, top), fill="#d1dce5")
        for offset, _, _ in bands[0]:
            draw.line((x(offset), top, x(offset), top + ROW_HEIGHT - 1), fill="#b8cadb")
        label, detail = _labels(line)
        left = 14 + 14 * line.get("depth", 0)
        room = LABEL_WIDTH - left - 6
        draw.text((left, top + (1 if detail else 9)), _fit(normal, label, room), fill=INK, font=normal)
        if detail:
            draw.text((left, top + 20), _fit(small, detail, room), fill="#415870", font=small)
        if marker is not None:
            pos = min(right - 1, x(marker))
            draw.line((pos, top, pos, top + ROW_HEIGHT - 1), fill=PURPLE, width=2)
        for start, end, color in _segments(line):
            draw.rectangle((x(start), top + 13, max(x(start), x(end) - 1), top + 26), fill=color)
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def render_chart(*, fmt, title, lines, count, total, start, end, today, months, scale, pdf_renderer, max_output):
    if fmt not in ("pdf", "png") or scale not in (2, 4, 8, 16) or len(lines) > 500:
        raise ValueError("Invalid chart output profile")
    first, last, current = map(date.fromisoformat, (start, end, today))
    span = ((last - first).days + 1) * scale
    height = TOP + len(lines) * ROW_HEIGHT
    width = 680 if fmt == "pdf" else min(max(610, span), MAX_PIXELS // height - LABEL_WIDTH)
    bands = _axis(first, last, current, months, width, scale, compact=fmt == "pdf" and months > 12)
    marker = ((current - first).days + 1) * scale - 1 if first <= current <= last else None
    summary = f"{start} – {end}     ·     {count} of {total} issues"
    if count < total:
        summary += " (truncated)"
    if fmt == "pdf":
        markup = _pdf(title, summary, lines, bands, span, marker)
        if len(markup.encode()) > max_output:
            raise ValueError("Excessive Gantt PDF markup")
        return pdf_renderer(markup)
    return _png(title, summary, lines, bands, span, marker, width, height)
