# frozen_string_literal: true

# Redmine - project management software
# Copyright (C) 2006-  Jean-Philippe Lang
#
# This program is free software; you can redistribute it and/or
# modify it under the terms of the GNU General Public License
# as published by the Free Software Foundation; either version 2
# of the License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program; if not, write to the Free Software
# Foundation, Inc., 51 Franklin Street, Fifth Floor, Boston, MA  02110-1301, USA.

require_relative '../test_helper'

class MailerHelperTest < Redmine::HelperTest
  include MailerHelper

  def test_applies_all_matching_rules_before_explicit_styles
    markup = <<~HTML
      <h1>Heading</h1>
      <a class="wiki-anchor" href="/issues?a=1&amp;b=2" style="color: navy;">Link</a>
      <table><tr><td>Text</td></tr></table>
      <div class="markdown-alert markdown-alert-tip"><p class="markdown-alert-title">Tip</p></div>
      <svg><use href="#icon"></use></svg>
    HTML
    html = Nokogiri::HTML5.fragment(inline_mail_styles {markup.html_safe})
    assert_includes html.at_css('h1')['style'], 'font-family: sans-serif;'
    assert_includes html.at_css('h1')['style'], 'font-size: 1.3em;'
    assert_equal '/issues?a=1&b=2', html.at_css('a')['href']
    assert_equal 'color: #1864ab; display: none; color: navy;', html.at_css('a')['style']
    assert_includes html.at_css('table')['style'], 'border-collapse: collapse;'
    assert_includes html.at_css('table')['style'], 'padding: 4px;'
    assert_includes html.at_css('td')['style'], 'padding: 4px;'
    assert_equal 'font-weight: bold; color: #2b8a3e;', html.at_css('p')['style']
    assert_equal 'display: none;', html.at_css('svg')['style']
  end

  def test_escapes_untrusted_text
    text = '<a>Text & more</a>'
    assert_equal '&lt;a&gt;Text &amp; more&lt;/a&gt;', inline_mail_styles {text}
  end

  def test_ignores_message_stylesheets
    markup = '<style>p { color: navy; }</style><p>Text</p>'
    html = Nokogiri::HTML5.fragment(inline_mail_styles {markup.html_safe})
    assert_nil html.at_css('p')['style']
  end

  def test_keeps_the_rendered_body_when_too_deep_to_inline
    markup = ('<div>' * 500 + '<h1>Heading</h1>' + '</div>' * 500).html_safe
    assert_equal markup, inline_mail_styles {markup}
  end
end
