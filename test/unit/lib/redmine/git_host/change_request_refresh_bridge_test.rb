# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../../../test_helper'
require 'digest'
require 'redmine/git_host/change_request_provider_snapshot_bridge'
require 'redmine/git_host/change_request_refresh_bridge'

class Redmine::GitHost::ChangeRequestRefreshBridgeTest < ActiveSupport::TestCase
  RUN_ID = '12345678-1234-4234-8234-123456789abc'
  RETRY_ID = '87654321-1234-4234-8234-123456789abc'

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

  def test_terminal_failure_allows_one_operator_retry_with_new_snapshot_identity
    connection = sync_connection
    request = add_request(connection, 7, 'operator-retry-one')
    4.times { @bridge.fail_request(connection.id, request.id, RUN_ID, 'timeout') }
    assert_equal 'failed', request.reload.status
    original_enqueued_at = request.enqueued_at

    result = @bridge.retry_failed(connection.id, request.id, RUN_ID, RETRY_ID, binding(connection))
    assert_equal({status: 'pending', replayed: false, authoritative: false}, result)
    request.reload
    assert_equal [1, RUN_ID, RETRY_ID, 'timeout', 0],
                 [request.operator_retry_count, request.previous_run_id, request.run_id,
                  request.previous_error_code, request.attempt_count]
    assert_equal original_enqueued_at, request.enqueued_at
    assert request.operator_retried_at
    assert_nil request.last_error_code
    assert_nil request.processed_at
    assert_equal RETRY_ID, @bridge.next_request(connection.id)[:run_id]
    assert_equal({status: 'pending', replayed: true, authoritative: false},
                 @bridge.retry_failed(connection.id, request.id, RUN_ID, RETRY_ID, binding(connection)))
    assert_raises(@bridge::Refused) do
      @bridge.retry_failed(connection.id, request.id, RUN_ID,
                           'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa', binding(connection))
    end
    assert_raises(@bridge::Refused) { @bridge.fail_request(connection.id, request.id, RUN_ID, 'timeout') }
    assert_raises(@bridge::Refused) { @bridge.complete(connection.id, request.id, RUN_ID) }

    persist_snapshot(connection, request)
    assert_equal({status: 'completed'}, @bridge.complete(connection.id, request.id, RETRY_ID))
    assert_equal({status: 'completed', replayed: true, authoritative: false},
                 @bridge.retry_failed(connection.id, request.id, RUN_ID, RETRY_ID, binding(connection)))
    assert_equal 1, request.reload.operator_retry_count
  end

  def test_retry_rejects_wrong_binding_and_existing_queue_or_snapshot_run
    connection = sync_connection
    request = add_request(connection, 7, 'operator-retry-two')
    4.times { @bridge.fail_request(connection.id, request.id, RUN_ID, 'snapshot_failed') }
    assert_raises(@bridge::Refused) do
      @bridge.retry_failed(connection.id, request.id, RUN_ID, RETRY_ID,
                           binding(connection).merge(external_repository_id: '999'))
    end
    other = add_request(connection, 8, 'operator-retry-three', RETRY_ID)
    assert_raises(@bridge::Refused) do
      @bridge.retry_failed(connection.id, request.id, RUN_ID, RETRY_ID, binding(connection))
    end
    persist_snapshot(connection, other)
    other.update_columns(run_id: 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa')
    assert_raises(@bridge::Refused) do
      @bridge.retry_failed(connection.id, request.id, RUN_ID, RETRY_ID, binding(connection))
    end
    request.reload
    assert_equal ['failed', 0, RUN_ID], [request.status, request.operator_retry_count, request.run_id]
  end

  def test_retry_rejects_historical_run_collision_and_second_cycle
    connection = sync_connection
    first = add_request(connection, 7, 'operator-retry-four')
    second = add_request(connection, 8, 'operator-retry-five', RETRY_ID)
    4.times { @bridge.fail_request(connection.id, first.id, RUN_ID, 'timeout') }
    4.times { @bridge.fail_request(connection.id, second.id, RETRY_ID, 'timeout') }
    second_retry = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
    @bridge.retry_failed(connection.id, second.id, RETRY_ID, second_retry, binding(connection))
    assert_raises(@bridge::Refused) do
      @bridge.retry_failed(connection.id, first.id, RUN_ID, RETRY_ID, binding(connection))
    end
    4.times { @bridge.fail_request(connection.id, second.id, second_retry, 'timeout') }
    assert_equal 'failed', second.reload.status
    assert_raises(@bridge::Refused) do
      @bridge.retry_failed(connection.id, second.id, second_retry,
                           'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb', binding(connection))
    end
    assert_equal({status: 'failed', replayed: true, authoritative: false},
                 @bridge.retry_failed(connection.id, second.id, RETRY_ID, second_retry, binding(connection)))
  end

  def test_database_rejects_operator_retry_count_outside_one
    connection = sync_connection
    request = add_request(connection, 7, 'operator-retry-six')
    assert_raises(ActiveRecord::StatementInvalid) do
      GitHostChangeRequestRefreshRequest.transaction(requires_new: true) do
        request.update_columns(operator_retry_count: 2)
      end
    end
    assert_equal 0, request.reload.operator_retry_count

    other = add_request(connection, 8, 'operator-retry-seven', RETRY_ID)
    request.update_columns(previous_run_id: 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa')
    assert_raises(ActiveRecord::StatementInvalid) do
      GitHostChangeRequestRefreshRequest.transaction(requires_new: true) do
        other.update_columns(previous_run_id: 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa')
      end
    end
    assert_nil other.reload.previous_run_id
  end

  def test_inspection_returns_only_one_failed_run_without_writing
    connection = sync_connection
    request = add_request(connection, 7, 'inspect-one')
    assert_raises(@bridge::Refused) { @bridge.inspect_failed(connection.id, request.id, binding(connection)) }
    4.times { @bridge.fail_request(connection.id, request.id, RUN_ID, 'timeout') }
    before = request.reload.attributes

    receipt = @bridge.inspect_failed(connection.id, request.id, binding(connection))
    assert_equal({status: 'failed', connection_id: connection.id, request_id: request.id,
                  run_id: RUN_ID, authoritative: false}, receipt)
    assert_equal before, request.reload.attributes
    assert_not_includes JSON.generate(receipt), 'Private title'
    assert_not_includes JSON.generate(receipt), 'synthetic-secret-value'
    assert_equal({status: 'idle'}, @bridge.next_request(connection.id))

    @bridge.retry_failed(connection.id, request.id, RUN_ID, RETRY_ID, binding(connection))
    assert_raises(@bridge::Refused) { @bridge.inspect_failed(connection.id, request.id, binding(connection)) }
    4.times { @bridge.fail_request(connection.id, request.id, RETRY_ID, 'timeout') }
    assert_raises(@bridge::Refused) { @bridge.inspect_failed(connection.id, request.id, binding(connection)) }
  end

  def test_inspection_rejects_changed_binding_and_stale_identity
    connection = sync_connection
    request = add_request(connection, 7, 'inspect-two')
    4.times { @bridge.fail_request(connection.id, request.id, RUN_ID, 'timeout') }

    mismatches = [
      {project_id: connection.project_id + 1}, {provider: 'gitlab'},
      {provider_instance: 'gitlab.example.test'}, {external_repository_id: '999'}
    ]
    mismatches.each do |mismatch|
      assert_raises(@bridge::Refused) do
        @bridge.inspect_failed(connection.id, request.id, binding(connection).merge(mismatch))
      end
    end
    assert_raises(@bridge::Refused) { @bridge.inspect_failed(connection.id + 1, request.id, binding(connection)) }
    assert_raises(@bridge::Refused) { @bridge.inspect_failed(connection.id, 0, binding(connection)) }

    original_repository_id = connection.repository_id
    other_repository = Repository::Git.create!(project: @project, identifier: 'inspect-other', url: '/tmp/other.git')
    connection.update_columns(repository_id: other_repository.id)
    assert_raises(@bridge::Refused) { @bridge.inspect_failed(connection.id, request.id, binding(connection.reload)) }
    connection.update_columns(repository_id: original_repository_id)

    request.update_columns(db_identity_sha256: '0' * 64)
    assert_raises(@bridge::Refused) { @bridge.inspect_failed(connection.id, request.id, binding(connection)) }
    request.update_columns(db_identity_sha256: Redmine::GitHost::DbIdentity.sha256(connection))
    request.update_columns(number: 8)
    assert_raises(@bridge::Refused) { @bridge.inspect_failed(connection.id, request.id, binding(connection)) }
    request.update_columns(number: 7)
    connection.update_columns(active: false)
    assert_raises(@bridge::Refused) { @bridge.inspect_failed(connection.id, request.id, binding(connection)) }
  end

  def test_inspection_rejects_completed_and_malformed_terminal_rows
    connection = sync_connection
    request = add_request(connection, 7, 'inspect-three')
    persist_snapshot(connection, request)
    @bridge.complete(connection.id, request.id, RUN_ID)
    assert_raises(@bridge::Refused) { @bridge.inspect_failed(connection.id, request.id, binding(connection)) }

    request.update_columns(status: 'failed', attempt_count: 4, last_error_code: 'timeout', processed_at: nil)
    assert_raises(@bridge::Refused) { @bridge.inspect_failed(connection.id, request.id, binding(connection)) }
    request.update_columns(processed_at: Time.current, last_error_code: 'invalid_error')
    assert_raises(@bridge::Refused) { @bridge.inspect_failed(connection.id, request.id, binding(connection)) }
    request.update_columns(last_error_code: 'timeout', next_retry_at: 1.minute.from_now)
    assert_raises(@bridge::Refused) { @bridge.inspect_failed(connection.id, request.id, binding(connection)) }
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

  def binding(connection)
    {
      project_id: connection.project_id, provider: connection.provider,
      provider_instance: connection.provider_instance,
      external_repository_id: connection.external_repository_id
    }
  end
end

class Redmine::GitHost::ChangeRequestRefreshRaceTest < ActiveSupport::TestCase
  self.use_transactional_tests = false
  RUN_ID = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
  NEXT_ID = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'
  OTHER_ID = 'cccccccc-cccc-4ccc-8ccc-cccccccccccc'
  EVENT_ID = 'dddddddd-dddd-4ddd-8ddd-dddddddddddd'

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

  def test_competing_operator_retries_and_new_event_allow_only_one_reset
    project = Project.find('ecookbook')
    @repository = Repository::Git.create!(
      project: project, identifier: "retry-race-#{SecureRandom.hex(4)}", url: '/tmp/retry-race.git'
    )
    @connection = GitHostConnection.new(
      project: project, provider: 'github', repository: @repository,
      external_repository_id: '12345', provider_instance: 'github.com', sync_enabled: true
    )
    @connection.secret = 'synthetic-race-secret'
    Redmine::GitHost::RepositoryLock.with_lock(@repository.id) { @connection.save! }
    first = insert_event_and_request(7, 'operator-race-one', RUN_ID)
    bridge = Redmine::GitHost::ChangeRequestRefreshBridge
    4.times { bridge.fail_request(@connection.id, first.id, RUN_ID, 'timeout') }
    binding = {
      project_id: project.id, provider: 'github', provider_instance: 'github.com',
      external_repository_id: '12345'
    }

    ready = Queue.new
    start = Queue.new
    operations = [
      -> { bridge.retry_failed(@connection.id, first.id, RUN_ID, NEXT_ID, binding) },
      -> { bridge.retry_failed(@connection.id, first.id, RUN_ID, OTHER_ID, binding) },
      -> { insert_event_and_request(8, 'operator-race-two', EVENT_ID) }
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
    assert joined.all?, 'competing operator retries did not finish'
    outcomes = threads.map(&:value)
    successes = outcomes.first(2).count { |outcome| outcome.is_a?(Hash) && outcome[:replayed] == false }
    assert_operator successes, :<=, 1
    outcomes.first(2).each do |outcome|
      next if outcome.is_a?(Hash) || outcome.is_a?(bridge::Refused)

      assert sqlite_busy?(outcome), "unexpected retry race error: #{outcome.class}"
    end
    assert outcomes.last.is_a?(GitHostChangeRequestRefreshRequest) || sqlite_busy?(outcomes.last)

    if first.reload.operator_retry_count == 0
      bridge.retry_failed(@connection.id, first.id, RUN_ID, NEXT_ID, binding)
    end
    first.reload
    assert_equal 1, first.operator_retry_count
    assert_equal RUN_ID, first.previous_run_id
    assert_includes [NEXT_ID, OTHER_ID], first.run_id
    assert_equal 'pending', first.status
    unless GitHostChangeRequestRefreshRequest.where(git_host_connection_id: @connection.id, run_id: EVENT_ID).exists?
      insert_event_and_request(8, 'operator-race-two', EVENT_ID)
    end
    assert_equal 2, GitHostChangeRequestRefreshRequest.where(git_host_connection_id: @connection.id).count
  end

  def test_old_completion_wins_race_and_refuses_retry
    request, outcomes = retry_vs_old_action(first: :old, old_action: :complete, snapshot: true)
    assert_equal({status: 'completed'}, outcomes[0])
    assert_kind_of Redmine::GitHost::ChangeRequestRefreshBridge::Refused, outcomes[1]
    assert_equal ['completed', 0, RUN_ID],
                 [request.reload.status, request.operator_retry_count, request.run_id]
  end

  def test_retry_wins_race_and_refuses_old_completion
    request, outcomes = retry_vs_old_action(first: :retry, old_action: :complete, snapshot: true)
    assert_equal({status: 'pending', replayed: false, authoritative: false}, outcomes[0])
    assert_kind_of Redmine::GitHost::ChangeRequestRefreshBridge::Refused, outcomes[1]
    assert_equal ['pending', 1, NEXT_ID],
                 [request.reload.status, request.operator_retry_count, request.run_id]
  end

  def test_old_failure_wins_race_before_retry
    request, outcomes = retry_vs_old_action(first: :old, old_action: :fail)
    assert_equal({status: 'failed'}, outcomes[0])
    assert_equal({status: 'pending', replayed: false, authoritative: false}, outcomes[1])
    assert_equal ['pending', 1, NEXT_ID],
                 [request.reload.status, request.operator_retry_count, request.run_id]
  end

  def test_retry_wins_row_lock_race_and_refuses_old_failure
    request, outcomes = retry_vs_old_action(first: :retry, old_action: :fail, lock_row: true)
    assert_equal({status: 'pending', replayed: false, authoritative: false}, outcomes[0])
    assert outcomes[1].is_a?(Redmine::GitHost::ChangeRequestRefreshBridge::Refused) || sqlite_busy?(outcomes[1]),
           "unexpected old failure race outcome: #{outcomes[1].class}"
    assert_equal ['pending', 1, NEXT_ID],
                 [request.reload.status, request.operator_retry_count, request.run_id]
    assert_raises(Redmine::GitHost::ChangeRequestRefreshBridge::Refused) do
      Redmine::GitHost::ChangeRequestRefreshBridge.fail_request(@connection.id, request.id, RUN_ID, 'timeout')
    end
  end

  def test_inspection_wins_repository_lock_before_retry_and_receipt_becomes_stale
    request, outcomes = inspect_vs_retry(first: :inspect)
    assert_equal ['failed', RUN_ID], outcomes[0].values_at(:status, :run_id)
    assert_equal({status: 'pending', replayed: false, authoritative: false}, outcomes[1])
    assert_equal ['pending', NEXT_ID], [request.reload.status, request.run_id]
    assert_raises(Redmine::GitHost::ChangeRequestRefreshBridge::Refused) do
      Redmine::GitHost::ChangeRequestRefreshBridge.retry_failed(
        @connection.id, request.id, outcomes[0][:run_id], OTHER_ID,
        project_id: @connection.project_id, provider: 'github',
        provider_instance: 'github.com', external_repository_id: '12345'
      )
    end
  end

  def test_retry_wins_repository_lock_before_inspection_and_inspection_refuses
    request, outcomes = inspect_vs_retry(first: :retry)
    assert_equal({status: 'pending', replayed: false, authoritative: false}, outcomes[0])
    assert_kind_of Redmine::GitHost::ChangeRequestRefreshBridge::Refused, outcomes[1]
    assert_equal ['pending', NEXT_ID], [request.reload.status, request.run_id]
  end

  private

  def inspect_vs_retry(first:)
    project = Project.find('ecookbook')
    @repository = Repository::Git.create!(
      project: project, identifier: "inspect-race-#{SecureRandom.hex(4)}", url: '/tmp/inspect-race.git'
    )
    @connection = GitHostConnection.new(
      project: project, provider: 'github', repository: @repository,
      external_repository_id: '12345', provider_instance: 'github.com', sync_enabled: true
    )
    @connection.secret = 'synthetic-race-secret'
    Redmine::GitHost::RepositoryLock.with_lock(@repository.id) { @connection.save! }
    request = insert_event_and_request(7, 'inspect-race-event', RUN_ID)
    bridge = Redmine::GitHost::ChangeRequestRefreshBridge
    4.times { bridge.fail_request(@connection.id, request.id, RUN_ID, 'timeout') }
    binding = {
      project_id: project.id, provider: 'github', provider_instance: 'github.com',
      external_repository_id: '12345'
    }
    inspect_action = -> { bridge.inspect_failed(@connection.id, request.id, binding) }
    retry_action = -> { bridge.retry_failed(@connection.id, request.id, RUN_ID, NEXT_ID, binding) }
    first_action, second_action = first == :inspect ? [inspect_action, retry_action] : [retry_action, inspect_action]

    entered = Queue.new
    started = Queue.new
    release = Queue.new
    first_thread = Thread.new do
      ActiveRecord::Base.connection_pool.with_connection do
        Redmine::GitHost::RepositoryLock.with_lock(@repository.id) do
          entered << true
          release.pop
          first_action.call
        end
      rescue StandardError => e
        e
      end
    end
    entered.pop
    second_thread = Thread.new do
      ActiveRecord::Base.connection_pool.with_connection do
        started << true
        begin
          second_action.call
        rescue StandardError => e
          e
        end
      end
    end
    started.pop
    Thread.pass
    release << true
    joined = [first_thread, second_thread].map { |thread| thread.join(10) }
    [first_thread, second_thread].zip(joined).each { |thread, done| thread.kill unless done }
    assert joined.all?, 'inspection/retry race did not finish'
    [request, [first_thread.value, second_thread.value]]
  end

  def retry_vs_old_action(first:, old_action:, snapshot: false, lock_row: false)
    project = Project.find('ecookbook')
    @repository = Repository::Git.create!(
      project: project, identifier: "retry-order-#{SecureRandom.hex(4)}", url: '/tmp/retry-order.git'
    )
    @connection = GitHostConnection.new(
      project: project, provider: 'github', repository: @repository,
      external_repository_id: '12345', provider_instance: 'github.com', sync_enabled: true
    )
    @connection.secret = 'synthetic-race-secret'
    Redmine::GitHost::RepositoryLock.with_lock(@repository.id) { @connection.save! }
    request = insert_event_and_request(7, 'retry-order-event', RUN_ID)
    persist_snapshot(request, project) if snapshot
    bridge = Redmine::GitHost::ChangeRequestRefreshBridge
    4.times { bridge.fail_request(@connection.id, request.id, RUN_ID, 'timeout') }
    binding = {
      project_id: project.id, provider: 'github', provider_instance: 'github.com',
      external_repository_id: '12345'
    }
    retry_action = -> { bridge.retry_failed(@connection.id, request.id, RUN_ID, NEXT_ID, binding) }
    old_action_call = if old_action == :complete
                        -> { bridge.complete(@connection.id, request.id, RUN_ID) }
                      else
                        -> { bridge.fail_request(@connection.id, request.id, RUN_ID, 'timeout') }
                      end
    first_action, second_action = first == :retry ? [retry_action, old_action_call] : [old_action_call, retry_action]

    entered = Queue.new
    started = Queue.new
    release = Queue.new
    first_thread = Thread.new do
      ActiveRecord::Base.connection_pool.with_connection do
        Redmine::GitHost::RepositoryLock.with_lock(@repository.id) do
          if lock_row
            GitHostChangeRequestRefreshRequest.transaction do
              GitHostChangeRequestRefreshRequest.lock.find(request.id)
              entered << true
              release.pop
              first_action.call
            end
          else
            entered << true
            release.pop
            first_action.call
          end
        end
      rescue StandardError => e
        e
      end
    end
    entered.pop
    second_thread = Thread.new do
      ActiveRecord::Base.connection_pool.with_connection do
        started << true
        begin
          second_action.call
        rescue StandardError => e
          e
        end
      end
    end
    started.pop
    Thread.pass
    release << true
    joined = [first_thread, second_thread].map { |thread| thread.join(10) }
    [first_thread, second_thread].zip(joined).each { |thread, done| thread.kill unless done }
    assert joined.all?, 'old-run race did not finish'
    [request, [first_thread.value, second_thread.value]]
  end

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
