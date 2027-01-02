# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'

class Redmine::ApiTest::PythonRolesXmlRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  OWNER_HEADER = 'X-Redmine-Python-Roles-Xml-Preflight'
  OWNER_TOKEN = 'synthetic-roles-xml-token-with-no-production-use'
  PUBLIC_HOST = 'www.example.com'

  def setup
    super
    @saved_env = %w[
      REDMINE_PYTHON_FRONT_ROLES_JSON_OWNER
      REDMINE_PYTHON_FRONT_ROLES_JSON_OWNER_TOKEN
      REDMINE_PYTHON_FRONT_ROLES_JSON_PUBLIC_HOST
      REDMINE_PYTHON_FRONT_ROLES_XML_OWNER
      REDMINE_PYTHON_FRONT_ROLES_XML_OWNER_TOKEN
      REDMINE_PYTHON_FRONT_ROLES_XML_PUBLIC_HOST TZ
    ].index_with {|name| ENV[name]}
    ENV['REDMINE_PYTHON_FRONT_ROLES_XML_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_ROLES_XML_OWNER_TOKEN'] = OWNER_TOKEN
    ENV['REDMINE_PYTHON_FRONT_ROLES_XML_PUBLIC_HOST'] = PUBLIC_HOST
    ENV['TZ'] = 'UTC'
    @previous_login_required = Setting.login_required
    @previous_rest_api_enabled = Setting.rest_api_enabled
    Setting.login_required = '0'
    Setting.rest_api_enabled = '1'
    User.anonymous
    Role.givable.to_a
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

  def approval
    get '/roles.xml', headers: front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
    assert_response :no_content
    assert_equal 'approved', response.headers[OWNER_HEADER]
    assert_equal 'private, no-store', response.headers['Cache-Control']
    assert_empty response.body
  end

  def python_body_from_approval
    database = File.expand_path(ActiveRecord::Base.connection_db_config.database, Rails.root)
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_roles_xml_route import roles_xml
      sys.stdout.buffer.write(roles_xml(
          Path(sys.argv[2]), expected_anonymous_id=int(sys.argv[3]),
          expected_count=int(sys.argv[4]), expected_digest=sys.argv[5]))
    PYTHON
    rendered, errors, status = Open3.capture3(
      {'TZ' => 'UTC', 'PYTHONDONTWRITEBYTECODE' => '1'}, '/usr/bin/python3', '-I', '-S', '-c', script,
      Rails.root.join('tools').to_s, database,
      response.headers['X-Redmine-Python-Roles-Xml-Anonymous-ID'],
      response.headers['X-Redmine-Python-Roles-Xml-Count'],
      response.headers['X-Redmine-Python-Roles-Xml-Digest']
    )
    assert status.success?, errors
    rendered.b
  end

  test 'anonymous JSON requires the exact format, token and a single marker' do
    require_sqlite
    ENV['REDMINE_PYTHON_FRONT_ROLES_JSON_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_ROLES_JSON_OWNER_TOKEN'] = 'j' * 64
    ENV['REDMINE_PYTHON_FRONT_ROLES_JSON_PUBLIC_HOST'] = PUBLIC_HOST
    marker = OWNER_HEADER.sub('-Xml-', '-Json-')
    get '/roles.json', headers: front_headers
    assert_response :success
    native = response.body
    get '/roles.json', headers: front_headers.merge(marker => 'j' * 64)
    assert_response :no_content
    assert_equal 'approved', response.headers[marker]
    assert_equal 'private, no-store', response.headers['Cache-Control']
    assert_empty response.body
    [
      {OWNER_HEADER => OWNER_TOKEN},
      {marker => OWNER_TOKEN},
      {marker => 'j' * 64, OWNER_HEADER => OWNER_TOKEN},
      {marker => 'j' * 64, 'Cookie' => 'fixture=1'}
    ].each do |extra|
      get '/roles.json', headers: front_headers.merge(extra)
      assert_response :success
      assert_nil response.headers[marker]
      assert_equal native, response.body
    end
  end

  test 'anonymous fixture roles match native XML bytes and headers' do
    require_sqlite
    get '/roles.xml', headers: front_headers
    assert_response :success
    ordinary = response.body.b
    assert_equal 'application/xml; charset=utf-8', response.headers['Content-Type']
    assert_equal 'max-age=0, private, must-revalidate', response.headers['Cache-Control']
    assert_equal %(W/"#{Digest::SHA256.hexdigest(ordinary)[0, 32]}"), response.headers['ETag']
    assert_equal [1, 2, 3], Role.givable.ids
    approval
    assert_equal ordinary, python_body_from_approval
  end

  test 'empty roles and escaped Unicode match Rails' do
    require_sqlite
    role = Role.find(2)
    previous_name = role.read_attribute(:name)
    begin
      role.update_columns(name: '日本語 & <Role> "quoted" Ω 😀')
      get '/roles.xml', headers: front_headers
      ordinary = response.body.b
      assert_includes ordinary, '日本語 &amp; &lt;Role&gt; "quoted" Ω 😀'.b
      approval
      assert_equal ordinary, python_body_from_approval
    ensure
      role.update_columns(name: previous_name)
    end

    original = Role.givable.pluck(:id, :builtin)
    begin
      Role.where(id: original.map(&:first)).update_all(builtin: 99)
      get '/roles.xml', headers: front_headers
      ordinary = response.body.b
      assert_equal '<?xml version="1.0" encoding="UTF-8"?><roles type="array"></roles>'.b, ordinary
      approval
      assert_equal ordinary, python_body_from_approval
    ensure
      original.each {|id, builtin| Role.where(id: id).update_all(builtin: builtin)}
    end
  end

  test 'plugin credentials conditional request and malformed names stay on Rails' do
    require_sqlite
    base = front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
    [
      {'Accept-Encoding' => 'gzip'},
      {'X-Redmine-API-Key' => 'invalid'},
      {'If-None-Match' => '"stale"'}
    ].each do |changes|
      get '/roles.xml', headers: base.merge(changes)
      assert_nil response.headers[OWNER_HEADER]
    end
    Redmine::Plugin.stubs(:registered_plugins).returns({synthetic: Object.new})
    get '/roles.xml', headers: base
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
    Redmine::Plugin.stubs(:registered_plugins).returns({})

    role = Role.find(2)
    previous_name = role.read_attribute(:name)
    begin
      role.update_columns(name: "legacy \u0080")
      get '/roles.xml', headers: base
      assert_response :success
      assert_nil response.headers[OWNER_HEADER]
    ensure
      role.update_columns(name: previous_name)
    end
  end

  test '256 roles are approved and 257 roles fall back to Rails' do
    require_sqlite
    assert_equal 3, Role.givable.count
    ids = (1..254).map {|number| 100_000 + number}
    Role.insert_all!(ids.take(253).each_with_index.map do |id, index|
      {id: id, name: "Synthetic role #{index}", builtin: 0, position: index + 4}
    end)
    assert_equal 256, Role.givable.count
    approval
    assert_equal 256, response.headers['X-Redmine-Python-Roles-Xml-Count'].to_i
    assert_equal 256, python_body_from_approval.scan('<role>').size

    Role.insert_all!([{id: ids.last, name: 'One beyond limit', builtin: 0, position: 257}])
    get '/roles.xml', headers: front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
  ensure
    Role.where(id: ids).delete_all if ids
  end

  test 'escaped role lists beyond the Python byte limit stay on Rails' do
    require_sqlite
    ids = (1..60).map {|number| 100_000 + number}
    Role.insert_all!(ids.each_with_index.map do |id, index|
      {id: id, name: "#{index}#{'&' * 240}", builtin: 0, position: index + 4}
    end)
    ENV['REDMINE_PYTHON_FRONT_ROLES_JSON_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_ROLES_JSON_OWNER_TOKEN'] = 'j' * 64
    ENV['REDMINE_PYTHON_FRONT_ROLES_JSON_PUBLIC_HOST'] = PUBLIC_HOST
    cases = [['xml', OWNER_HEADER, OWNER_TOKEN], ['json', OWNER_HEADER.sub('-Xml-', '-Json-'), 'j' * 64]]
    cases.each do |fmt, marker, token|
      path = "/roles.#{fmt}"
      get path, headers: front_headers
      assert_response :success
      native = response.body
      assert_operator native.bytesize, :>, 65_536
      get path, headers: front_headers.merge(marker => token)
      assert_response :success
      assert_nil response.headers[marker]
      assert_equal native, response.body
    end
  ensure
    Role.where(id: ids).delete_all if ids
  end

  test 'recorded SQL write blocks approval' do
    require_sqlite
    approval
    controller = @integration_session.controller
    controller.stubs(:head).returns(nil)
    controller.instance_variable_set(:@python_roles_xml_sql_wrote, true)
    assert_not controller.send(:python_roles_xml_preflight?)
  end

  test 'guard rejects callback and source drift' do
    require_sqlite
    controller = RolesController.new
    assert Redmine::RolesXmlOwnerGuard.current?(controller)
    callbacks = RolesController._process_action_callbacks.to_a
    added = Object.new
    added.define_singleton_method(:kind) {:after}
    added.define_singleton_method(:filter) {:synthetic_write}
    RolesController.stubs(:_process_action_callbacks).returns(callbacks + [added])
    assert_not Redmine::RolesXmlOwnerGuard.current?(controller)
    RolesController.stubs(:_process_action_callbacks).returns(callbacks)
    assert Redmine::RolesXmlOwnerGuard.current?(controller)

    original = Digest::SHA256.method(:file)
    target = Rails.root.join('app/controllers/roles_controller.rb').to_s
    Digest::SHA256.define_singleton_method(:file) do |path|
      path.to_s == target ? Struct.new(:hexdigest).new('0' * 64) : original.call(path)
    end
    assert_not Redmine::RolesXmlOwnerGuard.current?(controller)
  ensure
    Digest::SHA256.define_singleton_method(:file, original) if original
  end

  test 'guard rejects changed givable scope method' do
    require_sqlite
    controller = RolesController.new
    assert Redmine::RolesXmlOwnerGuard.current?(controller)
    Role.stubs(:givable).returns(Role.none)
    assert_not Redmine::RolesXmlOwnerGuard.current?(controller)
  end

  test 'non-SQLite adapter remains Rails owned' do
    skip 'The roles XML owner supports SQLite only' if ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    get '/roles.xml', headers: front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
  end

  private

  def require_sqlite
    skip 'The roles XML owner supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
  end
end
