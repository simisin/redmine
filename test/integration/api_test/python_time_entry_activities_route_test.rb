# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'
require 'pathname'

class Redmine::ApiTest::PythonTimeEntryActivitiesRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false
  OWNER_HEADER = 'X-Redmine-Python-Time-Entry-Activities-Preflight'
  OWNER_TOKEN = 'synthetic-activities-token-with-no-production-use'

  def setup
    Setting.stubs(:rest_api_enabled=)
    Setting.stubs(:rest_api_enabled?).returns(true)
    Setting.stubs(:login_required?).returns(false)
    super
  end

  test 'anonymous time-entry activity JSON matches the Python read-only candidate' do
    require_sqlite_candidate
    get '/enumerations/time_entry_activities.json'
    assert_response :success
    assert_python_time_entry_activities_candidate_matches
  end

  test 'API-key time-entry activity JSON matches the Python read-only candidate' do
    require_sqlite_candidate
    token = Token.create!(:user => User.find(1), :action => 'api')
    get '/enumerations/time_entry_activities.json', :headers => {'X-Redmine-API-Key' => token.value}
    assert_response :success
    assert_python_time_entry_activities_candidate_matches
  ensure
    token&.destroy
  end

  test 'invalid API key follows anonymous access when login is optional' do
    require_sqlite_candidate
    get '/enumerations/time_entry_activities.json', :headers => {'X-Redmine-API-Key' => 'invalid'}
    assert_response :success
    assert_python_time_entry_activities_candidate_matches
  end

  test 'shared inactive activity ordering and Rails custom fields are preserved' do
    require_sqlite_candidate
    get '/enumerations/time_entry_activities.json'
    assert_response :success
    activities = response.parsed_body.fetch('time_entry_activities')
    assert_equal [9, 10, 11, 14], activities.map {|activity| activity.fetch('id')}
    assert_equal false, activities.last.fetch('active')
    assert_equal true, activities.second.fetch('is_default')
    assert_includes activities.first.fetch('custom_fields').map {|field| field.fetch('id')}, 7
    assert_python_time_entry_activities_candidate_matches
  end

  test 'login-required anonymous time-entry activity JSON is denied before comparison' do
    Setting.stubs(:login_required?).returns(true)
    get '/enumerations/time_entry_activities.json'
    assert_response :unauthorized
  end

  test 'invalid API key follows Rails denial when login is required' do
    Setting.stubs(:login_required?).returns(true)
    get '/enumerations/time_entry_activities.json', :headers => {'X-Redmine-API-Key' => 'invalid'}
    assert_response :unauthorized
  end

  test 'private preflight follows Rails authentication and skips core rendering' do
    with_owner_token do
      TimeEntryActivityCustomField.stubs(:exists?).returns(false)
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([])
      get '/enumerations/time_entry_activities.json', :headers => {OWNER_HEADER => OWNER_TOKEN}
      assert_response :no_content
      assert_equal 'approved', response.headers[OWNER_HEADER]
      assert_empty response.body

      Setting.stubs(:login_required?).returns(true)
      get '/enumerations/time_entry_activities.json', :headers => {OWNER_HEADER => OWNER_TOKEN}
      assert_response :unauthorized
      token = Token.create!(:user => User.find(1), :action => 'api')
      get '/enumerations/time_entry_activities.json', :headers => {
        OWNER_HEADER => OWNER_TOKEN, 'X-Redmine-API-Key' => token.value
      }
      assert_response :no_content
    ensure
      token&.destroy
    end
  end

  test 'invalid token, plugins, and custom fields preserve Rails JSON' do
    with_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([])
      get '/enumerations/time_entry_activities.json', :headers => {OWNER_HEADER => 'invalid'}
      assert_response :success
      get '/enumerations/time_entry_activities.json?unused=1', :headers => {OWNER_HEADER => OWNER_TOKEN}
      assert_response :success

      get '/enumerations/time_entry_activities.json', :headers => {OWNER_HEADER => OWNER_TOKEN}
      assert_response :success
      TimeEntryActivityCustomField.stubs(:exists?).returns(false)
      Redmine::Plugin.stubs(:registered_plugins).returns({:synthetic => Object.new})
      get '/enumerations/time_entry_activities.json', :headers => {OWNER_HEADER => OWNER_TOKEN}
      assert_response :success
    end
  end

  test 'initialized plugin directories preserve Rails JSON' do
    with_owner_token do
      TimeEntryActivityCustomField.stubs(:exists?).returns(false)
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns(['synthetic'])
      get '/enumerations/time_entry_activities.json', :headers => {OWNER_HEADER => OWNER_TOKEN}
      assert_response :success
      assert response.parsed_body.fetch('time_entry_activities').any?
    end
  end

  private

  def require_sqlite_candidate
    skip 'The time-entry activity candidate supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
  end

  def with_owner_token
    previous = ENV['REDMINE_PYTHON_FRONT_TIME_ENTRY_ACTIVITIES_OWNER_TOKEN']
    ENV['REDMINE_PYTHON_FRONT_TIME_ENTRY_ACTIVITIES_OWNER_TOKEN'] = OWNER_TOKEN
    yield
  ensure
    ENV['REDMINE_PYTHON_FRONT_TIME_ENTRY_ACTIVITIES_OWNER_TOKEN'] = previous
  end

  def assert_python_time_entry_activities_candidate_matches
    activities = response.parsed_body.fetch('time_entry_activities')
    assert_kind_of Array, activities
    assert_equal TimeEntryActivity.shared.count, activities.length

    database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
    database = Rails.root.join(database) unless database.absolute?
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_time_entry_activities_route import time_entry_activities_json_with_oracle
      sys.stdout.buffer.write(time_entry_activities_json_with_oracle(Path(sys.argv[2]), sys.stdin.buffer.read()))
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

    assert status.success?, "Python time-entry activity candidate failed (exit #{status.exitstatus})"
    assert response.body == candidate, 'Python time-entry activity JSON differs from Rails bytes'
  end
end
