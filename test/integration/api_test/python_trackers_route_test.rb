# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'
require 'pathname'

class Redmine::ApiTest::PythonTrackersRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  def setup
    super
    @previous_login_required = Setting.login_required
    Setting.login_required = '0'
  end

  def teardown
    Setting.login_required = @previous_login_required
    super
  end

  test 'anonymous tracker JSON matches the Python read-only candidate' do
    require_sqlite_candidate
    get '/trackers.json'
    assert_response :success
    assert_python_trackers_candidate_matches
  end

  test 'API-key tracker JSON matches the Python read-only candidate' do
    require_sqlite_candidate
    token = Token.create!(:user => User.find(1), :action => 'api')
    get '/trackers.json', :headers => {'X-Redmine-API-Key' => token.value}
    assert_response :success
    assert_python_trackers_candidate_matches
  ensure
    token&.destroy
  end

  test 'invalid API key follows anonymous access when login is optional' do
    require_sqlite_candidate
    get '/trackers.json', :headers => {'X-Redmine-API-Key' => 'invalid'}
    assert_response :success
    assert_python_trackers_candidate_matches
  end

  test 'changed tracker fields and ordering match the Python candidate' do
    require_sqlite_candidate
    bits = Tracker::CORE_FIELDS.each_with_index.sum do |field, index|
      %w[assigned_to_id due_date].include?(field) ? 0 : (1 << index)
    end
    Tracker.find(2).update_columns(
      :name => 'Updated feature', :description => 'Unicode: 日本語',
      :default_status_id => 3, :fields_bits => bits, :position => 0
    )
    get '/trackers.json'
    assert_response :success
    trackers = response.parsed_body.fetch('trackers')
    assert_equal 2, trackers.first.fetch('id')
    assert_equal %w[assigned_to_id due_date], trackers.first.fetch('enabled_standard_fields')
    assert_python_trackers_candidate_matches
  end

  test 'missing default status follows the Rails omission' do
    require_sqlite_candidate
    Tracker.find(2).update_columns(:default_status_id => nil)
    get '/trackers.json'
    assert_response :success
    tracker = response.parsed_body.fetch('trackers').find {|item| item.fetch('id') == 2}
    assert_not tracker.key?('default_status')
    assert_python_trackers_candidate_matches
  end

  test 'login-required anonymous tracker JSON is denied before comparison' do
    Setting.login_required = '1'
    get '/trackers.json'
    assert_response :unauthorized
  end

  test 'invalid API key follows Rails denial when login is required' do
    Setting.login_required = '1'
    get '/trackers.json', :headers => {'X-Redmine-API-Key' => 'invalid'}
    assert_response :unauthorized
  end

  private

  def require_sqlite_candidate
    skip 'The tracker candidate supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
  end

  def assert_python_trackers_candidate_matches
    trackers = response.parsed_body.fetch('trackers')
    assert_kind_of Array, trackers
    assert_equal Tracker.count, trackers.length

    database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
    database = Rails.root.join(database) unless database.absolute?
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_trackers_route import trackers_json_with_oracle
      sys.stdout.buffer.write(
        trackers_json_with_oracle(Path(sys.argv[2]), sys.stdin.buffer.read())
      )
    PYTHON
    environment = {
      'PATH' => ENV.fetch('PATH', '/usr/bin:/bin'),
      'PYTHONUTF8' => '1',
      'PYTHONDONTWRITEBYTECODE' => '1'
    }
    candidate, _error, status = Open3.capture3(
      environment,
      'python3', '-c', script, Rails.root.join('tools').to_s,
      database.to_s,
      :stdin_data => response.body,
      :chdir => Rails.root.to_s,
      :unsetenv_others => true
    )

    assert status.success?, "Python tracker candidate failed (exit #{status.exitstatus})"
    assert response.body == candidate, 'Python tracker JSON differs from Rails bytes'
  end
end
