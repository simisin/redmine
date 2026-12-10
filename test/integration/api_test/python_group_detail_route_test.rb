# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'
require 'pathname'

class Redmine::ApiTest::PythonGroupDetailRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false
  OWNER_HEADER = 'X-Redmine-Python-Group-Detail-Preflight'
  OWNER_TOKEN = 'synthetic-group-detail-owner-token-123456'

  def setup
    Setting.stubs(:rest_api_enabled=)
    Setting.stubs(:rest_api_enabled?).returns(true)
    super
  end

  test 'ordinary group JSON matches independent Python bytes' do
    require_sqlite_candidate
    get '/groups/10.json', :headers => credentials('admin')
    assert_response :success
    assert_equal 'application/json', response.media_type
    assert_equal({'id' => 10, 'name' => 'A Team'}, response.parsed_body.fetch('group'))
    assert_python_detail_matches(10)
  end

  test 'Unicode and HTML-sensitive group JSON matches independent Python bytes' do
    require_sqlite_candidate
    group = Group.create!(:lastname => "日本語 & <group> \u2028 \u2029")
    get "/groups/#{group.id}.json", :headers => credentials('admin')
    assert_response :success
    assert_python_detail_matches(group.id)
  ensure
    group&.destroy
  end

  test 'administrator preflight requires authenticated canonical ordinary group' do
    with_owner_token do
      with_empty_plugin_registry do
        GroupCustomField.stubs(:exists?).returns(false)
        get '/groups/10.json', :headers => credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
        if sqlite_candidate?
          assert_response :no_content
          assert_equal 'approved', response.headers[OWNER_HEADER]
          assert_empty response.body
        else
          assert_response :success
          assert_nil response.headers[OWNER_HEADER]
        end

        token = Token.create!(:user => User.find(1), :action => 'api')
        get '/groups/10.json', :headers => {'X-Redmine-API-Key' => token.value, OWNER_HEADER => OWNER_TOKEN}
        if sqlite_candidate?
          assert_response :no_content
          assert_equal 'approved', response.headers[OWNER_HEADER]
        else
          assert_response :success
          assert_nil response.headers[OWNER_HEADER]
        end

        get '/groups/10.json', :headers => {OWNER_HEADER => OWNER_TOKEN}
        assert_response :success
        assert_nil response.headers[OWNER_HEADER]
        get '/groups/10.json', :headers => {'X-Redmine-API-Key' => 'invalid', OWNER_HEADER => OWNER_TOKEN}
        assert_nil response.headers[OWNER_HEADER]

        get '/groups/10.json', :headers => credentials('dlopper').merge(OWNER_HEADER => OWNER_TOKEN)
        assert_response :success
        assert_nil response.headers[OWNER_HEADER]

        Group.stubs(:visible).returns(Group.none)
        get '/groups/10.json', :headers => credentials('dlopper').merge(OWNER_HEADER => OWNER_TOKEN)
        assert_response :not_found
        assert_nil response.headers[OWNER_HEADER]
        Group.unstub(:visible)

        get '/groups/12.json', :headers => credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
        assert_response :success
        assert_nil response.headers[OWNER_HEADER]
        assert response.parsed_body.fetch('group').key?('builtin')
      ensure
        token&.destroy
      end
    end
  end

  test 'JSON session follows Rails API authentication before preflight' do
    with_owner_token do
      with_empty_plugin_registry do
        post '/login', :params => {:username => 'admin', :password => 'admin'}
        assert_response :redirect
        get '/groups/10.json', :headers => {OWNER_HEADER => OWNER_TOKEN}
        assert_response :success
        assert_nil response.headers[OWNER_HEADER]
      end
    end
  end

  test 'query plugin custom fields and invalid marker preserve Rails response' do
    with_owner_token do
      with_empty_plugin_registry do
        get '/groups/10.json?include=users', :headers => credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
        assert_response :success
        assert response.parsed_body.fetch('group').key?('users')

        get '/groups/10.json?include=memberships', :headers => credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
        assert_response :success
        assert response.parsed_body.fetch('group').key?('memberships')

        get '/groups/10.json?unused=1', :headers => credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
        assert_response :success
        get '/groups/10.json', :headers => credentials('admin').merge(OWNER_HEADER => 'wrong')
        assert_response :success

        GroupCustomField.stubs(:exists?).returns(true)
        get '/groups/10.json', :headers => credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
        assert_response :success
      end
      GroupCustomField.unstub(:exists?)
      Redmine::Plugin.stubs(:registered_plugins).returns({:synthetic => Object.new})
      get '/groups/10.json', :headers => credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
      assert_response :success
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns(['synthetic'])
      get '/groups/10.json', :headers => credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
      assert_response :success
    end
  end

  test 'disabled API and missing or noncanonical IDs never approve preflight' do
    with_owner_token do
      with_empty_plugin_registry do
        post '/login', :params => {:username => 'admin', :password => 'admin'}
        assert_response :redirect
        Setting.stubs(:rest_api_enabled?).returns(false)
        get '/groups/10.json', :headers => credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
        assert_response :success
        assert_nil response.headers[OWNER_HEADER]
        get '/groups/010.json', :headers => credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
        assert_nil response.headers[OWNER_HEADER]
        get '/groups/999999.json', :headers => credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
        assert_nil response.headers[OWNER_HEADER]
      end
    end
  end

  private

  def require_sqlite_candidate
    skip 'The group detail owner supports SQLite only' unless sqlite_candidate?
  end

  def sqlite_candidate?
    ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
  end

  def with_owner_token
    previous = ENV['REDMINE_PYTHON_FRONT_GROUP_DETAIL_OWNER_TOKEN']
    ENV['REDMINE_PYTHON_FRONT_GROUP_DETAIL_OWNER_TOKEN'] = OWNER_TOKEN
    yield
  ensure
    ENV['REDMINE_PYTHON_FRONT_GROUP_DETAIL_OWNER_TOKEN'] = previous
  end

  def with_empty_plugin_registry
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    Redmine::PluginLoader.stubs(:directories).returns([])
    yield
  end

  def assert_python_detail_matches(group_id)
    database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
    database = Rails.root.join(database) unless database.absolute?
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_groups_route import group_detail_json
      sys.stdout.buffer.write(group_detail_json(Path(sys.argv[2]), group_id=int(sys.argv[3])))
    PYTHON
    environment = {
      'PATH' => ENV.fetch('PATH', '/usr/bin:/bin'),
      'PYTHONUTF8' => '1',
      'PYTHONDONTWRITEBYTECODE' => '1'
    }
    candidate, _error, status = Open3.capture3(
      environment, 'python3', '-c', script, Rails.root.join('tools').to_s,
      database.to_s, group_id.to_s, :chdir => Rails.root.to_s,
      :unsetenv_others => true
    )
    assert status.success?, "Python group detail failed (exit #{status.exitstatus})"
    assert_equal response.body, candidate, 'Python group detail differs from Rails bytes'
  end
end
