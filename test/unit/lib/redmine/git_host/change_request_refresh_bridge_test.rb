# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../../../test_helper'
require 'digest'
require 'redmine/git_host/change_request_provider_snapshot_bridge'
require 'redmine/git_host/change_request_refresh_bridge'

class Redmine::GitHost::ChangeRequestRefreshBridgeTest < ActiveSupport::TestCase
  RUN_ID = '12345678-1234-4234-8234-123456789abc'

  setup do
    @project = Project.find('ecookbook')
    @bridge = Redmine::GitHost::ChangeRequestRefreshBridge
    @snapshot_bridge = Redmine::GitHost::ChangeRequestProviderSnapshotBridge
  end

  def test_one_due_event_completes_only_after_bound_snapshot_and_replays
    connection = sync_connection
    request = add_request(connection, 7, 'refresh-event-one')
    issue_count = Issue.count
    changeset_count = Changeset.count

    selected = @bridge.next_request(connection.id)
    assert_equal ['ready', request.id, request.git_host_change_request_event_id, 7, RUN_ID],
                 selected.values_at(:status, :request_id, :event_id, :number, :run_id)
    assert_not_includes JSON.generate(selected), 'Private title'
    assert_not_includes JSON.generate(selected), 'synthetic-secret-value'
    assert_raises(@bridge::Refused) { @bridge.complete(connection.id, request.id, RUN_ID) }
    assert_equal 'pending', request.reload.status

    persist_snapshot(connection, request)
    assert_equal({status: 'completed'}, @bridge.complete(connection.id, request.id, RUN_ID))
    assert_equal({status: 'completed'}, @bridge.complete(connection.id, request.id, RUN_ID))
    assert_equal 'completed', request.reload.status
    assert_nil request.next_retry_at
    assert_equal({status: 'idle'}, @bridge.next_request(connection.id))
    assert_equal issue_count, Issue.count
    assert_equal changeset_count, Changeset.count
  end

  def test_failure_backoff_is_finite_and_replay_identity_is_stable
    connection = sync_connection
    request = add_request(connection, 7, 'refresh-event-two')
    expected = [5.minutes, 15.minutes, 60.minutes]

    expected.each_with_index do |delay, index|
      now = Time.current
      assert_equal({status: 'pending'}, @bridge.fail_request(connection.id, request.id, RUN_ID, 'snapshot_failed'))
      request.reload
      assert_equal index + 1, request.attempt_count
      assert_in_delta (now + delay).to_f, request.next_retry_at.to_f, 2
      assert_equal RUN_ID, request.run_id
      assert_equal({status: 'idle'}, @bridge.next_request(connection.id))
    end
    assert_equal({status: 'failed'}, @bridge.fail_request(connection.id, request.id, RUN_ID, 'timeout'))
    assert_equal 4, request.reload.attempt_count
    assert_nil request.next_retry_at
    assert_equal 'timeout', request.last_error_code
    assert_equal({status: 'failed'}, @bridge.fail_request(connection.id, request.id, RUN_ID, 'timeout'))
    assert_equal({status: 'idle'}, @bridge.next_request(connection.id))
    assert_raises(@bridge::Refused) { @bridge.fail_request(connection.id, request.id, RUN_ID, 'untrusted_error') }
    assert_raises(@bridge::Refused) do
      @bridge.fail_request(connection.id, request.id, '87654321-1234-4234-8234-123456789abc', 'timeout')
    end
  end

  def test_wrong_identity_number_or_inactive_binding_refuses_completion
    connection = sync_connection
    request = add_request(connection, 7, 'refresh-event-three')
    persist_snapshot(connection, request)
    request.update_columns(db_identity_sha256: '0' * 64)
    assert_raises(@bridge::Refused) { @bridge.next_request(connection.id) }
    assert_raises(@bridge::Refused) { @bridge.complete(connection.id, request.id, RUN_ID) }
    request.update_columns(db_identity_sha256: Redmine::GitHost::DbIdentity.sha256(connection))
    request.update_columns(number: 8)
    assert_raises(@bridge::Refused) { @bridge.complete(connection.id, request.id, RUN_ID) }
    request.update_columns(number: 7)
    connection.update_columns(active: false)
    assert_equal({status: 'idle'}, @bridge.next_request(connection.id))
    assert_raises(@bridge::Refused) { @bridge.complete(connection.id, request.id, RUN_ID) }
    assert_equal 'pending', request.reload.status
  end

  def test_later_signed_event_for_same_number_does_not_change_prior_work_identity
    connection = sync_connection
    first = add_request(connection, 7, 'refresh-event-four')
    persist_snapshot(connection, first)
    second = add_request(connection, 7, 'refresh-event-five', '87654321-1234-4234-8234-123456789abc')

    assert_equal first.id, @bridge.next_request(connection.id)[:request_id]
    assert_equal({status: 'completed'}, @bridge.complete(connection.id, first.id, RUN_ID))
    assert_equal second.id, @bridge.next_request(connection.id)[:request_id]
    assert_raises(@bridge::Refused) { @bridge.complete(connection.id, second.id, second.run_id) }
    assert_equal 1, connection.provider_snapshot_runs.count
  end

  private

  def sync_connection
    repository = Repository::Git.create!(project: @project, identifier: 'refresh', url: '/tmp/refresh.git')
    connection = GitHostConnection.new(
      project: @project, provider: 'github', repository: repository,
      external_repository_id: '12345', provider_instance: 'github.com', sync_enabled: true
    )
    connection.secret = 'synthetic-secret-value'
    Redmine::GitHost::RepositoryLock.with_lock(repository.id) { connection.save! }
    connection
  end

  def add_request(connection, number, delivery_id, run_id = RUN_ID)
    digest = Digest::SHA256.hexdigest(delivery_id)
    delivery = connection.deliveries.create!(
      delivery_id: delivery_id, body_sha256: digest,
      replay_key: "body:#{digest}", received_at: 1.second.ago
    )
    event = connection.change_request_events.create!(
      git_host_delivery: delivery, number: number, title: 'Private title', state: 'open',
      action: 'opened', url: "https://github.com/example/sync/pull/#{number}", event_at: Time.current
    )
    GitHostChangeRequestRefreshRequest.create!(
      git_host_connection: connection, git_host_change_request_event: event,
      number: number, run_id: run_id,
      db_identity_sha256: Redmine::GitHost::DbIdentity.sha256(connection), enqueued_at: Time.current
    )
  end

  def persist_snapshot(connection, request)
    metadata = {
      connection_id: connection.id, project_id: @project.id,
      provider: 'github', provider_instance: 'github.com',
      external_repository_id: '12345', repository_path: 'example/sync', external_project_id: nil
    }
    stamp = Time.current.utc.strftime('%Y%m%dT%H%M%SZ')
    rows = @snapshot_bridge.parse_rows("#{request.number}:open:#{stamp}")
    @snapshot_bridge.persist(
      metadata, request.run_id, request.number - 1, false, rows,
      @snapshot_bridge.binding_sha256(metadata),
      @snapshot_bridge.page_sha256(metadata, request.run_id, request.number - 1, false, rows)
    )
  end
