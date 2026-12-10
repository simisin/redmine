# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'
require 'pathname'

class Redmine::ApiTest::PythonIssueStatusRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false
  OWNER_HEADER = 'X-Redmine-Python-Issue-Status-Preflight'
  OWNER_TOKEN = 'synthetic-test-token-with-no-production-use'

  def setup
    super
    @previous_login_required = Setting.login_required
    Setting.login_required = '0'
  end

  def teardown
    Setting.login_required = @previous_login_required
    super
  end

  test 'anonymous issue status JSON matches the Python read-only candidate' do
    require_sqlite_candidate
    get '/issue_statuses.json'
    assert_response :success
    assert_python_issue_status_candidate_matches
  end

  test 'API-key issue status JSON matches the Python read-only candidate' do
    require_sqlite_candidate
    token = Token.create!(:user => User.find(1), :action => 'api')
    get '/issue_statuses.json', :headers => {'X-Redmine-API-Key' => token.value}
    assert_response :success
    assert_python_issue_status_candidate_matches
  ensure
    token&.destroy
  end

  test 'invalid API key follows anonymous access when login is optional' do
    require_sqlite_candidate
    get '/issue_statuses.json', :headers => {'X-Redmine-API-Key' => 'invalid'}
    assert_response :success
    assert_python_issue_status_candidate_matches
  end

  test 'login-required anonymous issue status JSON is denied before comparison' do
    Setting.login_required = '1'
    get '/issue_statuses.json'
    assert_response :unauthorized
  end

  test 'invalid API key follows Rails denial when login is required' do
    Setting.login_required = '1'
    get '/issue_statuses.json', :headers => {'X-Redmine-API-Key' => 'invalid'}
    assert_response :unauthorized
  end

  test 'valid private preflight follows Rails authentication and skips the JSON action' do
    with_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([])
      get '/issue_statuses.json', :headers => {OWNER_HEADER => OWNER_TOKEN}
      assert_response :no_content
      assert_equal 'approved', response.headers[OWNER_HEADER]
      assert_empty response.body
    end
  end

  test 'preflight denies anonymous and invalid API keys when login is required' do
    with_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([])
      Setting.login_required = '1'
      get '/issue_statuses.json', :headers => {OWNER_HEADER => OWNER_TOKEN}
      assert_response :unauthorized
      get '/issue_statuses.json', :headers => {OWNER_HEADER => OWNER_TOKEN, 'X-Redmine-API-Key' => 'invalid'}
      assert_response :unauthorized
    end
  end

  test 'preflight accepts a valid API key when login is required' do
    with_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([])
      Setting.login_required = '1'
      token = Token.create!(:user => User.find(1), :action => 'api')
      get '/issue_statuses.json', :headers => {OWNER_HEADER => OWNER_TOKEN, 'X-Redmine-API-Key' => token.value}
      assert_response :no_content
      assert_equal 'approved', response.headers[OWNER_HEADER]
    ensure
      token&.destroy
    end
  end

  test 'invalid or absent preflight token preserves the normal Rails JSON response' do
    with_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([])
      get '/issue_statuses.json', :headers => {OWNER_HEADER => 'invalid'}
      assert_response :success
      assert response.parsed_body.key?('issue_statuses')
      get '/issue_statuses.json'
      assert_response :success
      assert response.parsed_body.key?('issue_statuses')
    end
  end

  test 'registered and non-registering plugin directories force Rails fallback' do
    with_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({:synthetic => Object.new})
      Redmine::PluginLoader.stubs(:directories).returns([])
      get '/issue_statuses.json', :headers => {OWNER_HEADER => OWNER_TOKEN}
      assert_response :success
      assert response.parsed_body.key?('issue_statuses')
    end

    with_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([Object.new])
      get '/issue_statuses.json', :headers => {OWNER_HEADER => OWNER_TOKEN}
      assert_response :success
      assert response.parsed_body.key?('issue_statuses')
    end

    with_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns(nil)
      get '/issue_statuses.json', :headers => {OWNER_HEADER => OWNER_TOKEN}
      assert_response :success
      assert response.parsed_body.key?('issue_statuses')
    end
  end

  test 'Python can render the complete core JSON without a Rails response body' do
    require_sqlite_candidate
    get '/issue_statuses.json'
    assert_response :success
    assert_python_issue_status_candidate_matches(:independent => true)
  end

  test 'Python-owned core JSON matches Rails for Unicode and escaped text' do
    require_sqlite_candidate
    status = IssueStatus.find(1)
    original_name = status.name
    original_description = status.description
    status.update_columns(:name => '日本語 "Ready"', :description => "A & <B> \u2028 \u2029")
    get '/issue_statuses.json'
    assert_response :success
    assert_python_issue_status_candidate_matches(:independent => true)
  ensure
    status&.update_columns(:name => original_name, :description => original_description)
  end

  private

  def require_sqlite_candidate
    skip 'The issue status candidate supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
  end

  def with_owner_token
    previous = ENV['REDMINE_PYTHON_FRONT_ISSUE_STATUS_OWNER_TOKEN']
    ENV['REDMINE_PYTHON_FRONT_ISSUE_STATUS_OWNER_TOKEN'] = OWNER_TOKEN
    yield
  ensure
    ENV['REDMINE_PYTHON_FRONT_ISSUE_STATUS_OWNER_TOKEN'] = previous
  end

  def assert_python_issue_status_candidate_matches(independent: false)
    statuses = response.parsed_body.fetch('issue_statuses')
    assert_kind_of Array, statuses
    assert_equal IssueStatus.count, statuses.length

    database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
    database = Rails.root.join(database) unless database.absolute?
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_issue_status_route import issue_status_json, issue_status_json_with_oracle
      sys.stdout.buffer.write(
        issue_status_json(Path(sys.argv[2])) if sys.argv[3] == 'independent'
        else issue_status_json_with_oracle(Path(sys.argv[2]), sys.stdin.buffer.read())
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
      database.to_s, independent ? 'independent' : 'shadow',
      :stdin_data => response.body,
      :chdir => Rails.root.to_s,
      :unsetenv_others => true
    )

    assert status.success?, "Python issue status candidate failed (exit #{status.exitstatus})"
    assert response.body == candidate, 'Python issue status JSON differs from Rails bytes'
  end
end
