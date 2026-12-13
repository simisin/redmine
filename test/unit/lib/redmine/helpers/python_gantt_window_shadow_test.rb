# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../../../test_helper'
require 'json'
require 'open3'

class Redmine::Helpers::PythonGanttWindowShadowTest < ActiveSupport::TestCase
  DURATIONS = [1, 2, 6, 12, 24].freeze

  setup do
    User.current = users(:users_001)
    User.current.stubs(:logged?).returns(false)
    Setting.stubs(:gantt_months_limit).returns('24')
  end

  teardown do
    User.current = nil
  end

  test 'Python month windows and navigation match the Rails Gantt helper' do
    cases = (1..12).flat_map do |month|
      DURATIONS.flat_map do |months|
        (1..4).map do |zoom|
          {year: 2024, month: month, months: months, zoom: zoom}
        end
      end
    end
    cases.push(
      {year: 1585, month: 1, months: 24, zoom: 1},
      {year: 2025, month: 12, months: 24, zoom: 4},
      {year: 9997, month: 12, months: 24, zoom: 4}
    )
    expected = cases.map do |item|
      gantt = Redmine::Helpers::Gantt.new(item)
      {
        'date_from' => gantt.date_from.iso8601,
        'date_to' => gantt.date_to.iso8601,
        'previous' => gantt.params_previous.slice(:year, :month, :months, :zoom).transform_keys(&:to_s),
        'next' => gantt.params_next.slice(:year, :month, :months, :zoom).transform_keys(&:to_s)
      }
    end
    script = <<~PYTHON
      import json
      import sys
      sys.path.insert(0, sys.argv[1])
      from python_gantt_window_shadow import gantt_window
      cases = json.load(sys.stdin)
      json.dump([gantt_window(**item) for item in cases], sys.stdout,
                separators=(',', ':'))
    PYTHON
    output, error, status = Open3.capture3(
      {'PYTHONUTF8' => '1', 'PYTHONDONTWRITEBYTECODE' => '1'},
      'python3', '-c', script, Rails.root.join('tools').to_s,
      :stdin_data => JSON.generate(cases), :chdir => Rails.root.to_s
    )
    assert status.success?, "Python Gantt shadow failed (exit #{status.exitstatus}): #{error.lines.first}"
    assert_equal expected, JSON.parse(output)
  end
end
