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

module MailerHelper
  # Only apply selectors from the layout. Never interpret CSS from the message
  # or fetch linked stylesheets. Later rules take priority over earlier ones.
  INLINE_STYLES = {
    'h1, h2, h3' => 'font-family: sans-serif; margin: 0px;',
    'h1' => 'font-size: 1.3em;',
    'h2, h3' => 'font-size: 1.1em;',
    'a' => 'color: #1864ab;',
    'a.wiki-anchor' => 'display: none;',
    'svg' => 'display: none;',
    'fieldset.attachments' => 'border-width: 1px 0 0 0; border-style: solid; border-color: #ced4da;',
    'hr' => 'width: 100%; height: 1px; background: #ced4da; border: 0; margin: 1.2em 0;',
    'span.footer' => 'font-size: 0.8em; font-style: italic;',
    'blockquote' => 'font-style: italic; border-left: 3px solid #dee2e6; padding-left: 0.6em; margin-left: 0;',
    'pre, code' => 'font-family: Consolas, Menlo, "Liberation Mono", Courier, monospace;',
    'pre' =>
      'margin: 1em 1em 1em 1.6em; padding: 8px; background-color: #f8f9fa; border: 1px solid ' \
      '#ced4da; border-radius: 3px; width: auto; overflow-x: auto; overflow-y: hidden;',
    'ul.details' => 'color: #868e96; margin-bottom: 1.5em;',
    'table' => 'border-collapse: collapse; margin-bottom: 1em;',
    'table, td, th' => 'border: 1px solid #adb5bd; padding: 4px;',
    '.badge' =>
      'position: relative; font-weight: bold; font-size: 10px; bottom: 2px; padding: 1px 3px; ' \
      'margin-right: 2px; margin-left: 2px; border-radius: 2px; text-transform: uppercase; ' \
      'text-decoration: none;',
    '.badge-status-open' => 'color: #1864ab; border: 1px solid #1864ab;',
    '.badge-status-closed' => 'color: #2b8a3e; border: 1px solid #2b8a3e;',
    '.markdown-alert' => 'border-left: 4px solid; padding-left: 0.6em; margin: 1em 0;',
    '.markdown-alert-title' => 'font-weight: bold;',
    '.markdown-alert-tip' => 'border-color: #37b24d;',
    '.markdown-alert-tip .markdown-alert-title' => 'color: #2b8a3e;',
    '.markdown-alert-important' => 'border-color: #ae3ec9;',
    '.markdown-alert-important .markdown-alert-title' => 'color: #862e9c;',
    '.markdown-alert-caution' => 'border-color: #f59f00;',
    '.markdown-alert-caution .markdown-alert-title' => 'color: #e67700;',
    '.markdown-alert-warning' => 'border-color: #f76707;',
    '.markdown-alert-warning .markdown-alert-title' => 'color: #d9480f;',
    '.markdown-alert-note' => 'border-color: #4263eb;',
    '.markdown-alert-note .markdown-alert-title' => 'color: #364fc7;'
  }.freeze

  def inline_mail_styles(&)
    body = capture(&)
    begin
      fragment = Nokogiri::HTML5.fragment(body)
    rescue ArgumentError
      # Preserve delivery if the rendered body exceeds the HTML parser limits.
      return body
    end

    # Prepend rules in reverse order so that explicit inline styles win.
    INLINE_STYLES.reverse_each do |selector, declarations|
      fragment.css(selector).each do |node|
        node['style'] = [declarations, node['style']].compact.join(' ')
      end
    end
    fragment.to_html.html_safe
  end
end
