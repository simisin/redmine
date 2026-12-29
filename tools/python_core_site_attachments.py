# SPDX-License-Identifier: GPL-2.0-or-later
"""Attachment and repository display preferences for local administrators."""

import re
from html import escape

import python_core_file_preview as preview

EXTENSIONS = {"attachment_extensions_allowed": "Allowed extensions", "attachment_extensions_denied": "Denied extensions"}
DEFAULTS = {"attachment_max_size": "5120", "bulk_download_max_size": "102400",
            **dict.fromkeys(EXTENSIONS, ""), **preview.DEFAULTS}
CHOICES = {}
MAXIMUM = 2**31 - 1
LIMITS = {"attachment_max_size": "Maximum file size (KiB)", "bulk_download_max_size": "Maximum ZIP input (KiB)",
          "file_max_size_displayed": "Maximum text preview size (KiB)", "diff_max_lines_displayed": "Lines per diff"}


def normalize(value):
    return (value or "").replace("\r\n", "\n").replace("\r", "\n")


def controls(values, disabled):
    def number(key):
        return (f'<label>{LIMITS[key]}<input type="number" name="settings[{key}]" min="0" max="{MAXIMUM}" '
                f'value="{escape(values[key])}" required></label>')

    parts = ['<div class="panels">', f'<fieldset{disabled}><legend>Uploads and downloads</legend>',
             number("attachment_max_size"), number("bulk_download_max_size"),
             '<p>Local limits still apply (64 MiB per file, 100 MiB per archive).</p>',
             '<p>Separate extensions with commas. Denials take priority. Leave both lists empty for all types.</p>']
    for key, label in EXTENSIONS.items():
        parts.append(f'<label>{label}<textarea name="settings[{key}]" rows="3" maxlength="4096">\n'
                     f'{escape(values[key])}</textarea></label>')
    parts.extend(['</fieldset>', f'<fieldset{disabled}><legend>File and Git previews</legend>',
                  number("file_max_size_displayed"), number("diff_max_lines_displayed"),
                  '<p>Local previews are limited to 512 KiB and 12,000 lines.</p>',
                  '<label>Character encodings in priority order<input name="settings[repositories_encodings]" '
                  f'maxlength="512" value="{escape(values["repositories_encodings"])}"></label>',
                  '<p>Separate up to 16 names with commas. For example, UTF-8, Windows-31J, EUC-JP.</p>',
                  '<details><summary>Supported encodings</summary><p>' + ", ".join(preview.CODECS) + '</p></details>',
                  '</fieldset></div>'])
    return parts


def validate(values):
    errors = []
    for key, label in LIMITS.items():
        value = values[key]
        if not re.fullmatch("0|[1-9][0-9]{0,9}", value) or int(value) > MAXIMUM:
            errors.append(f"{label} must be a whole number from 0 to {MAXIMUM}.")
    for key, label in EXTENSIONS.items():
        raw = normalize(values[key])
        values[key] = raw
        if len(raw) > 4096 or raw.strip() and any(
                not re.fullmatch(r"\.?[\w+-]{1,255}", item.strip()) for item in raw.split(",")):
            errors.append(f"{label} must contain comma-separated file extensions such as txt, png.")
    try:
        preview.encodings(values["repositories_encodings"], strict=True)
    except ValueError:
        errors.append("Use up to 16 supported character encodings separated by commas.")
    return errors
