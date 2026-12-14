# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'

class Redmine::ApiTest::PythonNewsDetailXmlRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  OWNER_HEADER = 'X-Redmine-Python-News-Detail-Xml-Preflight'
  OWNER_TOKEN = 'synthetic-news-detail-xml-token-2026'
  PUBLIC_HOST = 'redmine.example.test'

  def setup
    super
    @keys = %w[REDMINE_PYTHON_FRONT_NEWS_DETAIL_XML_OWNER
               REDMINE_PYTHON_FRONT_NEWS_DETAIL_XML_OWNER_TOKEN
               REDMINE_PYTHON_FRONT_NEWS_DETAIL_XML_PUBLIC_HOST TZ]
    @saved_env = @keys.index_with {|key| ENV[key]}
    ENV['REDMINE_PYTHON_FRONT_NEWS_DETAIL_XML_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_NEWS_DETAIL_XML_OWNER_TOKEN'] = OWNER_TOKEN
    ENV['REDMINE_PYTHON_FRONT_NEWS_DETAIL_XML_PUBLIC_HOST'] = PUBLIC_HOST
    ENV['TZ'] = 'UTC'
    User.current = nil
    Redmine::PluginLoader.stubs(:directories).returns([])
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    core_hook_classes = [Redmine::Hook::ViewListener,
                         Redmine::PluginCompatibility::MegaCalendarIssueGuard::HeadHook]
    @original_hook_classes = Redmine::Hook.listeners.map(&:class)
    Redmine::Hook.clear_listeners
    core_hook_classes.each {|klass| Redmine::Hook.add_listener(klass)}
  end

  def teardown
    Redmine::Hook.clear_listeners
    @original_hook_classes&.each {|klass| Redmine::Hook.add_listener(klass)}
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

  def with_owner_settings(&)
    with_settings(rest_api_enabled: '1', login_required: '0',
                  user_format: 'firstname_lastname', reactions_enabled: '1', &)
  end

  def python_body_from_approval
    database = File.expand_path(ActiveRecord::Base.connection_db_config.database, Rails.root)
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_news_detail_xml_route import news_detail_xml
      sys.stdout.buffer.write(news_detail_xml(Path(sys.argv[2]), news_id=int(sys.argv[3]),
          expected_digest=sys.argv[4], expected_host=sys.argv[5]))
    PYTHON
    rendered, errors, status = Open3.capture3(
      {'TZ' => 'UTC'}, '/usr/bin/python3', '-c', script,
      Rails.root.join('tools').to_s, database,
      response.headers['X-Redmine-Python-News-Detail-Xml-Id'],
      response.headers['X-Redmine-Python-News-Detail-Xml-Digest'], PUBLIC_HOST
    )
    assert status.success?, errors
    rendered.b
  end

  test 'approved News detail has exact native XML bytes' do
    skip 'The News XML owner supports SQLite only' unless
      ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    with_owner_settings do
      get '/news/2.xml'
      assert_response :ok
      native = response.body.b
      get '/news/2.xml', :headers => owner_headers
      assert_response :no_content
      assert_equal 'approved', response.headers[OWNER_HEADER]
      assert_empty response.body
      assert_equal native, python_body_from_approval
    end
  end

  test 'comments, credentials and query stay native' do
    with_owner_settings do
      get '/news/1.xml', :headers => owner_headers
      assert_nil response.headers[OWNER_HEADER]
      get '/news/2.xml?include=comments', :headers => owner_headers
      assert_nil response.headers[OWNER_HEADER]
      get '/news/2.xml', :headers => owner_headers.merge('Cookie' => 'synthetic-session')
      assert_nil response.headers[OWNER_HEADER]
    end
  end

  test 'summary variants and XML escaping match native Rails' do
    skip 'The News XML owner supports SQLite only' unless
      ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    with_owner_settings do
      news = News.find(2)
      author = news.author
      original_news = news.attributes.slice('title', 'summary', 'description')
      original_author = author.attributes.slice('firstname', 'lastname')
      begin
        [{summary: nil}, {summary: ''}, {summary: '   '}, {summary: "\u2003"},
         {title: 'A & < 海 😀', summary: 'Note & <text>', description: '"Quoted" & <body>'}].each do |values|
          news.update_columns(values)
          author.update_columns(firstname: 'Jo"hn', lastname: 'Sm&ith')
          get '/news/2.xml'
          assert_response :ok
          native = response.body.b
          get '/news/2.xml', :headers => owner_headers
          assert_response :no_content
          assert_equal native, python_body_from_approval
          news.update_columns(original_news)
        end
      ensure
        news.update_columns(original_news)
        author.update_columns(original_author)
      end
    end
  end

  test 'disabled reactions match native XML and illegal controls fall back' do
    skip 'The News XML owner supports SQLite only' unless
      ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    with_settings(rest_api_enabled: '1', login_required: '0',
                  user_format: 'firstname_lastname', reactions_enabled: '0') do
      get '/news/2.xml'
      assert_response :ok
      native = response.body.b
      get '/news/2.xml', :headers => owner_headers
      assert_response :no_content
      assert_equal native, python_body_from_approval

      news = News.find(2)
      original_title = news.title
      begin
        news.update_column(:title, "Invalid\u0001 title")
        get '/news/2.xml', :headers => owner_headers
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
      ensure
        news.update_column(:title, original_title)
      end
    end
  end

  test 'noncanonical and conditional requests remain native' do
    with_owner_settings do
      get '/news/999.xml', :headers => owner_headers
      assert_response :not_found
      assert_nil response.headers[OWNER_HEADER]

      get '/news/02.xml', :headers => owner_headers
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]

      get '/news/2.xml', :headers => owner_headers.merge('If-None-Match' => '"synthetic"')
      assert_nil response.headers[OWNER_HEADER]
      get '/news/2.xml', :headers => owner_headers.merge('Accept-Encoding' => 'gzip')
      assert_nil response.headers[OWNER_HEADER]
    end
  end

  test 'project and author attribute newlines match native Builder bytes' do
    skip 'The News XML owner supports SQLite only' unless
      ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    with_owner_settings do
      project = Project.find(1)
      author = News.find(2).author
      original_name = project.name
      original_firstname, original_lastname = author.firstname, author.lastname
      begin
        project.update_column(:name, "e\nCookbook")
        author.update_columns(firstname: "Jo\nhn", lastname: "Sm\rith")
        get '/news/2.xml'
        assert_response :ok
        native = response.body.b
        assert_includes native, 'name="e&#10;Cookbook"'
        assert_includes native, 'name="Jo&#10;hn Sm&#13;ith"'
        get '/news/2.xml', :headers => owner_headers
        assert_response :no_content
        assert_equal native, python_body_from_approval
      ensure
        project.update_column(:name, original_name)
        author.update_columns(firstname: original_firstname, lastname: original_lastname)
      end
    end
  end

  test 'permission, project, attachment and plugin changes stay native' do
    with_owner_settings do
      role = Role.find_by!(builtin: Role::BUILTIN_ANONYMOUS)
      original_permissions = role.permissions_before_type_cast
      project = Project.find(1)
      attachment = Attachment.first
      original_attachment = attachment&.attributes&.slice('container_type', 'container_id')
      begin
        role.update_column(:permissions, '--- []')
        get '/news/2.xml', :headers => owner_headers
        assert_nil response.headers[OWNER_HEADER]
        role.update_column(:permissions, original_permissions)

        project.update_column(:is_public, false)
        get '/news/2.xml', :headers => owner_headers
        assert_nil response.headers[OWNER_HEADER]
        project.update_column(:is_public, true)

        if attachment
          attachment.update_columns(container_type: 'News', container_id: 2)
          get '/news/2.xml', :headers => owner_headers
          assert_nil response.headers[OWNER_HEADER]
          attachment.update_columns(original_attachment)
        end
        Redmine::Plugin.stubs(:registered_plugins).returns({synthetic: Object.new})
        get '/news/2.xml', :headers => owner_headers
        assert_nil response.headers[OWNER_HEADER]
      ensure
        role.update_column(:permissions, original_permissions)
        project.update_column(:is_public, true)
        attachment.update_columns(original_attachment) if attachment && original_attachment
      end
    end
  end

  test 'core hook and attachment method replacement fail closed' do
    with_owner_settings do
      Redmine::Hook.stubs(:listeners).returns([Object.new])
      get '/news/2.xml', :headers => owner_headers
      assert_nil response.headers[OWNER_HEADER]
    end
    with_owner_settings do
      News.any_instance.stubs(:attachments).returns([])
      get '/news/2.xml', :headers => owner_headers
      assert_nil response.headers[OWNER_HEADER]
    end
    with_owner_settings do
      Comment.stubs(:preload_reaction_details).returns(nil)
      get '/news/2.xml', :headers => owner_headers
      assert_nil response.headers[OWNER_HEADER]
    end
    with_owner_settings do
      Builder::XmlBase.any_instance.stubs(:_escape_attribute).returns('synthetic')
      get '/news/2.xml', :headers => owner_headers
      assert_nil response.headers[OWNER_HEADER]
    end
  end

  test 'callback and source drift fail closed' do
    with_owner_settings do
      callback = NewsController._process_action_callbacks.find do |item|
        item.filter == :guard_python_news_detail_xml_builtins
      end
      filter = callback.instance_variable_get(:@if).first
      original = filter.instance_variable_get(:@actions)
      begin
        filter.instance_variable_set(:@actions, Set['index'])
        get '/news/2.xml', :headers => owner_headers
        assert_nil response.headers[OWNER_HEADER]
      ensure
        filter.instance_variable_set(:@actions, original)
      end
    end
    with_owner_settings do
      Digest::SHA256.stubs(:file).returns('unexpected-source')
      get '/news/2.xml', :headers => owner_headers
      assert_nil response.headers[OWNER_HEADER]
    end
  end

  test 'disabled flag and changed project policy stay native' do
    with_owner_settings do
      ENV['REDMINE_PYTHON_FRONT_NEWS_DETAIL_XML_OWNER'] = '0'
      get '/news/2.xml', :headers => owner_headers
      assert_nil response.headers[OWNER_HEADER]
      ENV['REDMINE_PYTHON_FRONT_NEWS_DETAIL_XML_OWNER'] = '1'

      project = Project.find(1)
      enabled = EnabledModule.find_by!(project_id: 1, name: 'news')
      begin
        project.update_column(:parent_id, 3)
        get '/news/2.xml', :headers => owner_headers
        assert_nil response.headers[OWNER_HEADER]
        project.update_column(:parent_id, nil)

        enabled.update_column(:name, 'synthetic_disabled_news')
        get '/news/2.xml', :headers => owner_headers
        assert_nil response.headers[OWNER_HEADER]
        enabled.update_column(:name, 'news')
      ensure
        project.update_column(:parent_id, nil)
        enabled.update_column(:name, 'news')
      end
    end
  end

  test 'marked SQL observer rejects writes and unreviewed PRAGMA' do
    controller = NewsController.new
    controller.stubs(:news_detail_xml_marked?).returns(true)
    allowed = ['SELECT 1', 'PRAGMA table_xinfo("news")']
    rejected = ['PRAGMA user_version', 'PRAGMA table_xinfo(queries)',
                'PRAGMA table_xinfo(news)', 'SELECT 1; DELETE FROM news',
                'SELECT 1 -- injected', "UPDATE news SET title = 'changed'"]
    allowed.each do |sql|
      controller.send(:track_python_news_detail_xml_sql) do
        ActiveSupport::Notifications.instrument('sql.active_record', :sql => sql)
      end
      assert_equal false, controller.instance_variable_get(:@python_news_detail_xml_sql_wrote), sql
    end
    rejected.each do |sql|
      controller.send(:track_python_news_detail_xml_sql) do
        ActiveSupport::Notifications.instrument('sql.active_record', :sql => sql)
      end
      assert_equal true, controller.instance_variable_get(:@python_news_detail_xml_sql_wrote), sql
    end
  end

  test 'approved request has no database or external side effects' do
    skip 'The News XML owner supports SQLite only' unless
      ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    with_owner_settings do
      get '/news/2.xml', :headers => owner_headers
      assert_response :no_content
      sql = []
      side_effects = []
      usage_calls = 0
      subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
        sql << payload[:sql].to_s
      end
      trace = TracePoint.new(:call, :c_call) do |event|
        owner = event.defined_class.to_s
        method = event.method_id
        if event.defined_class == Redmine::ProjectJumpBox && method == :project_used
          usage_calls += 1
        elsif File.equal?(event.self) && [:write, :binwrite, :rename, :unlink, :delete, :truncate].include?(method)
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
        trace.enable {get '/news/2.xml', :headers => owner_headers}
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

  test 'marked non-SQLite adapter remains native' do
    skip 'Requires PostgreSQL, MySQL2 or Trilogy' if
      ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    with_owner_settings do
      get '/news/2.xml', :headers => owner_headers
      assert_nil response.headers[OWNER_HEADER]
      assert_response :ok
    end
  end
end
