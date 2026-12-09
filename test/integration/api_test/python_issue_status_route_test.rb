# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'
require 'pathname'

class Redmine::ApiTest::PythonIssueStatusRouteTest < Redmine::ApiTest::Base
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

  private

  def require_sqlite_candidate
    skip 'The issue status candidate supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
  end

  def assert_python_issue_status_candidate_matches
    statuses = response.parsed_body.fetch('issue_statuses')
    assert_kind_of Array, statuses
    assert_equal IssueStatus.count, statuses.length

    database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
    database = Rails.root.join(database) unless database.absolute?
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_issue_status_route import issue_status_json_with_oracle
      sys.stdout.buffer.write(
        issue_status_json_with_oracle(Path(sys.argv[2]), sys.stdin.buffer.read())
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

    assert status.success?, "Python issue status candidate failed (exit #{status.exitstatus})"
    assert response.body == candidate, 'Python issue status JSON differs from Rails bytes'
  end
end
