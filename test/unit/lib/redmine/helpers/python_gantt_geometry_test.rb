# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../../../test_helper'
require_relative '../../../../../lib/redmine/helpers/python_gantt_geometry'

class Redmine::Helpers::PythonGanttGeometryTest < ActiveSupport::TestCase
  Geometry = Redmine::Helpers::PythonGanttGeometry

  setup do
    @previous = ENV['REDMINE_GANTT_PYTHON']
    ENV['REDMINE_GANTT_PYTHON'] = '/usr/bin/python3'
    @today = User.current.today
    @issue = Issue.new(:start_date => @today, :due_date => @today + 2, :done_ratio => 20)
    @issue.status = IssueStatus.first
    @chart = Struct.new(:date_from, :date_to, :issues).new(@today - 1, @today + 5, [@issue])
  end

  teardown do
    ENV['REDMINE_GANTT_PYTHON'] = @previous
  end

  test 'disabled, relative paths, plugins and oversized charts skip the worker' do
    Geometry.expects(:run).never
    [nil, 'python3'].each do |python|
      ENV['REDMINE_GANTT_PYTHON'] = python
      assert_nil Geometry.for_chart(@chart, 4)
    end
    ENV['REDMINE_GANTT_PYTHON'] = '/usr/bin/python3'
    @chart.issues = [@issue] * (Geometry::MAX_ROWS + 1)
    assert_nil Geometry.for_chart(@chart, 4)
    @chart.issues = [@issue]
    Redmine::PluginLoader.stubs(:directories).returns([Object.new])
    assert_nil Geometry.for_chart(@chart, 4)
    Redmine::PluginLoader.stubs(:directories).returns([])
    Redmine::Plugin.stubs(:registered_plugins).returns({:test => Object.new})
    assert_nil Geometry.for_chart(@chart, 4)
  end

  test 'batch is deduplicated and tied to the original issue values' do
    @chart.issues << @issue << @issue.dup
    @chart.issues.last.done_ratio = 50
    Geometry.expects(:run).once.with do |_python, payload|
      data = JSON.parse(payload)
      assert_equal %w[date_from date_to rows today zoom], data.keys.sort
      assert_equal [20, 50].map {|ratio| [@today.iso8601, (@today + 2).iso8601, ratio]}, data['rows']
      true
    end.returns('[{"bar_start":4,"bar_end":16},null]')
    batch = Geometry.for_chart(@chart, 4)
    assert_equal({:bar_start => 4, :bar_end => 16}, batch[[@today, @today + 2, 20]])
    assert_nil batch[[@today, @today + 2, 50]]
    assert_nil batch[[@today, @today + 3, 20]]
  end

  test 'incomplete or invalid replies discard the batch' do
    ['{', '{}', '[]', '[{},null]', '[{}]', '[false]', '[{"bar_start":4,"bar_end":29}]',
     '[{"bar_start":4,"bar_end":16,"other":1}]', '[{"bar_start":16,"bar_end":4}]',
     '[{"bar_start":4,"bar_end":16.5}]', '[{"bar_start":4,"bar_end":16,"start":5}]'].each do |reply|
      Geometry.stubs(:run).returns(reply)
      assert_nil Geometry.for_chart(@chart, 4), reply
    end
  end

  test 'incomplete calendars discard the entire batch' do
    @chart.date_from = Date.new(2024, 2, 1)
    @chart.date_to = Date.new(2024, 2, 29)
    @chart.issues = []
    grid = nil
    assert_equal({}, Geometry.for_chart(@chart, 16, months: 1) {|value| grid = value})
    assert_equal [448, 29, 4], grid['days'].last
    [grid.merge('months' => []), grid.merge('weeks' => [[1, 463, 1]]),
     grid.merge('days' => grid['days'].drop(1)), grid.merge('today' => 464),
     grid.merge('previous' => [2024, 13]), grid.merge('next' => [2024, '3'])].each do |bad|
      Geometry.stubs(:run).returns(JSON.generate(:bars => [], :calendar => bad))
      assert_nil Geometry.for_chart(@chart, 16, months: 1) {flunk 'Invalid calendar supplied'}
    end
  end

  test 'worker timeout terminates the process and returns control to Rails' do
    Dir.mktmpdir do |dir|
      path = File.join(dir, 'slow-worker')
      File.write(path, "#!/bin/sh\nexec /bin/sleep 30\n")
      File.chmod(0o700, path)
      ENV['REDMINE_GANTT_PYTHON'] = path
      started = Process.clock_gettime(Process::CLOCK_MONOTONIC)
      assert_nil Geometry.for_chart(@chart, 4)
      elapsed = Process.clock_gettime(Process::CLOCK_MONOTONIC) - started
      assert_operator elapsed, :>=, Geometry::TIMEOUT_SECONDS
      assert_operator elapsed, :<, 10
    end
  end
end
