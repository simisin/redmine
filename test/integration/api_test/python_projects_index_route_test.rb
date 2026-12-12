# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'digest'
require 'open3'

class Redmine::ApiTest::PythonProjectsIndexRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  OWNER_HEADER = 'X-Redmine-Python-Projects-Index-Preflight'
  OWNER_TOKEN = 'synthetic-projects-index-owner-token-2026'

  def setup
    super
    @saved_env = %w[REDMINE_PYTHON_FRONT_PROJECTS_INDEX_OWNER REDMINE_PYTHON_FRONT_PROJECTS_INDEX_OWNER_TOKEN TZ].index_with {|key| ENV[key]}
    ENV['REDMINE_PYTHON_FRONT_PROJECTS_INDEX_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_PROJECTS_INDEX_OWNER_TOKEN'] = OWNER_TOKEN
    ENV['TZ'] = 'UTC'
    Redmine::PluginLoader.stubs(:directories).returns([])
    Redmine::Plugin.stubs(:registered_plugins).returns({})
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
    {OWNER_HEADER => OWNER_TOKEN}
  end

  def python_body_from_approval
    database = File.expand_path(ActiveRecord::Base.connection_db_config.database, Rails.root)
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_projects_index_route import projects_index_json
      ids = () if sys.argv[3] == '0' else tuple(int(value) for value in sys.argv[3].split(','))
      sys.stdout.buffer.write(projects_index_json(Path(sys.argv[2]), expected_ids=ids,
          expected_count=int(sys.argv[4]), expected_digest=sys.argv[5]))
    PYTHON
    rendered, errors, status = Open3.capture3(
      {'TZ' => 'UTC'}, '/usr/bin/python3', '-c', script,
      Rails.root.join('tools').to_s, database,
      response.headers['X-Redmine-Python-Projects-Index-IDs'],
      response.headers['X-Redmine-Python-Projects-Index-Count'],
      response.headers['X-Redmine-Python-Projects-Index-Digest']
    )
    assert status.success?, errors
    rendered.b
  end

  def assert_owned_parity
    get '/projects.json'
    assert_response :ok
    rails_body = response.body.b
    rails_headers = response.headers.slice('Content-Type', 'Content-Length', 'Cache-Control', 'ETag')
    get '/projects.json', headers: owner_headers
    assert_response :no_content
    assert_equal 'approved', response.headers[OWNER_HEADER]
    assert_equal 'no-cache', response.headers['Cache-Control']
    assert_equal rails_body, python_body_from_approval
    assert_equal 'application/json; charset=utf-8', rails_headers['Content-Type']
    assert_equal 'max-age=0, private, must-revalidate', rails_headers['Cache-Control']
    assert_equal %(W/"#{Digest::SHA256.hexdigest(rails_body)[0, 32]}"), rails_headers['ETag']
    assert_equal rails_body.bytesize.to_s, rails_headers['Content-Length']
  end

  test 'zero one and twenty five project pages have exact Python bytes' do
    skip 'The Python projects index owner supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    with_settings(rest_api_enabled: '1', login_required: '0') do
      project = Project.find(1)
      original = project.attributes.slice('name', 'description', 'homepage')
      begin
        project.update_columns(name: 'A & < 海 😀', description: nil, homepage: '')
        assert_owned_parity
        project.update_column(:is_public, false)
        assert_owned_parity
        project.update_column(:is_public, true)
        rows = (100..123).map do |id|
          {id: id, name: "Project #{id}", identifier: "project-#{id}",
           description: '', homepage: '', status: Project::STATUS_ACTIVE,
           is_public: true, inherit_members: false, lft: id * 2, rgt: id * 2 + 1,
           created_on: Time.utc(2020, 1, 1), updated_on: Time.utc(2020, 2, 2)}
        end
        Project.insert_all!(rows)
        assert_owned_parity
      ensure
        Project.where(id: 100..123).delete_all
        project.update_columns(original.merge('is_public' => true))
      end
    end
  end

  test 'credentials query and changed visibility retain Rails responses' do
    with_settings(rest_api_enabled: '1', login_required: '0') do
      get '/projects.json', headers: owner_headers.merge(credentials('admin'))
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]
      get '/projects.json?include=trackers', headers: owner_headers
      assert_nil response.headers[OWNER_HEADER]
      get '/projects.json', headers: owner_headers.merge('If-None-Match' => '"old"')
      assert_nil response.headers[OWNER_HEADER]
      get '/projects.json', headers: owner_headers.merge('Range' => 'bytes=0-1')
      assert_nil response.headers[OWNER_HEADER]
      %w[X-Forwarded-User X-Forwarded-Email X-Auth-Request-User Forwarded].each do |name|
        get '/projects.json', headers: owner_headers.merge(name => 'synthetic-user')
        assert_nil response.headers[OWNER_HEADER]
      end
      project = Project.find(3)
      project.update_column(:is_public, true)
      get '/projects.json', headers: owner_headers
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]
    end
  end

  test 'plugins custom fields and other database adapters retain Rails' do
    with_settings(rest_api_enabled: '1', login_required: '0') do
      Redmine::Plugin.stubs(:registered_plugins).returns({synthetic: Object.new})
      get '/projects.json', headers: owner_headers
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      CustomField.where(id: @field_ids).update_all(type: 'ProjectCustomField')
      get '/projects.json', headers: owner_headers
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]
      CustomField.where(id: @field_ids).update_all(type: 'DisabledProjectCustomField')
      %w[PostgreSQL Mysql2 Trilogy].each do |adapter|
        ActiveRecord::Base.connection.stubs(:adapter_name).returns(adapter)
        get '/projects.json', headers: owner_headers
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
      end
    end
  end

  test 'role changes are bound and group child and count changes prevent approval' do
    skip 'The Python projects index owner supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    with_settings(rest_api_enabled: '1', login_required: '0') do
      connection = ActiveRecord::Base.connection
      role = Role.find_by!(builtin: Role::BUILTIN_ANONYMOUS)
      raw_permissions = connection.select_value("SELECT permissions FROM roles WHERE id = #{role.id}")
      begin
        connection.execute("UPDATE roles SET permissions = '--- []' WHERE id = #{role.id}")
        get '/projects.json', headers: owner_headers
        assert_response :no_content
        assert_equal 'approved', response.headers[OWNER_HEADER]
        assert_includes python_body_from_approval, '"projects"'
      ensure
        connection.execute("UPDATE roles SET permissions = #{connection.quote(raw_permissions)} WHERE id = #{role.id}")
      end

      begin
        oversized_permissions = raw_permissions + (' ' * 16_385)
        connection.execute("UPDATE roles SET permissions = #{connection.quote(oversized_permissions)} WHERE id = #{role.id}")
        get '/projects.json', headers: owner_headers
        assert_nil response.headers[OWNER_HEADER]
      ensure
        connection.execute("UPDATE roles SET permissions = #{connection.quote(raw_permissions)} WHERE id = #{role.id}")
      end

      group_id = Principal.find_by!(type: 'GroupAnonymous').id
      begin
        connection.execute("INSERT INTO members (user_id, project_id, mail_notification) VALUES (#{group_id}, 1, 0)")
        get '/projects.json', headers: owner_headers
        assert_nil response.headers[OWNER_HEADER]
      ensure
        Member.where(user_id: group_id, project_id: 1).delete_all
      end

      project = Project.find(1)
      begin
        project.update_column(:parent_id, 3)
        get '/projects.json', headers: owner_headers
        assert_nil response.headers[OWNER_HEADER]
      ensure
        project.update_column(:parent_id, nil)
      end

      ProjectQuery.any_instance.stubs(:result_count).returns(2)
      get '/projects.json', headers: owner_headers
      assert_nil response.headers[OWNER_HEADER]
    end
  end

  test 'a SQL write during preflight prevents ownership' do
    with_settings(rest_api_enabled: '1', login_required: '0') do
      triggered = false
      subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
        sql = payload[:sql].to_s
        next if triggered || !sql.match?(/\ASELECT\b/i) || !sql.include?('users')

        triggered = true
        User.where(id: 1).update_all('updated_on = updated_on')
      end
      begin
        get '/projects.json', headers: owner_headers
        assert triggered
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
      ensure
        ActiveSupport::Notifications.unsubscribe(subscriber)
      end
    end
  end
end
