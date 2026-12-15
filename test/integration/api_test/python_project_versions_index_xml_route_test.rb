# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'

class Redmine::ApiTest::PythonProjectVersionsIndexXmlRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  EXPECTED_HOOK_CLASSES = [Redmine::Hook::ViewListener,
                           Redmine::PluginCompatibility::MegaCalendarIssueGuard::HeadHook].freeze
  OWNER_HEADER = 'X-Redmine-Python-Project-Versions-Index-Xml-Preflight'
  OWNER_TOKEN = 'synthetic-project-versions-xml-token-2026'
  PUBLIC_HOST = 'redmine.example.test'

  def setup
    super
    keys = %w[REDMINE_PYTHON_FRONT_PROJECT_VERSIONS_INDEX_XML_OWNER
              REDMINE_PYTHON_FRONT_PROJECT_VERSIONS_INDEX_XML_OWNER_TOKEN
              REDMINE_PYTHON_FRONT_PROJECT_VERSIONS_INDEX_XML_PUBLIC_HOST TZ]
    @saved_env = keys.index_with {|key| ENV[key]}
    ENV['REDMINE_PYTHON_FRONT_PROJECT_VERSIONS_INDEX_XML_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_PROJECT_VERSIONS_INDEX_XML_OWNER_TOKEN'] = OWNER_TOKEN
    ENV['REDMINE_PYTHON_FRONT_PROJECT_VERSIONS_INDEX_XML_PUBLIC_HOST'] = PUBLIC_HOST
    ENV['TZ'] = 'UTC'
    User.current = nil
    Redmine::PluginLoader.stubs(:directories).returns([])
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    @hook_classes = Redmine::Hook.listeners.map(&:class)
    Redmine::Hook.clear_listeners
    EXPECTED_HOOK_CLASSES.each do |klass|
      Redmine::Hook.add_listener(klass)
    end

    @anonymous = User.anonymous
    @role = Role.anonymous
    @role_permissions = @role.permissions_before_type_cast
    @role.add_permission!(:view_issues) unless @role.allowed_to?(:view_issues)
    @sharing = Version.where.not(:sharing => 'none').pluck(:id, :sharing)
    Version.where(:id => @sharing.map(&:first)).update_all(:sharing => 'none')
    @project = Project.create!(:name => 'Versions XML parity',
                               :identifier => 'versions-xml-parity',
                               :is_public => true, :status => Project::STATUS_ACTIVE)
    @project.enabled_module_names = ['issue_tracking']
    @project.save!
    @version_ids = []
  end

  def teardown
    Version.where(:id => @version_ids).delete_all if @version_ids
    @project&.destroy!
    @sharing&.each {|id, sharing| Version.where(:id => id).update_all(:sharing => sharing)}
    @role&.update_column(:permissions, @role_permissions) if @role_permissions
    Redmine::Hook.clear_listeners
    @hook_classes&.each {|klass| Redmine::Hook.add_listener(klass)}
    @saved_env&.each {|key, value| value.nil? ? ENV.delete(key) : ENV[key] = value}
    User.current = nil
    super
  end

  def route
    "/projects/#{@project.identifier}/versions.xml"
  end

  def rack_request(path = route, marked: true, extra_headers: {})
    User.current = nil
    env = Rack::MockRequest.env_for("https://#{PUBLIC_HOST}#{path}", :method => 'GET')
    env.delete('HTTP_COOKIE')
    headers = {
      'Accept-Encoding' => 'identity', 'Host' => PUBLIC_HOST,
      'X-Forwarded-For' => '127.0.0.1', 'X-Forwarded-Host' => PUBLIC_HOST,
      'X-Forwarded-Port' => '443', 'X-Forwarded-Proto' => 'https'
    }
    headers[OWNER_HEADER] = OWNER_TOKEN if marked
    headers.merge!(extra_headers)
    headers.each do |name, value|
      env["HTTP_#{name.upcase.tr('-', '_')}"] = value unless name == 'Host'
    end
    env['HTTP_HOST'] = headers['Host']
    status, response_headers, chunks = Rails.application.call(env)
    body = +''
    chunks.each {|chunk| body << chunk}
    chunks.close if chunks.respond_to?(:close)
    [status, response_headers, body.b]
  end

  def header(headers, name)
    headers.find {|key, _value| key.casecmp?(name)}&.last
  end

  def add_versions(count)
    initial_count = @version_ids.length
    maximum_id = Version.maximum(:id).to_i
    rows = (0...count).map do |offset|
      number = initial_count + offset
      id = maximum_id + offset + 1
      @version_ids << id
      {id: id, project_id: @project.id, name: "Release #{number + 1}",
       description: "Roadmap & <item #{number + 1}>",
       status: 'open', sharing: 'none',
       effective_date: Date.new(2024, 2, 1) + number,
       wiki_page_title: number.zero? ? '' : nil,
       created_on: Time.utc(2024, 1, 1, 0, 0, number),
       updated_on: Time.utc(2024, 1, 1, 0, 0, number)}
    end
    Version.insert_all!(rows) unless rows.empty?
  end

  def python_body_from_approval(headers)
    database = File.expand_path(ActiveRecord::Base.connection_db_config.database, Rails.root)
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_project_versions_index_xml_route import project_versions_index_xml
      sys.stdout.buffer.write(project_versions_index_xml(
          Path(sys.argv[2]), project_id=int(sys.argv[3]),
          project_identifier=sys.argv[4], expected_digest=sys.argv[5],
          expected_host=sys.argv[6]))
    PYTHON
    rendered, errors, status = Open3.capture3(
      {'TZ' => 'UTC'}, '/usr/bin/python3', '-c', script,
      Rails.root.join('tools').to_s, database,
      header(headers, 'X-Redmine-Python-Project-Versions-Index-Xml-Project-ID'),
      @project.identifier,
      header(headers, 'X-Redmine-Python-Project-Versions-Index-Xml-Digest'),
      PUBLIC_HOST
    )
    assert status.success?, errors
    rendered.b
  end

  test 'zero one and twenty five rows match native XML byte for byte' do
    skip 'The Versions XML owner supports SQLite only' unless
      ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    with_settings(:rest_api_enabled => '1', :login_required => '0') do
      [0, 1, 25].each do |count|
        add_versions(count - @version_ids.length)
        native_status, _native_headers, native = rack_request(marked: false)
        assert_equal 200, native_status
        status, headers, body = rack_request
        assert_equal 204, status
        assert_equal 'approved', header(headers, OWNER_HEADER)
        assert_empty body
        assert_equal native, python_body_from_approval(headers)
      end
    end
  end

  test 'header presence and policy drift use ordinary Rails' do
    with_settings(:rest_api_enabled => '1', :login_required => '0') do
      [{'Cookie' => ''}, {'X-Redmine-Nometa' => ''},
       {'Authorization' => 'Basic synthetic'},
       {'If-None-Match' => '"synthetic"'}].each do |extra_headers|
        status, headers, = rack_request(extra_headers: extra_headers)
        assert_equal 200, status
        assert_nil header(headers, OWNER_HEADER)
      end
      status, headers, = rack_request("#{route}?nometa=1")
      assert_equal 200, status
      assert_nil header(headers, OWNER_HEADER)
    end
    with_settings(:rest_api_enabled => '1', :login_required => '1') do
      status, headers, = rack_request
      assert_nil header(headers, OWNER_HEADER)
      assert_includes [200, 401, 403], status
    end
  end

  test 'missing persisted builtins halt the marked request before native auth' do
    with_settings(:rest_api_enabled => '1', :login_required => '0') do
      @role.update_column(:builtin, 0)
      status, headers, body = rack_request
      assert_equal 204, status
      assert_nil header(headers, OWNER_HEADER)
      assert_empty body
      @role.update_column(:builtin, Role::BUILTIN_ANONYMOUS)

      @anonymous.update_column(:lastname, 'Missing')
      status, headers, body = rack_request
      assert_equal 204, status
      assert_nil header(headers, OWNER_HEADER)
      assert_empty body
    ensure
      @role.update_column(:builtin, Role::BUILTIN_ANONYMOUS)
      @anonymous.update_column(:lastname, 'Anonymous')
    end
  end

  test 'runtime approval helper drift denies ownership' do
    with_settings(:rest_api_enabled => '1', :login_required => '0') do
      [:python_project_versions_index_xml_digest,
       :python_project_versions_index_xml_text?].each do |name|
        original = VersionsController.instance_method(name)
        begin
          VersionsController.send(:define_method, name) {|*| 'synthetic override'}
          VersionsController.send(:private, name)
          status, headers, = rack_request
          assert_equal 200, status
          assert_nil header(headers, OWNER_HEADER)
        ensure
          VersionsController.send(:define_method, name, original)
          VersionsController.send(:private, name)
        end
      end
    end
  end

  test 'runtime guard override denies ownership' do
    with_settings(:rest_api_enabled => '1', :login_required => '0') do
      Redmine::ProjectVersionsIndexXmlOwnerGuard.stubs(:current?).returns(true)
      status, headers, = rack_request
      assert_equal 200, status
      assert_nil header(headers, OWNER_HEADER)
    end
  end

  test 'plugins stay on the ordinary route with the owner disabled' do
    ENV['REDMINE_PYTHON_FRONT_PROJECT_VERSIONS_INDEX_XML_OWNER'] = '0'
    Redmine::Plugin.stubs(:registered_plugins).returns({synthetic: Object.new})
    with_settings(:rest_api_enabled => '1', :login_required => '0') do
      status, headers, = rack_request
      assert_equal 200, status
      assert_nil header(headers, OWNER_HEADER)
    end
  end
end
