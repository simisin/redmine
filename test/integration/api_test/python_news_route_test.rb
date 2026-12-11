# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'
require 'pathname'

class Redmine::ApiTest::PythonNewsRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false
  OWNER_HEADER = 'X-Redmine-Python-News-Detail-Preflight'
  PROJECT_ID_HEADER = 'X-Redmine-Python-News-Detail-Project-ID'
  AUTHOR_ID_HEADER = 'X-Redmine-Python-News-Detail-Author-ID'
  OWNER_TOKEN = 'synthetic-news-detail-owner-token-for-tests-only'

  def setup
    super
    skip 'The Python News owner supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    Setting.stubs(:login_required?).returns(false)
  end

  test 'real Rails News detail bytes match independent Python with committed settings' do
    with_owner_utc do
      get '/news/1.json'
      assert_response :success
      assert_equal '1', Setting.find_by(:name => 'rest_api_enabled').read_attribute(:value)
      assert_python_news_matches(1)

      news = News.find(1)
      project = news.project
      author = news.author
      previous_news = news.attributes.slice('title', 'summary', 'description', 'created_on')
      previous_name = project.name
      previous_author = author.attributes.slice('firstname', 'lastname')
      begin
        news.update_columns(
          :title => "日本語 & <Title> \u2028",
          :summary => "Summary \u2029",
          :description => 'Description & <body>',
          :created_on => Time.utc(2026, 12, 11, 1, 2, 3)
        )
        project.update_column(:name, 'Project & <One>')
        author.update_columns(:firstname => '花子', :lastname => 'Smith')
        get '/news/1.json'
        assert_response :success
        assert_includes response.body, '\u2028'
        assert_includes response.body, '\u2029'
        assert_python_news_matches(1)

        news.update_column(:summary, '')
        get '/news/1.json'
        assert_response :success
        assert_nil response.parsed_body.fetch('news')['summary']
        assert_python_news_matches(1)

        news.update_column(:summary, nil)
        get '/news/1.json'
        assert_response :success
        assert_nil response.parsed_body.fetch('news')['summary']
        assert_python_news_matches(1)
      ensure
        news.update_columns(previous_news)
        project.update_column(:name, previous_name)
        author.update_columns(previous_author)
      end
    end
  end

  test 'preflight follows Rails authorization and exact canonical News ID' do
    with_owner_utc do
      with_owner_token do
        with_empty_plugins do
          headers = {OWNER_HEADER => OWNER_TOKEN}
          get '/news/1.json', :headers => headers
          assert_response :no_content
          assert_equal 'approved', response.headers[OWNER_HEADER]
          assert_equal News.find(1).project_id.to_s, response.headers[PROJECT_ID_HEADER]
          assert_equal News.find(1).author_id.to_s, response.headers[AUTHOR_ID_HEADER]
          assert_empty response.body

          token = Token.create!(:user => User.find(1), :action => 'api')
          begin
            get '/news/1.json', :headers => {'X-Redmine-API-Key' => token.value, OWNER_HEADER => OWNER_TOKEN}
            assert_response :no_content
            post '/login', :params => {:username => 'admin', :password => 'admin'}
            assert_response :redirect
            get '/news/1.json', :headers => headers
            assert_response :no_content
          ensure
            token.destroy
          end

          get '/news/999999.json', :headers => headers
          assert_response :not_found
          assert_nil response.headers[OWNER_HEADER]
          assert_nil response.headers[PROJECT_ID_HEADER]
          assert_nil response.headers[AUTHOR_ID_HEADER]

          original = News.find(1)
          News.stubs(:find).returns(original)
          get '/news/2.json', :headers => headers
          assert_response :success
          assert_nil response.headers[OWNER_HEADER]
        end
      end
    end
  end

  test 'incompatible requests settings and plugins remain Rails owned' do
    with_owner_utc do
      with_owner_token do
        with_empty_plugins do
          headers = {OWNER_HEADER => OWNER_TOKEN}
          get '/news/01.json', :headers => headers
          assert_response :success
          assert_nil response.headers[OWNER_HEADER]
          get '/news/1.json?include=comments', :headers => headers
          assert_response :success
          assert_nil response.headers[OWNER_HEADER]
          get '/news/1.json', :headers => headers.merge('Range' => 'bytes=0-1')
          assert_response :success
          assert_nil response.headers[OWNER_HEADER]
          get '/news/1.xml', :headers => headers
          assert_response :success
          assert_nil response.headers[OWNER_HEADER]
          get '/news/1.json', :headers => {OWNER_HEADER => 'invalid'}
          assert_response :success
          assert_nil response.headers[OWNER_HEADER]

          Setting.user_format = :lastname_firstname
          get '/news/1.json', :headers => headers
          assert_response :success
          assert_nil response.headers[OWNER_HEADER]
          Setting.user_format = :firstname_lastname

          Setting.rest_api_enabled = '0'
          get '/news/1.json', :headers => headers
          assert_not_equal 204, response.status
          assert_nil response.headers[OWNER_HEADER]
          Setting.rest_api_enabled = '1'

          Redmine::Plugin.stubs(:registered_plugins).returns({:synthetic => Object.new})
          get '/news/1.json', :headers => headers
          assert_response :success
          assert_nil response.headers[OWNER_HEADER]
          Redmine::Plugin.stubs(:registered_plugins).returns({})
          Redmine::PluginLoader.stubs(:directories).returns(['synthetic'])
          get '/news/1.json', :headers => headers
          assert_response :success
          assert_nil response.headers[OWNER_HEADER]
        end
      end
    end
  end

  test 'private or disabled-module News cannot approve ownership' do
    with_owner_utc do
      with_owner_token do
        with_empty_plugins do
          headers = {OWNER_HEADER => OWNER_TOKEN}
          get '/news/3.json', :headers => headers
          assert_response :unauthorized
          assert_nil response.headers[OWNER_HEADER]

          get '/news/3.json', :headers => credentials('admin').merge(headers)
          assert_response :success
          assert_nil response.headers[OWNER_HEADER]

          module_record = EnabledModule.find_by!(:project_id => 1, :name => 'news')
          begin
            module_record.destroy!
            get '/news/1.json', :headers => credentials('admin').merge(headers)
            assert_not_equal 204, response.status
            assert_nil response.headers[OWNER_HEADER]
          ensure
            EnabledModule.create!(:project_id => 1, :name => 'news')
          end
        end
      end
    end
  end

  test 'a public News reparent can change view permission between projects' do
    news = News.find(1)
    destination = Project.find(3)
    role = Role.non_member
    original_permissions = role.permissions.dup
    original_project_id = news.project_id
    module_record = EnabledModule.find_by(:project_id => destination.id, :name => 'news')
    created_module = EnabledModule.create!(:project_id => destination.id, :name => 'news') unless module_record
    begin
      role.remove_permission!(:view_news)
      assert User.find(2).allowed_to?(:view_news, Project.find(1))
      assert_not User.find(2).allowed_to?(:view_news, destination)
      with_owner_utc do
        with_owner_token do
          with_empty_plugins do
            headers = credentials('jsmith').merge(OWNER_HEADER => OWNER_TOKEN)
            get '/news/1.json', :headers => headers
            assert_response :no_content
            assert_equal original_project_id.to_s, response.headers[PROJECT_ID_HEADER]
            news.update_column(:project_id, destination.id)
            get '/news/1.json', :headers => headers
            assert_response :forbidden
            assert_nil response.headers[OWNER_HEADER]
          end
        end
      end
    ensure
      news.update_column(:project_id, original_project_id)
      role.update_column(:permissions, original_permissions)
      created_module&.destroy!
    end
  end

  private

  def with_owner_utc
    previous = ENV['TZ']
    ENV['TZ'] = 'UTC'
    yield
  ensure
    ENV['TZ'] = previous
  end

  def with_owner_token
    previous = ENV['REDMINE_PYTHON_FRONT_NEWS_DETAIL_OWNER_TOKEN']
    ENV['REDMINE_PYTHON_FRONT_NEWS_DETAIL_OWNER_TOKEN'] = OWNER_TOKEN
    yield
  ensure
    ENV['REDMINE_PYTHON_FRONT_NEWS_DETAIL_OWNER_TOKEN'] = previous
  end

  def with_empty_plugins
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    Redmine::PluginLoader.stubs(:directories).returns([])
    yield
  end

  def assert_python_news_matches(news_id)
    database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
    database = Rails.root.join(database) unless database.absolute?
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_news_route import news_detail_json
      sys.stdout.buffer.write(news_detail_json(
          Path(sys.argv[2]), int(sys.argv[3]),
          expected_project_id=int(sys.argv[4]), expected_author_id=int(sys.argv[5])
      ))
    PYTHON
    environment = {
      'PATH' => ENV.fetch('PATH', '/usr/bin:/bin'),
      'PYTHONUTF8' => '1',
      'PYTHONDONTWRITEBYTECODE' => '1',
      'TZ' => 'UTC'
    }
    candidate, _error, status = Open3.capture3(
      environment, 'python3', '-c', script, Rails.root.join('tools').to_s,
      database.to_s, news_id.to_s, News.find(news_id).project_id.to_s,
      News.find(news_id).author_id.to_s, :chdir => Rails.root.to_s,
      :unsetenv_others => true
    )
    assert status.success?, "Python News renderer failed (exit #{status.exitstatus})"
    assert_equal response.body, candidate, 'Python News JSON differs from Rails bytes'
  end
end
