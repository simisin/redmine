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
    Setting.rest_api_enabled = '1'
    @request.env[Redmine::GitHost::Ingress::TLS_VERIFIED_KEY] = true
    @request.headers['X-Redmine-API-Key'] = manager.api_key
    User.current = nil
  end

  def teardown
    GitHostConnection.where(id: @connection.id).delete_all if @connection
    Setting.rest_api_enabled = @saved_rest_api_setting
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
