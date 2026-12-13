# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'
require 'pathname'

class Redmine::ApiTest::PythonTimeEntryActivitiesRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false
  OWNER_HEADER = 'X-Redmine-Python-Time-Entry-Activities-Json-Preflight'
  OWNER_TOKEN = 'synthetic-activities-token-with-no-production-use'
  PUBLIC_HOST = 'www.example.com'

  def setup
    super
    @saved_env = %w[
      REDMINE_PYTHON_FRONT_TIME_ENTRY_ACTIVITIES_OWNER
      REDMINE_PYTHON_FRONT_TIME_ENTRY_ACTIVITIES_OWNER_TOKEN
      REDMINE_PYTHON_FRONT_TIME_ENTRY_ACTIVITIES_PUBLIC_HOST TZ
    ].index_with {|name| ENV[name]}
    ENV['REDMINE_PYTHON_FRONT_TIME_ENTRY_ACTIVITIES_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_TIME_ENTRY_ACTIVITIES_OWNER_TOKEN'] = OWNER_TOKEN
    ENV['REDMINE_PYTHON_FRONT_TIME_ENTRY_ACTIVITIES_PUBLIC_HOST'] = PUBLIC_HOST
    ENV['TZ'] = 'UTC'
    @previous_login_required = Setting.login_required
    @previous_rest_api_enabled = Setting.rest_api_enabled
    Setting.login_required = '0'
    Setting.rest_api_enabled = '1'
    @saved_activity_custom_fields = TimeEntryActivityCustomField.all.map(&:attributes)
    TimeEntryActivityCustomField.delete_all
    User.anonymous
    TimeEntryActivity.shared.sorted.to_a
    User.current = nil
  end

  def teardown
    if @saved_activity_custom_fields
      TimeEntryActivityCustomField.delete_all
      TimeEntryActivityCustomField.insert_all!(@saved_activity_custom_fields) if @saved_activity_custom_fields.any?
    end
    Setting.login_required = @previous_login_required
    Setting.rest_api_enabled = @previous_rest_api_enabled
    @saved_env&.each {|key, value| value.nil? ? ENV.delete(key) : ENV[key] = value}
    User.current = nil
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
    inactive = TimeEntryActivity.find(14)
    project_specific = TimeEntryActivity.find(9)
    previous_position = inactive.position
    previous_project = project_specific.project_id
    inactive.update_columns(:position => 0)
    project_specific.update_columns(:project_id => 1)
    field = TimeEntryActivityCustomField.generate!(:field_format => 'string')
    inactive.custom_field_values = {field.id.to_s => 'Rails-owned value'}
    inactive.save!

    get '/enumerations/time_entry_activities.json'
    assert_response :success
    activities = response.parsed_body.fetch('time_entry_activities')
    assert_equal 14, activities.first.fetch('id')
    assert_equal false, activities.first.fetch('active')
    assert_not activities.any? {|item| item.fetch('id') == 9}
    assert_equal 'Rails-owned value', activities.first.fetch('custom_fields').first.fetch('value')
    assert_python_time_entry_activities_candidate_matches
  ensure
    inactive&.update_columns(:position => previous_position) if previous_position
    project_specific&.update_columns(:project_id => previous_project) if project_specific
    field&.destroy
  end

  test 'only the stored time-entry activity default flag is serialized' do
    require_sqlite_candidate
    get '/enumerations/time_entry_activities.json'
    assert_response :success
    activities = response.parsed_body.fetch('time_entry_activities')
    assert_equal [9, 10, 11, 14], activities.map {|activity| activity.fetch('id')}
    assert_equal [false, true, false, false], activities.map {|activity| activity.fetch('is_default')}
    assert_equal 10, TimeEntryActivity.default.id

    TimeEntryActivity.where(id: 10).update_all(is_default: false)
    get '/enumerations/time_entry_activities.json'
    activities = response.parsed_body.fetch('time_entry_activities')
    assert_equal [false, false, false, false], activities.map {|activity| activity.fetch('is_default')}
    assert_nil TimeEntryActivity.default
    assert_equal false, activities.last.fetch('active')
    ordinary_body = response.body.b
    approved_response
    assert_equal ordinary_body, python_body_from_approval
  ensure
    TimeEntryActivity.where(id: 10).update_all(is_default: true)
  end

  test 'login-required anonymous time-entry activity JSON is denied before comparison' do
    Setting.login_required = '1'
    get '/enumerations/time_entry_activities.json'
    assert_response :unauthorized
  end

  test 'invalid API key follows Rails denial when login is required' do
    Setting.login_required = '1'
    get '/enumerations/time_entry_activities.json', :headers => {'X-Redmine-API-Key' => 'invalid'}
    assert_response :unauthorized
  end

  test 'private approval binds Rails activities to exact Python JSON bytes' do
    require_sqlite_candidate
    get '/enumerations/time_entry_activities.json', :headers => front_headers
    assert_response :success
    ordinary_body = response.body.b
    assert_equal 'application/json; charset=utf-8', response.headers['Content-Type']
    assert_equal 'max-age=0, private, must-revalidate', response.headers['Cache-Control']
    assert_equal %(W/"#{Digest::SHA256.hexdigest(ordinary_body)[0, 32]}"), response.headers['ETag']

    approved_response
    assert_equal ordinary_body, python_body_from_approval
  end

  test 'successful approval completes callbacks without SQL or session writes' do
    require_sqlite_candidate
    approved_response
    writes = []
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      writes << payload[:sql] unless /\ASELECT\b/i.match?(payload[:sql].to_s.lstrip)
    end
    begin
      get '/enumerations/time_entry_activities.json', :headers => front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
    assert_response :no_content
    assert_empty writes
    assert_nil response.headers['Set-Cookie']
    assert_equal false, Redmine::SudoMode.was_used?
  end

  test 'credentials, private fields, plugins, and custom fields stay on Rails' do
    require_sqlite_candidate
    base = front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
    get '/enumerations/time_entry_activities.json', :headers => base.merge('Accept-Encoding' => 'gzip')
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
    get '/enumerations/time_entry_activities.json?unused=1', :headers => base
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
    get '/enumerations/time_entry_activities.json', :headers => base.merge(
      'X-Redmine-Python-Future-Owner-Preflight' => 'forged'
    )
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
    get '/enumerations/time_entry_activities.json', :headers => base.merge('Cookie' => 'synthetic=x')
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]

    field = TimeEntryActivityCustomField.generate!(:field_format => 'string')
    get '/enumerations/time_entry_activities.json', :headers => base
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
    field.destroy
    field = nil

    Redmine::Plugin.stubs(:registered_plugins).returns({:synthetic => Object.new})
    get '/enumerations/time_entry_activities.json', :headers => base
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
  ensure
    field&.destroy
  end

  test 'login requirement and API credentials remain Rails owned' do
    base = front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
    Setting.login_required = '1'
    get '/enumerations/time_entry_activities.json', :headers => base
    assert_response :unauthorized
    Setting.login_required = '0'
    token = Token.create!(:user => User.find(1), :action => 'api')
    get '/enumerations/time_entry_activities.json', :headers => base.merge('X-Redmine-API-Key' => token.value)
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
  ensure
    token&.destroy
  end

  test 'plugin directories keep time-entry activity JSON on Rails' do
    require_sqlite_candidate
    approved_response
    Redmine::PluginLoader.stubs(:directories).returns(['synthetic'])
    assert_marked_rails_fallback
  ensure
    Redmine::PluginLoader.unstub(:directories)
  end

  test 'Python independently renders the core activity JSON bytes' do
    require_sqlite_candidate
    activity = TimeEntryActivity.find(10)
    previous_name = activity.name
    activity.update_columns(:name => "日本語 \"High\" & <level> \u0001\n😀 \u2028 \u2029")
    get '/enumerations/time_entry_activities.json', :headers => front_headers
    assert_response :success
    assert_python_time_entry_activities_candidate_matches(:independent => true)
    ordinary_body = response.body.b
    assert_includes ordinary_body, '\\u0001\\n'.b
    assert_includes ordinary_body, '😀'.b
    approved_response
    assert_equal ordinary_body, python_body_from_approval
  ensure
    activity&.update_columns(:name => previous_name) if previous_name
  end

  test 'changed controller source refuses marked approval' do
    require_sqlite_candidate
    approved_response
    original = Digest::SHA256.method(:file)
    original_owner = original.owner
    original_source = original.source_location
    target = Rails.root.join('app/controllers/enumerations_controller.rb').to_s
    other = Rails.root.join('app/models/enumeration.rb').to_s
    changed = Struct.new(:hexdigest).new('0' * 64)
    stub = Digest::SHA256.stubs(:file)
    stub.with do |path|
      changed.hexdigest = path.to_s == target ? '0' * 64 : original.call(path).hexdigest
      true
    end
    stub.returns(changed)
    assert_equal original.call(other).hexdigest, Digest::SHA256.file(other).hexdigest
    assert_marked_rails_fallback
  ensure
    if original_owner
      Digest::SHA256.unstub(:file)
      assert_equal original_owner, Digest::SHA256.method(:file).owner
      assert_equal original_source, Digest::SHA256.method(:file).source_location
    end
  end

  test 'changed callback inventory refuses marked approval' do
    require_sqlite_candidate
    approved_response
    callbacks = EnumerationsController._process_action_callbacks.to_a
    added = Object.new
    added.define_singleton_method(:kind) {:after}
    added.define_singleton_method(:filter) {:synthetic_write}
    EnumerationsController.stubs(:_process_action_callbacks).returns(callbacks + [added])
    assert_marked_rails_fallback
  ensure
    EnumerationsController.unstub(:_process_action_callbacks)
  end

  test 'changed JSON serializer setting refuses marked approval' do
    require_sqlite_candidate
    approved_response
    ActiveSupport::JSON::Encoding.stubs(:escape_html_entities_in_json).returns(false)
    assert_marked_rails_fallback
  ensure
    ActiveSupport::JSON::Encoding.unstub(:escape_html_entities_in_json)
  end

  test 'changed Rack middleware inventory refuses marked approval' do
    require_sqlite_candidate
    approved_response
    Rails.application.middleware.stubs(:to_a).returns([])
    assert_marked_rails_fallback
  ensure
    Rails.application.middleware.unstub(:to_a)
  end

  private

  def assert_marked_rails_fallback
    get '/enumerations/time_entry_activities.json', :headers => front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
    assert_kind_of Array, response.parsed_body.fetch('time_entry_activities')
  end

  def front_headers
    {
      'Host' => PUBLIC_HOST,
      'Accept-Encoding' => 'identity',
      'X-Forwarded-Proto' => 'https',
      'X-Forwarded-Host' => PUBLIC_HOST,
      'X-Forwarded-Port' => '443',
      'X-Forwarded-For' => '127.0.0.1'
    }
  end

  def approved_response
    2.times {get '/enumerations/time_entry_activities.json', :headers => front_headers.merge(OWNER_HEADER => OWNER_TOKEN)}
    assert_response :no_content
    assert_equal 'approved', response.headers[OWNER_HEADER]
    assert_equal TimeEntryActivity.shared.count.to_s, response.headers['X-Redmine-Python-Time-Entry-Activities-Json-Count']
    assert_equal 'private, no-store', response.headers['Cache-Control']
    assert_empty response.body
  end

  def python_body_from_approval
    database = File.expand_path(ActiveRecord::Base.connection_db_config.database, Rails.root)
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_time_entry_activities_route import time_entry_activities_approved_json
      sys.stdout.buffer.write(time_entry_activities_approved_json(
          Path(sys.argv[2]), expected_anonymous_id=int(sys.argv[3]),
          expected_count=int(sys.argv[4]), expected_digest=sys.argv[5]))
    PYTHON
    rendered, errors, status = Open3.capture3(
      {'TZ' => 'UTC', 'PYTHONDONTWRITEBYTECODE' => '1'}, '/usr/bin/python3', '-I', '-S', '-c', script,
      Rails.root.join('tools').to_s, database,
      response.headers['X-Redmine-Python-Time-Entry-Activities-Json-Anonymous-ID'],
      response.headers['X-Redmine-Python-Time-Entry-Activities-Json-Count'],
      response.headers['X-Redmine-Python-Time-Entry-Activities-Json-Digest']
    )
    assert status.success?, errors
    rendered.b
  end

  def require_sqlite_candidate
    skip 'The time-entry activity candidate supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
  end

  def assert_python_time_entry_activities_candidate_matches(independent: false)
    activities = response.parsed_body.fetch('time_entry_activities')
    assert_kind_of Array, activities
    assert_equal TimeEntryActivity.shared.count, activities.length

    database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
    database = Rails.root.join(database) unless database.absolute?
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_time_entry_activities_route import time_entry_activities_json, time_entry_activities_json_with_oracle
      sys.stdout.buffer.write(
        time_entry_activities_json(Path(sys.argv[2])) if sys.argv[3] == 'independent'
        else time_entry_activities_json_with_oracle(Path(sys.argv[2]), sys.stdin.buffer.read())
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

    assert status.success?, "Python time-entry activity candidate failed (exit #{status.exitstatus})"
    assert response.body == candidate, 'Python time-entry activity JSON differs from Rails bytes'
  end
end