end

class Redmine::GitHost::ChangeRequestRefreshRaceTest < ActiveSupport::TestCase
  self.use_transactional_tests = false
  RUN_ID = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
  NEXT_ID = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'

  teardown do
    @connection&.destroy! if @connection&.persisted?
    @repository&.destroy! if @repository&.persisted?
  end

  def test_concurrent_completion_failure_and_new_signed_event_insert_finish_without_lock_inversion
    project = Project.find('ecookbook')
    @repository = Repository::Git.create!(
      project: project, identifier: "refresh-race-#{SecureRandom.hex(4)}", url: '/tmp/refresh-race.git'
    )
    @connection = GitHostConnection.new(
      project: project, provider: 'github', repository: @repository,
      external_repository_id: '12345', provider_instance: 'github.com', sync_enabled: true
    )
    @connection.secret = 'synthetic-race-secret'
    Redmine::GitHost::RepositoryLock.with_lock(@repository.id) { @connection.save! }
    first = insert_event_and_request(7, 'race-one', RUN_ID)
    persist_snapshot(first, project)
    bridge = Redmine::GitHost::ChangeRequestRefreshBridge

    ready = Queue.new
    start = Queue.new
    operations = [
      -> { bridge.complete(@connection.id, first.id, RUN_ID) },
      -> { bridge.fail_request(@connection.id, first.id, RUN_ID, 'snapshot_failed') },
      -> { insert_event_and_request(8, 'race-two', NEXT_ID) }
    ]
    threads = operations.map do |operation|
      Thread.new do
        ActiveRecord::Base.connection_pool.with_connection do
          ready << true
          start.pop
          begin
            operation.call
          rescue StandardError => e
            e
          end
        end
      end
    end
    3.times { ready.pop }
    3.times { start << true }
    joined = threads.map { |thread| thread.join(10) }
    threads.zip(joined).each { |thread, done| thread.kill unless done }
    assert joined.all?, 'concurrent refresh operations did not finish'
    outcomes = threads.map(&:value)
    outcomes.each do |outcome|
      next if outcome.is_a?(Hash) || outcome.is_a?(GitHostChangeRequestRefreshRequest)

      assert sqlite_busy?(outcome), "unexpected concurrent error: #{outcome.class}"
    end

    assert_equal({status: 'completed'}, bridge.complete(@connection.id, first.id, RUN_ID))
    assert_equal 'completed', first.reload.status
    unless GitHostChangeRequestRefreshRequest.where(git_host_connection_id: @connection.id, run_id: NEXT_ID).exists?
      insert_event_and_request(8, 'race-two', NEXT_ID)
    end
    assert_equal 2, GitHostChangeRequestRefreshRequest.where(git_host_connection_id: @connection.id).count
    assert_equal 1, @connection.provider_snapshot_runs.count
  end

  private

  def insert_event_and_request(number, delivery_id, run_id)
    GitHostDelivery.transaction do
      digest = Digest::SHA256.hexdigest(delivery_id)
      delivery = @connection.deliveries.create!(
        delivery_id: delivery_id, body_sha256: digest,
        replay_key: "body:#{digest}", received_at: 1.second.ago
      )
      event = @connection.change_request_events.create!(
        git_host_delivery: delivery, number: number, title: 'Private title', state: 'open',
        action: 'opened', url: "https://github.com/example/sync/pull/#{number}", event_at: Time.current
      )
      GitHostChangeRequestRefreshRequest.create!(
        git_host_connection: @connection, git_host_change_request_event: event,
        number: number, run_id: run_id,
        db_identity_sha256: Redmine::GitHost::DbIdentity.sha256(@connection), enqueued_at: Time.current
      )
    end
  end

  def persist_snapshot(request, project)
    service = Redmine::GitHost::ChangeRequestProviderSnapshotBridge
    metadata = {
      connection_id: @connection.id, project_id: project.id,
      provider: 'github', provider_instance: 'github.com',
      external_repository_id: '12345', repository_path: 'example/sync', external_project_id: nil
    }
    rows = service.parse_rows("7:open:#{Time.current.utc.strftime('%Y%m%dT%H%M%SZ')}")
    service.persist(metadata, request.run_id, 6, false, rows,
                    service.binding_sha256(metadata), service.page_sha256(metadata, request.run_id, 6, false, rows))
  end

  def sqlite_busy?(error)
    return false unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    cause = error.cause
    error.is_a?(ActiveRecord::StatementInvalid) && cause && cause.class.name.match?(/BusyException|LockedException/)
  end
end
