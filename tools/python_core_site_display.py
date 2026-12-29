# SPDX-License-Identifier: GPL-2.0-or-later
"""Display preferences shared with Redmine settings and browser views."""

import re
from html import escape

from python_core_issue_list import _select
from python_core_locale import LOCALES
from python_core_projects import InvalidProjectQuery, format_user_name
from python_core_thumbnail import MAX_SIZE
from python_core_user_editor import YES_NO

DEFAULTS = {
    "ui_theme": "", "default_language": "en", "force_default_language_for_anonymous": "0",
    "force_default_language_for_loggedin": "0", "start_of_week": "", "date_format": "", "time_format": "",
    "timespan_format": "minutes", "user_format": "firstname_lastname", "gravatar_enabled": "0",
    "gravatar_default": "identicon", "thumbnails_enabled": "1", "thumbnails_size": "100",
    "new_item_menu_tab": "2", "wiki_tablesort_enabled": "0",
}
FORMATS = ("firstname_lastname", "firstname_lastinitial", "firstinitial_lastname", "firstname", "lastname_firstname",
           "lastnamefirstname", "lastname_comma_firstname", "lastname", "username")
DATES = ("%Y-%m-%d", "%d/%m/%Y", "%d.%m.%Y", "%d-%m-%Y", "%m/%d/%Y", "%d %b %Y", "%d %B %Y",
         "%b %d, %Y", "%B %d, %Y")
CHOICES = {
    "ui_theme": ("Theme", {"": "Default", "alternate": "Alternate", "classic": "Classic"}),
    "default_language": ("Default language", {f.stem: f.stem for f in sorted(LOCALES.values())}),
    "force_default_language_for_anonymous": ("Use default language for visitors", YES_NO),
    "force_default_language_for_loggedin": ("Use default language for signed-in users", YES_NO),
    "user_format": ("User names", {k: format_user_name("Alex", "Smith", "asmith", k) for k in FORMATS}),
    "start_of_week": ("First day of the week", {"": "Language default", "1": "Monday", "6": "Saturday", "7": "Sunday"}),
    "date_format": ("Date format", {"": "Language default", **{fmt: fmt for fmt in DATES}}),
    "time_format": ("Clock", {"": "Language default", "%H:%M": "13:30", "%I:%M %p": "01:30 PM"}),
    "timespan_format": ("Duration", {"decimal": "0.75", "minutes": "0:45 h"}),
    "gravatar_enabled": ("Enable avatars", YES_NO),
    "gravatar_default": ("Default avatar", {"": "None", "initials": "Initials", "color": "Color", "mm": "Mystery man",
                                           "identicon": "Identicon", "monsterid": "Monster", "wavatar": "Wavatar",
                                           "retro": "Retro", "robohash": "Robohash"}),
    "thumbnails_enabled": ("Show attachment previews", YES_NO),
    "new_item_menu_tab": ("Project creation menu", {"0": "None", "1": "New issue", "2": "New object"}),
    "wiki_tablesort_enabled": ("Sort Wiki tables", YES_NO),
}


def controls(values, disabled):
    parts = ['<div class="panels">']
    for title, names in (
        ("Appearance and language", ("ui_theme", "default_language", "force_default_language_for_anonymous",
                                     "force_default_language_for_loggedin", "user_format")),
        ("Dates and time", ("start_of_week", "date_format", "time_format", "timespan_format")),
        ("Images and navigation", ("gravatar_enabled", "gravatar_default", "thumbnails_enabled", "thumbnails_size",
                                   "new_item_menu_tab", "wiki_tablesort_enabled")),
    ):
        parts.append(f'<fieldset{disabled}><legend>{title}</legend>')
        for name in names:
            if name == "thumbnails_size":
                parts.append(f'<label>Thumbnail size in pixels<input type="number" min="1" max="{MAX_SIZE}" '
                             f'name="settings[thumbnails_size]" value="{escape(values[name])}" required></label>')
            else:
                label, options = CHOICES[name]
                parts.append(_select(f"settings[{name}]", label, options, values[name]))
        parts.append('</fieldset>')
    return parts + ['</div>']


def validate(values):
    if any(values[key] not in options for key, (_, options) in CHOICES.items()):
        raise InvalidProjectQuery
    size = values["thumbnails_size"]
    if not re.fullmatch(r"[1-9][0-9]{0,2}", size) or int(size) > MAX_SIZE:
        return [f"Use a thumbnail size between 1 and {MAX_SIZE} pixels."]
    return []
