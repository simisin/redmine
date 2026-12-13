# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../../../test_helper'
require 'json'
require 'open3'

class Redmine::Helpers::PythonGanttGeometryShadowTest < ActiveSupport::TestCase
  TODAY = Date.iso8601('2026-02-15')

  setup do
    User.current = users(:users_001)
    User.current.stubs(:today).returns(TODAY)
  end

  teardown do
    User.current = nil
  end

  test 'Python coordinates match the Rails helper for bounded Gantt bars' do
    cases = [
      case_for('2026-02-10', '2026-02-10', 0),
      case_for('2026-02-10', '2026-02-10', 100),
      case_for('2026-02-10', '2026-02-10', nil),
      case_for(nil, '2026-02-10', 50),
      case_for('2026-02-10', nil, 50),
      case_for('2026-01-20', '2026-03-15', 40),
      case_for('2026-01-01', '2026-01-31', 50),
      case_for('2026-03-01', '2026-03-20', 50),
      case_for('2026-02-12', '2026-02-25', 20),
      case_for('2026-02-12', '2026-02-25', 90),
      case_for('2026-02-20', '2026-03-04', 100, zoom: 16),
      case_for('2026-01-01', '2026-01-25', 29,
               date_from: '2026-01-01', date_to: '2026-03-31'),
      case_for('2026-01-01', '2026-03-16', 57,
               date_from: '2026-01-01', date_to: '2026-03-31'),
      case_for('1582-10-15', '1582-10-15', 100,
               date_from: '1582-10-15', date_to: '1582-10-16'),
      case_for('1582-10-15', '9999-12-31', 0),
      case_for('1582-10-15', '9999-12-31', 5),
      case_for('1582-10-15', '9999-12-31', 50)
    ]
    [25, 75].each do |duration|
      ending = (Date.iso8601('2026-01-01') + duration - 1).iso8601
      (0..100).each do |ratio|
        cases << case_for('2026-01-01', ending, ratio,
                          date_from: '2026-01-01', date_to: '2026-03-31')
      end
    end

    expected = cases.map do |item|
      gantt = Redmine::Helpers::Gantt.allocate
      gantt.instance_variable_set(:@date_from, Date.iso8601(item.fetch(:date_from)))
      gantt.instance_variable_set(:@date_to, Date.iso8601(item.fetch(:date_to)))
      start_date = item[:start_date] && Date.iso8601(item[:start_date])
      end_date = item[:end_date] && Date.iso8601(item[:end_date])
      gantt.send(:coordinates, start_date, end_date, item[:progress], item[:zoom]).transform_keys(&:to_s)
    end

    script = <<~PYTHON
      import json
      import sys
      sys.path.insert(0, sys.argv[1])
      from python_gantt_geometry_shadow import gantt_coordinates
      cases = json.load(sys.stdin)
      json.dump([gantt_coordinates(**item) for item in cases], sys.stdout,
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

  private

  def case_for(start_date, end_date, progress, date_from: '2026-02-01',
               date_to: '2026-02-28', zoom: 4)
    {date_from: date_from, date_to: date_to,
     start_date: start_date, end_date: end_date,
     progress: progress, today: TODAY.iso8601, zoom: zoom}
  end
end
