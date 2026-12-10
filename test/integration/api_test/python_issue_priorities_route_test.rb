# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'
require 'pathname'

class Redmine::ApiTest::PythonIssuePrioritiesRouteTest < Redmine::ApiTest::Base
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

  test 'anonymous issue priority JSON matches the Python read-only candidate' do
    require_sqlite_candidate
    get '/enumerations/issue_priorities.json'
    assert_response :success
    assert_python_issue_priorities_candidate_matches
  end

  test 'API-key issue priority JSON matches the Python read-only candidate' do
    require_sqlite_candidate
    token = Token.create!(:user => User.find(1), :action => 'api')
    get '/enumerations/issue_priorities.json', :headers => {'X-Redmine-API-Key' => token.value}
    assert_response :success
    assert_python_issue_priorities_candidate_matches
  ensure
    token&.destroy
  end

  test 'invalid API key follows anonymous access when login is optional' do
    require_sqlite_candidate
    get '/enumerations/issue_priorities.json', :headers => {'X-Redmine-API-Key' => 'invalid'}
    assert_response :success
    assert_python_issue_priorities_candidate_matches
  end

  test 'shared inactive priority ordering and Rails custom fields are preserved' do
    require_sqlite_candidate
    inactive = IssuePriority.find(15)
    project_specific = IssuePriority.find(4)
    previous_position = inactive.position
    previous_project = project_specific.project_id
    inactive.update_columns(:position => 0)
    project_specific.update_columns(:project_id => 1)
    field = IssuePriorityCustomField.generate!(:field_format => 'string')
    inactive.custom_field_values = {field.id.to_s => 'Rails-owned value'}
    inactive.save!

    get '/enumerations/issue_priorities.json'
    assert_response :success
    priorities = response.parsed_body.fetch('issue_priorities')
    assert_equal 15, priorities.first.fetch('id')
    assert_equal false, priorities.first.fetch('active')
    assert_not priorities.any? {|item| item.fetch('id') == 4}
    assert_equal 'Rails-owned value', priorities.first.fetch('custom_fields').first.fetch('value')
    assert_python_issue_priorities_candidate_matches
  ensure
    inactive&.update_columns(:position => previous_position) if previous_position
    project_specific&.update_columns(:project_id => previous_project) if project_specific
    field&.destroy
  end

  test 'login-required anonymous issue priority JSON is denied before comparison' do
    Setting.login_required = '1'
    get '/enumerations/issue_priorities.json'
    assert_response :unauthorized
  end

  test 'invalid API key follows Rails denial when login is required' do
    Setting.login_required = '1'
    get '/enumerations/issue_priorities.json', :headers => {'X-Redmine-API-Key' => 'invalid'}
    assert_response :unauthorized
  end

  private

  def require_sqlite_candidate
    skip 'The issue priority candidate supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
  end

  def assert_python_issue_priorities_candidate_matches
    priorities = response.parsed_body.fetch('issue_priorities')
    assert_kind_of Array, priorities
    assert_equal IssuePriority.shared.count, priorities.length

    database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
    database = Rails.root.join(database) unless database.absolute?
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_issue_priorities_route import issue_priorities_json_with_oracle
      sys.stdout.buffer.write(
        issue_priorities_json_with_oracle(Path(sys.argv[2]), sys.stdin.buffer.read())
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

    assert status.success?, "Python issue priority candidate failed (exit #{status.exitstatus})"
    assert response.body == candidate, 'Python issue priority JSON differs from Rails bytes'
  end
end
