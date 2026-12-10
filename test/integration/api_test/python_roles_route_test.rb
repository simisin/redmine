# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'
require 'pathname'

class Redmine::ApiTest::PythonRolesRouteTest < Redmine::ApiTest::Base
  # The Python subprocess must see committed SQLite fixtures.
  self.use_transactional_tests = false
  OWNER_HEADER = 'X-Redmine-Python-Roles-Preflight'
  OWNER_TOKEN = 'synthetic-roles-token-with-no-production-use'

  def setup
    Setting.stubs(:rest_api_enabled=)
    Setting.stubs(:rest_api_enabled?).returns(true)
    super
    Setting.stubs(:login_required?).returns(false)
  end

  test 'anonymous role JSON matches independent Python bytes' do
    require_sqlite_candidate
    get '/roles.json'
    assert_response :success
    assert_equal [1, 2, 3], response.parsed_body.fetch('roles').map {|role| role.fetch('id')}
    assert_python_roles_match
  end

  test 'nonadmin API key role JSON matches independent Python bytes' do
    require_sqlite_candidate
    token = Token.create!(:user => User.find(2), :action => 'api')
    get '/roles.json', :headers => {'X-Redmine-API-Key' => token.value}
    assert_response :success
    assert_python_roles_match
  ensure
    token&.destroy
  end

  test 'invalid API key follows anonymous access when login is optional' do
    require_sqlite_candidate
    get '/roles.json', :headers => {'X-Redmine-API-Key' => 'invalid'}
    assert_response :success
    assert_python_roles_match
  end

  test 'Unicode and HTML-sensitive role names match independent Python bytes' do
    require_sqlite_candidate
    role = Role.find(2)
    previous_name = role.name
    role.update_columns(:name => '日本語 "Role" & <developer> \u2028 \u2029')
    get '/roles.json'
    assert_response :success
    assert_python_roles_match
  ensure
    role&.update_columns(:name => previous_name) if previous_name
  end

  test 'login-required anonymous and invalid-key role requests are denied' do
    Setting.stubs(:login_required?).returns(true)
    get '/roles.json'
    assert_response :unauthorized
    get '/roles.json', :headers => {'X-Redmine-API-Key' => 'invalid'}
    assert_response :unauthorized
  end

  test 'private preflight follows Rails access and skips core rendering' do
    with_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([])
      get '/roles.json', :headers => {OWNER_HEADER => OWNER_TOKEN}
      assert_response :no_content
      assert_equal 'approved', response.headers[OWNER_HEADER]
      assert_empty response.body

      Setting.stubs(:login_required?).returns(true)
      get '/roles.json', :headers => {OWNER_HEADER => OWNER_TOKEN}
      assert_response :unauthorized
      token = Token.create!(:user => User.find(2), :action => 'api')
      get '/roles.json', :headers => {OWNER_HEADER => OWNER_TOKEN, 'X-Redmine-API-Key' => token.value}
      assert_response :no_content
    ensure
      token&.destroy
    end
  end

  test 'invalid token and plugin presence preserve Rails JSON' do
    with_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([])
      get '/roles.json', :headers => {OWNER_HEADER => 'invalid'}
      assert_response :success
      get '/roles.json?unused=1', :headers => {OWNER_HEADER => OWNER_TOKEN}
      assert_response :success

      Redmine::Plugin.stubs(:registered_plugins).returns({:synthetic => Object.new})
      get '/roles.json', :headers => {OWNER_HEADER => OWNER_TOKEN}
      assert_response :success

      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns(['synthetic'])
      get '/roles.json', :headers => {OWNER_HEADER => OWNER_TOKEN}
      assert_response :success
    end
  end

  test 'XML and HTML role requests preserve Rails behavior' do
    with_owner_token do
      get '/roles.xml', :headers => {OWNER_HEADER => OWNER_TOKEN}
      assert_response :success
      assert_equal 'application/xml', response.media_type
      get '/roles', :headers => {OWNER_HEADER => OWNER_TOKEN}
      assert_response :redirect
    end
  end

  private

  def require_sqlite_candidate
    skip 'The Python roles owner supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
  end

  def with_owner_token
    previous = ENV['REDMINE_PYTHON_FRONT_ROLES_OWNER_TOKEN']
    ENV['REDMINE_PYTHON_FRONT_ROLES_OWNER_TOKEN'] = OWNER_TOKEN
    yield
  ensure
    ENV['REDMINE_PYTHON_FRONT_ROLES_OWNER_TOKEN'] = previous
  end

  def assert_python_roles_match
    roles = response.parsed_body.fetch('roles')
    assert_kind_of Array, roles
    assert_equal Role.givable.count, roles.length
    database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
    database = Rails.root.join(database) unless database.absolute?
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_roles_route import roles_json
      sys.stdout.buffer.write(roles_json(Path(sys.argv[2])))
    PYTHON
    environment = {
      'PATH' => ENV.fetch('PATH', '/usr/bin:/bin'),
      'PYTHONUTF8' => '1',
      'PYTHONDONTWRITEBYTECODE' => '1'
    }
    candidate, _error, status = Open3.capture3(
      environment, 'python3', '-c', script, Rails.root.join('tools').to_s,
      database.to_s, :chdir => Rails.root.to_s, :unsetenv_others => true
    )
    assert status.success?, "Python roles renderer failed (exit #{status.exitstatus})"
    assert_equal response.body, candidate, 'Python roles JSON differs from Rails bytes'
  end
end
