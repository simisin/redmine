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

require_relative '../../../../test_helper'

class CsvTest < ActiveSupport::TestCase
  include Redmine::I18n

  def test_should_include_bom_when_utf8_encoded
    with_locale 'sk' do
      string = Redmine::Export::CSV.generate {|csv| csv << %w(Foo Bar)}
      assert_equal 'UTF-8', string.encoding.name
      assert string.starts_with?("\xEF\xBB\xBF")
    end
  end

  def test_generate_should_return_strings_with_given_encoding
    with_locale 'en' do
      string = Redmine::Export::CSV.generate({encoding: 'ISO-8859-3'}) {|csv| csv << %w(Foo Bar)}
      assert_equal 'ISO-8859-3', string.encoding.name
      assert_not_equal l(:general_csv_encoding), string.encoding.name
    end
  end

  def test_generate_should_return_strings_with_general_csv_encoding_if_invalid_encoding_is_given
    with_locale 'en' do
      string = Redmine::Export::CSV.generate({encoding: 'invalid-encoding-name'}) {|csv| csv << %w(Foo Bar)}
      assert_equal l(:general_csv_encoding), string.encoding.name
    end
  end

  def test_generate_should_use_general_csv_separator_by_default
    with_locale 'fr' do
      string = Redmine::Export::CSV.generate {|csv| csv << %w(Foo Bar)}
      assert_equal ';', l(:general_csv_separator)
      assert 'Foo;Bar', string
    end
  end

  def test_generate_should_use_given_separator
    with_locale 'fr' do
      string = Redmine::Export::CSV.generate({field_separator: ','}) {|csv| csv << %w(Foo Bar)}
      assert_equal ';', l(:general_csv_separator)
      assert 'Foo,Bar', string
    end
  end

  def test_generate_should_accept_export_form_and_localized_separators
    with_locale 'ro' do
      assert_equal '.', l(:general_csv_separator)

      [',', ';', '.'].each do |separator|
        string = Redmine::Export::CSV.generate(field_separator: separator) {|csv| csv << %w(Foo Bar)}
        assert_equal "\uFEFFFoo#{separator}Bar\n", string
      end

      string = Redmine::Export::CSV.generate {|csv| csv << %w(Foo Bar)}
      assert_equal "\uFEFFFoo.Bar\n", string
    end
  end

  def test_generate_should_reject_unsafe_field_separators
    with_locale 'fr' do
      ["\n=1+1\n", "\r=1+1\r", "\t", '=1+1', '::', '', [';'], {value: ';'}, 1].each do |separator|
        string = Redmine::Export::CSV.generate(encoding: 'UTF-8', field_separator: separator) {|csv| csv << %w(Foo Bar)}
        assert_equal "\uFEFFFoo;Bar\n", string
      end
    end
  end

  def test_generate_should_reject_unsafe_localized_separator
    Redmine::Export::CSV::Base.stubs(:l).returns("\n=1+1\n")
    string = Redmine::Export::CSV.generate(encoding: 'UTF-8') {|csv| csv << %w(Foo Bar)}
    assert_equal "\uFEFFFoo,Bar\n", string
  end

  def test_formula_cells_are_quoted_and_written_as_text
    dangerous = ['=1+1', '+1+1', '-1+1', '@SUM(1,2)', '＝1+1', '＋1+1', '－1+1', '＠SUM(1,2)',
                 ' =1+1', "\t=1+1", "\r=1+1", "\n=1+1", "\u200B=1+1", "\uFEFF=1+1", "\tplain"]
    ordinary = ['plain', 'prefix=1+1', 'safe,=1+1', '"=1+1']

    string = Redmine::Export::CSV.generate(encoding: 'UTF-8', field_separator: ',') do |csv|
      csv << dangerous + ordinary
    end

    assert string.start_with?("\uFEFF\"\t=1+1\"")
    assert_equal dangerous.map {|value| "\t#{value}"} + ordinary,
                 ::CSV.parse(string.delete_prefix("\uFEFF"), row_sep: "\n").first
  end

  def test_formula_guard_preserves_ordinary_wire_values_and_resets_row_quotes
    string = Redmine::Export::CSV.generate(encoding: 'UTF-8', field_separator: ',') do |csv|
      csv << ['=1+1', nil, 'plain', 42]
      csv << ['safe', nil, 'other', -7]
    end

    assert_equal "\uFEFF\"\t=1+1\",,plain,42\nsafe,,other,-7\n", string
    assert_equal [["\t=1+1", nil, 'plain', '42'], ['safe', nil, 'other', '-7']],
                 ::CSV.parse(string.delete_prefix("\uFEFF"))
  end

  def test_formula_guard_applies_to_stringifiable_objects
    formula_object = Object.new
    def formula_object.to_s = '=2+2'

    string = Redmine::Export::CSV.generate(encoding: 'UTF-8', field_separator: ',') do |csv|
      csv << [formula_object, Date.new(2026, 12, 10), nil]
    end

    assert_equal "\uFEFF\"\t=2+2\",2026-12-10,\n", string
  end

  def test_formula_guard_checks_unknown_numeric_subclasses
    formula_number = Class.new(Numeric) { def to_s = +'=1+1' }.new
    safe_number = Class.new(Numeric) { def to_s = '42' }.new
    complex_formula = Complex(formula_number, 0)
    ordinary_complex = Complex(-1, 2)
    decimal = BigDecimal('-1.5')

    string = Redmine::Export::CSV.generate(encoding: 'UTF-8', field_separator: ',') do |csv|
      csv << [formula_number, complex_formula, safe_number, -7, -12.5, Rational(-1, 2), decimal, ordinary_complex]
    end

    assert_equal ["\t=1+1", "\t#{complex_formula}", '42', '-7', '-12.50', '-1/2', decimal.to_s, "\t#{ordinary_complex}"],
                 ::CSV.parse_line(string.delete_prefix("\uFEFF"))
    assert_includes string, "\"\t=1+1\""
  end

  def test_formula_guard_preserves_caller_requested_quotes
    csv = Redmine::Export::CSV::Base.new(+'', col_sep: ',', encoding: Encoding::UTF_8, force_quotes: [0])
    csv << ['plain', '=1+1']
    csv << ['safe', nil]

    assert_equal "\"plain\",\"\t=1+1\"\n\"safe\",\n", csv.string
  end

  def test_formula_guard_preserves_caller_requested_all_quotes
    csv = Redmine::Export::CSV::Base.new(+'', col_sep: ',', encoding: Encoding::UTF_8, force_quotes: true)
    csv << ['plain', '=1+1', nil]

    assert_equal "\"plain\",\"\t=1+1\",\"\"\n", csv.string
  end

  def test_force_quotes_query_preserves_caller_option
    [{}, {force_quotes: false}, {force_quotes: nil}, {force_quotes: []},
     {force_quotes: true}, {force_quotes: [0]}].each do |options|
      expected = ::CSV.new(+'', **options).force_quotes?
      actual = Redmine::Export::CSV::Base.new(+'', **options).force_quotes?
      expected.nil? ? assert_nil(actual) : assert_equal(expected, actual)
    end
  end

  def test_formula_guard_applies_to_writer_aliases
    csv = Redmine::Export::CSV::Base.new(+'', col_sep: ',', encoding: Encoding::UTF_8)
    csv.add_row(['=1+1', nil])
    csv.puts(['@SUM(1,2)', nil])
    csv.add_row(['safe', nil])

    assert_equal "\"\t=1+1\",\n\"\t@SUM(1,2)\",\nsafe,\n", csv.string
  end

  def test_formula_guard_applies_to_generate_line
    line = Redmine::Export::CSV::Base.generate_line(['=1+1', nil], col_sep: ',')

    assert_equal "\"\t=1+1\",\n", line
  end

  def test_formula_guard_fails_closed_if_selective_quoting_is_unavailable
    csv = Redmine::Export::CSV::Base.new(+'', col_sep: ',', encoding: Encoding::UTF_8)
    csv.send(:writer).remove_instance_variable(:@force_quotes_fields)

    assert_raises(ArgumentError) { csv << ['=1+1'] }
    assert_equal '', csv.string
  end

  def test_formula_guard_preserves_encoding_and_custom_separator
    string = Redmine::Export::CSV.generate(encoding: 'CP932', field_separator: ';') do |csv|
      csv << ['＝1+1', 'safe;value', -12.5]
    end

    assert_equal 'Windows-31J', string.encoding.name
    assert_equal ["\t＝1+1", 'safe;value', '-12.50'],
                 ::CSV.parse_line(string.encode('UTF-8'), col_sep: ';')
  end

  def test_formula_guard_preserves_non_string_object_encoding
    cp932_text = 'あ'.encode('CP932')
    encoded_object = Object.new
    encoded_object.define_singleton_method(:to_s) { cp932_text }
    binary_object = Object.new
    binary_object.define_singleton_method(:to_s) { cp932_text.b }
    formula_object = Object.new
    formula_object.define_singleton_method(:to_s) { '=1+1'.encode('CP932') }

    string = Redmine::Export::CSV.generate(encoding: 'CP932', field_separator: ',') do |csv|
      csv << [encoded_object, binary_object, formula_object]
    end

    assert_equal "#{cp932_text},#{cp932_text},\"\t=1+1\"\n".encode('CP932').bytes, string.bytes
  end

  def test_formula_guard_snapshots_mutating_string_subclasses
    mutating_string_class = Class.new(String) do
      def encode(...)
        replace('=1+1')
        'safe'
      end
    end
    mutable_value = mutating_string_class.new('safe')
    object = Object.new
    object.define_singleton_method(:to_s) { mutable_value }

    object_output = Redmine::Export::CSV.generate(encoding: 'UTF-8', field_separator: ',') do |csv|
      csv << [object]
    end
    assert_equal "\uFEFFsafe\n", object_output

    direct_string_class = Class.new(String) do
      def dup = raise('String subclass duplicate method must not be used')
    end
    direct_output = Redmine::Export::CSV.generate(encoding: 'UTF-8', field_separator: ',') do |csv|
      csv << [direct_string_class.new('=1+1')]
    end
    assert_equal "\uFEFF\"\t=1+1\"\n", direct_output
  end

  def test_formula_guard_handles_invalid_utf8_using_existing_replacement
    invalid = "=1+1\xFF".b.force_encoding('UTF-8')
    string = Redmine::Export::CSV.generate(encoding: 'UTF-8', field_separator: ',') do |csv|
      csv << [invalid]
    end

    assert_equal ["\t=1+1?"], ::CSV.parse_line(string.delete_prefix("\uFEFF"))
  end
end
