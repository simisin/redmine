# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'

class Redmine::ApiTest::PythonRoleDetailXmlRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  TOKEN = 'synthetic-role-detail-xml-token-not-for-production'
  HEADER = 'X-Redmine-Python-Role-Detail-Xml-Preflight'
  HOST = 'www.example.com'

  def setup
    super
    @saved_env = %w[
      REDMINE_PYTHON_FRONT_ROLE_DETAIL_JSON_OWNER
      REDMINE_PYTHON_FRONT_ROLE_DETAIL_JSON_OWNER_TOKEN
      REDMINE_PYTHON_FRONT_ROLE_DETAIL_JSON_PUBLIC_HOST
      REDMINE_PYTHON_FRONT_ROLE_DETAIL_XML_OWNER
      REDMINE_PYTHON_FRONT_ROLE_DETAIL_XML_OWNER_TOKEN
      REDMINE_PYTHON_FRONT_ROLE_DETAIL_XML_PUBLIC_HOST TZ
    ].index_with {|key| ENV[key]}
    ENV['REDMINE_PYTHON_FRONT_ROLE_DETAIL_XML_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_ROLE_DETAIL_XML_OWNER_TOKEN'] = TOKEN
    ENV['REDMINE_PYTHON_FRONT_ROLE_DETAIL_XML_PUBLIC_HOST'] = HOST
    ENV['TZ'] = 'UTC'
    @saved_settings = [Setting.rest_api_enabled, Setting.login_required]
    Setting.rest_api_enabled = '1'
    Setting.login_required = '0'
    User.anonymous
    User.current = nil
  end

  def teardown
    Setting.rest_api_enabled = @saved_settings[0]
    Setting.login_required = @saved_settings[1]
    @saved_env.each {|key, value| value.nil? ? ENV.delete(key) : ENV[key] = value}
    User.current = nil
    super
  end

  def front_headers
    {
      'Host' => HOST, 'Accept-Encoding' => 'identity',
      'X-Forwarded-Proto' => 'https', 'X-Forwarded-Host' => HOST,
      'X-Forwarded-Port' => '443', 'X-Forwarded-For' => '127.0.0.1'
    }
  end

  def approved_xml(id)
    path = "/roles/#{id}.xml"
    get path, headers: front_headers
    assert_response :success
    native = response.body.b
    assert_equal 'application/xml; charset=utf-8', response.headers['Content-Type']
    get path, headers: front_headers.merge(HEADER => TOKEN)
    assert_response :no_content
    assert_equal 'approved', response.headers[HEADER]
    assert_equal 'private, no-store', response.headers['Cache-Control']
    assert_empty response.body
    assert_equal id.to_s, response.headers['X-Redmine-Python-Role-Detail-Xml-Role-ID']
    db = File.expand_path(ActiveRecord::Base.connection_db_config.database, Rails.root)
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_role_detail_xml_route import role_detail_xml
      sys.stdout.buffer.write(role_detail_xml(
          Path(sys.argv[2]), int(sys.argv[3]),
          expected_anonymous_id=int(sys.argv[4]),
          expected_role_id=int(sys.argv[5]), expected_digest=sys.argv[6]))
    PYTHON
    rendered, errors, status = Open3.capture3(
      {'TZ' => 'UTC', 'PYTHONDONTWRITEBYTECODE' => '1'}, '/usr/bin/python3', '-I', '-S', '-c', script,
      Rails.root.join('tools').to_s, db, id.to_s,
      response.headers['X-Redmine-Python-Role-Detail-Xml-Anonymous-ID'],
      response.headers['X-Redmine-Python-Role-Detail-Xml-Role-ID'],
      response.headers['X-Redmine-Python-Role-Detail-Xml-Digest']
    )
    assert status.success?, errors
    assert_equal native, rendered.b
    native
  end

  test 'anonymous JSON requires the exact format, token and a single marker' do
    require_sqlite
    ENV['REDMINE_PYTHON_FRONT_ROLE_DETAIL_JSON_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_ROLE_DETAIL_JSON_OWNER_TOKEN'] = 'j' * 64
    ENV['REDMINE_PYTHON_FRONT_ROLE_DETAIL_JSON_PUBLIC_HOST'] = HOST
    marker = HEADER.sub('-Xml-', '-Json-')
    get '/roles/1.json', headers: front_headers
    assert_response :success
    native = response.body
    get '/roles/1.json', headers: front_headers.merge(marker => 'j' * 64)
    assert_response :no_content
    assert_equal 'approved', response.headers[marker]
    assert_equal 'private, no-store', response.headers['Cache-Control']
    assert_empty response.body
    [
      {HEADER => TOKEN},
      {marker => TOKEN},
      {marker => 'j' * 64, HEADER => TOKEN},
      {marker => 'j' * 64, 'Cookie' => 'fixture=1'}
    ].each do |extra|
      get '/roles/1.json', headers: front_headers.merge(extra)
      assert_response :success
      assert_nil response.headers[marker]
      assert_equal native, response.body
    end
  end

  test 'ordinary roles have exact native XML and approvals' do
    require_sqlite
    assert_includes approved_xml(1), '<permissions type="array"><permission>add_project</permission>'
    assert_includes approved_xml(2), '<issues_visibility>default</issues_visibility>'
  end

  test 'Unicode name and empty permission array preserve Builder bytes' do
    require_sqlite
    role = Role.find(1)
    original_name = role.read_attribute(:name)
    original_permissions = role.read_attribute_before_type_cast(:permissions)
    begin
      role.update_columns(name: '日本語 & <Role> "quoted" Ω 😀')
      assert_includes approved_xml(1), '日本語 &amp; &lt;Role&gt; "quoted" Ω 😀'.b
      role.update_column(:permissions, [])
      assert_includes approved_xml(1), '<permissions type="array"></permissions>'
    ensure
      role.update_columns(name: original_name, permissions: original_permissions)
    end
  end

  test 'builtin missing credentials and unsupported request stay on Rails' do
    require_sqlite
    get '/roles/4.xml', headers: front_headers.merge(HEADER => TOKEN)
    assert_response :success
    assert_nil response.headers[HEADER]
    get '/roles/999999.xml', headers: front_headers.merge(HEADER => TOKEN)
    assert_response :not_found
    get '/roles/1.xml?x=1', headers: front_headers.merge(HEADER => TOKEN)
    assert_response :success
    assert_nil response.headers[HEADER]
    get '/roles/1.xml', headers: front_headers.merge(HEADER => 'wrong')
    assert_response :success
    assert_nil response.headers[HEADER]
    get '/roles/1.xml', headers: front_headers.merge(HEADER => TOKEN, 'Cookie' => 'test=1')
    assert_response :success
    assert_nil response.headers[HEADER]
    get '/roles/1.xml', headers: front_headers.merge(HEADER => TOKEN, 'If-None-Match' => '"old"')
    assert_not_equal 204, response.status
  end

  test 'source and callback drift reject approval' do
    require_sqlite
    get '/roles/1.xml', headers: front_headers.merge(HEADER => TOKEN)
    assert_response :no_content
    Redmine::Plugin.stubs(:registered_plugins).returns({synthetic: Object.new})
    get '/roles/1.xml', headers: front_headers.merge(HEADER => TOKEN)
    assert_response :success
    assert_nil response.headers[HEADER]
  end

  test 'a post-action SQL write and cookie callback cannot approve or replay' do
    require_sqlite
    get '/roles/1.xml', headers: front_headers
    assert_response :success
    native = response.body.b
    observed = 0
    callback = lambda do |controller|
      observed += 1
      Role.where(id: 1).update_all('name = name')
      controller.response.set_cookie('synthetic_callback', value: '1')
    end
    original_callbacks = RolesController._process_action_callbacks
    original_filters = original_callbacks.map {|item| [item.kind, item.filter]}
    RolesController.after_action callback, only: :show
    begin
      get '/roles/1.xml', headers: front_headers.merge(HEADER => TOKEN)
      assert_response :success
      assert_equal native, response.body.b
      assert_nil response.headers[HEADER]
      assert_equal 1, observed
      assert_includes response.headers['Set-Cookie'].to_s, 'synthetic_callback=1'
    ensure
      RolesController._process_action_callbacks = original_callbacks
    end
    assert_equal original_filters,
                 RolesController._process_action_callbacks.map {|item| [item.kind, item.filter]}
  end

  test 'a SQL-writing callback installed between approvals stays on ordinary Rails' do
    verify_between_approvals_callback(write: true)
  end

  test 'a cookie callback installed between approvals stays on ordinary Rails' do
    verify_between_approvals_callback(cookie: true)
  end

  test 'a show method override between approvals rejects ownership' do
    require_sqlite
    get '/roles/1.xml', headers: front_headers.merge(HEADER => TOKEN)
    assert_response :no_content
    original_show = RolesController.instance_method(:show)
    calls = 0
    RolesController.define_method(:show) do
      calls += 1
      original_show.bind_call(self)
    end
    begin
      get '/roles/1.xml', headers: front_headers.merge(HEADER => TOKEN)
      assert_response :success
      assert_nil response.headers[HEADER]
      marked = stable_response
      assert_equal 1, calls
      get '/roles/1.xml', headers: front_headers
      assert_equal marked, stable_response
      assert_equal 2, calls
    ensure
      RolesController.define_method(:show, original_show)
    end
    assert_equal original_show.source_location, RolesController.instance_method(:show).source_location
  end

  test 'middleware inventory drift between approvals rejects ownership' do
    require_sqlite
    get '/roles/1.xml', headers: front_headers.merge(HEADER => TOKEN)
    assert_response :no_content
    original_stack = Rails.application.middleware.to_a
    added = Struct.new(:klass).new(Class.new)
    Rails.application.middleware.stubs(:to_a).returns(original_stack + [added])
    assert_includes Rails.application.middleware.to_a, added
    get '/roles/1.xml', headers: front_headers.merge(HEADER => TOKEN)
    assert_response :success
    assert_nil response.headers[HEADER]
    marked = stable_response
    get '/roles/1.xml', headers: front_headers
    assert_equal marked, stable_response
  end

  private

  def stable_response
    names = %w[
      Content-Type Content-Length Cache-Control ETag Content-Encoding
      Content-Security-Policy Strict-Transport-Security X-Content-Type-Options
      X-Frame-Options Referrer-Policy X-Download-Options
      X-Permitted-Cross-Domain-Policies X-XSS-Protection Set-Cookie Vary
    ]
    [response.status, response.body.b, names.map {|name| [name, response.headers[name]]}]
  end

  def verify_between_approvals_callback(write: false, cookie: false)
    require_sqlite
    get '/roles/1.xml', headers: front_headers.merge(HEADER => TOKEN)
    assert_response :no_content
    observed = 0
    writes = []
    callback = lambda do |controller|
      observed += 1
      Role.where(id: 1).update_all('name = name') if write
      controller.response.set_cookie('synthetic_callback', value: '1') if cookie
    end
    original_callbacks = RolesController._process_action_callbacks
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      writes << payload[:sql] if payload[:sql].to_s.lstrip.match?(/\AUPDATE\s+"?roles"?/i)
    end
    RolesController.after_action callback, only: :show
    begin
      get '/roles/1.xml', headers: front_headers.merge(HEADER => TOKEN)
      assert_response :success
      assert_nil response.headers[HEADER]
      marked = stable_response
      assert_equal 1, observed
      assert_equal(write ? 1 : 0, writes.length)
      assert_includes response.headers['Set-Cookie'].to_s, 'synthetic_callback=1' if cookie
      get '/roles/1.xml', headers: front_headers
      assert_equal marked, stable_response
      assert_equal 2, observed
      assert_equal(write ? 2 : 0, writes.length)
    ensure
      RolesController._process_action_callbacks = original_callbacks
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def require_sqlite
    skip 'The XML owner supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
  end
end
