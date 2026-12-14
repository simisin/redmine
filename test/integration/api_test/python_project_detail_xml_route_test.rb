# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'

class Redmine::ApiTest::PythonProjectDetailXmlRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  OWNER_HEADER = 'X-Redmine-Python-Project-Detail-Xml-Preflight'
  OWNER_TOKEN = 'synthetic-project-detail-xml-token-2026'
  PUBLIC_HOST = 'redmine.example.test'

  def setup
    super
    keys = %w[REDMINE_PYTHON_FRONT_PROJECT_DETAIL_XML_OWNER
              REDMINE_PYTHON_FRONT_PROJECT_DETAIL_XML_OWNER_TOKEN
              REDMINE_PYTHON_FRONT_PROJECT_DETAIL_XML_PUBLIC_HOST TZ]
    @saved_env = keys.index_with {|key| ENV[key]}
    ENV['REDMINE_PYTHON_FRONT_PROJECT_DETAIL_XML_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_PROJECT_DETAIL_XML_OWNER_TOKEN'] = OWNER_TOKEN
    ENV['REDMINE_PYTHON_FRONT_PROJECT_DETAIL_XML_PUBLIC_HOST'] = PUBLIC_HOST
    ENV['TZ'] = 'UTC'
    @field_ids = CustomField.where(type: 'ProjectCustomField').pluck(:id)
    CustomField.where(id: @field_ids).update_all(type: 'DisabledProjectCustomField')
    @custom_values = CustomValue.where(customized_type: 'Project', customized_id: 1).map(&:attributes)
    CustomValue.where(customized_type: 'Project', customized_id: 1).delete_all
    User.current = nil
  end

  def teardown
    CustomField.where(id: @field_ids).update_all(type: 'ProjectCustomField') if @field_ids
    CustomValue.insert_all!(@custom_values) if @custom_values.present?
    @saved_env&.each {|key, value| value.nil? ? ENV.delete(key) : ENV[key] = value}
    User.current = nil
    super
  end

  def owner_headers
    {
      OWNER_HEADER => OWNER_TOKEN,
      'Accept-Encoding' => 'identity',
      'Host' => PUBLIC_HOST,
      'X-Forwarded-For' => '127.0.0.1',
      'X-Forwarded-Host' => PUBLIC_HOST,
      'X-Forwarded-Port' => '443',
      'X-Forwarded-Proto' => 'https'
    }
  end

  def python_body_from_approval
    database = File.expand_path(ActiveRecord::Base.connection_db_config.database, Rails.root)
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_project_detail_xml_route import project_detail_xml
      sys.stdout.buffer.write(project_detail_xml(Path(sys.argv[2]), project_id=int(sys.argv[3]),
          expected_digest=sys.argv[4], expected_host=sys.argv[5]))
    PYTHON
    rendered, errors, status = Open3.capture3(
      {'TZ' => 'UTC'}, '/usr/bin/python3', '-c', script,
      Rails.root.join('tools').to_s, database,
      response.headers['X-Redmine-Python-Project-Detail-Xml-Id'],
      response.headers['X-Redmine-Python-Project-Detail-Xml-Digest'],
      PUBLIC_HOST
    )
    assert status.success?, errors
    rendered.b
  end

  test 'anonymous public project detail has exact XML bytes' do
    skip 'The Python project detail XML owner supports SQLite only' unless
      ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    with_settings(rest_api_enabled: '1', login_required: '0') do
      project = Project.find(1)
      original = project.attributes.slice('name', 'description', 'homepage')
      connection = ActiveRecord::Base.connection
      original_journal_mode = connection.select_value('PRAGMA journal_mode')
      begin
        assert_equal 'delete', connection.select_value('PRAGMA journal_mode=DELETE')
        project.update_columns(name: 'A & < 海 😀', description: nil, homepage: '')
        get '/projects/1.xml'
        assert_response :ok
        native_body = response.body.b
        get '/projects/1.xml', headers: owner_headers
        assert_response :no_content
        assert_equal 'approved', response.headers[OWNER_HEADER]
        assert_empty response.body
        assert_equal native_body, python_body_from_approval
      ensure
        project.update_columns(original)
        connection.execute('PRAGMA journal_mode=WAL') if original_journal_mode == 'wal'
      end
    end
  end

  test 'unsupported requests and project shapes remain native' do
    with_settings(rest_api_enabled: '1', login_required: '0') do
      [owner_headers.merge('Cookie' => 'synthetic-session'),
       owner_headers.merge('If-None-Match' => '"old"'),
       owner_headers.merge('X-Forwarded-User' => 'synthetic-user')].each do |headers|
        get '/projects/1.xml', headers: headers
        assert_nil response.headers[OWNER_HEADER]
      end
      get '/projects/1.xml?include=trackers', headers: owner_headers
      assert_nil response.headers[OWNER_HEADER]
      get '/projects/ecookbook.xml', headers: owner_headers
      assert_nil response.headers[OWNER_HEADER]

      project = Project.find(1)
      begin
        {parent_id: 3, default_version_id: 1, default_assigned_to_id: 2}.each do |field, value|
          project.update_column(field, value)
          get '/projects/1.xml', headers: owner_headers
          assert_nil response.headers[OWNER_HEADER], field.to_s
          project.update_column(field, nil)
        end
        project.update_column(:is_public, false)
        get '/projects/1.xml', headers: owner_headers
        assert_nil response.headers[OWNER_HEADER]
      ensure
        project.update_columns(parent_id: nil, default_version_id: nil,
                               default_assigned_to_id: nil, is_public: true)
      end
      CustomField.where(id: @field_ids).update_all(type: 'ProjectCustomField')
      get '/projects/1.xml', headers: owner_headers
      assert_nil response.headers[OWNER_HEADER]
    end
  end

  test 'plugin and customizable mixin changes fail closed' do
    with_settings(rest_api_enabled: '1', login_required: '0') do
      Redmine::Plugin.stubs(:registered_plugins).returns({synthetic: Object.new})
      get '/projects/1.xml', headers: owner_headers
      assert_nil response.headers[OWNER_HEADER]
    end
  end

  test 'project value override and show callback action drift fail closed' do
    with_settings(rest_api_enabled: '1', login_required: '0') do
      Project.any_instance.stubs(:custom_field_values).returns([])
      get '/projects/1.xml', headers: owner_headers
      assert_nil response.headers[OWNER_HEADER]
    end

    with_settings(rest_api_enabled: '1', login_required: '0') do
      callback = ProjectsController._process_action_callbacks.find do |item|
        item.filter == :guard_python_project_detail_xml_builtins
      end
      filter = callback.instance_variable_get(:@if).first
      original = filter.instance_variable_get(:@actions)
      begin
        filter.instance_variable_set(:@actions, Set['index'])
        get '/projects/1.xml', headers: owner_headers
        assert_nil response.headers[OWNER_HEADER]
      ensure
        filter.instance_variable_set(:@actions, original)
      end
    end
  end

  test 'approved anonymous request has no database write or project usage update' do
    skip 'The Python project detail XML owner supports SQLite only' unless
      ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    with_settings(rest_api_enabled: '1', login_required: '0') do
      sql = []
      usage_calls = 0
      side_effects = []
      subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
        sql << payload[:sql].to_s
      end
      trace = TracePoint.new(:call, :c_call) do |event|
        if event.defined_class == Redmine::ProjectJumpBox && event.method_id == :project_used
          usage_calls += 1
        end
        owner = event.defined_class.to_s
        method = event.method_id
        if File.equal?(event.self) && [:write, :binwrite, :rename, :unlink, :delete, :truncate].include?(method)
          side_effects << :file
        elsif File === event.self && [:write, :syswrite, :truncate].include?(method) # rubocop:disable Style/CaseEquality
          side_effects << :file unless event.self.path&.end_with?('/log/test.log')
        elsif owner.include?('ActiveSupport::Cache') && [:write, :delete, :clear].include?(method)
          side_effects << :cache
        elsif owner.include?('ActiveJob') && [:perform_later, :enqueue, :perform_all_later].include?(method)
          side_effects << :job
        elsif owner.match?(/Net::HTTP|TCPSocket|UDPSocket|Socket/) &&
              [:request, :connect, :connect_nonblock, :send].include?(method)
          side_effects << :network
        elsif owner.match?(/\A(?:#<Class:)?Process/) && [:spawn, :exec, :fork].include?(method)
          side_effects << :process
        end
      end
      begin
        trace.enable {get '/projects/1.xml', headers: owner_headers}
      ensure
        ActiveSupport::Notifications.unsubscribe(subscriber)
      end
      assert_response :no_content
      assert_equal 'approved', response.headers[OWNER_HEADER]
      assert_equal 0, usage_calls
      assert_empty side_effects
      assert_nil response.headers['Set-Cookie']
      assert sql.none? {|statement| /\A\s*(?:INSERT|UPDATE|DELETE|BEGIN|COMMIT|ALTER|CREATE|DROP)\b/i.match?(statement)}, sql.inspect
    end
  end

  test 'marked SQL observer rejects writes and other schema introspection' do
    controller = ProjectsController.new
    controller.stubs(:project_detail_xml_marked?).returns(true)
    tables = %w[users roles settings projects members member_roles custom_fields
                custom_values versions enabled_modules]
    allowed = ['SELECT 1'] + tables.map {|table| %(PRAGMA table_xinfo("#{table}"))}
    rejected = ['PRAGMA user_version', 'PRAGMA table_xinfo(queries)',
                'PRAGMA table_xinfo(projects)', 'SELECT 1; DELETE FROM projects',
                'SELECT 1 -- injected', 'UPDATE projects SET name = \'changed\'']
    allowed.each do |sql|
      controller.send(:track_python_project_detail_xml_sql) do
        ActiveSupport::Notifications.instrument('sql.active_record', :sql => sql)
      end
      assert_equal false, controller.instance_variable_get(:@python_project_detail_xml_sql_wrote), sql
    end
    rejected.each do |sql|
      controller.send(:track_python_project_detail_xml_sql) do
        ActiveSupport::Notifications.instrument('sql.active_record', :sql => sql)
      end
      assert_equal true, controller.instance_variable_get(:@python_project_detail_xml_sql_wrote), sql
    end
  end

  test 'actual non-SQLite adapter remains native' do
    skip 'This case requires PostgreSQL, MySQL2, or Trilogy' if
      ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    with_settings(rest_api_enabled: '1', login_required: '0') do
      get '/projects/1.xml', headers: owner_headers.except(OWNER_HEADER)
      native_body = response.body.b
      native_headers = response.headers.slice('Content-Type', 'Content-Length', 'Cache-Control', 'ETag')
      get '/projects/1.xml', headers: owner_headers
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]
      assert_equal native_body, response.body.b
      assert_equal native_headers,
                   response.headers.slice('Content-Type', 'Content-Length', 'Cache-Control', 'ETag')
    end
  end
end
