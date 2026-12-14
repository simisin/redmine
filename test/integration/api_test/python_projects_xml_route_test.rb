# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'digest'
require 'open3'
require 'tempfile'

class Redmine::ApiTest::PythonProjectsXmlRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  OWNER_HEADER = 'X-Redmine-Python-Projects-Xml-Preflight'
  OWNER_TOKEN = 'synthetic-projects-xml-owner-token-2026'
  PUBLIC_HOST = 'redmine.example.test'

  def setup
    super
    keys = %w[REDMINE_PYTHON_FRONT_PROJECTS_XML_OWNER REDMINE_PYTHON_FRONT_PROJECTS_XML_OWNER_TOKEN
              REDMINE_PYTHON_FRONT_PROJECTS_XML_PUBLIC_HOST TZ]
    @saved_env = keys.index_with {|key| ENV[key]}
    ENV['REDMINE_PYTHON_FRONT_PROJECTS_XML_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_PROJECTS_XML_OWNER_TOKEN'] = OWNER_TOKEN
    ENV['REDMINE_PYTHON_FRONT_PROJECTS_XML_PUBLIC_HOST'] = PUBLIC_HOST
    ENV['TZ'] = 'UTC'
    @public_states = Project.where(id: [3, 4, 6]).pluck(:id, :is_public).to_h
    Project.where(id: [3, 4, 6]).update_all(is_public: false)
    @field_ids = CustomField.where(type: 'ProjectCustomField').pluck(:id)
    CustomField.where(id: @field_ids).update_all(type: 'DisabledProjectCustomField')
    @custom_values = CustomValue.where(customized_type: 'Project', customized_id: 1).map(&:attributes)
    CustomValue.where(customized_type: 'Project', customized_id: 1).delete_all
    User.current = nil
  end

  def teardown
    if @public_states
      Project.where(id: @public_states.keys).each do |project|
        project.update_column(:is_public, @public_states.fetch(project.id))
      end
    end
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
      from python_projects_xml_route import projects_xml
      ids = () if sys.argv[3] == '0' else tuple(int(value) for value in sys.argv[3].split(','))
      sys.stdout.buffer.write(projects_xml(Path(sys.argv[2]), expected_ids=ids,
          expected_count=int(sys.argv[4]), expected_digest=sys.argv[5]))
    PYTHON
    rendered, errors, status = Open3.capture3(
      {'TZ' => 'UTC'}, '/usr/bin/python3', '-c', script,
      Rails.root.join('tools').to_s, database,
      response.headers['X-Redmine-Python-Projects-Xml-IDs'],
      response.headers['X-Redmine-Python-Projects-Xml-Count'],
      response.headers['X-Redmine-Python-Projects-Xml-Digest']
    )
    assert status.success?, errors
    rendered.b
  end

  def assert_owned_parity
    get '/projects.xml'
    assert_response :ok
    native_body = response.body.b
    get '/projects.xml', headers: owner_headers
    assert_response :no_content
    assert_equal 'approved', response.headers[OWNER_HEADER]
    assert_equal 'private, no-store', response.headers['Cache-Control']
    assert_empty response.body
    assert_equal native_body, python_body_from_approval
    native_body
  end

  def assert_marked_native_parity
    get '/projects.xml'
    assert_response :ok
    native_body = response.body.b
    native_headers = response.headers.slice('Content-Type', 'Content-Length', 'Cache-Control', 'ETag')

    get '/projects.xml', headers: owner_headers
    assert_response :ok
    assert_nil response.headers[OWNER_HEADER]
    assert_nil response.headers['X-Redmine-Python-Projects-Xml-Digest']
    assert_equal native_body, response.body.b
    assert_equal native_headers,
                 response.headers.slice('Content-Type', 'Content-Length', 'Cache-Control', 'ETag')
    native_body
  end

  test 'anonymous public project XML has exact Python bytes' do
    skip 'The Python projects XML owner supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    with_settings(rest_api_enabled: '1', login_required: '0') do
      project = Project.find(1)
      original = project.attributes.slice('name', 'description', 'homepage')
      begin
        project.update_columns(name: 'A & < 海 😀', description: nil, homepage: '')
        assert_owned_parity
      ensure
        project.update_columns(original)
      end
    end
  end

  test 'empty and twenty five project XML pages have exact Python bytes' do
    skip 'The Python projects XML owner supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    with_settings(rest_api_enabled: '1', login_required: '0') do
      project = Project.find(1)
      begin
        project.update_column(:is_public, false)
        assert_equal 0, assert_owned_parity.scan('<project>').length
        project.update_column(:is_public, true)
        rows = (100..123).map do |id|
          {id: id, name: "Project #{id}", identifier: "project-#{id}",
           description: '', homepage: '', status: Project::STATUS_ACTIVE,
           is_public: true, inherit_members: false, lft: id * 2, rgt: id * 2 + 1,
           created_on: Time.utc(2020, 1, 1), updated_on: Time.utc(2020, 2, 2)}
        end
        Project.insert_all!(rows)
        assert_equal 25, assert_owned_parity.scan('<project>').length
      ensure
        Project.where(id: 100..123).delete_all
        project.update_column(:is_public, true)
      end
    end
  end

  test 'headers query changes and unsupported default columns fail closed' do
    with_settings(rest_api_enabled: '1', login_required: '0') do
      [
        owner_headers.merge('Cookie' => 'synthetic-session'),
        owner_headers.merge('If-None-Match' => '"old"'),
        owner_headers.merge('X-Redmine-Nometa' => '1'),
        owner_headers.merge('X-Forwarded-User' => 'synthetic-user')
      ].each do |headers|
        get '/projects.xml', headers: headers
        assert_nil response.headers[OWNER_HEADER]
      end
      get '/projects.xml?include=trackers', headers: owner_headers
      assert_nil response.headers[OWNER_HEADER]
      %w[parent_id last_activity_date].each do |column|
        with_settings(project_list_defaults: {'column_names' => %w[name identifier short_description] + [column]}) do
          get '/projects.xml', headers: owner_headers
          assert_response :ok
          assert_nil response.headers[OWNER_HEADER]
        end
      end
      field_id = @field_ids.first
      CustomField.where(id: field_id).update_all(type: 'ProjectCustomField')
      begin
        with_settings(project_list_defaults: {'column_names' => %w[name identifier short_description] + ["cf_#{field_id}"]}) do
          get '/projects.xml', headers: owner_headers
          assert_response :ok
          assert_nil response.headers[OWNER_HEADER]
        end
      ensure
        CustomField.where(id: field_id).update_all(type: 'DisabledProjectCustomField')
      end
    end
  end

  test 'approved project XML does not enter activity or association preload branches' do
    skip 'The Python projects XML owner supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    with_settings(rest_api_enabled: '1', login_required: '0') do
      calls = Hash.new(0)
      trace = TracePoint.new(:call) do |event|
        if event.defined_class == Project.singleton_class && event.method_id == :load_last_activity_date
          calls[:activity] += 1
        elsif event.defined_class == ActiveRecord::Associations::Preloader && event.method_id == :call
          calls[:preload] += 1
        elsif event.defined_class == Project && event.method_id == :visible_custom_field_values
          calls[:custom_values] += 1
        end
      end
      trace.enable {get '/projects.xml', headers: owner_headers}
      assert_response :no_content
      assert_equal 'approved', response.headers[OWNER_HEADER]
      assert_equal 0, calls[:activity]
      assert_equal 0, calls[:preload]
      assert_equal 1, calls[:custom_values]
    end
  end

  test 'custom fields child project and non-SQLite adapters fail closed' do
    with_settings(rest_api_enabled: '1', login_required: '0') do
      CustomField.where(id: @field_ids).update_all(type: 'ProjectCustomField')
      get '/projects.xml', headers: owner_headers
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]
      CustomField.where(id: @field_ids).update_all(type: 'DisabledProjectCustomField')
      project = Project.find(1)
      begin
        project.update_column(:parent_id, 3)
        get '/projects.xml', headers: owner_headers
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
      ensure
        project.update_column(:parent_id, nil)
      end
      %w[PostgreSQL Mysql2 Trilogy].each do |adapter|
        ActiveRecord::Base.connection.stubs(:adapter_name).returns(adapter)
        get '/projects.xml', headers: owner_headers
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
      end
    end
  end

  test 'anonymous group membership and runtime ACL drift fail closed' do
    with_settings(rest_api_enabled: '1', login_required: '0') do
      membership = Member.create!(:project_id => 1, :principal => Group.anonymous, :role_ids => [1])
      begin
        get '/projects.xml', headers: owner_headers
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
      ensure
        membership.destroy!
      end

      Project.stubs(:allowed_to_condition).returns('1=1')
      get '/projects.xml', headers: owner_headers
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]
    end
  end

  test 'lower customizable methods retain core owner and source' do
    with_settings(rest_api_enabled: '1', login_required: '0') do
      mixin = Redmine::Acts::Customizable::InstanceMethods
      [:custom_field_values, :available_custom_fields].each do |name|
        assert_not Project.method_defined?(name, false)
        Project.send(:define_method, name) {[]}
        begin
          assert_marked_native_parity
        ensure
          Project.send(:remove_method, name)
        end

        original = mixin.instance_method(name)
        mixin.send(:define_method, name) {[]}
        begin
          assert_marked_native_parity
        ensure
          mixin.send(:define_method, name, original)
        end
        assert_equal original.source_location, mixin.instance_method(name).source_location
      end
    end
  end

  test 'selected project bound methods reject singleton drift' do
    guard = Redmine::ProjectsXmlOwnerGuard
    [:visible_custom_field_values, :custom_field_values, :available_custom_fields].each do |name|
      project = Project.find(1)
      assert guard.selected_project_custom_fields_current?(project)
      project.define_singleton_method(name) {[]}
      assert_not guard.selected_project_custom_fields_current?(project)
    end
  end

  test 'native custom field canary rejects a non-Array result' do
    skip 'The Python projects XML owner supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    with_settings(rest_api_enabled: '1', login_required: '0') do
      nonarray = Object.new
      nonarray.define_singleton_method(:each) {nil}
      nonarray.define_singleton_method(:empty?) {true}
      canary_calls = 0
      nonarray.define_singleton_method(:instance_of?) do |_klass|
        canary_calls += 1
        false
      end
      Project.any_instance.stubs(:visible_custom_field_values).returns(nonarray)
      Redmine::ProjectsXmlOwnerGuard.stubs(:current?).returns(true)
      Redmine::ProjectsXmlOwnerGuard.stubs(:selected_project_custom_fields_current?).returns(true)
      assert_same nonarray, Project.find(1).visible_custom_field_values
      assert_equal 1, assert_marked_native_parity.scan('<project>').length
      assert_equal 1, canary_calls
    end
  end

  test 'changed mixin bytes in a disposable copy fail closed' do
    with_settings(rest_api_enabled: '1', login_required: '0') do
      source = Rails.root.join('lib/plugins/acts_as_customizable/lib/acts_as_customizable.rb').to_s
      Tempfile.create(['customizable-drift', '.rb']) do |copy|
        copy.binmode
        copy.write(File.binread(source))
        copy.write("\n# synthetic source drift\n")
        copy.flush
        original = Digest::SHA256.method(:file)
        had_own_file = Digest::SHA256.singleton_class.method_defined?(:file, false)
        Digest::SHA256.define_singleton_method(:file) do |path|
          original.call(path.to_s == source ? copy.path : path)
        end
        begin
          assert_marked_native_parity
        ensure
          if had_own_file
            Digest::SHA256.define_singleton_method(:file, original)
          else
            Digest::SHA256.singleton_class.send(:remove_method, :file)
          end
        end
      end
    end
  end

  test 'marked SQL monitor allows only exact read-only schema introspection' do
    controller = ProjectsController.new
    controller.stubs(:projects_xml_marked?).returns(true)
    tables = %w[users roles settings queries projects members member_roles custom_fields custom_values]
    allowed = ['SELECT 1'] + tables.map {|table| %(PRAGMA table_xinfo("#{table}"))}
    rejected = [
      'PRAGMA user_version', 'PRAGMA table_xinfo(projects)',
      "PRAGMA table_xinfo('projects')", 'PRAGMA table_xinfo("projects\')',
      'PRAGMA table_xinfo("projects"); DELETE FROM projects',
      'SELECT 1; DELETE FROM projects', 'SELECT 1 -- injected',
      'UPDATE projects SET name = \'changed\'',
      'INSERT INTO projects DEFAULT VALUES', 'DELETE FROM projects',
      'BEGIN IMMEDIATE', 'COMMIT'
    ]
    allowed.each do |sql|
      controller.send(:track_python_projects_xml_sql) do
        ActiveSupport::Notifications.instrument('sql.active_record', :sql => sql)
      end
      assert_equal false, controller.instance_variable_get(:@python_projects_xml_sql_wrote), sql
    end
    rejected.each do |sql|
      controller.send(:track_python_projects_xml_sql) do
        ActiveSupport::Notifications.instrument('sql.active_record', :sql => sql)
      end
      assert_equal true, controller.instance_variable_get(:@python_projects_xml_sql_wrote), sql
    end
  end

  test 'actual non-SQLite adapter uses one native XML response' do
    skip 'This case requires PostgreSQL, MySQL2, or Trilogy' if
      ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    with_settings(rest_api_enabled: '1', login_required: '0') do
      get '/projects.xml', headers: owner_headers.except(OWNER_HEADER)
      assert_response :ok
      native_body = response.body.b
      native_headers = response.headers.slice('Content-Type', 'Content-Length', 'Cache-Control', 'ETag')
      get '/projects.xml', headers: owner_headers
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]
      assert_nil response.headers['X-Redmine-Python-Projects-Xml-Digest']
      assert_equal native_body, response.body.b
      assert_equal native_headers,
                   response.headers.slice('Content-Type', 'Content-Length', 'Cache-Control', 'ETag')
    end
  end

  test 'custom defaults and loaded plugins retain native XML' do
    with_settings(rest_api_enabled: '1', login_required: '0') do
      Redmine::Plugin.stubs(:registered_plugins).returns({synthetic: Object.new})
      get '/projects.xml', headers: owner_headers
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]
    end
  end
end
