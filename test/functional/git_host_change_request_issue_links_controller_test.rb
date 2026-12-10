# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../test_helper'

class GitHostChangeRequestIssueLinksControllerTest < Redmine::ControllerTest
  tests GitHostChangeRequestIssueLinksController

  setup do
    @project = Project.find('ecookbook')
    @issue = Issue.find(1)
    @actor = User.find_by_login('jsmith')
    @original_rest_api_setting = Setting.rest_api_enabled
    Setting.rest_api_enabled = '1'
    @request.env[Redmine::GitHost::Ingress::TLS_VERIFIED_KEY] = true
    @request.headers['X-Redmine-API-Key'] = @actor.api_key
    @request.headers['Content-Type'] = 'application/json'
    @request.env['PATH_INFO'] = path
  end

  teardown do
    Setting.rest_api_enabled = @original_rest_api_setting
  end

  def test_get_returns_service_projection_without_cache
    Redmine::GitHost::IssueLinkService.expects(:list).with(
      project_id: @project.id, issue_id: @issue.id, actor_id: @actor.id
    ).returns(links: [], authoritative: false)

    get :index, params: route_params, format: :json

    assert_response :success
    assert_equal({'links' => [], 'authoritative' => false}, JSON.parse(response.body))
    assert_match(/no-store/, response.headers['Cache-Control'])
  end

  def test_post_accepts_only_exact_json_command_and_returns_receipt
    command = payload
    @request.env[Redmine::GitHost::BodyGate::BOUNDED_BODY_KEY] = JSON.generate(command)
    Redmine::GitHost::IssueLinkService.expects(:command).with do |input|
      input[:project_id] == @project.id && input[:issue_id] == @issue.id &&
        input[:actor_id] == @actor.id && input[:attributes] == command
    end.returns(active: true, version: 1, replayed: false, authoritative: false)

    post :create, params: route_params, format: :json

    assert_response :success
    assert_equal true, JSON.parse(response.body)['active']
    assert_match(/no-store/, response.headers['Cache-Control'])
  end

  def test_post_rejects_duplicate_unknown_and_invalid_json_without_service_call
    Redmine::GitHost::IssueLinkService.expects(:command).never
    [
      '{"connection_id":1,"connection_id":1,"number":7,"active":true,"expected_version":0,"command_id":"12345678-1234-4234-8234-123456789abc"}',
      JSON.generate(payload.merge('extra' => 'value')),
      '{"connection_id":1',
      JSON.generate(payload) + ' trailing'
    ].each do |raw|
      @request.env[Redmine::GitHost::BodyGate::BOUNDED_BODY_KEY] = raw
      post :create, params: route_params, format: :json
      assert_response :bad_request
    end
  end

  def test_rejects_missing_api_key_and_untrusted_tls
    Redmine::GitHost::IssueLinkService.expects(:list).never
    @request.headers['X-Redmine-API-Key'] = nil
    get :index, params: route_params, format: :json
    assert_response :unauthorized

    @request.headers['X-Redmine-API-Key'] = @actor.api_key
    @request.env[Redmine::GitHost::Ingress::TLS_VERIFIED_KEY] = false
    get :index, params: route_params, format: :json
    assert_response :service_unavailable
  end

  def test_rejects_noncanonical_path_and_query_before_service_call
    Redmine::GitHost::IssueLinkService.expects(:list).never
    [
      '/projects/123/issues/1/git_host_change_requests',
      '/projects/Ecookbook/issues/1/git_host_change_requests',
      '/projects/ecookbook/issues/01/git_host_change_requests',
      '/projects/ecookbook/issues/%2f/git_host_change_requests',
      '/projects/ecookbook/issues/1/git_host_change_requests/'
    ].each do |invalid|
      @request.env['PATH_INFO'] = invalid
      get :index, params: route_params, format: :json
      assert_response :not_found
    end
    @request.env['PATH_INFO'] = path
    @request.env['QUERY_STRING'] = 'key=forbidden'
    get :index, params: route_params, format: :json
    assert_includes [400, 401], response.status
  end

  def test_rejects_cross_project_issue_and_missing_relation_permission
    Redmine::GitHost::IssueLinkService.expects(:list).never
    other_issue = Issue.find(6)
    @request.env['PATH_INFO'] = "/projects/#{@project.identifier}/issues/#{other_issue.id}/git_host_change_requests"
    get :index, params: {project_id: @project.identifier, issue_id: other_issue.id.to_s}, format: :json
    assert_response :not_found

    @request.env['PATH_INFO'] = path
    Role.find_by!(name: 'Developer').remove_permission!(:manage_issue_relations)
    @request.headers['X-Redmine-API-Key'] = User.find_by_login('dlopper').api_key
    @request.env[Redmine::GitHost::BodyGate::BOUNDED_BODY_KEY] = JSON.generate(payload)
    post :create, params: route_params, format: :json
    assert_response :forbidden
  end

  def test_moved_issue_is_hidden_from_old_project_and_served_in_destination
    destination = Project.find('onlinestore')
    @issue.project = destination
    assert @issue.save!

    get :index, params: route_params, format: :json
    assert_response :not_found

    admin = User.find(1)
    @request.headers['X-Redmine-API-Key'] = admin.api_key
    @request.env['PATH_INFO'] = "/projects/#{destination.identifier}/issues/#{@issue.id}/git_host_change_requests"
    Redmine::GitHost::IssueLinkService.expects(:list).with(
      project_id: destination.id, issue_id: @issue.id, actor_id: admin.id
    ).returns(links: [], authoritative: false)
    get :index, params: {project_id: destination.identifier, issue_id: @issue.id.to_s}, format: :json
    assert_response :success
    assert_equal [], JSON.parse(response.body)['links']
  end

  private

  def route_params
    {project_id: @project.identifier, issue_id: @issue.id.to_s}
  end

  def path
    "/projects/#{@project.identifier}/issues/#{@issue.id}/git_host_change_requests"
  end

  def payload
    {
      'connection_id' => 1, 'number' => 7, 'active' => true,
      'expected_version' => 0, 'command_id' => '12345678-1234-4234-8234-123456789abc'
    }
  end
end
