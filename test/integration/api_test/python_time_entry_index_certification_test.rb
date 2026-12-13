# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'digest'
require 'open3'
require 'pathname'

class Redmine::ApiTest::PythonTimeEntryIndexCertificationTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false
  CERTIFY_TOKEN = 'synthetic-time-entry-index-certification-token'
  CERTIFY_HEADER = 'X-Redmine-Python-Time-Entry-Index-Preflight'

  def setup
    super
    @saved_tz = ENV['TZ']
    @saved_certify = ENV['REDMINE_PYTHON_FRONT_TIME_ENTRY_INDEX_CERTIFY']
    @saved_token = ENV['REDMINE_PYTHON_FRONT_TIME_ENTRY_INDEX_CERTIFY_TOKEN']
    ENV['TZ'] = 'UTC'
    ENV['REDMINE_PYTHON_FRONT_TIME_ENTRY_INDEX_CERTIFY'] = '1'
    ENV['REDMINE_PYTHON_FRONT_TIME_ENTRY_INDEX_CERTIFY_TOKEN'] = CERTIFY_TOKEN
    User.current = nil
    Redmine::PluginLoader.stubs(:directories).returns([])
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    # Other test classes register synthetic listeners while the suite loads.
    builtin_listeners = [Redmine::Hook::ViewListener.instance,
                         Redmine::PluginCompatibility::MegaCalendarIssueGuard::HeadHook.instance]
    Redmine::Hook.stubs(:listeners).returns(builtin_listeners)
  end

  def teardown
    @saved_tz.nil? ? ENV.delete('TZ') : ENV['TZ'] = @saved_tz
    @saved_certify.nil? ? ENV.delete('REDMINE_PYTHON_FRONT_TIME_ENTRY_INDEX_CERTIFY') : ENV['REDMINE_PYTHON_FRONT_TIME_ENTRY_INDEX_CERTIFY'] = @saved_certify
    @saved_token.nil? ? ENV.delete('REDMINE_PYTHON_FRONT_TIME_ENTRY_INDEX_CERTIFY_TOKEN') : ENV['REDMINE_PYTHON_FRONT_TIME_ENTRY_INDEX_CERTIFY_TOKEN'] = @saved_token
    User.current = nil
    super
  end

  test 'empty anonymous default page obtains a bound 204 approval' do
    require_sqlite_certification
    with_certification_settings do
      TimeEntry.delete_all
      TimeEntryCustomField.delete_all
      get '/time_entries.json'
      assert_response :ok
      rails_body = response.body.b
      assert_equal 'max-age=0, private, must-revalidate', response.headers['Cache-Control']
      assert_equal %(W/"#{Digest::SHA256.hexdigest(rails_body)[0, 32]}"), response.headers['ETag']
      assert_nil response.headers['Set-Cookie']

      get '/time_entries.json', headers: {CERTIFY_HEADER => CERTIFY_TOKEN}
      assert_response :no_content
      assert_equal 'approved', response.headers[CERTIFY_HEADER]
      assert_equal '0', response.headers['X-Redmine-Python-Time-Entry-Index-Count']
      assert_equal '', response.headers['X-Redmine-Python-Time-Entry-Index-IDs']
      assert_equal 'no-cache', response.headers['Cache-Control']
      assert_nil response.headers['ETag']
      assert_nil response.headers['Set-Cookie']
      assert_equal rails_body, certified_body
    end
  end

  test 'one selected entry binds the visible values and refuses drift' do
    require_sqlite_certification
    with_certification_settings do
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
      rails_body = response.body.b
      get '/time_entries.json', headers: {CERTIFY_HEADER => CERTIFY_TOKEN}
      assert_response :no_content
      assert_equal 'approved', response.headers[CERTIFY_HEADER]
      approval = approval_headers
      assert_equal entry.id.to_s, approval['X-Redmine-Python-Time-Entry-Index-IDs']
      assert_equal '1', approval['X-Redmine-Python-Time-Entry-Index-Count']
      assert_equal rails_body, certified_body(approval)

      entry.update_column(:comments, 'Changed after approval')
      rendered, errors, status = certification_process(approval)
      assert_not status.success?
      assert_empty rendered
      assert_includes errors, 'Time-entry approval changed'
    end
  end

  test 'full default page is certified and a later visible row invalidates it' do
    require_sqlite_certification
    with_certification_settings do
      TimeEntry.delete_all
      TimeEntryCustomField.delete_all
      entries = (1..25).map do |day|
        create_simple_entry(day)
      end

      get '/time_entries.json'
      assert_response :ok
      rails_body = response.body.b
      get '/time_entries.json', headers: {CERTIFY_HEADER => CERTIFY_TOKEN}
      assert_response :no_content
      approval = approval_headers
      assert_equal '25', approval['X-Redmine-Python-Time-Entry-Index-Count']
      assert_equal entries.reverse.map(&:id).join(','), approval['X-Redmine-Python-Time-Entry-Index-IDs']
      assert_equal rails_body, certified_body(approval)

      create_simple_entry(26)
      rendered, errors, status = certification_process(approval)
      assert_not status.success?
      assert_empty rendered
      assert_includes errors, 'Approved time-entry selection changed'
      assert_fallback_parity(CERTIFY_HEADER => CERTIFY_TOKEN)
    end
  end

  test 'unsupported request and changed policy preserve ordinary Rails response' do
    require_sqlite_certification
    with_certification_settings do
      assert_fallback_parity(CERTIFY_HEADER => 'invalid-token')
      assert_fallback_parity(CERTIFY_HEADER => CERTIFY_TOKEN, 'Range' => 'bytes=0-10')
      assert_fallback_parity(CERTIFY_HEADER => CERTIFY_TOKEN, 'Cookie' => 'synthetic=session')

      role = Role.anonymous
      role.update_column(:time_entries_visibility, 'own')
      assert_fallback_parity(CERTIFY_HEADER => CERTIFY_TOKEN)
      role.update_column(:time_entries_visibility, 'all')

      Redmine::Plugin.stubs(:registered_plugins).returns({synthetic: Object.new})
      assert_fallback_parity(CERTIFY_HEADER => CERTIFY_TOKEN)
    end
  end

  test 'an additional hook listener prevents approval without changing the response' do
    require_sqlite_certification
    with_certification_settings do
      TimeEntry.delete_all
      listeners = Redmine::Hook.listeners
      Redmine::Hook.stubs(:listeners).returns(listeners + [Object.new])
      baseline_queries = selected_time_entry_queries do
        get '/time_entries.json'
      end
      expected = response_fingerprint
      candidate_queries = selected_time_entry_queries do
        get '/time_entries.json', headers: {CERTIFY_HEADER => CERTIFY_TOKEN}
      end
      assert_equal expected, response_fingerprint
      assert_not_equal 'approved', response.headers[CERTIFY_HEADER]
      assert_equal 2, baseline_queries.length
      assert_equal baseline_queries, candidate_queries
    end
  end

  test 'non SQLite adapters retain the Rails response' do
    with_certification_settings do
      %w[PostgreSQL Mysql2].each do |adapter|
        ActiveRecord::Base.connection.stubs(:adapter_name).returns(adapter)
        assert_fallback_parity(CERTIFY_HEADER => CERTIFY_TOKEN)
      end
    end
  end

  test 'the front forwarded envelope can certify but extra forwarded headers stay on Rails' do
    require_sqlite_certification
    with_certification_settings do
      TimeEntry.delete_all
      TimeEntryCustomField.delete_all
      headers = {
        CERTIFY_HEADER => CERTIFY_TOKEN,
        'Host' => 'redmine.example.test:39473',
        'X-Forwarded-For' => '203.0.113.9',
        'X-Forwarded-Host' => 'redmine.example.test:39473',
        'X-Forwarded-Port' => '39473',
        'X-Forwarded-Proto' => 'https'
      }
      get '/time_entries.json', headers: headers
      assert_response :no_content
      assert_equal 'approved', response.headers[CERTIFY_HEADER]

      get '/time_entries.json', headers: headers.merge('X-Forwarded-Prefix' => '/synthetic')
      assert_response :ok
      assert_nil response.headers[CERTIFY_HEADER]

      get '/time_entries.json', headers: headers.merge('Authorization' => 'Bearer synthetic')
      assert_not_equal 'approved', response.headers[CERTIFY_HEADER]
    end
  end

  test 'real non SQLite adapters keep marked time entries on Rails' do
    skip 'SQLite certification is tested separately' if ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    with_settings(rest_api_enabled: '1', login_required: '0', user_format: 'firstname_lastname') do
      get '/time_entries.json'
      assert_response :ok
      get '/time_entries.json'
      assert_response :ok
      expected = response_fingerprint

      get '/time_entries.json', headers: {CERTIFY_HEADER => CERTIFY_TOKEN}
      assert_response :ok
      assert_equal expected, response_fingerprint
      assert_nil response.headers[CERTIFY_HEADER]
    end
  end

  test 'duplicate time tracking module prevents an unverifiable approval' do
    require_sqlite_certification
    with_certification_settings do
      TimeEntry.delete_all
      TimeEntryCustomField.delete_all
      create_simple_entry(1)
      EnabledModule.new(project: Project.find(1), name: 'time_tracking').save!(validate: false)
      assert_fallback_parity(CERTIFY_HEADER => CERTIFY_TOKEN)
    end
  end

  test 'anonymous role fields are restored when the settings block fails' do
    role = Role.unscoped.find_by!(builtin: Role::BUILTIN_ANONYMOUS)
    original = role_raw_fields(role.id)
    assert_raises(RuntimeError) do
      with_certification_settings do
        role.reload.update_columns(permissions: [], time_entries_visibility: 'own')
        raise 'synthetic test failure'
      end
    end
    assert_equal original, role_raw_fields(role.id)
  end

  private

  def create_simple_entry(day)
    entry = TimeEntry.create!(
      project: Project.find(1), issue: nil, user: User.find(2), author: User.find(1),
      activity: TimeEntryActivity.find(9), hours: 1.5,
      spent_on: Date.new(2026, 12, day), comments: 'Work'
    )
    entry.update_columns(created_on: Time.utc(2026, 12, day),
                         updated_on: Time.utc(2026, 12, day, 1))
    entry
  end

  def require_sqlite_certification
    skip 'The time-entry index certification uses SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
  end

  def with_certification_settings(&)
    original_role = Role.unscoped.find_by(builtin: Role::BUILTIN_ANONYMOUS)
    role = original_role || Role.anonymous
    original_permissions = role.read_attribute_before_type_cast(:permissions)
    original_visibility = role.read_attribute_before_type_cast(:time_entries_visibility)
    begin
      role.add_permission!(:view_time_entries) unless role.has_permission?(:view_time_entries)
      role.update_column(:time_entries_visibility, 'all')
      with_settings(rest_api_enabled: '1', login_required: '0', user_format: 'firstname_lastname', &)
    ensure
      if original_role
        connection = Role.connection
        connection.exec_update(
          "UPDATE roles SET permissions = #{connection.quote(original_permissions)}, " \
          "time_entries_visibility = #{connection.quote(original_visibility)} WHERE id = #{role.id}"
        )
      elsif role&.persisted?
        role.delete
      end
    end
  end

  def role_raw_fields(role_id)
    Role.connection.select_one(
      "SELECT permissions, time_entries_visibility FROM roles WHERE id = #{role_id}"
    )
  end

  def approval_headers
    %w[
      X-Redmine-Python-Time-Entry-Index-IDs X-Redmine-Python-Time-Entry-Index-Count
      X-Redmine-Python-Time-Entry-Index-Anonymous-ID X-Redmine-Python-Time-Entry-Index-Role-ID
      X-Redmine-Python-Time-Entry-Index-Digest
    ].index_with {|name| response.headers[name]}
  end

  def certification_process(approval)
    database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
    database = Rails.root.join(database) unless database.absolute?
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_time_entry_index_shadow import time_entry_index_certified_json
      ids = tuple(int(value) for value in sys.argv[3].split(',') if value)
      sys.stdout.buffer.write(time_entry_index_certified_json(
          Path(sys.argv[2]), ids, int(sys.argv[4]), int(sys.argv[5]),
          int(sys.argv[6]), sys.argv[7]
      ))
    PYTHON
    Open3.capture3(
      {'TZ' => 'UTC', 'PYTHONUTF8' => '1', 'PYTHONDONTWRITEBYTECODE' => '1'},
      '/usr/bin/python3', '-I', '-S', '-c', script,
      Rails.root.join('tools').to_s, database.to_s,
      approval.fetch('X-Redmine-Python-Time-Entry-Index-IDs'),
      approval.fetch('X-Redmine-Python-Time-Entry-Index-Count'),
      approval.fetch('X-Redmine-Python-Time-Entry-Index-Anonymous-ID'),
      approval.fetch('X-Redmine-Python-Time-Entry-Index-Role-ID'),
      approval.fetch('X-Redmine-Python-Time-Entry-Index-Digest')
    )
  end

  def certified_body(approval = approval_headers)
    rendered, errors, status = certification_process(approval)
    assert status.success?, errors
    rendered.b
  end

  def response_fingerprint
    [response.status, response.body.b,
     %w[Content-Type ETag Cache-Control Set-Cookie].index_with {|name| response.headers[name]}]
  end

  def assert_fallback_parity(headers)
    get '/time_entries.json'
    expected = response_fingerprint
    get '/time_entries.json', headers: headers
    assert_equal expected, response_fingerprint
    assert_not_equal 'approved', response.headers[CERTIFY_HEADER]
  end

  def selected_time_entry_queries(&)
    statements = []
    callback = lambda do |*, payload|
      sql = payload[:sql].to_s
      statements << sql if /\ASELECT\b/i.match?(sql) &&
                           /\bFROM\s+["`]?time_entries["`]?\b/i.match?(sql)
    end
    ActiveSupport::Notifications.subscribed(callback, 'sql.active_record', &)
    statements
  end
end
