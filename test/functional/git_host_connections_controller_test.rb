# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../test_helper'
require 'tmpdir'
require 'redmine/git_host/change_request_refresh_bridge'
require 'redmine/git_host/db_identity'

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

  def test_project_manager_lists_bounded_change_request_events_without_secret
    connection = sync_connection_for_change_requests
    101.times do |number|
      delivery = connection.deliveries.create!(
        delivery_id: "change-request-#{number}", body_sha256: Digest::SHA256.hexdigest(number.to_s),
        replay_key: "id:#{Digest::SHA256.hexdigest(number.to_s)}", received_at: Time.current
      )
      connection.change_request_events.create!(
        git_host_delivery: delivery, number: number + 1, title: "Change #{number}", state: 'open',
        action: 'updated', url: "https://github.com/example/sync/pull/#{number + 1}", event_at: Time.current
      )
    end

    get :change_requests, params: {project_id: @project.identifier, id: connection.id}, format: :json
    assert_response :success
    rows = JSON.parse(response.body)
    assert_equal 100, rows.size
    assert_equal 101, rows.first['number']
    assert_equal 2, rows.last['number']
    assert_equal 'Change 100', rows.first['title']
    assert_nil rows.first['refresh']
    assert_not_includes response.body, 'synthetic-secret-value'
    assert_not rows.first.key?('body_sha256')

    @request.headers['X-Redmine-API-Key'] = User.find_by_login('dlopper').api_key
    get :change_requests, params: {project_id: @project.identifier, id: connection.id}, format: :json
    assert_response :forbidden

    @request.headers['X-Redmine-API-Key'] = nil
    get :change_requests, params: {project_id: @project.identifier, id: connection.id}, format: :json
    assert_response :unauthorized
  end

  def test_change_request_listing_exposes_only_bounded_refresh_queue_metadata
    connection = sync_connection_for_change_requests
    now = Time.current.change(usec: 0)
    events = Array.new(6) do |number|
      delivery = connection.deliveries.create!(
        delivery_id: "refresh-status-#{number}", body_sha256: Digest::SHA256.hexdigest(number.to_s),
        replay_key: "id:#{Digest::SHA256.hexdigest("refresh-status-#{number}")}", received_at: now
      )
      connection.change_request_events.create!(
        git_host_delivery: delivery, number: number + 1, title: "Change #{number}",
        state: 'open', action: 'updated',
        url: "https://github.com/example/sync/pull/#{number + 1}", event_at: now
      )
    end
    queue = [
      {status: 'pending', attempt_count: 0},
      {status: 'pending', attempt_count: 1, next_retry_at: now + 5.minutes, last_error_code: 'timeout'},
      {status: 'completed', attempt_count: 0, processed_at: now},
      {status: 'failed', attempt_count: 4, processed_at: now, last_error_code: 'snapshot_failed'},
      {status: 'pending', attempt_count: 0}
    ].each_with_index.map do |attributes, number|
      GitHostChangeRequestRefreshRequest.create!(
        git_host_connection: connection, git_host_change_request_event: events[number],
        number: number + 1, run_id: "12345678-1234-4234-8234-123456789ab#{number}",
        db_identity_sha256: 'a' * 64, enqueued_at: now, **attributes
      )
    end
    queue.last.update_column(:git_host_connection_id, sync_connection_for_change_requests(project: Project.find('subproject1')).id)
    before = queue.map { |request| request.reload.attributes }
    queries = []
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |_name, _start, _finish, _id, payload|
      sql = payload[:sql].to_s
      queries << sql if sql.match?(/\ASELECT\b/i) && sql.include?('git_host_change_request_refresh_requests')
    end

    get :change_requests, params: {project_id: @project.identifier, id: connection.id}, format: :json

    assert_response :success
    rows = JSON.parse(response.body)
    assert_equal [6, 5, 4, 3, 2, 1], rows.pluck('number')
    assert_nil rows[0]['refresh']
    assert_nil rows[1]['refresh']
    assert_equal 'failed', rows[2]['refresh']['status']
    assert_equal 4, rows[2]['refresh']['attempt_count']
    assert_equal 'snapshot_failed', rows[2]['refresh']['last_error_code']
    assert_equal({'status' => 'completed', 'attempt_count' => 0,
                  'next_retry_at' => nil, 'processed_at' => now.iso8601,
                  'last_error_code' => nil}, rows[3]['refresh'])
    assert_equal 'pending', rows[4]['refresh']['status']
    assert_equal (now + 5.minutes).iso8601, rows[4]['refresh']['next_retry_at']
    assert_equal 'timeout', rows[4]['refresh']['last_error_code']
    assert_equal 'pending', rows[5]['refresh']['status']
    assert_equal 1, queries.size
    assert_equal before, queue.map { |request| request.reload.attributes }
    assert_not_includes response.body, 'db_identity_sha256'
    assert_not_includes response.body, 'run_id'
    assert_not_includes response.body, 'body_sha256'

    failed = queue[3]
    failed.update_column(:db_identity_sha256, Redmine::GitHost::DbIdentity.sha256(connection))
    Redmine::GitHost::ChangeRequestRefreshBridge.retry_failed(
      connection.id, failed.id, failed.run_id, 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa',
      {project_id: connection.project_id, provider: connection.provider,
       provider_instance: connection.provider_instance,
       external_repository_id: connection.external_repository_id}
    )
    get :change_requests, params: {project_id: @project.identifier, id: connection.id}, format: :json
    assert_response :success
    retried = JSON.parse(response.body).find { |row| row['number'] == 4 }['refresh']
    assert_equal 'pending', retried['status']
    assert_equal 0, retried['attempt_count']
    assert_nil retried['last_error_code']
    assert_not_includes response.body, 'previous_run_id'
    assert_not_includes response.body, 'previous_error_code'
    assert_not_includes response.body, 'operator_retried_at'

    queue.first.update_column(:status, 'unexpected')
    get :change_requests, params: {project_id: @project.identifier, id: connection.id}, format: :json
    assert_response :service_unavailable

    queue.first.update_columns(status: 'pending', last_error_code: 'unexpected')
    get :change_requests, params: {project_id: @project.identifier, id: connection.id}, format: :json
    assert_response :service_unavailable
  ensure
    ActiveSupport::Notifications.unsubscribe(subscriber) if subscriber
  end

  def test_change_request_listing_rejects_unbound_and_cross_project_connections
    receipt_only = GitHostConnection.new(project: @project, provider: 'github')
    receipt_only.secret = 'synthetic-secret-value'
    receipt_only.save!

    get :change_requests, params: {project_id: @project.identifier, id: receipt_only.id}, format: :json
    assert_response :not_found

    other = sync_connection_for_change_requests(project: Project.find('subproject1'))
    get :change_requests, params: {project_id: @project.identifier, id: other.id}, format: :json
    assert_response :not_found

    @request.env[Redmine::GitHost::Ingress::TLS_VERIFIED_KEY] = false
    get :change_requests, params: {project_id: @project.identifier, id: other.id}, format: :json
    assert_response :service_unavailable
  end

  def test_revoking_sync_connection_cascades_change_request_events
    connection = sync_connection_for_change_requests
    delivery = connection.deliveries.create!(
      delivery_id: 'change-request-one', body_sha256: 'a' * 64,
      replay_key: 'body:' + 'a' * 64, received_at: Time.current
    )
    event = connection.change_request_events.create!(
      git_host_delivery: delivery, number: 1, title: 'A change', state: 'open',
      action: 'opened', url: 'https://github.com/example/sync/pull/1', event_at: Time.current
    )
    @request.headers['X-Redmine-API-Key'] = User.find_by_login('admin').api_key

    delete :destroy, params: {project_id: @project.identifier, id: connection.id}, format: :json
    assert_response :no_content
    assert_not GitHostConnection.exists?(connection.id)
    assert_not GitHostDelivery.exists?(delivery.id)
    assert_not GitHostChangeRequestEvent.exists?(event.id)
  end

  def test_change_request_observation_selects_provider_time_and_hides_conflict_state
    connection = sync_connection_for_change_requests
    add_change_request_event(connection, 'recent', 'latest', '2026-12-10T04:00:00Z')
    add_change_request_event(connection, 'old', 'old', '2026-12-10T01:00:00Z')

    get :change_request_observation,
        params: {project_id: @project.identifier, id: connection.id, number: '7'}, format: :json
    assert_response :success
    observed = JSON.parse(response.body)
    assert_equal 'observed', observed['status']
    assert_equal 'latest', observed['title']
    assert_equal 'open', observed['state']
    assert_equal false, observed['authoritative']
    assert_equal 'signed_event_journal', observed['source']

    add_change_request_event(connection, 'conflict', 'LATEST', '2026-12-10T04:00:00Z')
    get :change_request_observation,
        params: {project_id: @project.identifier, id: connection.id, number: '7'}, format: :json
    assert_response :success
    conflict = JSON.parse(response.body)
    assert_equal 'conflict', conflict['status']
    assert_equal false, conflict['authoritative']
    assert_not conflict.key?('title')
    assert_not conflict.key?('state')
    assert_not conflict.key?('url')
  end

  def test_change_request_observation_enforces_number_scope_key_and_tls
    connection = sync_connection_for_change_requests
    add_change_request_event(connection, 'only', 'latest', '2026-12-10T04:00:00Z')

    %w[0 -1 1e3 9223372036854775808].each do |number|
      get :change_request_observation,
          params: {project_id: @project.identifier, id: connection.id, number: number}, format: :json
      assert_response :not_found
    end
    get :change_request_observation,
        params: {project_id: @project.identifier, id: connection.id, number: '8'}, format: :json
    assert_response :not_found
    other = sync_connection_for_change_requests(project: Project.find('subproject1'))
    add_change_request_event(other, 'other', 'private', '2026-12-10T05:00:00Z')
    get :change_request_observation,
        params: {project_id: @project.identifier, id: other.id, number: '7'}, format: :json
    assert_response :not_found

    @request.headers['X-Redmine-API-Key'] = User.find_by_login('dlopper').api_key
    get :change_request_observation,
        params: {project_id: @project.identifier, id: connection.id, number: '7'}, format: :json
    assert_response :forbidden

    @request.headers['X-Redmine-API-Key'] = nil
    get :change_request_observation,
        params: {project_id: @project.identifier, id: connection.id, number: '7'}, format: :json
    assert_response :unauthorized

    @request.headers['X-Redmine-API-Key'] = User.find_by_login('jsmith').api_key
    Setting.rest_api_enabled = '0'
    get :change_request_observation,
        params: {project_id: @project.identifier, id: connection.id, number: '7'}, format: :json
    assert_response :unauthorized

    Setting.rest_api_enabled = '1'
    @request.env[Redmine::GitHost::Ingress::TLS_VERIFIED_KEY] = false
    get :change_request_observation,
        params: {project_id: @project.identifier, id: connection.id, number: '7'}, format: :json
    assert_response :service_unavailable
  end

  def test_reconciliation_evidence_is_opt_in_and_uses_saved_historical_state
    connection = sync_connection_for_change_requests
    event = add_change_request_event(connection, 'evidence-event', 'Synthetic request', Time.current.iso8601(6))
    fetched_at = Time.current.change(usec: 0)
    run = connection.provider_snapshot_runs.create!(
      repository: connection.repository, run_id: SecureRandom.uuid,
      binding_sha256: 'a' * 64, page_sha256: 'b' * 64,
      db_identity_sha256: Redmine::GitHost::DbIdentity.sha256(connection),
      after_number: 0, has_more: false, item_count: 1,
      recorded_at: fetched_at + 1.second
    )
    run.snapshots.create!(
      git_host_connection_id: connection.id, number: 7,
      provider_state: 'closed', fetched_at: fetched_at,
      journal_status: 'observed', journal_state: 'open',
      journal_event_at: event.event_at, comparison: 'different'
    )

    request_evidence(connection)
    assert_response :not_found
    with_evidence_feature do
      before = [GitHostChangeRequestEvent.count, GitHostChangeRequestProviderSnapshot.count,
                GitHostChangeRequestIssueLink.count]
      request_evidence(connection)
      assert_response :success
      result = JSON.parse(response.body)
      assert_equal 'possible_missed_transition', result['evidence_status']
      assert_equal 'closed', result['provider_state']
      assert_equal run.recorded_at.utc.iso8601(6), result['checked_at']
      assert_equal false, result['authoritative']
      assert_equal false, result['operator_config_verified']
      assert_equal 'no-store', response.headers['Cache-Control']
      assert_not_includes response.body, 'Synthetic request'
      assert_equal before, [GitHostChangeRequestEvent.count, GitHostChangeRequestProviderSnapshot.count,
                            GitHostChangeRequestIssueLink.count]
    end
  end

  def test_reconciliation_evidence_denies_wrong_project_key_tls_and_noncanonical_path
    connection = sync_connection_for_change_requests
    add_change_request_event(connection, 'evidence-auth-event', 'Synthetic request', Time.current.iso8601(6))
    with_evidence_feature do
      request_evidence(connection, path: "/projects/#{@project.identifier}/git_host_connections/0#{connection.id}/change_requests/7/reconciliation_evidence")
      assert_response :not_found

      @request.headers['X-Redmine-API-Key'] = User.find_by_login('dlopper').api_key
      request_evidence(connection)
      assert_response :forbidden

      @request.headers['X-Redmine-API-Key'] = nil
      request_evidence(connection)
      assert_response :unauthorized

      @request.headers['X-Redmine-API-Key'] = User.find_by_login('jsmith').api_key
      @request.env[Redmine::GitHost::Ingress::TLS_VERIFIED_KEY] = false
      request_evidence(connection)
      assert_response :service_unavailable
    end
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

  private

  def with_evidence_feature
    previous = ENV['REDMINE_GIT_HOST_RECONCILIATION_EVIDENCE']
    ENV['REDMINE_GIT_HOST_RECONCILIATION_EVIDENCE'] = '1'
    yield
  ensure
    ENV['REDMINE_GIT_HOST_RECONCILIATION_EVIDENCE'] = previous
  end

  def request_evidence(connection, path: nil)
    @request.env['PATH_INFO'] = path ||
      "/projects/#{@project.identifier}/git_host_connections/#{connection.id}/change_requests/7/reconciliation_evidence"
    @request.env['QUERY_STRING'] = ''
    get :change_request_reconciliation_evidence,
        params: {project_id: @project.identifier, id: connection.id, number: '7'}, format: :json
  end

  def sync_connection_for_change_requests(project: @project)
    repository = Repository::Git.create!(project: project, identifier: 'change-request-sync', url: '/tmp/change-request-sync.git')
    connection = GitHostConnection.new(
      project: project, provider: 'github', repository: repository,
      external_repository_id: '12345', provider_instance: 'github.com', sync_enabled: true
    )
    connection.secret = 'synthetic-secret-value'
    Redmine::GitHost::RepositoryLock.with_lock(repository.id) { connection.save! }
    connection
  end

  def add_change_request_event(connection, delivery_id, title, event_time)
    digest = Digest::SHA256.hexdigest(delivery_id)
    delivery = connection.deliveries.create!(
      delivery_id: delivery_id, body_sha256: digest, replay_key: "body:#{digest}", received_at: Time.current
    )
    connection.change_request_events.create!(
      git_host_delivery: delivery, number: 7, title: title, state: 'open', action: 'updated',
      url: 'https://github.com/example/sync/pull/7', event_at: Time.iso8601(event_time)
    )
  end
end
