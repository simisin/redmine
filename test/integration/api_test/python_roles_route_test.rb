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
  DETAIL_OWNER_HEADER = 'X-Redmine-Python-Role-Detail-Preflight'
  DETAIL_OWNER_TOKEN = 'synthetic-role-detail-token-for-tests-only'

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

  test 'ordinary role detail matches committed Python bytes and preserves index bytes' do
    require_sqlite_candidate
    with_rest_api_setting do
      get '/roles.json', :headers => credentials('admin')
      assert_response :success
      original_index = response.body
      [1, 2].each do |id|
        get "/roles/#{id}.json", :headers => credentials('admin')
        assert_response :success
        assert_python_role_detail_match(id)
      end
      role = Role.find(2)
      original = [role.name, role.assignable, role.issues_visibility,
                  role.time_entries_visibility, role.users_visibility, role.read_attribute_before_type_cast(:permissions)]
      begin
        role.update_columns(:name => "日本語 & <>\u2028\u2029", :assignable => false,
                            :issues_visibility => 'own', :time_entries_visibility => 'own',
                            :users_visibility => 'members_of_visible_projects',
                            :permissions => "---\n- :view_issues\n- :edit_issues\n- :view_issues\n")
        get '/roles/2.json', :headers => credentials('admin')
        assert_response :success
        assert_python_role_detail_match(2)
        assert_equal %w[view_issues edit_issues view_issues], response.parsed_body.fetch('role').fetch('permissions')
      ensure
        role.update_columns(:name => original[0], :assignable => original[1],
                            :issues_visibility => original[2], :time_entries_visibility => original[3],
                            :users_visibility => original[4], :permissions => original[5])
      end
      get '/roles.json', :headers => credentials('admin')
      assert_equal original_index, response.body
      assert_python_roles_match
    end
  end

  test 'role detail preflight follows Rails admin access and plugin gates' do
    require_sqlite_candidate
    with_detail_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([])
      headers = credentials('admin').merge(DETAIL_OWNER_HEADER => DETAIL_OWNER_TOKEN)
      get '/roles/1.json', :headers => headers
      assert_response :no_content
      assert_equal 'approved', response.headers[DETAIL_OWNER_HEADER]
      assert_equal '1', response.headers['X-Redmine-Python-Role-Detail-Role-ID']
      assert_equal User.find_by_login('admin').id.to_s, response.headers['X-Redmine-Python-Role-Detail-Admin-ID']
      assert_match(/\A[0-9a-f]{64}\z/, response.headers['X-Redmine-Python-Role-Detail-Digest'])

      get '/roles/1.json', :headers => credentials('jsmith').merge(DETAIL_OWNER_HEADER => DETAIL_OWNER_TOKEN)
      assert_response :success
      assert_nil response.headers[DETAIL_OWNER_HEADER]
      get '/roles/1.json', :headers => {DETAIL_OWNER_HEADER => DETAIL_OWNER_TOKEN}
      assert_not_equal 204, response.status
      get '/roles/4.json', :headers => headers
      assert_response :success
      assert_nil response.headers[DETAIL_OWNER_HEADER]
      get '/roles/999999.json', :headers => headers
      assert_response :not_found

      get '/roles/1.json', :headers => credentials('admin').merge(DETAIL_OWNER_HEADER => 'wrong')
      assert_response :success
      Redmine::Plugin.stubs(:registered_plugins).returns({:synthetic => Object.new})
      get '/roles/1.json', :headers => headers
      assert_response :success
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns(['synthetic'])
      get '/roles/1.json', :headers => headers
      assert_response :success
    end
  end

  test 'role detail preflight rejects unsupported requests and preserves body cursor' do
    require_sqlite_candidate
    with_detail_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([])
      headers = credentials('admin').merge(DETAIL_OWNER_HEADER => DETAIL_OWNER_TOKEN)
      ['/roles/01.json', '/roles/1.json?callback=x', '/roles/1.json?include=permissions'].each do |path|
        get path, :headers => headers
        assert_not_equal 204, response.status
      end
      get '/roles/1.json', :headers => headers.merge('If-None-Match' => '"old"')
      assert_not_equal 204, response.status
      get '/roles/1.json', :headers => headers.merge('Range' => 'bytes=0-1')
      assert_not_equal 204, response.status
      get '/roles/1.json', :headers => headers.merge('X-Redmine-Nometa' => '1')
      assert_not_equal 204, response.status
      [0, 7].each do |position|
        body = StringIO.new('payload')
        body.seek(position)
        get '/roles/1.json', :headers => headers,
            :env => {'rack.input' => body, 'CONTENT_LENGTH' => '0'}
        assert_not_equal 204, response.status
        assert_equal position, body.pos
      end
      reader, writer = IO.pipe
      writer.close
      begin
        get '/roles/1.json', :headers => headers,
            :env => {'rack.input' => reader, 'CONTENT_LENGTH' => '0'}
        assert_response :success
        assert_equal 1, response.parsed_body.fetch('role').fetch('id')
        assert_nil response.headers[DETAIL_OWNER_HEADER]
      ensure
        reader.close
      end
      Setting.stubs(:rest_api_enabled?).returns(false)
      get '/roles/1.json', :headers => headers
      assert_not_equal 204, response.status
    end
  end

  test 'role detail remains Rails-owned on non-SQLite databases' do
    skip 'SQLite role owner can be approved here' if ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    with_detail_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([])
      get '/roles/1.json', :headers => credentials('admin').merge(DETAIL_OWNER_HEADER => DETAIL_OWNER_TOKEN)
      assert_response :success
      assert_nil response.headers[DETAIL_OWNER_HEADER]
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

  def with_detail_owner_token
    previous = [ENV['REDMINE_PYTHON_FRONT_ROLE_DETAIL_OWNER'],
                ENV['REDMINE_PYTHON_FRONT_ROLE_DETAIL_OWNER_TOKEN']]
    ENV['REDMINE_PYTHON_FRONT_ROLE_DETAIL_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_ROLE_DETAIL_OWNER_TOKEN'] = DETAIL_OWNER_TOKEN
    yield
  ensure
    ENV['REDMINE_PYTHON_FRONT_ROLE_DETAIL_OWNER'] = previous&.[](0)
    ENV['REDMINE_PYTHON_FRONT_ROLE_DETAIL_OWNER_TOKEN'] = previous&.[](1)
  end

  def with_rest_api_setting
    setting = Setting.find_by(:name => 'rest_api_enabled')
    existed = !setting.nil?
    previous = setting&.value
    if setting
      setting.update_columns(:value => '1')
    else
      setting = Setting.create!(:name => 'rest_api_enabled', :value => '1')
    end
    yield
  ensure
    if existed
      setting&.update_columns(:value => previous)
    else
      setting&.destroy
    end
  end

  def assert_python_role_detail_match(role_id)
    data = response.parsed_body.fetch('role')
    fields = [data.fetch('name'), data.fetch('assignable'), data.fetch('issues_visibility'),
              data.fetch('time_entries_visibility'), data.fetch('users_visibility')]
    permissions = data.fetch('permissions')
    values = fields + [permissions.length] + permissions
    digest = Digest::SHA256.hexdigest(values.map do |value|
      case value
      when nil then 'N'.b
      when true then 'T'.b
      when false then 'F'.b
      when Integer then "I#{value}:".b
      when String
        encoded = value.encode(Encoding::UTF_8).b
        "S#{encoded.bytesize}:".b + encoded
      end
    end.join)
    database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
    database = Rails.root.join(database) unless database.absolute?
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_roles_route import role_detail_json
      sys.stdout.buffer.write(role_detail_json(
          Path(sys.argv[2]), int(sys.argv[3]), expected_role_id=int(sys.argv[3]),
          expected_admin_id=int(sys.argv[4]), expected_digest=sys.argv[5]))
    PYTHON
    environment = {
      'PATH' => ENV.fetch('PATH', '/usr/bin:/bin'), 'PYTHONUTF8' => '1',
      'PYTHONDONTWRITEBYTECODE' => '1'
    }
    candidate, error, status = Open3.capture3(
      environment, 'python3', '-c', script, Rails.root.join('tools').to_s,
      database.to_s, role_id.to_s, User.find_by_login('admin').id.to_s,
      digest, :chdir => Rails.root.to_s, :unsetenv_others => true
    )
    assert status.success?, "Python role detail renderer failed (exit #{status.exitstatus}): #{error.lines.last}"
    assert_equal response.body, candidate, 'Python role detail JSON differs from Rails bytes'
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
