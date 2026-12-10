# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'
require 'pathname'

class Redmine::ApiTest::PythonGroupsRouteTest < Redmine::ApiTest::Base
  # Python reads committed rows from a separate SQLite connection.
  self.use_transactional_tests = false
  OWNER_HEADER = 'X-Redmine-Python-Groups-Preflight'
  OWNER_TOKEN = 'synthetic-groups-token-with-no-production-use'

  def setup
    Setting.stubs(:rest_api_enabled=)
    Setting.stubs(:rest_api_enabled?).returns(true)
    super
  end

  test 'administrator group JSON matches independent Python bytes' do
    require_sqlite_candidate
    before = Group.count
    get '/groups.json', :headers => credentials('admin')
    assert_response :success
    assert_equal before, Group.count
    assert_python_groups_candidate_matches(:independent => true)
    assert_python_groups_candidate_matches
  end

  test 'administrator API key group JSON matches independent Python bytes' do
    require_sqlite_candidate
    token = Token.create!(:user => User.find(1), :action => 'api')
    get '/groups.json', :headers => {'X-Redmine-API-Key' => token.value}
    assert_response :success
    assert_python_groups_candidate_matches(:independent => true)
  ensure
    token&.destroy
  end

  test 'HTML-sensitive Unicode group name matches actual Rails JSON bytes' do
    require_sqlite_candidate
    group = Group.create!(:lastname => "日本語 & <group> \u2028 \u2029")
    get '/groups.json', :headers => credentials('admin')
    assert_response :success
    assert_python_groups_candidate_matches(:independent => true)
  ensure
    group&.destroy
  end

  test 'private preflight follows Rails administrator authorization' do
    with_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([])
      GroupCustomField.stubs(:exists?).returns(false)
      get '/groups.json', :headers => credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
      assert_response :no_content
      assert_equal 'approved', response.headers[OWNER_HEADER]
      assert_empty response.body

      get '/groups.json', :headers => {OWNER_HEADER => OWNER_TOKEN}
      assert_response :unauthorized
      get '/groups.json', :headers => credentials('jsmith').merge(OWNER_HEADER => OWNER_TOKEN)
      assert_response :forbidden
    end
  end

  test 'JSON session alone cannot approve private preflight' do
    with_owner_token do
      post '/login', :params => {:username => 'admin', :password => 'admin'}
      assert_response :redirect
      get '/groups.json', :headers => {OWNER_HEADER => OWNER_TOKEN}
      assert_response :unauthorized
    end
  end

  test 'disabled REST API cannot approve private preflight' do
    with_owner_token do
      Setting.stubs(:rest_api_enabled?).returns(false)
      get '/groups.json', :headers => credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
      assert_response :forbidden
      assert_nil response.headers[OWNER_HEADER]
    end
  end

  test 'invalid marker, query and custom fields preserve Rails JSON' do
    with_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([])
      get '/groups.json', :headers => credentials('admin').merge(OWNER_HEADER => 'invalid')
      assert_response :success
      get '/groups.json?builtin=1', :headers => credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
      assert_response :success
      assert response.parsed_body.fetch('groups').any? {|group| group.key?('builtin')}
      get '/groups.json?unused=1', :headers => credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
      assert_response :success

      GroupCustomField.stubs(:exists?).returns(true)
      get '/groups.json', :headers => credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
      assert_response :success
    end
  end

  test 'registered or unregistered plugins preserve Rails JSON' do
    with_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({:synthetic => Object.new})
      Redmine::PluginLoader.stubs(:directories).returns([])
      get '/groups.json', :headers => credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
      assert_response :success
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns(['synthetic'])
      get '/groups.json', :headers => credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
      assert_response :success
    end
  end

  private

  def require_sqlite_candidate
    skip 'The group candidate supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
  end

  def with_owner_token
    previous = ENV['REDMINE_PYTHON_FRONT_GROUPS_OWNER_TOKEN']
    ENV['REDMINE_PYTHON_FRONT_GROUPS_OWNER_TOKEN'] = OWNER_TOKEN
    yield
  ensure
    ENV['REDMINE_PYTHON_FRONT_GROUPS_OWNER_TOKEN'] = previous
  end

  def assert_python_groups_candidate_matches(independent: false)
    groups = response.parsed_body.fetch('groups')
    assert_kind_of Array, groups
    assert_equal Group.givable.count, groups.length

    database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
    database = Rails.root.join(database) unless database.absolute?
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_groups_route import groups_json, groups_json_with_oracle
      sys.stdout.buffer.write(
        groups_json(Path(sys.argv[2])) if sys.argv[3] == 'independent'
        else groups_json_with_oracle(Path(sys.argv[2]), sys.stdin.buffer.read())
      )
    PYTHON
    environment = {
      'PATH' => ENV.fetch('PATH', '/usr/bin:/bin'),
      'PYTHONUTF8' => '1',
      'PYTHONDONTWRITEBYTECODE' => '1'
    }
    candidate, _error, status = Open3.capture3(
      environment,
      'python3', '-c', script, Rails.root.join('tools').to_s,
      database.to_s, independent ? 'independent' : 'shadow',
      :stdin_data => response.body,
      :chdir => Rails.root.to_s,
      :unsetenv_others => true
    )
    assert status.success?, "Python group candidate failed (exit #{status.exitstatus})"
    assert response.body == candidate, 'Python group JSON differs from Rails bytes'
  end
end
