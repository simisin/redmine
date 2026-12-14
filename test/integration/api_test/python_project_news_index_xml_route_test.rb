# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'

class Redmine::ApiTest::PythonProjectNewsIndexXmlRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  OWNER_HEADER = 'X-Redmine-Python-Project-News-Index-Xml-Preflight'
  OWNER_TOKEN = 'synthetic-project-news-index-xml-token-2026'
  PUBLIC_HOST = 'redmine.example.test'

  def setup
    super
    keys = %w[REDMINE_PYTHON_FRONT_PROJECT_NEWS_INDEX_XML_OWNER
              REDMINE_PYTHON_FRONT_PROJECT_NEWS_INDEX_XML_OWNER_TOKEN
              REDMINE_PYTHON_FRONT_PROJECT_NEWS_INDEX_XML_PUBLIC_HOST TZ]
    @saved_env = keys.index_with {|key| ENV[key]}
    ENV['REDMINE_PYTHON_FRONT_PROJECT_NEWS_INDEX_XML_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_PROJECT_NEWS_INDEX_XML_OWNER_TOKEN'] = OWNER_TOKEN
    ENV['REDMINE_PYTHON_FRONT_PROJECT_NEWS_INDEX_XML_PUBLIC_HOST'] = PUBLIC_HOST
    ENV['TZ'] = 'UTC'
    User.current = nil
    Redmine::PluginLoader.stubs(:directories).returns([])
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    core_hook_classes = [Redmine::Hook::ViewListener,
                         Redmine::PluginCompatibility::MegaCalendarIssueGuard::HeadHook]
    @hook_classes = Redmine::Hook.listeners.map(&:class)
    Redmine::Hook.clear_listeners
    core_hook_classes.each do |klass|
      Redmine::Hook.add_listener(klass)
    end
  end

  def teardown
    Redmine::Hook.clear_listeners
    @hook_classes&.each {|klass| Redmine::Hook.add_listener(klass)}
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
      from python_project_news_index_xml_route import project_news_index_xml
      sys.stdout.buffer.write(project_news_index_xml(Path(sys.argv[2]), project_id=int(sys.argv[3]),
          expected_digest=sys.argv[4], expected_host=sys.argv[5]))
    PYTHON
    rendered, errors, status = Open3.capture3(
      {'TZ' => 'UTC'}, '/usr/bin/python3', '-c', script,
      Rails.root.join('tools').to_s, database,
      response.headers['X-Redmine-Python-Project-News-Index-Xml-Project-ID'],
      response.headers['X-Redmine-Python-Project-News-Index-Xml-Digest'], PUBLIC_HOST
    )
    assert status.success?, errors
    rendered.b
  end

  test 'zero, one and twenty five rows have exact native XML bytes' do
    skip 'The project News XML owner supports SQLite only' unless
      ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    moved_ids = News.where(project_id: 1).pluck(:id)
    inserted_ids = []
    News.where(id: moved_ids).update_all(project_id: 2)
    begin
      with_settings(rest_api_enabled: '1', login_required: '0',
                    user_format: 'firstname_lastname') do
        [0, 1, 25].each do |count|
          while inserted_ids.length < count
            number = inserted_ids.length
            id = News.maximum(:id).to_i + 1
            News.insert_all!([{
                               id: id, project_id: 1, author_id: 2, title: "Synthetic #{number}",
              summary: nil, description: "Description #{number}",
              created_on: Time.utc(2026, 12, 14, 0, 0, number)
                             }])
            inserted_ids << id
          end
          get '/projects/1/news.xml'
          assert_response :ok
          native = response.body.b
          get '/projects/1/news.xml', headers: owner_headers
          assert_response :no_content
          assert_equal 'approved', response.headers[OWNER_HEADER]
          assert_empty response.body
          assert_equal native, python_body_from_approval
        end

        id = News.maximum(:id).to_i + 1
        News.insert_all!([{id: id, project_id: 1, author_id: 2,
                           title: 'Twenty sixth', description: 'Overflow',
                           created_on: Time.utc(2026, 12, 14, 0, 0, 25)}])
        inserted_ids << id
        get '/projects/1/news.xml', headers: owner_headers
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
      end
    ensure
      News.where(id: inserted_ids).delete_all
      News.where(id: moved_ids).update_all(project_id: 1)
    end
  end

  test 'credentials, policy and noncanonical requests remain Rails owned' do
    with_settings(rest_api_enabled: '1', login_required: '0',
                  user_format: 'firstname_lastname') do
      [owner_headers.merge('Cookie' => 'synthetic-session'),
       owner_headers.merge('Authorization' => 'Basic synthetic'),
       owner_headers.merge('If-None-Match' => '"synthetic"'),
       owner_headers.merge('X-Redmine-Nometa' => '1')].each do |headers|
        get '/projects/1/news.xml', headers: headers
        assert_nil response.headers[OWNER_HEADER]
      end
      get '/projects/01/news.xml', headers: owner_headers
      assert_nil response.headers[OWNER_HEADER]
      get '/projects/1/news.xml?limit=1', headers: owner_headers
      assert_nil response.headers[OWNER_HEADER]
    end
    with_settings(rest_api_enabled: '1', login_required: '1',
                  user_format: 'firstname_lastname') do
      get '/projects/1/news.xml', headers: owner_headers
      assert_nil response.headers[OWNER_HEADER]
    end
  end

  test 'loaded plugins use ordinary Rails with the owner disabled' do
    ENV['REDMINE_PYTHON_FRONT_PROJECT_NEWS_INDEX_XML_OWNER'] = '0'
    Redmine::Plugin.stubs(:registered_plugins).returns({synthetic: Object.new})
    with_settings(rest_api_enabled: '1', login_required: '0') do
      get '/projects/1/news.xml', headers: owner_headers
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]
    end
  end

  test 'project permission and ambiguous order deny private approval' do
    with_settings(rest_api_enabled: '1', login_required: '0',
                  user_format: 'firstname_lastname') do
      project = Project.find(1)
      role = Role.find_by!(builtin: Role::BUILTIN_ANONYMOUS)
      module_row = EnabledModule.find_by!(project_id: project.id, name: 'news')
      original_permissions = role.permissions_before_type_cast
      rows = News.where(project_id: project.id).order(:id).limit(2).to_a
      original_times = rows.map {|row| [row.id, row.created_on]}
      begin
        project.update_column(:is_public, false)
        get '/projects/1/news.xml', headers: owner_headers
        assert_nil response.headers[OWNER_HEADER]
        project.update_column(:is_public, true)

        role.update_column(:permissions, '--- []')
        get '/projects/1/news.xml', headers: owner_headers
        assert_nil response.headers[OWNER_HEADER]
        role.update_column(:permissions, original_permissions)

        module_row.update_column(:name, 'synthetic-disabled-news')
        get '/projects/1/news.xml', headers: owner_headers
        assert_nil response.headers[OWNER_HEADER]
        module_row.update_column(:name, 'news')

        if rows.length == 2
          rows.last.update_column(:created_on, rows.first.created_on)
          get '/projects/1/news.xml', headers: owner_headers
          assert_response :ok
          assert_nil response.headers[OWNER_HEADER]
        end
      ensure
        project.update_column(:is_public, true)
        role.update_column(:permissions, original_permissions)
        module_row.update_column(:name, 'news')
        original_times.each {|id, value| News.where(id: id).update_all(created_on: value)}
      end
    end
  end

  test 'source drift denies private approval' do
    with_settings(rest_api_enabled: '1', login_required: '0',
                  user_format: 'firstname_lastname') do
      Digest::SHA256.stubs(:file).returns('0' * 64)
      get '/projects/1/news.xml', headers: owner_headers
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]
    end
  end

  test 'callback drift denies private approval' do
    with_settings(rest_api_enabled: '1', login_required: '0',
                  user_format: 'firstname_lastname') do
      callback = NewsController._process_action_callbacks.find do |item|
        item.filter == :track_python_project_news_index_xml_sql
      end
      filter = callback.instance_variable_get(:@if).first
      original = filter.instance_variable_get(:@actions)
      begin
        filter.instance_variable_set(:@actions, Set['show'])
        get '/projects/1/news.xml', headers: owner_headers
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
      ensure
        filter.instance_variable_set(:@actions, original)
      end
    end
  end

  test 'runtime approval helper overrides deny private approval' do
    with_settings(rest_api_enabled: '1', login_required: '0',
                  user_format: 'firstname_lastname') do
      [:python_project_news_index_xml_digest,
       :python_project_news_index_xml_text?].each do |name|
        original = NewsController.instance_method(name)
        begin
          NewsController.send(:define_method, name) {|*| 'synthetic override'}
          NewsController.send(:private, name)
          get '/projects/1/news.xml', headers: owner_headers
          assert_response :ok
          assert_nil response.headers[OWNER_HEADER]
        ensure
          NewsController.send(:define_method, name, original)
          NewsController.send(:private, name)
        end
      end
    end
  end

  test 'approved preflight is read only and has no session cookie' do
    skip 'The project News XML owner supports SQLite only' unless
      ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    with_settings(rest_api_enabled: '1', login_required: '0',
                  user_format: 'firstname_lastname') do
      statements = []
      subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
        statements << payload[:sql].to_s
      end
      begin
        get '/projects/1/news.xml', headers: owner_headers
      ensure
        ActiveSupport::Notifications.unsubscribe(subscriber)
      end
      assert_response :no_content
      assert_equal 'approved', response.headers[OWNER_HEADER]
      assert_empty response.body
      assert_nil response.headers['Set-Cookie']
      assert statements.none? {|sql|
        /\A\s*(?:INSERT|UPDATE|DELETE|BEGIN|COMMIT|ALTER|CREATE|DROP)\b/i.match?(sql)
      }, statements.inspect
    end
  end
end
