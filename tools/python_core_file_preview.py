# SPDX-License-Identifier: GPL-2.0-or-later
"""Shared display limits and Redmine character set preferences for untrusted file bytes."""

import re
from dataclasses import dataclass

MAX_BYTES = 512 * 1024
MAX_LINES = 12_000
DEFAULTS = {"file_max_size_displayed": "512", "diff_max_lines_displayed": "1500", "repositories_encodings": ""}
# Accept only text codecs that preserve ASCII framing and line boundaries.
CODECS = {
    "utf-8": "utf-8", "us-ascii": "ascii", "shift_jis": "shift_jis", "sjis": "cp932",
    "windows-31j": "cp932", "cp932": "cp932", "euc-jp": "euc_jp", "euc-kr": "euc_kr",
    "big5": "big5", "gbk": "gbk", "gb18030": "gb18030", "koi8-r": "koi8_r",
    **{f"iso-8859-{i}": f"iso8859_{i}" for i in range(1, 17) if i != 12},
    **{f"windows-{i}": f"cp{i}" for i in range(1250, 1258)},
}


def encodings(raw, *, strict=False):
    if len(raw) > 512 or strict and not (raw.isascii() and raw.isprintable()):
        raise ValueError("Invalid encoding list")
    if not raw.strip():
        return ()
    names = raw.lower().split(",")
    if len(names) > 16:
        raise ValueError("Too many preview encodings")
    result = []
    for name in names:
        codec = CODECS.get(name.strip())
        if codec:
            result.append(codec)
        elif strict:
            raise ValueError("Unsupported preview encoding")
    return tuple(result)


def decode(data, codecs):
    # Redmine tries the configured encodings in order, then replaces invalid UTF-8.
    if not data.isascii():
        for codec in codecs:
            try:
                return data.decode(codec)
            except UnicodeDecodeError:
                continue
    return data.decode("utf-8", "replace")


@dataclass(frozen=True)
class Policy:
    size: int
    lines: int
    codecs: tuple[str, ...]


def policy(db):
    values = DEFAULTS.copy()
    rows = db.execute("""SELECT name,value FROM settings WHERE name IN
        ('file_max_size_displayed','diff_max_lines_displayed','repositories_encodings') LIMIT 4""").fetchall()
    if len({name for name, _ in rows}) != len(rows):
        raise ValueError("Duplicate preview settings")
    for name, value in rows:
        if name not in values or not isinstance(value, str):
            raise ValueError("Invalid preview setting")
        values[name] = value

    def limit(key):
        if not re.fullmatch("[0-9]{1,19}", values[key]):
            raise ValueError("Invalid preview limit")
        return int(values[key])

    return Policy(min(MAX_BYTES, limit("file_max_size_displayed") * 1024),
                  min(MAX_LINES, limit("diff_max_lines_displayed")), encodings(values["repositories_encodings"]))
