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

require_relative '../../../../../test_helper'

if Object.const_defined?(:Commonmarker)
  require 'redmine/wiki_formatting/common_mark/markdown_filter'

  class Redmine::WikiFormatting::CommonMark::MarkdownFilterTest < ActiveSupport::TestCase
    def filter(markdown)
      filter = Redmine::WikiFormatting::CommonMark::MarkdownFilter.new(
        markdown,
        Redmine::WikiFormatting::CommonMark::PIPELINE_CONFIG)
      filter.call
    end

    # just a basic sanity test. more formatting tests in the formatter_test
    def test_should_render_markdown
      assert_equal "<p><strong>bold</strong></p>", filter("**bold**")
    end

    def test_should_escape_gfm_disallowed_raw_html_tags
      block_tags = %w[title textarea style iframe noframes script]
      %w[title textarea style xmp iframe noembed noframes script plaintext].each do |tag|
        escaped = "&lt;#{tag}>content&lt;/#{tag}>"
        expected = block_tags.include?(tag) ? escaped : "<p>#{escaped}</p>"
        assert_equal expected, filter("<#{tag}>content</#{tag}>")
      end
    end

    def test_should_escape_disallowed_raw_html_without_changing_code_or_entities
      input = "A <ScRiPt>alert(1)</ScRiPt> `<script>` &lt;script&gt;"
      expected = '<p>A &lt;ScRiPt>alert(1)&lt;/ScRiPt> <code>&lt;script&gt;</code> &lt;script&gt;</p>'
      assert_equal expected, filter(input)
    end

    def test_should_escape_disallowed_raw_html_blocks
      input = "<script>\nalert(1)\n</script>\n\n`<script>`"
      expected = "&lt;script>\nalert(1)\n&lt;/script>\n<p><code>&lt;script&gt;</code></p>"
      assert_equal expected, filter(input)
    end

    def test_should_not_double_escape_disallowed_tags_in_image_alt_text
      input = 'A ![<script>ok</script>](http://example.com) B'
      expected = '<p>A <img src="http://example.com" alt="&lt;script&gt;ok&lt;/script&gt;" /> B</p>'
      assert_equal expected, filter(input)
    end

    def test_should_not_double_escape_disallowed_tags_nested_in_image_alt_text
      input = '[![*<script>ok</script>*](http://example.com)](http://example.net)'
      expected = '<p><a href="http://example.net"><img src="http://example.com" alt="&lt;script&gt;ok&lt;/script&gt;" /></a></p>'
      assert_equal expected, filter(input)
    end

    def test_should_preserve_nested_tags_in_inline_comments_and_attributes
      assert_equal '<p>A <!-- <script> --> B</p>', filter('A <!-- <script> --> B')
      assert_equal '<p>A <a title="<script>">B</a></p>', filter('A <a title="<script>">B</a>')
      assert_equal '<p>A &lt;script title="<style>">B&lt;/script></p>',
                   filter('A <script title="<style>">B</script>')
      assert_equal '<p>A <scripted>keep</scripted> B</p>', filter('A <scripted>keep</scripted> B')
    end
  end
end
