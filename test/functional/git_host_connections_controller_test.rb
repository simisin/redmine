# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../test_helper'
require 'tmpdir'

class GitHostConnectionsControllerTest < Redmine::ControllerTest
  tests GitHostConnectionsController

  setup do
    @project = Project.find('ecookbook')
    manager = User.find_by_login('jsmith')
    assert @project.active?
    assert manager.allowed_to?(:manage_repository, @project)
    @original_rest_api_setting = Setting.rest_api_enabled
    Setting.rest_api_enabled = '1'
    @request.env[Redmine::GitHost::Ingress::TLS_VERIFIED_KEY] = true
    @request.headers['X-Redmine-API-Key'] = manager.api_key
  end

  teardown do
    Setting.rest_api_enabled = @original_rest_api_setting
  end

  def test_project_manager_creates_and_lists_without_exposing_secret
    assert_difference 'GitHostConnection.count', 1 do
      post :create, params: {
        project_id: @project.identifier,
        connection: {provider: 'github', secret: 'synthetic-secret-value'}
      }, format: :json
    end

    assert_response :created
    created = JSON.parse(response.body)
    assert_equal 'github', created['provider']
    assert_not response.body.include?('synthetic-secret-value')
    assert_not created.key?('secret_ciphertext')

    get :index, params: {project_id: @project.identifier}, format: :json
    assert_response :success
    assert_equal created['public_id'], JSON.parse(response.body).first['public_id']
    assert_not response.body.include?('synthetic-secret-value')
  end

  def test_only_server_administrator_can_enable_sync
    repository = Repository::Git.create!(project: @project, identifier: 'managed-sync', url: '/tmp/managed-sync.git')
    attributes = {
      provider: 'github', secret: 'synthetic-secret-value', repository_id: repository.id,
      external_repository_id: '12345', provider_instance: 'github.com', sync_enabled: true
    }

    assert_no_difference 'GitHostConnection.count' do
      post :create, params: {project_id: @project.identifier, connection: attributes}, format: :json
    end
    assert_response :forbidden

    @request.headers['X-Redmine-API-Key'] = User.find_by_login('admin').api_key
    assert_difference 'GitHostConnection.count', 1 do
      post :create, params: {project_id: @project.identifier, connection: attributes}, format: :json
    end
    assert_response :created
    assert repository.reload.git_host_reference_only?
    payload = JSON.parse(response.body)
    assert_equal repository.id, payload['repository_id']
    assert_equal '12345', payload['external_repository_id']
    assert_not_includes response.body, 'synthetic-secret-value'
  end

  def test_administrator_can_bind_gitlab_project_without_exposing_signing_token
    repository = Repository::Git.create!(project: @project, identifier: 'gitlab-managed-sync', url: '/tmp/gitlab-managed-sync.git')
    @request.headers['X-Redmine-API-Key'] = User.find_by_login('admin').api_key
    token = 'whsec_' + Base64.strict_encode64('synthetic-gitlab-test-key')

    assert_difference 'GitHostConnection.count', 1 do
      post :create, params: {
        project_id: @project.identifier,
        connection: {
          provider: 'gitlab', secret: token, repository_id: repository.id,
          external_repository_id: '12345', provider_instance: 'gitlab.example.test',
          sync_enabled: true
        }
      }, format: :json
    end
    assert_response :created
    payload = JSON.parse(response.body)
    assert_equal 'gitlab', payload['provider']
    assert_equal repository.id, payload['repository_id']
    assert repository.reload.git_host_reference_only?
    assert_not_includes response.body, token
  end

  def test_administrator_cannot_bind_a_repository_from_another_project
    repository = Repository::Git.create!(project: Project.find('subproject1'), identifier: 'other-sync', url: '/tmp/other-sync.git')
    @request.headers['X-Redmine-API-Key'] = User.find_by_login('admin').api_key

    assert_no_difference 'GitHostConnection.count' do
      post :create, params: {
        project_id: @project.identifier,
        connection: {
          provider: 'github', secret: 'synthetic-secret-value', repository_id: repository.id,
          external_repository_id: '12345', provider_instance: 'github.com', sync_enabled: true
        }
      }, format: :json
    end
    assert_response :unprocessable_content
  end

  def test_sync_activation_fails_closed_when_repository_lock_is_unsafe
    repository = Repository::Git.create!(project: @project, identifier: 'unsafe-lock-sync', url: '/tmp/unsafe-lock-sync.git')
    @request.headers['X-Redmine-API-Key'] = User.find_by_login('admin').api_key

    Dir.mktmpdir('redmine-lock-parent-') do |parent|
      previous = ENV['REDMINE_GIT_SYNC_REPOSITORY_LOCK_DIR']
      ENV['REDMINE_GIT_SYNC_REPOSITORY_LOCK_DIR'] = File.join(parent, 'locks')
      File.chmod(0o777, parent)
      assert_no_difference 'GitHostConnection.count' do
        post :create, params: {
          project_id: @project.identifier,
          connection: {
            provider: 'github', secret: 'synthetic-secret-value', repository_id: repository.id,
            external_repository_id: '12345', provider_instance: 'github.com', sync_enabled: true
          }
        }, format: :json
      end
      assert_response :service_unavailable
      assert_not repository.reload.git_host_reference_only?
    ensure
      File.chmod(0o700, parent)
      ENV['REDMINE_GIT_SYNC_REPOSITORY_LOCK_DIR'] = previous
    end
  end

  def test_non_manager_and_anonymous_user_cannot_list_connections
    @request.headers['X-Redmine-API-Key'] = User.find_by_login('dlopper').api_key
    get :index, params: {project_id: @project.identifier}, format: :json
    assert_response :forbidden

    @request.headers['X-Redmine-API-Key'] = nil
    get :index, params: {project_id: @project.identifier}, format: :json
    assert_response :unauthorized
  end

  def test_rejects_invalid_secret_and_provider
    assert_no_difference 'GitHostConnection.count' do
      post :create, params: {
        project_id: @project.identifier,
        connection: {provider: 'gitlab', secret: 'plain-token'}
      }, format: :json
    end
    assert_response :unprocessable_content
  end

  def test_rejects_api_key_in_query_parameters
    key = @request.headers['X-Redmine-API-Key']
    @request.headers['X-Redmine-API-Key'] = nil

    get :index, params: {project_id: @project.identifier, key: key}, format: :json
    assert_response :unauthorized
  end

  def test_rejects_invalid_header_key_with_browser_session
    @request.headers['X-Redmine-API-Key'] = 'invalid-key'
    @request.headers['Accept'] = 'application/json'
    session[:user_id] = User.find_by_login('jsmith').id

    get :index, params: {project_id: @project.identifier}
    assert_response :unauthorized
  end

  def test_rejects_header_key_for_another_browser_session_user
    @request.headers['Accept'] = 'application/json'
    session[:user_id] = User.find_by_login('dlopper').id

    get :index, params: {project_id: @project.identifier}
    assert_response :unauthorized
  end

  def test_rejects_header_key_when_rest_api_is_disabled
    Setting.rest_api_enabled = '0'
    @request.headers['Accept'] = 'application/json'
    session[:user_id] = User.find_by_login('jsmith').id

    get :index, params: {project_id: @project.identifier}
    assert_response :unauthorized
  end

  def test_accepts_valid_header_key_with_accept_json_without_format_suffix
    @request.headers['Accept'] = 'application/json'

    get :index, params: {project_id: @project.identifier}
    assert_response :success
  end

  def test_requires_trusted_tls_for_management
    @request.env[Redmine::GitHost::Ingress::TLS_VERIFIED_KEY] = false

    get :index, params: {project_id: @project.identifier}, format: :json
    assert_response :service_unavailable
  end

  def test_revoke_is_scoped_to_project
    connection = GitHostConnection.new(project: Project.find('subproject1'), provider: 'github')
    connection.secret = 'synthetic-secret-value'
    connection.save!

    delete :destroy, params: {project_id: @project.identifier, id: connection.id}, format: :json
    assert_response :not_found
    assert GitHostConnection.exists?(connection.id)
  end
end
