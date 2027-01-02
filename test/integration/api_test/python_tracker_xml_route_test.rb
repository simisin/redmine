# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'

class Redmine::ApiTest::PythonTrackerXmlRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  OWNER_HEADER = 'X-Redmine-Python-Trackers-Xml-Preflight'
  OWNER_TOKEN = 'synthetic-tracker-xml-token-123456789'
  PUBLIC_HOST = 'www.example.com'

  def setup
    super
    @saved_env = %w[
      REDMINE_PYTHON_FRONT_TRACKERS_XML_OWNER
      REDMINE_PYTHON_FRONT_TRACKERS_XML_OWNER_TOKEN
      REDMINE_PYTHON_FRONT_TRACKERS_XML_PUBLIC_HOST TZ
    ].index_with {|name| ENV[name]}
    ENV['REDMINE_PYTHON_FRONT_TRACKERS_XML_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_TRACKERS_XML_OWNER_TOKEN'] = OWNER_TOKEN
    ENV['REDMINE_PYTHON_FRONT_TRACKERS_XML_PUBLIC_HOST'] = PUBLIC_HOST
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
      get '/trackers.xml', headers: front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
    end
    assert_response :no_content
    assert_equal 'approved', response.headers[OWNER_HEADER]
    assert_equal Tracker.count.to_s, response.headers['X-Redmine-Python-Trackers-Xml-Count']
    assert_empty response.body
  end

  def python_body_from_approval
    database = File.expand_path(ActiveRecord::Base.connection_db_config.database, Rails.root)
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_tracker_xml_route import tracker_xml
      sys.stdout.buffer.write(tracker_xml(
          Path(sys.argv[2]), expected_anonymous_id=int(sys.argv[3]),
          expected_count=int(sys.argv[4]), expected_digest=sys.argv[5]))
    PYTHON
    rendered, errors, status = Open3.capture3(
      {'TZ' => 'UTC', 'PYTHONDONTWRITEBYTECODE' => '1'}, '/usr/bin/python3', '-I', '-S', '-c', script,
      Rails.root.join('tools').to_s, database,
      response.headers['X-Redmine-Python-Trackers-Xml-Anonymous-ID'],
      response.headers['X-Redmine-Python-Trackers-Xml-Count'],
      response.headers['X-Redmine-Python-Trackers-Xml-Digest']
    )
    assert status.success?, errors
    rendered.b
  end

  test 'an additional listener keeps tracker XML on Rails' do
    require_sqlite
    approved_response
    Redmine::Hook.stubs(:listeners).returns([Object.new])
    get '/trackers.xml', headers: front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
    assert_includes response.body, '<trackers'
  end

  test 'approved anonymous XML matches exact Rails bytes and native headers' do
    require_sqlite
    get '/trackers.xml', headers: front_headers
    assert_response :success
    ordinary_body = response.body.b
    assert_equal 'application/xml; charset=utf-8', response.headers['Content-Type']
    assert_equal 'max-age=0, private, must-revalidate', response.headers['Cache-Control']
    assert_equal %(W/"#{Digest::SHA256.hexdigest(ordinary_body)[0, 32]}"), response.headers['ETag']
    assert_includes ordinary_body, '<enabled_standard_fields type="array">'.b

    approved_response
    assert_equal ordinary_body, python_body_from_approval
  end

  test 'default status attribute and enabled field bytes match Builder' do
    require_sqlite
    tracker = Tracker.find(2)
    status = IssueStatus.find(1)
    original_tracker = [tracker.name, tracker.description, tracker.fields_bits, tracker.default_status_id]
    original_status = status.name
    bits = (1 << Tracker::CORE_FIELDS.length) - 1 - 1
    status.update_columns(name: "Ready \" & <B>\n\r\t")
    tracker.update_columns(name: '日本語 & <Bug>', description: '', fields_bits: bits,
                           default_status_id: status.id)
    get '/trackers.xml', headers: front_headers
    assert_response :success
    ordinary_body = response.body.b
    assert_includes ordinary_body, 'name="Ready &quot; &amp; &lt;B&gt;&#10;&#13;'.b
    assert_includes ordinary_body, '<description></description>'.b
    approved_response
    assert_equal ordinary_body, python_body_from_approval
  ensure
    if original_tracker
      tracker&.update_columns(name: original_tracker[0], description: original_tracker[1],
                              fields_bits: original_tracker[2], default_status_id: original_tracker[3])
    end
    status&.update_columns(name: original_status) if original_status
  end

  test 'plugin credential compression and unsupported XML data stay on Rails' do
    require_sqlite
    base = front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
    get '/trackers.xml', headers: base.merge('Accept-Encoding' => 'gzip')
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
    get '/trackers.xml', headers: base.merge('X-Redmine-API-Key' => 'invalid')
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
    Redmine::Plugin.stubs(:registered_plugins).returns({synthetic: Object.new})
    get '/trackers.xml', headers: base
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    tracker = Tracker.find(2)
    original_name = tracker.name
    original = tracker.description
    original_status = tracker.default_status_id
    tracker.update_columns(description: "legacy \u0080")
    get '/trackers.xml', headers: base
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
    tracker.update_columns(description: nil, default_status_id: 99)
    get '/trackers.xml', headers: base
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
    tracker.update_columns(default_status_id: 1, name: "A\u0000B")
    get '/trackers.xml', headers: base
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
  ensure
    if tracker
      tracker.update_columns(name: original_name, description: original,
                             default_status_id: original_status)
    end
  end

  test 'authenticated API key and query stay on ordinary Rails' do
    require_sqlite
    token = Token.create!(user: User.find(1), action: 'api')
    base = front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
    get '/trackers.xml', headers: base.merge('X-Redmine-API-Key' => token.value)
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
    get '/trackers.xml?unused=1', headers: base
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
  ensure
    token&.destroy
  end

  test 'middleware drift rejects the owner guard' do
    controller = TrackersController.new
    assert Redmine::TrackerXmlOwnerGuard.current?(controller)
    Rails.application.middleware.stubs(:to_a).returns([])
    assert_not Redmine::TrackerXmlOwnerGuard.current?(controller)
  end

  test 'tracker XML middleware profiles accept only their exact Rails environment' do
    guard = Redmine::TrackerXmlOwnerGuard
    test_names = guard::EXPECTED_MIDDLEWARE_NAMES
    production_names = guard::EXPECTED_PRODUCTION_MIDDLEWARE_NAMES
    assert_equal 25, test_names.length
    assert_equal 22, production_names.length
    assert_equal test_names - %w[
      Propshaft::Server ActiveSupport::Cache::Strategy::LocalCache
      ActionDispatch::ActionableExceptions
    ], production_names
    assert guard.middleware_profile_matches?('test', test_names)
    assert guard.middleware_profile_matches?('production', production_names)
    assert_not guard.middleware_profile_matches?('test', production_names)
    assert_not guard.middleware_profile_matches?('production', test_names)
    assert_not guard.middleware_profile_matches?('development', production_names)
    assert_not guard.middleware_profile_matches?('', production_names)
    assert_not guard.middleware_profile_matches?('production', production_names + ['Extra'])
    assert_not guard.middleware_profile_matches?('production', production_names[0...-1])
    assert_not guard.middleware_profile_matches?('production', production_names + [production_names.last])
    reordered = production_names.dup
    reordered[0], reordered[1] = reordered[1], reordered[0]
    assert_not guard.middleware_profile_matches?('production', reordered)
    assert_not guard.middleware_profile_matches?('production', production_names.join(','))
  end

  test 'changed Rack ContentLength source rejects the owner guard' do
    source = File.join(Gem.loaded_specs.fetch('rack').full_gem_path, 'lib/rack/content_length.rb')
    assert_guard_rejects_changed_source(source)
  end

  test 'changed Builder attribute escaping source rejects the owner guard' do
    source = File.join(Gem.loaded_specs.fetch('builder').full_gem_path, 'lib/builder/xmlbase.rb')
    assert_guard_rejects_changed_source(source)
  end

  test 'changed project usage callback source rejects the owner guard' do
    source = Rails.root.join('app/controllers/application_controller.rb').to_s
    assert_guard_rejects_changed_source(source)
  end

  test 'changed Rack ETag args and duplicate middleware reject the owner guard' do
    controller = TrackersController.new
    original = Rails.application.middleware.to_a
    assert Redmine::TrackerXmlOwnerGuard.current?(controller)
    etag = original.find {|middleware| middleware.klass == Rack::ETag}
    changed = Struct.new(:klass, :args, :block).new(Rack::ETag, ['public'], nil)
    Rails.application.middleware.stubs(:to_a).returns(original.map {|item| item == etag ? changed : item})
    assert_not Redmine::TrackerXmlOwnerGuard.current?(controller)
    Rails.application.middleware.stubs(:to_a).returns(original + [etag])
    assert_not Redmine::TrackerXmlOwnerGuard.current?(controller)
  end

  test 'callback drift rejects the owner guard' do
    controller = TrackersController.new
    assert Redmine::TrackerXmlOwnerGuard.current?(controller)
    callbacks = TrackersController._process_action_callbacks.to_a
    added = Object.new
    added.define_singleton_method(:kind) {:after}
    added.define_singleton_method(:filter) {:synthetic_write}
    TrackersController.stubs(:_process_action_callbacks).returns(callbacks + [added])
    assert_not Redmine::TrackerXmlOwnerGuard.current?(controller)
    reordered = callbacks.dup
    after_index = reordered.index {|callback| callback.filter == :record_project_usage}
    reordered.delete_at(after_index)
    reordered.insert(0, callbacks[after_index])
    TrackersController.stubs(:_process_action_callbacks).returns(reordered)
    assert_not Redmine::TrackerXmlOwnerGuard.current?(controller)
  end

  test 'non-nil project refuses an otherwise eligible XML approval' do
    require_sqlite
    get '/trackers.xml', headers: front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
    assert_response :no_content
    controller = @integration_session.controller
    assert_instance_of TrackersController, controller
    controller.stubs(:head).returns(nil)
    assert controller.send(:python_tracker_xml_preflight?)
    controller.instance_variable_set(:@project, Project.find(1))
    assert_not controller.send(:python_tracker_xml_preflight?)
  end

  test 'changed controller source refuses approval' do
    require_sqlite
    original = Digest::SHA256.method(:file)
    changed = Struct.new(:hexdigest).new('0' * 64)
    target = Rails.root.join('app/controllers/trackers_controller.rb').to_s
    Digest::SHA256.define_singleton_method(:file) do |path|
      path.to_s == target ? changed : original.call(path)
    end
    get '/trackers.xml', headers: front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
  ensure
    Digest::SHA256.define_singleton_method(:file, original) if original
  end

  private

  def assert_guard_rejects_changed_source(source)
    controller = TrackersController.new
    assert Redmine::TrackerXmlOwnerGuard.current?(controller)
    original = Digest::SHA256.method(:file)
    changed = Struct.new(:hexdigest).new('0' * 64)
    Digest::SHA256.define_singleton_method(:file) do |path|
      path.to_s == source ? changed : original.call(path)
    end
    assert_not Redmine::TrackerXmlOwnerGuard.current?(controller)
  ensure
    Digest::SHA256.define_singleton_method(:file, original) if original
  end

  def require_sqlite
    skip 'The tracker XML owner supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
  end
end
