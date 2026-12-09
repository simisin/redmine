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

module Redmine
  module WikiFormatting
    module CommonMark
      # Converts Markdown to HTML using CommonMarker
      #
      # We do not use the stock HTML::Pipeline::MarkdownFilter because this
      # does not allow for straightforward configuration of render and parsing
      # options
      class MarkdownFilter
        # Commonmarker 2.9 removed tagfilter while Redmine still relies on its GFM output.
        DISALLOWED_RAW_HTML_TAGS = /<\/?(?:title|textarea|style|xmp|iframe|noembed|noframes|script|plaintext)(?=[\t\n\f\r \/>])/i

        attr_reader :context

        def initialize(text, context = nil)
          @text = text.delete "\r"
          @context = context
        end

        def call
          options = {
            extension: extensions,
            render: render_options,
            parse: parse_options
          }
          html =
            if @text.match?(DISALLOWED_RAW_HTML_TAGS)
              document = Commonmarker.parse(@text, options: options)
              document.walk do |node|
                next unless [:html_inline, :html_block].include?(node.type)
                next if inside_image?(node)

                if node.type == :html_inline
                  match = DISALLOWED_RAW_HTML_TAGS.match(node.literal)
                  next unless match && match.begin(0).zero?

                  node.literal = node.literal.sub(DISALLOWED_RAW_HTML_TAGS) do |tag|
                    "&lt;#{tag[1..]}"
                  end
                else
                  node.literal = node.literal.gsub(DISALLOWED_RAW_HTML_TAGS) do |tag|
                    "&lt;#{tag[1..]}"
                  end
                end
              end
              document.to_html(options: options, plugins: plugins)
            else
              Commonmarker.to_html(@text, options: options, plugins: plugins)
            end

          html.rstrip!
          html
        end

        private

        def inside_image?(node)
          ancestor = node.parent
          while ancestor
            return true if ancestor.type == :image

            ancestor = ancestor.parent
          end
          false
        end

        def extensions
          context.fetch :commonmarker_extensions, {}
        end

        def parse_options
          context.fetch :commonmarker_parse_options, {}
        end

        def render_options
          context.fetch :commonmarker_render_options, {}
        end

        def plugins
          context.fetch :commonmarker_plugins, {}
        end
      end
    end
  end
end
