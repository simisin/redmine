# SPDX-License-Identifier: GPL-2.0-or-later
"""Relative date choices for project and time entry searches."""

from html import escape


def past_date_input(name, title, params):
    value = escape(params.get(name, ""))
    key = escape(name)
    return (
        f'<label>{escape(title)}<input type="text" name="{key}" maxlength="256" value="{value}" '
        f'list="{key}-dates" placeholder="Choose a week or enter a date"></label>'
        f'<datalist id="{key}-dates"><option value="t">Today</option><option value="ld">Yesterday</option>'
        '<option value="w">This week</option><option value="lw">Last week</option>'
        '<option value="l2w">Previous two weeks</option><option value="m">This month</option>'
        '<option value="lm">Last month</option><option value="y">This year</option></datalist>'
    )
