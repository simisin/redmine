# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'digest'
require 'open3'
require 'pathname'

class Redmine::ApiTest::PythonNewsIndexRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false
  OWNER_HEADER = 'X-Redmine-Python-News-Index-Preflight'
  OWNER_TOKEN = 'synthetic-news-index-owner-token-for-tests-only'

  def setup
    super
    skip 'The Python News index owner supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    Setting.login_required = '0'
  end

  test 'committed Rails News index bytes match independent Python' do
    with_owner_utc do
      get '/projects/1/news.json'
      assert_response :success
      assert_equal '1', Setting.find_by(:name => 'rest_api_enabled').read_attribute(:value)
      assert_python_news_index_matches(1)

      news = News.find(1)
      previous = news.attributes.slice('title', 'summary', 'description', 'created_on')
      begin
        news.update_columns(
          :title => "日本語 & <Title> \u2028",
          :summary => nil,
          :description => 'Description & <body>',
          :created_on => Time.utc(2026, 12, 11, 1, 2, 3)
        )
        get '/projects/1/news.json'
        assert_response :success
        assert_nil response.parsed_body.fetch('news').first.fetch('summary')
        assert_python_news_index_matches(1)
      ensure
        news.update_columns(previous)
      end
    end
  end

  test 'default 25-row boundary and total count match Rails bytes' do
    with_owner_utc do
      rows = (1..23).map do |number|
        {
          :project_id => 1, :author_id => 2,
          :title => "Python index parity #{number}",
          :summary => '', :description => 'Bounded page',
          :created_on => Time.utc(2026, 12, 11, 1, 0, number)
        }
      end
      News.insert_all!(rows)
      get '/projects/1/news.json'
      assert_response :success
      assert_equal 25, response.parsed_body.fetch('total_count')
      assert_python_news_index_matches(1)

      last_row = {
        :project_id => 1, :author_id => 2,
        :title => 'Python index parity 24',
        :summary => nil, :description => 'Bounded page',
        :created_on => Time.utc(2026, 12, 11, 1, 0, 24)
      }
      News.insert_all!([last_row])
      get '/projects/1/news.json'
      assert_response :success
      assert_equal 26, response.parsed_body.fetch('total_count')
      assert_equal 25, response.parsed_body.fetch('news').size
      assert_python_news_index_matches(1)
    ensure
      News.where("title LIKE 'Python index parity %'").delete_all
    end
  end

  test 'preflight binds anonymous project group and role without memberships' do
    with_owner_utc do
      with_owner_token do
        with_empty_plugins do
          get '/projects/1/news.json', :headers => {OWNER_HEADER => OWNER_TOKEN}
          assert_response :no_content
          assert_equal 'approved', response.headers[OWNER_HEADER]
          assert_equal '1', response.headers['X-Redmine-Python-News-Index-Project-ID']
          assert_equal User.anonymous.id.to_s, response.headers['X-Redmine-Python-News-Index-Anonymous-ID']
          assert_equal GroupAnonymous.first.id.to_s, response.headers['X-Redmine-Python-News-Index-Group-ID']
          assert_equal Role.anonymous.id.to_s, response.headers['X-Redmine-Python-News-Index-Role-ID']
          assert_equal Digest::SHA256.hexdigest(Role.anonymous.read_attribute_before_type_cast(:permissions)), response.headers['X-Redmine-Python-News-Index-Role-Digest']
          assert_empty response.body

          get '/projects/ecookbook/news.json', :headers => {OWNER_HEADER => OWNER_TOKEN}
          assert_response :success
          assert_nil response.headers[OWNER_HEADER]
          get '/projects/1/news.json?limit=1', :headers => {OWNER_HEADER => OWNER_TOKEN}
          assert_response :success
          assert_nil response.headers[OWNER_HEADER]
          get '/projects/2/news.json', :headers => {OWNER_HEADER => OWNER_TOKEN}
          assert_not_equal 204, response.status
          assert_nil response.headers[OWNER_HEADER]

          api_token = Token.create!(:user => User.find(1), :action => 'api')
          begin
            get '/projects/1/news.json', :headers => {'X-Redmine-API-Key' => api_token.value, OWNER_HEADER => OWNER_TOKEN}
            assert_response :success
            assert_nil response.headers[OWNER_HEADER]
          ensure
            api_token.destroy
          end
        end
      end
    end
  end

  test 'target project role overrides and plugin directories stay with Rails' do
    with_owner_utc do
      with_owner_token do
        with_empty_plugins do
          [User.anonymous.id, GroupAnonymous.first.id].each do |principal_id|
            member = Member.new(:project_id => 1, :user_id => principal_id)
            member.save!(:validate => false)
            begin
              get '/projects/1/news.json', :headers => {OWNER_HEADER => OWNER_TOKEN}
              assert_not_equal 204, response.status
              assert_nil response.headers[OWNER_HEADER]
              MemberRole.create!(:member => member, :role => Role.find(1))
              get '/projects/1/news.json', :headers => {OWNER_HEADER => OWNER_TOKEN}
              assert_not_equal 204, response.status
              assert_nil response.headers[OWNER_HEADER]
            ensure
              member.destroy!
            end
          end
          Redmine::PluginLoader.stubs(:directories).returns(['synthetic'])
          get '/projects/1/news.json', :headers => {OWNER_HEADER => OWNER_TOKEN}
          assert_response :success
          assert_nil response.headers[OWNER_HEADER]
        end
      end
    end
  end

  test 'changed settings stay on Rails and do not approve the index' do
    with_owner_utc do
      with_owner_token do
        with_empty_plugins do
          Setting.login_required = '1'
          get '/projects/1/news.json', :headers => {OWNER_HEADER => OWNER_TOKEN}
          assert_not_equal 204, response.status
          assert_nil response.headers[OWNER_HEADER]
          Setting.login_required = '0'
          Setting.user_format = :lastname_firstname
          get '/projects/1/news.json', :headers => {OWNER_HEADER => OWNER_TOKEN}
          assert_response :success
          assert_nil response.headers[OWNER_HEADER]
        ensure
          Setting.login_required = '0'
          Setting.user_format = :firstname_lastname
        end
      end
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
    previous = ENV['REDMINE_PYTHON_FRONT_NEWS_INDEX_OWNER_TOKEN']
    ENV['REDMINE_PYTHON_FRONT_NEWS_INDEX_OWNER_TOKEN'] = OWNER_TOKEN
    yield
  ensure
    ENV['REDMINE_PYTHON_FRONT_NEWS_INDEX_OWNER_TOKEN'] = previous
  end

  def with_empty_plugins
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    Redmine::PluginLoader.stubs(:directories).returns([])
    yield
  end

  def assert_python_news_index_matches(project_id)
    database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
    database = Rails.root.join(database) unless database.absolute?
    role = Role.anonymous
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_news_index_route import news_index_json
      sys.stdout.buffer.write(news_index_json(
          Path(sys.argv[2]), int(sys.argv[3]),
          expected_project_id=int(sys.argv[3]),
          expected_anonymous_id=int(sys.argv[4]),
          expected_group_id=int(sys.argv[5]),
          expected_role_id=int(sys.argv[6]),
          expected_role_digest=sys.argv[7]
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
      database.to_s, project_id.to_s, User.anonymous.id.to_s,
      GroupAnonymous.first.id.to_s, role.id.to_s,
      Digest::SHA256.hexdigest(role.read_attribute_before_type_cast(:permissions)),
      :chdir => Rails.root.to_s, :unsetenv_others => true
    )
    assert status.success?, "Python News index renderer failed (exit #{status.exitstatus})"
    assert_equal response.body, candidate, 'Python News index JSON differs from Rails bytes'
  end
end
