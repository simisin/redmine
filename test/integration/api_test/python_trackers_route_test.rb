# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'
require 'pathname'

class Redmine::ApiTest::PythonTrackersRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false
  OWNER_HEADER = 'X-Redmine-Python-Trackers-Json-Preflight'
  OWNER_TOKEN = 'synthetic-trackers-token-with-no-production-use'
  PUBLIC_HOST = 'www.example.com'

  def setup
    super
    @saved_env = %w[
      REDMINE_PYTHON_FRONT_TRACKERS_OWNER
      REDMINE_PYTHON_FRONT_TRACKERS_OWNER_TOKEN
      REDMINE_PYTHON_FRONT_TRACKERS_PUBLIC_HOST TZ
    ].index_with {|name| ENV[name]}
    ENV['REDMINE_PYTHON_FRONT_TRACKERS_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_TRACKERS_OWNER_TOKEN'] = OWNER_TOKEN
    ENV['REDMINE_PYTHON_FRONT_TRACKERS_PUBLIC_HOST'] = PUBLIC_HOST
    ENV['TZ'] = 'UTC'
    @previous_login_required = Setting.login_required
    @previous_rest_api_enabled = Setting.rest_api_enabled
    Setting.login_required = '0'
    Setting.rest_api_enabled = '1'
    User.anonymous
    Tracker.sorted.preload(:default_status).to_a
    User.current = nil
  end

  def teardown
    Setting.login_required = @previous_login_required if @previous_login_required
    Setting.rest_api_enabled = @previous_rest_api_enabled if @previous_rest_api_enabled
    @saved_env&.each {|key, value| value.nil? ? ENV.delete(key) : ENV[key] = value}
    User.current = nil
    super
  end

  test 'an extra hook prevents tracker approval' do
    require_sqlite_candidate
    approved_response
    Redmine::Hook.stubs(:listeners).returns([Object.new])
    get '/trackers.json', headers: front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
    assert_includes response.body, 'trackers'
  end

  test 'anonymous tracker JSON matches the Python read-only candidate' do
    require_sqlite_candidate
    get '/trackers.json'
    assert_response :success
    assert_python_trackers_candidate_matches
  end

  test 'API-key tracker JSON matches the Python read-only candidate' do
    require_sqlite_candidate
    token = Token.create!(:user => User.find(1), :action => 'api')
    get '/trackers.json', :headers => {'X-Redmine-API-Key' => token.value}
    assert_response :success
    assert_python_trackers_candidate_matches
  ensure
    token&.destroy
  end

  test 'invalid API key follows anonymous access when login is optional' do
    require_sqlite_candidate
    get '/trackers.json', :headers => {'X-Redmine-API-Key' => 'invalid'}
    assert_response :success
    assert_python_trackers_candidate_matches
  end

  test 'changed tracker fields and ordering match the Python candidate' do
    require_sqlite_candidate
    bits = Tracker::CORE_FIELDS.each_with_index.sum do |field, index|
      %w[assigned_to_id due_date].include?(field) ? 0 : (1 << index)
    end
    Tracker.find(2).update_columns(
      :name => 'Updated feature', :description => 'Unicode: 日本語',
      :default_status_id => 3, :fields_bits => bits, :position => 0
    )
    get '/trackers.json'
    assert_response :success
    trackers = response.parsed_body.fetch('trackers')
    assert_equal 2, trackers.first.fetch('id')
    assert_equal %w[assigned_to_id due_date], trackers.first.fetch('enabled_standard_fields')
    assert_python_trackers_candidate_matches
  end

  test 'missing default status follows the Rails omission' do
    require_sqlite_candidate
    Tracker.find(2).update_columns(:default_status_id => nil)
    get '/trackers.json'
    assert_response :success
    tracker = response.parsed_body.fetch('trackers').find {|item| item.fetch('id') == 2}
    assert_not tracker.key?('default_status')
    assert_python_trackers_candidate_matches
  end

  test 'login-required anonymous tracker JSON is denied before comparison' do
    Setting.login_required = '1'
    get '/trackers.json'
    assert_response :unauthorized
  end

  test 'invalid API key follows Rails denial when login is required' do
    Setting.login_required = '1'
    get '/trackers.json', :headers => {'X-Redmine-API-Key' => 'invalid'}
    assert_response :unauthorized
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
    2.times do
      get '/trackers.json', headers: front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
    end
    assert_response :no_content
    assert_equal 'approved', response.headers[OWNER_HEADER]
    assert_equal Tracker.count.to_s, response.headers['X-Redmine-Python-Trackers-Json-Count']
    assert_empty response.body
  end

  def python_body_from_approval
    database = File.expand_path(ActiveRecord::Base.connection_db_config.database, Rails.root)
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_trackers_route import tracker_approved_json
      sys.stdout.buffer.write(tracker_approved_json(
          Path(sys.argv[2]), expected_anonymous_id=int(sys.argv[3]),
          expected_count=int(sys.argv[4]), expected_digest=sys.argv[5]))
    PYTHON
    rendered, errors, status = Open3.capture3(
      {'TZ' => 'UTC', 'PYTHONDONTWRITEBYTECODE' => '1'}, '/usr/bin/python3', '-I', '-S', '-c', script,
      Rails.root.join('tools').to_s, database,
      response.headers['X-Redmine-Python-Trackers-Json-Anonymous-ID'],
      response.headers['X-Redmine-Python-Trackers-Json-Count'],
      response.headers['X-Redmine-Python-Trackers-Json-Digest']
    )
    assert status.success?, errors
    rendered.b
  end

  test 'approved anonymous tracker JSON matches exact Rails bytes and native headers' do
    require_sqlite_candidate
    get '/trackers.json', headers: front_headers
    assert_response :success
    ordinary_body = response.body.b
    assert_equal 'application/json; charset=utf-8', response.headers['Content-Type']
    assert_equal 'max-age=0, private, must-revalidate', response.headers['Cache-Control']
    assert_equal %(W/"#{Digest::SHA256.hexdigest(ordinary_body)[0, 32]}"), response.headers['ETag']

    approved_response
    assert_equal ordinary_body, python_body_from_approval
  end

  test 'approved empty tracker JSON matches exact Rails bytes' do
    require_sqlite_candidate
    Tracker.delete_all
    get '/trackers.json', headers: front_headers
    assert_response :success
    ordinary_body = response.body.b
    assert_equal '{"trackers":[]}'.b, ordinary_body
    approved_response
    assert_equal ordinary_body, python_body_from_approval
  end

  test 'default status and core fields match the JSON Builder' do
    require_sqlite_candidate
    tracker = Tracker.find(2)
    status = IssueStatus.find(1)
    original_tracker = [tracker.name, tracker.description, tracker.fields_bits, tracker.default_status_id]
    original_status = status.name
    bits = (1 << Tracker::CORE_FIELDS.length) - 1 - 1
    status.update_columns(name: 'Ready & <B>')
    tracker.update_columns(name: '日本語 & <Bug>', description: '', fields_bits: bits,
                           default_status_id: status.id)
    get '/trackers.json', headers: front_headers
    assert_response :success
    ordinary_body = response.body.b
    assert_includes ordinary_body, '"default_status":{"id":1,"name":"Ready \u0026 \u003cB\u003e"}'.b
    assert_includes ordinary_body, '"description":"","enabled_standard_fields":["assigned_to_id"]'.b
    approved_response
    assert_equal ordinary_body, python_body_from_approval
  ensure
    if original_tracker
      tracker&.update_columns(name: original_tracker[0], description: original_tracker[1],
                              fields_bits: original_tracker[2], default_status_id: original_tracker[3])
    end
    status&.update_columns(name: original_status) if original_status
  end

  test 'credential plugin nometa and unsupported data preserve Rails JSON' do
    require_sqlite_candidate
    base = front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
    token = Token.create!(user: User.find(1), action: 'api')
    get '/trackers.json', headers: base.merge('X-Redmine-API-Key' => token.value)
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
    get '/trackers.json', headers: base.merge('X-Redmine-API-Key' => 'invalid')
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
    get '/trackers.json', headers: base.merge('X-Redmine-Nometa' => '1')
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
    Redmine::Plugin.stubs(:registered_plugins).returns({synthetic: Object.new})
    get '/trackers.json', headers: base
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    Redmine::PluginLoader.stubs(:directories).returns([Object.new])
    get '/trackers.json', headers: base
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
    Redmine::PluginLoader.stubs(:directories).returns([])
    tracker = Tracker.find(2)
    original = [tracker.name, tracker.description, tracker.default_status_id]
    tracker.update_columns(description: nil, default_status_id: 99)
    get '/trackers.json', headers: base
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
    tracker.update_columns(default_status_id: 1, name: "A\u0000B")
    get '/trackers.json', headers: base
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
  ensure
    token&.destroy
    if original
      tracker&.update_columns(name: original[0], description: original[1],
                              default_status_id: original[2])
    end
  end

  test 'conditional and query requests stay on ordinary Rails' do
    require_sqlite_candidate
    base = front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
    get '/trackers.json', headers: base.merge('If-None-Match' => '"test"')
    assert_nil response.headers[OWNER_HEADER]
    get '/trackers.json?unused=1', headers: base
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
    get '/trackers.json', headers: base.merge('Accept-Encoding' => 'gzip')
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
  end

  test 'tracker JSON guard rejects middleware and callback drift' do
    get '/trackers.json', headers: front_headers
    controller = @integration_session.controller
    assert Redmine::TrackerJsonOwnerGuard.current?(controller)
    Rails.application.middleware.stubs(:to_a).returns([])
    assert_not Redmine::TrackerJsonOwnerGuard.current?(controller)
  end

  test 'tracker JSON guard rejects JSON encoder source drift' do
    get '/trackers.json', headers: front_headers
    controller = @integration_session.controller
    assert Redmine::TrackerJsonOwnerGuard.current?(controller)
    source = File.join(Gem.loaded_specs.fetch('activesupport').full_gem_path,
                       'lib/active_support/json/encoding.rb')
    original = Digest::SHA256.method(:file)
    changed = Struct.new(:hexdigest).new('0' * 64)
    Digest::SHA256.define_singleton_method(:file) do |path|
      path.to_s == source ? changed : original.call(path)
    end
    assert_not Redmine::TrackerJsonOwnerGuard.current?(controller)
  ensure
    Digest::SHA256.define_singleton_method(:file, original) if original
  end

  test 'non-nil project refuses an otherwise eligible JSON approval' do
    require_sqlite_candidate
    get '/trackers.json', headers: front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
    assert_response :no_content
    controller = @integration_session.controller
    controller.stubs(:head).returns(nil)
    assert controller.send(:python_tracker_json_preflight?)
    controller.instance_variable_set(:@project, Project.find(1))
    assert_not controller.send(:python_tracker_json_preflight?)
  end

  test 'Python renders the core tracker JSON with Rails property order and escaping' do
    require_sqlite_candidate
    tracker = Tracker.find(2)
    original_name = tracker.name
    original_description = tracker.description
    tracker.update_columns(:name => '日本語 "Ready"', :description => "A & <B> \u2028 \u2029")
    get '/trackers.json'
    assert_response :success
    assert_python_trackers_candidate_matches(:independent => true)
  ensure
    tracker&.update_columns(:name => original_name, :description => original_description)
  end

  test 'Python omits a missing default status like Rails' do
    require_sqlite_candidate
    Tracker.find(2).update_columns(:default_status_id => nil)
    get '/trackers.json'
    assert_response :success
    assert_python_trackers_candidate_matches(:independent => true)
  end

  private

  def require_sqlite_candidate
    skip 'The tracker candidate supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
  end

  def assert_python_trackers_candidate_matches(independent: false)
    trackers = response.parsed_body.fetch('trackers')
    assert_kind_of Array, trackers
    assert_equal Tracker.count, trackers.length

    database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
    database = Rails.root.join(database) unless database.absolute?
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_trackers_route import trackers_json, trackers_json_with_oracle
      sys.stdout.buffer.write(
        trackers_json(Path(sys.argv[2])) if sys.argv[3] == 'independent'
        else trackers_json_with_oracle(Path(sys.argv[2]), sys.stdin.buffer.read())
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

    assert status.success?, "Python tracker candidate failed (exit #{status.exitstatus})"
    assert response.body == candidate, 'Python tracker JSON differs from Rails bytes'
  end
end
