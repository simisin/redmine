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

require 'csv'

module Redmine
  module Export
    module CSV
      def self.generate(...)
        Base.generate(...)
      end

      class Base < ::CSV
        include Redmine::I18n

        FORMULA_PREFIX = /\A(?:[\p{Space}\p{Cc}\p{Cf}]*[=+\-@＝＋－＠]|[\t\r\n])/
        SAFE_FIELD_SEPARATORS = [',', ';', '.'].freeze

        class << self
          def generate(options = {}, &)
            col_sep = safe_field_separator(options[:field_separator]) || safe_field_separator(l(:general_csv_separator)) || ','
            encoding = Encoding.find(options[:encoding]) rescue Encoding.find(l(:general_csv_encoding))

            str =
              if encoding == Encoding::UTF_8
                +"\xEF\xBB\xBF" # BOM
              else
                (+'').force_encoding(encoding)
              end

            super(str, :col_sep => col_sep, :encoding => encoding, &)
          end

          private

          def safe_field_separator(value)
            return unless value.instance_of?(String)

            SAFE_FIELD_SEPARATORS.find {|separator| separator == value}
          end
        end

        def initialize(data, **options)
          @caller_force_quotes = options.fetch(:force_quotes, false)
          super(data, **(options[:force_quotes] ? options : options.merge(force_quotes: [])))
        end

        def force_quotes?
          @caller_force_quotes
        end

        def <<(row)
          quote_indexes = []
          row = row.each_with_index.map do |field, index|
            if field.instance_of?(Float)
              @decimal_separator ||= l(:general_csv_decimal_separator)
              ("%.2f" % field).gsub('.', @decimal_separator)
            elsif field.nil? || (field.is_a?(Numeric) && built_in_numeric?(field))
              field
            else
              direct_string = field.is_a?(String)
              text = direct_string ? String.new(field) : String.new(field.to_s)
              if direct_string
                utf8_field = Redmine::CodesetUtil.replace_invalid_utf8(text)
                encoded_field =
                  self.encoding == Encoding::UTF_8 ? utf8_field : Redmine::CodesetUtil.from_utf8(utf8_field, self.encoding.name)
              else
                text = text.dup.force_encoding(self.encoding) if text.encoding == Encoding::ASCII_8BIT
                utf8_field = text.encode(Encoding::UTF_8, invalid: :replace, undef: :replace, replace: '?')
                encoded_field =
                  if text.encoding == self.encoding && text.valid_encoding?
                    text
                  elsif self.encoding == Encoding::UTF_8
                    utf8_field
                  else
                    Redmine::CodesetUtil.from_utf8(utf8_field, self.encoding.name)
                  end
              end
              if FORMULA_PREFIX.match?(utf8_field)
                quote_indexes << index
                "\t#{encoded_field}"
              else
                encoded_field
              end
            end
          end

          csv_writer = writer
          unless csv_writer.instance_variable_get(:@force_quotes)
            # Ruby CSV builds this map once; refresh it for each row to preserve ordinary fields and nil values.
            quoted_fields = csv_writer.instance_variable_get(:@force_quotes_fields)
            raise ArgumentError, 'CSV selective quoting is unavailable' unless quoted_fields.is_a?(Hash)

            @base_force_quotes_fields ||= quoted_fields.dup
            quoted_fields.replace(@base_force_quotes_fields)
            quote_indexes.each {|index| quoted_fields[index] = true}
          end
          super
        end
        alias add_row <<
        alias puts <<

        private

        def built_in_numeric?(field)
          field.instance_of?(Integer) ||
            field.instance_of?(Rational) ||
            (defined?(::BigDecimal) && field.instance_of?(::BigDecimal))
        end
      end
    end
  end
end
