# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../test_helper'
require 'open3'
require 'pathname'

class PythonGitHostConnectionsIndexShadowTest < Redmine::ControllerTest
  tests GitHostConnectionsController
  self.use_transactional_tests = false

  def setup
    super
    @project = Project.find('ecookbook')
    manager = User.find_by_login('jsmith')
    @saved_rest_api_setting = Setting.rest_api_enabled
    @saved_owner_mode = ENV['REDMINE_GIT_HOST_CONNECTIONS_INDEX_OWNER']
    @saved_owner_token = ENV['REDMINE_GIT_HOST_CONNECTIONS_INDEX_OWNER_TOKEN']
    Setting.rest_api_enabled = '1'
    Redmine::PluginLoader.stubs(:directories).returns([])
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    @request.env[Redmine::GitHost::Ingress::TLS_VERIFIED_KEY] = true
    @request.headers['X-Redmine-API-Key'] = manager.api_key
    User.current = nil
  end

  def teardown
    GitHostConnection.where(id: @connection.id).delete_all if @connection
    Setting.rest_api_enabled = @saved_rest_api_setting
    if @saved_owner_mode.nil?
      ENV.delete('REDMINE_GIT_HOST_CONNECTIONS_INDEX_OWNER')
    else
      ENV['REDMINE_GIT_HOST_CONNECTIONS_INDEX_OWNER'] = @saved_owner_mode
    end
    if @saved_owner_token.nil?
      ENV.delete('REDMINE_GIT_HOST_CONNECTIONS_INDEX_OWNER_TOKEN')
    else
      ENV['REDMINE_GIT_HOST_CONNECTIONS_INDEX_OWNER_TOKEN'] = @saved_owner_token
    end
    User.current = nil
    super
  end

  test 'manager index JSON matches Python bytes without exposing encrypted secret' do
    skip 'The Git host index shadow uses SQLite only' unless sqlite_adapter?
    @connection = GitHostConnection.new(project: @project, provider: 'github')
    @connection.secret = 'synthetic-shadow-secret'
    @connection.save!

    get :index, params: {project_id: @project.identifier}, format: :json
    assert_response :success
    body = response.body.b
    payload = JSON.parse(body)
    assert_includes payload.map { |row| row.fetch('id') }, @connection.id
    assert_not_includes body, 'synthetic-shadow-secret'
    assert_not_includes body, @connection.secret_ciphertext
    rendered, errors, status = shadow_process(body)
    assert status.success?, errors
    assert_equal body, rendered.b
  end

  test 'Rails rejects an index request without the required API key' do
    @request.headers['X-Redmine-API-Key'] = nil
    get :index, params: {project_id: @project.identifier}, format: :json
    assert_response :unauthorized
  end

  test 'manager preflight binds the exact Rails JSON and keeps approval private' do
    skip 'The Git host index owner uses SQLite only' unless sqlite_adapter?
    @connection = GitHostConnection.new(project: @project, provider: 'github')
    @connection.secret = 'synthetic-shadow-secret'
    @connection.save!
    @request.headers['Accept'] = 'application/json'
    get :index, params: {project_id: @project.identifier}
    assert_response :success
    ordinary_body = response.body.b

    token = 'A' * 48
    ENV['REDMINE_GIT_HOST_CONNECTIONS_INDEX_OWNER'] = '1'
    ENV['REDMINE_GIT_HOST_CONNECTIONS_INDEX_OWNER_TOKEN'] = token
    @request.headers['X-Redmine-Python-Git-Connections-Index-Preflight'] = token
    get :index, params: {project_id: @project.identifier}
    assert_response :no_content
    assert_empty response.body
    assert_equal 'approved', response.headers['X-Redmine-Python-Git-Connections-Index-Preflight']
    assert_equal 'private, no-store', response.headers['Cache-Control']
    assert_equal @project.id.to_s, response.headers['X-Redmine-Python-Git-Connections-Index-Project-ID']
    assert_equal '1', response.headers['X-Redmine-Python-Git-Connections-Index-Count']
    assert_equal @connection.id.to_s, response.headers['X-Redmine-Python-Git-Connections-Index-IDs']
    actor = response.headers['X-Redmine-Python-Git-Connections-Index-Actor-ID']
    bound = "git-host-connections-index-v1\0#{@project.id}\0#{actor}\0".b + ordinary_body
    assert_equal Digest::SHA256.hexdigest(bound),
                 response.headers['X-Redmine-Python-Git-Connections-Index-Digest']
    assert_not response.headers.key?('Set-Cookie')
    assert_not response.headers.key?('ETag')

    Redmine::PluginLoader.stubs(:directories).returns(['/tmp/plugin'])
    get :index, params: {project_id: @project.identifier}
    assert_response :success
    assert_equal ordinary_body, response.body.b
    assert_not response.headers.key?('X-Redmine-Python-Git-Connections-Index-Preflight')
  end

  private

  def sqlite_adapter?
    ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
  end

  def shadow_process(body)
    database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
    database = Rails.root.join(database) unless database.absolute?
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_git_host_connections_index_shadow import git_host_connections_index_shadow_json
      sys.stdout.buffer.write(git_host_connections_index_shadow_json(
          Path(sys.argv[2]), sys.argv[3], sys.stdin.buffer.read()))
    PYTHON
    Open3.capture3(
      {'PYTHONUTF8' => '1', 'PYTHONDONTWRITEBYTECODE' => '1'},
      '/usr/bin/python3', '-I', '-S', '-c', script,
      Rails.root.join('tools').to_s, database.to_s, @project.identifier,
      stdin_data: body.dup.force_encoding(Encoding::UTF_8)
    )
  end
end
