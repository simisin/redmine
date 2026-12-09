# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'
require 'pathname'

class Redmine::ApiTest::PythonProjectRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  def setup
    super
    skip 'The first promoted project response supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
  end

  test 'private project remains denied by Rails before Python promotion' do
    get '/projects/2.json'
    assert_response :unauthorized
  end

  test 'project scalar JSON bytes match the Python read-only response' do
    get '/projects/2.json', :headers => credentials('admin')
    assert_response :success

    database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
    database = Rails.root.join(database) unless database.absolute?
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_project_route import project_json_with_oracle
      sys.stdout.buffer.write(
        project_json_with_oracle(Path(sys.argv[2]), int(sys.argv[3]), sys.stdin.buffer.read())
      )
    PYTHON
    candidate, error, status = Open3.capture3(
      'python3', '-c', script, Rails.root.join('tools').to_s,
      database.to_s, '2', :stdin_data => response.body
    )

    assert status.success?, "Python project response failed: #{error}"
    assert_equal response.body, candidate
  end
end
