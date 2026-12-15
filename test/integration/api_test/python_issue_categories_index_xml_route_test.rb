# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'

class Redmine::ApiTest::PythonIssueCategoriesIndexXmlRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  OWNER_HEADER = 'X-Redmine-Python-Issue-Categories-Index-Xml-Preflight'
  OWNER_TOKEN = 'synthetic-issue-categories-index-xml-token-2026'
  DETAIL_HEADER = 'X-Redmine-Python-Issue-Category-Detail-Xml-Preflight'
  DETAIL_TOKEN = 'synthetic-issue-category-detail-xml-token-2026'
  PUBLIC_HOST = 'redmine.example.test'
  EXPECTED_HOOK_CLASSES = [Redmine::Hook::ViewListener,
                           Redmine::PluginCompatibility::MegaCalendarIssueGuard::HeadHook].freeze

  def setup
    super
    keys = %w[REDMINE_PYTHON_FRONT_ISSUE_CATEGORIES_INDEX_XML_OWNER
              REDMINE_PYTHON_FRONT_ISSUE_CATEGORIES_INDEX_XML_OWNER_TOKEN
              REDMINE_PYTHON_FRONT_ISSUE_CATEGORIES_INDEX_XML_PUBLIC_HOST
              REDMINE_PYTHON_FRONT_ISSUE_CATEGORY_DETAIL_XML_OWNER
              REDMINE_PYTHON_FRONT_ISSUE_CATEGORY_DETAIL_XML_OWNER_TOKEN
              REDMINE_PYTHON_FRONT_ISSUE_CATEGORY_DETAIL_XML_PUBLIC_HOST TZ]
    @saved_env = keys.index_with {|key| ENV[key]}
    ENV['REDMINE_PYTHON_FRONT_ISSUE_CATEGORIES_INDEX_XML_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_ISSUE_CATEGORIES_INDEX_XML_OWNER_TOKEN'] = OWNER_TOKEN
    ENV['REDMINE_PYTHON_FRONT_ISSUE_CATEGORIES_INDEX_XML_PUBLIC_HOST'] = PUBLIC_HOST
    ENV['REDMINE_PYTHON_FRONT_ISSUE_CATEGORY_DETAIL_XML_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_ISSUE_CATEGORY_DETAIL_XML_OWNER_TOKEN'] = DETAIL_TOKEN
    ENV['REDMINE_PYTHON_FRONT_ISSUE_CATEGORY_DETAIL_XML_PUBLIC_HOST'] = PUBLIC_HOST
    ENV['TZ'] = 'UTC'
    User.current = nil
    User.anonymous
    Redmine::PluginLoader.stubs(:directories).returns([])
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    @hook_classes = Redmine::Hook.listeners.map(&:class)
    Redmine::Hook.clear_listeners
    EXPECTED_HOOK_CLASSES.each {|klass| Redmine::Hook.add_listener(klass)}
    @first = IssueCategory.find(1)
    @second = IssueCategory.find(2)
    @project = Project.find(1)
    @original_assignment = @first.assigned_to_id
    @first.update_columns(:assigned_to_id => nil)
  end

  def teardown
    @first&.update_columns(:assigned_to_id => @original_assignment)
    Redmine::Hook.clear_listeners
    @hook_classes&.each {|klass| Redmine::Hook.add_listener(klass)}
    @saved_env&.each {|key, value| value.nil? ? ENV.delete(key) : ENV[key] = value}
    User.current = nil
    super
  end

  def rack_request(path = '/projects/1/issue_categories.xml', marked: true, extra_headers: {})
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

  def python_body_from_approval(headers)
    database = File.expand_path(ActiveRecord::Base.connection_db_config.database, Rails.root)
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_issue_categories_index_xml_route import issue_categories_index_xml
      sys.stdout.buffer.write(issue_categories_index_xml(
          Path(sys.argv[2]), project_id=int(sys.argv[3]),
          anonymous_id=int(sys.argv[4]), expected_digest=sys.argv[5]))
    PYTHON
    rendered, errors, status = Open3.capture3(
      {'TZ' => 'UTC'}, '/usr/bin/python3', '-I', '-S', '-c', script,
      Rails.root.join('tools').to_s, database,
      header(headers, 'X-Redmine-Python-Issue-Categories-Index-Xml-Project-ID'),
      header(headers, 'X-Redmine-Python-Issue-Categories-Index-Xml-Anonymous-ID'),
      header(headers, 'X-Redmine-Python-Issue-Categories-Index-Xml-Digest')
    )
    assert status.success?, errors
    rendered.b
  end

  def assert_owned_parity
    native_status, _native_headers, native = rack_request(marked: false)
    assert_equal 200, native_status
    status, headers, body = rack_request
    assert_equal 204, status
    assert_equal 'approved', header(headers, OWNER_HEADER)
    assert_equal 'private, no-store', header(headers, 'Cache-Control')
    assert_empty body
    assert_equal native, python_body_from_approval(headers)
  end

  test 'index and detail approvals retain native XML byte parity' do
    skip 'The index XML owner supports SQLite only' unless
      ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    with_settings(:rest_api_enabled => '1', :login_required => '0') do
      assert_owned_parity
      status, headers, = rack_request('/issue_categories/2.xml', marked: false,
                                      extra_headers: {DETAIL_HEADER => DETAIL_TOKEN})
      assert_equal 204, status
      assert_equal 'approved', header(headers, DETAIL_HEADER)

      first_name = @first.name
      second_name = @second.name
      project_name = @project.name
      begin
        @first.update_columns(:name => 'A & <B>')
        @second.update_columns(:name => '東京 <β>')
        @project.update_columns(:name => '雪 & Ω')
        assert_owned_parity
        @first.update_columns(:project_id => 3)
        assert_owned_parity
        @second.update_columns(:project_id => 3)
        assert_owned_parity
      ensure
        @first.update_columns(:name => first_name, :project_id => 1)
        @second.update_columns(:name => second_name, :project_id => 1)
        @project.update_columns(:name => project_name)
      end
    end
  end

  test 'plugins credentials and assigned categories stay on Rails' do
    with_settings(:rest_api_enabled => '1', :login_required => '0') do
      [{'Authorization' => 'Basic synthetic'}, {'X-Redmine-API-Key' => 'a' * 40},
       {'Cookie' => ''}, {'X-Redmine-Nometa' => ''},
       {'Accept-Encoding' => 'gzip'}, {'If-None-Match' => '"synthetic"'}].each do |extra|
        _status, headers, = rack_request(extra_headers: extra)
        assert_nil header(headers, OWNER_HEADER)
      end
      _status, headers, = rack_request('/projects/1/issue_categories.xml?unused=1')
      assert_nil header(headers, OWNER_HEADER)
      Redmine::PluginLoader.stubs(:directories).returns(['synthetic-plugin'])
      _status, headers, = rack_request
      assert_nil header(headers, OWNER_HEADER)
      Redmine::PluginLoader.stubs(:directories).returns([])
      Redmine::Plugin.stubs(:registered_plugins).returns({'synthetic' => Object.new})
      _status, headers, = rack_request
      assert_nil header(headers, OWNER_HEADER)
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      @first.update_columns(:assigned_to_id => 2)
      _status, headers, = rack_request
      assert_nil header(headers, OWNER_HEADER)
    end
  end

  test 'non SQLite and changed project policy keep Rails' do
    with_settings(:rest_api_enabled => '1', :login_required => '0') do
      %w[PostgreSQL Mysql2 Trilogy].each do |adapter|
        ActiveRecord::Base.connection.stubs(:adapter_name).returns(adapter)
        status, headers, = rack_request
        assert_equal 200, status
        assert_nil header(headers, OWNER_HEADER)
      end
      ActiveRecord::Base.connection.unstub(:adapter_name)
      original = @project.is_public
      begin
        @project.update_columns(:is_public => false)
        _status, headers, = rack_request
        assert_nil header(headers, OWNER_HEADER)
      ensure
        @project.update_columns(:is_public => original)
      end
    end
  end

  test 'anonymous permission and issue module changes keep Rails' do
    with_settings(:rest_api_enabled => '1', :login_required => '0') do
      role = Role.find_by(:builtin => Role::BUILTIN_ANONYMOUS)
      original_permissions = role.read_attribute_before_type_cast(:permissions)
      module_row = EnabledModule.find_by!(:project_id => @project.id,
                                          :name => 'issue_tracking')
      begin
        role.update_columns(:permissions => '--- []\n')
        _status, headers, = rack_request
        assert_nil header(headers, OWNER_HEADER)
        role.update_columns(:permissions => original_permissions)

        module_row.update_columns(:name => 'unsupported_tracking')
        _status, headers, = rack_request
        assert_nil header(headers, OWNER_HEADER)
      ensure
        role.update_columns(:permissions => original_permissions)
        module_row.update_columns(:name => 'issue_tracking')
      end
    end
  end

  test 'inherited guard drift returns native Rails' do
    with_settings(:rest_api_enabled => '1', :login_required => '0') do
      source = 'lib/redmine/issue_category_detail_xml_owner_guard.rb'
      target = Rails.root.join(source).to_s
      original = Digest::SHA256.method(:file)
      assert_equal original.call(target).hexdigest,
                   Redmine::IssueCategoriesIndexXmlOwnerGuard::SOURCE_SHA256.fetch(source)
      changed = Struct.new(:hexdigest).new(nil)
      stub = Digest::SHA256.stubs(:file)
      stub.with do |path|
        changed.hexdigest = path.to_s == target ? '0' * 64 : original.call(path).hexdigest
        true
      end
      stub.returns(changed)
      status, headers, = rack_request
      assert_equal 200, status
      assert_nil header(headers, OWNER_HEADER)
    ensure
      Digest::SHA256.unstub(:file)
    end
  end

  test 'view context api metadata override returns native Rails' do
    with_settings(:rest_api_enabled => '1', :login_required => '0') do
      view_class = IssueCategoriesController.view_context_class
      had_direct_method = view_class.method_defined?(:api_meta, false)
      original_method = view_class.instance_method(:api_meta) if had_direct_method
      begin
        view_class.class_eval {define_method(:api_meta) {|_options| nil}}
        native_status, _native_headers, native_body = rack_request(marked: false)
        assert_equal 200, native_status
        assert_not_includes native_body, 'total_count'

        status, headers, body = rack_request
        assert_equal 200, status
        assert_nil header(headers, OWNER_HEADER)
        assert_equal native_body, body
      ensure
        if had_direct_method
          view_class.class_eval {define_method(:api_meta, original_method)}
        else
          view_class.class_eval {remove_method(:api_meta)}
        end
      end
    end
  end

  test 'application helper api metadata override returns native Rails' do
    with_settings(:rest_api_enabled => '1', :login_required => '0') do
      original_method = ApplicationHelper.instance_method(:api_meta)
      begin
        ApplicationHelper.module_eval {define_method(:api_meta) {|_options| nil}}
        native_status, _native_headers, native_body = rack_request(marked: false)
        assert_equal 200, native_status
        assert_not_includes native_body, 'total_count'

        status, headers, body = rack_request
        assert_equal 200, status
        assert_nil header(headers, OWNER_HEADER)
        assert_equal native_body, body
      ensure
        ApplicationHelper.module_eval {define_method(:api_meta, original_method)}
      end
      assert_equal original_method.source_location,
                   ApplicationHelper.instance_method(:api_meta).source_location
    end
  end

  test 'conditional view context api metadata override returns native Rails' do
    with_settings(:rest_api_enabled => '1', :login_required => '0') do
      view_class = IssueCategoriesController.view_context_class
      had_direct_method = view_class.method_defined?(:api_meta, false)
      original_method = view_class.instance_method(:api_meta) if had_direct_method
      begin
        view_class.class_eval do
          define_method(:api_meta) do |options|
            options[:total_count] == 1 ? options : nil
          end
        end
        native_status, _native_headers, native_body = rack_request(marked: false)
        assert_equal 200, native_status
        assert_not_includes native_body, 'total_count'

        status, headers, body = rack_request
        assert_equal 200, status
        assert_nil header(headers, OWNER_HEADER)
        assert_equal native_body, body
      ensure
        if had_direct_method
          view_class.class_eval {define_method(:api_meta, original_method)}
        else
          view_class.class_eval {remove_method(:api_meta)}
        end
      end
    end
  end
end
