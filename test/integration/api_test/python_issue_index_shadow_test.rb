# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'
require 'pathname'

class Redmine::ApiTest::PythonIssueIndexShadowTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  def setup
    super
    @saved_tz = ENV['TZ']
    ENV['TZ'] = 'UTC'
    User.current = nil
    Redmine::PluginLoader.stubs(:directories).returns([])
    Redmine::Plugin.stubs(:registered_plugins).returns({})
  end

  def teardown
    @saved_tz.nil? ? ENV.delete('TZ') : ENV['TZ'] = @saved_tz
    User.current = nil
    super
  end

  test 'canonical anonymous empty page matches Python shadow bytes' do
    require_sqlite_shadow
    with_shadow_settings do
      Issue.delete_all
      get '/issues.json'
      assert_response :ok
      assert_equal [], response.parsed_body.fetch('issues')
      assert_equal 0, response.parsed_body.fetch('total_count')
      assert_shadow_matches(response.body)
    end
  end

  test 'canonical anonymous public root issues match Python shadow bytes and refuse drift' do
    require_sqlite_shadow
    with_shadow_settings do
      Issue.where.not(id: [7, 8]).delete_all
      issue = Issue.find(8)
      issue.update_columns(status_id: 1, closed_on: nil, subject: 'Sea & <tag> 日本語',
                           description: nil, estimated_hours: nil)
      TimeEntry.where(issue_id: [7, 8]).delete_all
      IssueRelation.where(issue_from_id: [7, 8]).or(
        IssueRelation.where(issue_to_id: [7, 8])
      ).delete_all
      Attachment.where(container_type: 'Issue', container_id: [7, 8]).delete_all
      CustomValue.where(customized_type: 'Issue', customized_id: [7, 8]).delete_all

      get '/issues.json'
      assert_response :ok
      assert_equal [8, 7], response.parsed_body.fetch('issues').map {|record| record.fetch('id')}
      assert_equal 2, response.parsed_body.fetch('total_count')
      rails_body = response.body.b
      assert_shadow_matches(rails_body)

      issue.update_column(:subject, 'Changed after Rails response')
      rendered, errors, status = shadow_process(rails_body)
      assert_not status.success?
      assert_empty rendered
      assert_includes errors, 'Python index differs from Rails'
    end
  end

  private

  def require_sqlite_shadow
    skip 'The issue index shadow uses SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
  end

  def with_shadow_settings(&)
    role = Role.anonymous
    saved_permissions = role.permissions.dup
    role.remove_permission!(:view_time_entries)
    IssueCustomField.delete_all
    with_settings(rest_api_enabled: '1', login_required: '0', user_format: 'firstname_lastname', &)
  ensure
    role&.update!(permissions: saved_permissions) if saved_permissions
  end

  def shadow_process(body)
    database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
    database = Rails.root.join(database) unless database.absolute?
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_issue_index_shadow import issue_index_shadow_json
      sys.stdout.buffer.write(issue_index_shadow_json(Path(sys.argv[2]), sys.stdin.buffer.read()))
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
    assert_equal body.b, rendered.b
  end
end
