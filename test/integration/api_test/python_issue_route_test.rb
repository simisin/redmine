# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'json'
require 'open3'
require 'pathname'

class Redmine::ApiTest::PythonIssueRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  test 'public issue JSON bytes match the Python read-only candidate' do
    require_sqlite_candidate
    get '/issues/1.json'
    assert_response :success
    assert_python_issue_candidate_matches(1)
  end

  test 'authorized private issue JSON bytes match the Python read-only candidate' do
    require_sqlite_candidate
    get '/issues/14.json', :headers => credentials('admin')
    assert_response :success
    assert_python_issue_candidate_matches(14)
  end

  test 'anonymous private issue is denied before Python candidate comparison' do
    get '/issues/14.json'
    assert_response :unauthorized
  end

  private

  def require_sqlite_candidate
    skip 'The issue scalar candidate supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
  end

  def assert_python_issue_candidate_matches(issue_id)
    record = JSON.parse(response.body).fetch('issue')
    assert_equal issue_id, record.fetch('id'), 'Rails API returned a different issue'

    database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
    database = Rails.root.join(database) unless database.absolute?
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_issue_route import issue_json_with_oracle
      sys.stdout.buffer.write(
        issue_json_with_oracle(Path(sys.argv[2]), int(sys.argv[3]), sys.stdin.buffer.read())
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
      database.to_s, issue_id.to_s,
      :stdin_data => response.body,
      :chdir => Rails.root.to_s,
      :unsetenv_others => true
    )

    assert status.success?, "Python issue candidate failed (exit #{status.exitstatus})"
    assert_equal response.body, candidate
  end
end
