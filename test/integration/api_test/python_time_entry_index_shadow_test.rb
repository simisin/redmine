# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'
require 'pathname'

class Redmine::ApiTest::PythonTimeEntryIndexShadowTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  def setup
    super
    @saved_tz = ENV['TZ']
    ENV['TZ'] = 'UTC'
    User.current = nil
  end

  def teardown
    @saved_tz.nil? ? ENV.delete('TZ') : ENV['TZ'] = @saved_tz
    User.current = nil
    super
  end

  test 'anonymous empty default page matches the Python shadow' do
    require_sqlite_shadow
    with_settings(rest_api_enabled: '1', login_required: '0', user_format: 'firstname_lastname') do
      TimeEntry.delete_all
      TimeEntryCustomField.delete_all
      get '/time_entries.json'
      assert_response :ok
      assert_equal [], response.parsed_body.fetch('time_entries')
      assert_equal 0, response.parsed_body.fetch('total_count')
      assert_shadow_matches(response.body.b)
    end
  end

  test 'one public time entry matches Rails bytes and changed data is refused' do
    require_sqlite_shadow
    with_settings(rest_api_enabled: '1', login_required: '0', user_format: 'firstname_lastname') do
      TimeEntry.delete_all
      TimeEntryCustomField.delete_all
      entry = TimeEntry.create!(
        project: Project.find(1), issue: nil, user: User.find(2), author: User.find(1),
        activity: TimeEntryActivity.find(9), hours: 1.5,
        spent_on: Date.new(2026, 12, 11), comments: 'Sea & <tag> 日本語'
      )
      entry.update_columns(created_on: Time.utc(2026, 12, 11),
                           updated_on: Time.utc(2026, 12, 11, 1))
      get '/time_entries.json'
      assert_response :ok
      assert_equal [entry.id], response.parsed_body.fetch('time_entries').map {|item| item.fetch('id')}
      assert_equal 1, response.parsed_body.fetch('total_count')
      rails_body = response.body.b
      assert_shadow_matches(rails_body)

      entry.update_column(:comments, 'Changed after Rails response')
      rendered, errors, status = shadow_process(rails_body)
      assert_not status.success?
      assert_empty rendered
      assert_includes errors, 'Python index differs from Rails'
    end
  end

  private

  def require_sqlite_shadow
    skip 'The time-entry index shadow uses SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
  end

  def shadow_process(body)
    database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
    database = Rails.root.join(database) unless database.absolute?
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_time_entry_index_shadow import time_entry_index_shadow_json
      sys.stdout.buffer.write(time_entry_index_shadow_json(Path(sys.argv[2]), sys.stdin.buffer.read()))
    PYTHON
    Open3.capture3(
      {'TZ' => 'UTC', 'PYTHONUTF8' => '1', 'PYTHONDONTWRITEBYTECODE' => '1'},
      '/usr/bin/python3', '-I', '-S', '-c', script,
      Rails.root.join('tools').to_s, database.to_s,
      stdin_data: body.dup.force_encoding(Encoding::UTF_8)
    )
  end

  def assert_shadow_matches(body)
    rendered, errors, status = shadow_process(body)
    assert status.success?, errors
    assert_equal body, rendered.b
  end
end
