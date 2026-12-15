# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'

class Redmine::ApiTest::PythonNewsGlobalIndexXmlRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  OWNER_HEADER = 'X-Redmine-Python-News-Global-Index-Xml-Preflight'
  OWNER_TOKEN = 'synthetic-news-global-index-xml-token-2026'
  PUBLIC_HOST = 'redmine.example.test'

  def setup
    super
    keys = %w[REDMINE_PYTHON_FRONT_NEWS_GLOBAL_INDEX_XML_OWNER
              REDMINE_PYTHON_FRONT_NEWS_GLOBAL_INDEX_XML_OWNER_TOKEN
              REDMINE_PYTHON_FRONT_NEWS_GLOBAL_INDEX_XML_PUBLIC_HOST TZ]
    @saved_env = keys.index_with {|key| ENV[key]}
    ENV['REDMINE_PYTHON_FRONT_NEWS_GLOBAL_INDEX_XML_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_NEWS_GLOBAL_INDEX_XML_OWNER_TOKEN'] = OWNER_TOKEN
    ENV['REDMINE_PYTHON_FRONT_NEWS_GLOBAL_INDEX_XML_PUBLIC_HOST'] = PUBLIC_HOST
    ENV['TZ'] = 'UTC'
    User.current = nil
    Group.anonymous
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
    {OWNER_HEADER => OWNER_TOKEN, 'Accept-Encoding' => 'identity',
     'Host' => PUBLIC_HOST, 'X-Forwarded-For' => '127.0.0.1',
     'X-Forwarded-Host' => PUBLIC_HOST, 'X-Forwarded-Port' => '443',
     'X-Forwarded-Proto' => 'https'}
  end

  def require_sqlite_owner!
    skip 'The global News XML owner supports SQLite only' unless
      ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
  end

  def rack_request(path = '/news.xml', marked: true, extra_headers: {})
    User.current = nil
    env = Rack::MockRequest.env_for("https://#{PUBLIC_HOST}#{path}", :method => 'GET')
    env.delete('HTTP_COOKIE')
    headers = owner_headers.except(OWNER_HEADER)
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

  def with_empty_news
    saved = News.unscoped.map(&:attributes)
    saved_comments = Comment.where(:commented_type => 'News').map(&:attributes)
    Comment.where(:commented_type => 'News').delete_all
    News.unscoped.delete_all
    yield
  ensure
    News.unscoped.delete_all
    News.insert_all!(saved) if saved&.any?
    Comment.insert_all!(saved_comments) if saved_comments&.any?
  end

  def add_news(number, title: nil, summary: nil)
    News.insert_all!([{id: News.maximum(:id).to_i + 1,
                       project_id: 1, author_id: 2,
                       title: title || "Synthetic #{number}", summary: summary,
                       description: "Description #{number}",
                       created_on: Time.utc(2026, 12, 14, 0, 0, number)}])
  end

  def python_body_from_approval(approval)
    database = File.expand_path(ActiveRecord::Base.connection_db_config.database, Rails.root)
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_news_global_index_xml_route import news_global_index_xml
      sys.stdout.buffer.write(news_global_index_xml(Path(sys.argv[2]),
          expected_count=int(sys.argv[3]), expected_project_id=int(sys.argv[4]),
          expected_digest=sys.argv[5], expected_host=sys.argv[6]))
    PYTHON
    rendered, errors, status = Open3.capture3(
      {'TZ' => 'UTC'}, '/usr/bin/python3', '-c', script,
      Rails.root.join('tools').to_s, database,
      approval['X-Redmine-Python-News-Global-Index-Xml-Count'],
      approval['X-Redmine-Python-News-Global-Index-Xml-Project-ID'],
      approval['X-Redmine-Python-News-Global-Index-Xml-Digest'], PUBLIC_HOST
    )
    assert status.success?, errors
    rendered.b
  end

  test 'empty, one, two and twenty five rows have native XML bytes' do
    require_sqlite_owner!

    with_empty_news do
      with_settings(rest_api_enabled: '1', login_required: '0',
                    user_format: 'firstname_lastname') do
        [0, 1, 2, 25].each do |count|
          add_news(0, title: '東京 & <β>', summary: '') if count == 1
          add_news(1) if count == 2
          (2...25).each {|number| add_news(number)} if count == 25
          native_status, _native_headers, native = rack_request(marked: false)
          assert_equal 200, native_status
          status, approval, body = rack_request
          assert_equal 204, status
          assert_equal 'approved', approval[OWNER_HEADER]
          assert_empty body
          assert_equal native, python_body_from_approval(approval)
        end
        add_news(25)
        status, approval, = rack_request
        assert_equal 200, status
        assert_nil approval[OWNER_HEADER]
      end
    end
  end

  test 'credentials, policy, plugins and overrides retain Rails' do
    require_sqlite_owner!
    with_empty_news do
      add_news(0)
      with_settings(rest_api_enabled: '1', login_required: '0',
                    user_format: 'firstname_lastname') do
        assert_equal 204, rack_request.first
        [{'Cookie' => 'synthetic-session'},
         {'Authorization' => 'Basic synthetic'},
         {'If-None-Match' => '"synthetic"'},
         {'X-Redmine-Nometa' => '1'}].each do |extra|
          _status, headers, = rack_request(extra_headers: extra)
          assert_nil headers[OWNER_HEADER]
        end
        _status, headers, = rack_request('/news.xml?limit=1')
        assert_nil headers[OWNER_HEADER]

        Redmine::Plugin.stubs(:registered_plugins).returns({synthetic: Object.new})
        _status, headers, = rack_request
        assert_nil headers[OWNER_HEADER]
      end
      with_settings(rest_api_enabled: '1', login_required: '1') do
        _status, headers, = rack_request
        assert_nil headers[OWNER_HEADER]
      end
    end
  end

  test 'role, project, source and effective view helper drift deny approval' do
    require_sqlite_owner!
    with_empty_news do
      add_news(0)
      with_settings(rest_api_enabled: '1', login_required: '0',
                    user_format: 'firstname_lastname') do
        assert_equal 204, rack_request.first
        project = Project.find(1)
        role = Role.find_by!(builtin: Role::BUILTIN_ANONYMOUS)
        original_permissions = role.permissions_before_type_cast
        module_row = EnabledModule.find_by!(project_id: 1, name: 'news')
        begin
          project.update_column(:is_public, false)
          assert_nil rack_request[1][OWNER_HEADER]
          project.update_column(:is_public, true)

          role.update_column(:permissions, '--- []')
          assert_nil rack_request[1][OWNER_HEADER]
          role.update_column(:permissions, original_permissions)

          module_row.update_column(:name, 'synthetic-disabled-news')
          assert_nil rack_request[1][OWNER_HEADER]
          module_row.update_column(:name, 'news')

          Digest::SHA256.stubs(:file).returns('0' * 64)
          assert_nil rack_request[1][OWNER_HEADER]
          Digest::SHA256.unstub(:file)

          context_class = NewsController.view_context_class
          context_class.define_method(:api_meta) do |options|
            options[:total_count] == 1 ? options : nil
          end
          assert_nil rack_request[1][OWNER_HEADER]
        ensure
          context_class&.remove_method(:api_meta) if context_class&.method_defined?(:api_meta, false)
          project.update_column(:is_public, true)
          role.update_column(:permissions, original_permissions)
          module_row.update_column(:name, 'news')
        end
      end
    end
  end

  test 'first-use anonymous group and callback drift deny approval' do
    require_sqlite_owner!
    with_empty_news do
      with_settings(rest_api_enabled: '1', login_required: '0',
                    user_format: 'firstname_lastname') do
        assert_equal 204, rack_request.first
        GroupAnonymous.unscoped.delete_all
        begin
          assert_nil rack_request[1][OWNER_HEADER]
        ensure
          Group.anonymous
        end

        callback = NewsController._process_action_callbacks.find do |item|
          item.filter == :track_python_news_global_index_xml_sql
        end
        filter = callback.instance_variable_get(:@if).first
        original = filter.instance_variable_get(:@actions)
        begin
          filter.instance_variable_set(:@actions, Set['show'])
          assert_nil rack_request[1][OWNER_HEADER]
        ensure
          filter.instance_variable_set(:@actions, original)
        end
      end
    end
  end

  test 'non SQLite adapters keep native XML without private approval' do
    skip 'This fallback test requires a non-SQLite adapter' if
      ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    with_empty_news do
      with_settings(rest_api_enabled: '1', login_required: '0',
                    user_format: 'firstname_lastname') do
        native_status, _native_headers, native_body = rack_request(marked: false)
        marked_status, marked_headers, marked_body = rack_request
        assert_equal 200, native_status
        assert_equal 200, marked_status
        assert_nil marked_headers[OWNER_HEADER]
        assert_equal native_body, marked_body
      end
    end
  end
end
