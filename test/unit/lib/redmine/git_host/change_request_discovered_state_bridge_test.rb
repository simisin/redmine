# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../../../test_helper'
require 'digest'
require 'timeout'
require 'redmine/git_host/change_request_discovered_state_bridge'

class Redmine::GitHost::ChangeRequestDiscoveredStateBridgeTest < ActiveSupport::TestCase
  SOURCE_RUN_ID = '12345678-1234-4234-8234-123456789abc'
  RUN_ID = '87654321-1234-4234-8234-123456789abc'

  setup do
    @project = Project.find('ecookbook')
    @source_bridge = Redmine::GitHost::ChangeRequestDiscoverySnapshotBridge
    @bridge = Redmine::GitHost::ChangeRequestDiscoveredStateBridge
    @connection = sync_connection
    @metadata = {
      connection_id: @connection.id, project_id: @project.id,
      provider: 'github', provider_instance: 'github.com',
      external_repository_id: '12345', repository_path: 'example/sync',
      external_project_id: nil, token_file: '/private/token'
    }
    @binding_digest = @source_bridge.binding_sha256(@metadata)
  end

  def test_missing_journal_state_persists_and_replays_without_a_signed_event
    create_source(7, present: false)
    assert_equal 'eligible', lookup[:status]
    baseline = [@connection.change_request_events.count, Issue.count, Changeset.count]

    created = @bridge.persist(*persist_arguments)
    receipt = created[:receipt]
    assert_equal 'missing', receipt[:journal_status]
    assert_equal 'missing_from_journal', receipt[:comparison]
    assert_nil receipt[:journal_event_at]
    assert_equal false, receipt[:authoritative]
    assert_equal false, receipt[:replayed]
    assert_equal baseline, [@connection.change_request_events.count, Issue.count, Changeset.count]

    replay = lookup[:receipt]
    assert_equal true, replay[:replayed]
    assert_equal receipt.except(:replayed), replay.except(:replayed)
    assert_equal 1, GitHostChangeRequestDiscoveredStateObservation.where(git_host_connection_id: @connection.id).count
    assert_not_includes JSON.generate(replay), 'synthetic-test-only-secret'
  end

  def test_state_changed_since_discovery_and_signed_event_before_recheck_are_recorded
    create_source(7, present: false)
    add_event(7, 'open')
    receipt = @bridge.persist(*persist_arguments(state: 'merged'))[:receipt]
    assert_equal 'merged', receipt[:provider_state]
    assert_equal 'observed', receipt[:journal_status]
    assert_equal 'open', receipt[:journal_state]
    assert_equal 'different', receipt[:comparison]
  end

  def test_equal_time_conflict_and_indeterminate_are_never_marked_same
    create_source(7, present: false)
    stamp = Time.current
    add_event(7, 'open', event_at: stamp)
    add_event(7, 'closed', event_at: stamp)
    conflict = @bridge.persist(*persist_arguments)[:receipt]
    assert_equal 'conflict', conflict[:journal_status]
    assert_equal 'indeterminate', conflict[:comparison]
    assert_nil conflict[:journal_state]

    Redmine::GitHost::ChangeRequestObservation.stubs(:resolve).returns(
      {status: 'indeterminate', event_at: stamp.utc.iso8601(6)}
    )
    other = @bridge.persist(*persist_arguments(run_id: '87654321-1234-4234-8234-123456789abd'))[:receipt]
    assert_equal 'indeterminate', other[:journal_status]
    assert_equal 'indeterminate', other[:comparison]
  end

  def test_event_after_recording_keeps_the_old_receipt_historical
    create_source(7, present: false)
    saved = @bridge.persist(*persist_arguments)[:receipt]
    add_event(7, 'merged')
    replay = lookup[:receipt]
    assert_equal 'missing', saved[:journal_status]
    assert_equal 'missing', replay[:journal_status]
    assert_equal false, replay[:authoritative]
  end

  def test_unselected_number_stale_source_and_rebound_connection_refuse
    create_source(7, present: false)
    assert_raises(@bridge::Refused) do
      @bridge.lookup(@metadata, SOURCE_RUN_ID, RUN_ID, 8, @binding_digest)
    end
    travel 11.minutes do
      assert_raises(@bridge::Refused) { lookup }
    end
    @connection.update_columns(active: false)
    assert_raises(@source_bridge::Refused) { lookup }
    assert_equal 0, GitHostChangeRequestDiscoveredStateObservation.count
  end

  def test_run_id_reuse_with_changed_number_or_provider_input_refuses
    create_source(7, present: false)
    @bridge.persist(*persist_arguments)
    assert_raises(@bridge::Refused) do
      @bridge.lookup(@metadata, SOURCE_RUN_ID, RUN_ID, 8, @binding_digest)
    end
    assert_raises(@bridge::Refused) do
      @bridge.persist(*persist_arguments(state: 'closed'))
    end
    assert_equal 1, GitHostChangeRequestDiscoveredStateObservation.count
  end

  def test_capacity_insert_error_and_file_lock_leave_no_partial_row
    create_source(7, present: false)
    original = @bridge::MAX_STORED
    @bridge.send(:remove_const, :MAX_STORED)
    @bridge.const_set(:MAX_STORED, 0)
    assert_raises(@bridge::Refused) { @bridge.persist(*persist_arguments) }
    @bridge.send(:remove_const, :MAX_STORED)
    @bridge.const_set(:MAX_STORED, original)
    assert_equal 0, GitHostChangeRequestDiscoveredStateObservation.count

    GitHostChangeRequestDiscoveredStateObservation.stubs(:create!).raises(ActiveRecord::RecordNotSaved)
    assert_raises(ActiveRecord::RecordNotSaved) { @bridge.persist(*persist_arguments) }
    assert_equal 0, GitHostChangeRequestDiscoveredStateObservation.count
  ensure
    if original != @bridge::MAX_STORED
      @bridge.send(:remove_const, :MAX_STORED)
      @bridge.const_set(:MAX_STORED, original)
    end
  end

  def test_repository_file_lock_wait_is_bounded
    create_source(7, present: false)
    held = Queue.new
    release = Queue.new
    holder = Thread.new do
      Redmine::GitHost::RepositoryLock.with_lock(@connection.repository_id) do
        held << true
        release.pop
      end
    end
    Timeout.timeout(5) { held.pop }

    started = Process.clock_gettime(Process::CLOCK_MONOTONIC)
    assert_raises(Redmine::GitHost::RepositoryLock::UnsafeLock) { lookup }
    assert_operator Process.clock_gettime(Process::CLOCK_MONOTONIC) - started, :<, 2
  ensure
    release << true if holder&.alive?
    Timeout.timeout(5) { holder&.value }
  end

  def test_page_two_member_is_eligible_for_historical_state_observation
    rows = @source_bridge.parse_rows((0...11).map { |ordinal| "#{ordinal}:#{ordinal + 1}:0" }.join(','), pages: 2)
    stamp = Time.current.utc.iso8601
    continuation_digest = 'a' * 64
    result_digest = @source_bridge.result_sha256_two(
      @metadata, SOURCE_RUN_ID, 10, 1, continuation_digest, stamp, rows
    )
    @source_bridge.persist(@metadata, SOURCE_RUN_ID, 'open', 10, stamp, rows, @binding_digest,
                           result_digest, pages: 2, second_count: 1, continuation_digest: continuation_digest)

    assert_equal 'eligible', @bridge.lookup(@metadata, SOURCE_RUN_ID, RUN_ID, 11, @binding_digest)[:status]
    travel 11.minutes do
      assert_raises(@bridge::Refused) do
        @bridge.lookup(@metadata, SOURCE_RUN_ID, RUN_ID, 11, @binding_digest)
      end
    end
    assert_raises(@bridge::Refused) { @bridge.lookup(@metadata, SOURCE_RUN_ID, RUN_ID, 12, @binding_digest) }
    fetched_at = Time.current.utc.iso8601
    input = @bridge.provider_input_sha256(@metadata, SOURCE_RUN_ID, RUN_ID, 11, 'open', fetched_at)
    receipt = @bridge.persist(@metadata, SOURCE_RUN_ID, RUN_ID, 11, 'open', fetched_at,
                              @binding_digest, input)[:receipt]
    assert_equal 11, receipt[:number]
    assert_equal false, receipt[:authoritative]

    source = GitHostChangeRequestDiscoveryRun.find_by!(git_host_connection_id: @connection.id, run_id: SOURCE_RUN_ID)
    source.update_column(:second_page_request_sha256, 'b' * 64)
    assert_raises(@source_bridge::Refused) do
      @bridge.lookup(@metadata, SOURCE_RUN_ID, RUN_ID, 11, @binding_digest)
    end
  end

  private

  def lookup
    @bridge.lookup(@metadata, SOURCE_RUN_ID, RUN_ID, 7, @binding_digest)
  end

  def persist_arguments(state: 'open', run_id: RUN_ID)
    fetched_at = Time.current.utc.iso8601
    input = @bridge.provider_input_sha256(@metadata, SOURCE_RUN_ID, run_id, 7, state, fetched_at)
    [@metadata, SOURCE_RUN_ID, run_id, 7, state, fetched_at, @binding_digest, input]
  end

  def create_source(number, present:)
    rows = @source_bridge.parse_rows("0:#{number}:#{present ? 1 : 0}")
    stamp = Time.current.utc.iso8601
    digest = @source_bridge.result_sha256(@metadata, SOURCE_RUN_ID, 'open', 1, stamp, rows)
    @source_bridge.persist(@metadata, SOURCE_RUN_ID, 'open', 1, stamp, rows, @binding_digest, digest)
  end

  def add_event(number, state, event_at: Time.current)
    delivery_id = "synthetic-discovered-state-#{SecureRandom.hex(8)}"
    hash = Digest::SHA256.hexdigest(delivery_id)
    delivery = @connection.deliveries.create!(
      delivery_id: delivery_id, body_sha256: hash,
      replay_key: "body:#{hash}", received_at: Time.current
    )
    @connection.change_request_events.create!(
      git_host_delivery: delivery, number: number, title: 'Private title', state: state,
      action: 'updated', url: "https://github.com/example/sync/pull/#{number}", event_at: event_at
    )
  end

  def sync_connection
    repository = Repository::Git.create!(
      project: @project, identifier: "discovered-state-#{SecureRandom.hex(4)}", url: '/tmp/discovered-state.git'
    )
    connection = GitHostConnection.new(
      project: @project, provider: 'github', repository: repository,
      external_repository_id: '12345', provider_instance: 'github.com', sync_enabled: true
    )
    connection.secret = 'synthetic-test-only-secret'
    Redmine::GitHost::RepositoryLock.with_lock(repository.id) { connection.save! }
    connection
  end
end

class Redmine::GitHost::ChangeRequestDiscoveredStateRaceTest < ActiveSupport::TestCase
  self.use_transactional_tests = false
  SOURCE_RUN_ID = '12345678-1234-4234-8234-123456789abc'
  RUN_ID = '87654321-1234-4234-8234-123456789abc'

  setup do
    skip 'Git host sync is Linux-only' if Redmine::Platform.mswin?

    User.current = nil
    project = Project.find('ecookbook')
    @repository = Repository::Git.create!(
      project: project, identifier: "discovered-race-#{SecureRandom.hex(4)}", url: '/tmp/discovered-race.git'
    )
    @connection = GitHostConnection.new(
      project: project, provider: 'github', repository: @repository,
      external_repository_id: '12345', provider_instance: 'github.com', sync_enabled: true
    )
    @connection.secret = 'synthetic-test-only-secret'
    Redmine::GitHost::RepositoryLock.with_lock(@repository.id) { @connection.save! }
    @source_bridge = Redmine::GitHost::ChangeRequestDiscoverySnapshotBridge
    @bridge = Redmine::GitHost::ChangeRequestDiscoveredStateBridge
    @metadata = {
      connection_id: @connection.id, project_id: project.id,
      provider: 'github', provider_instance: 'github.com',
      external_repository_id: '12345', repository_path: 'example/sync',
      external_project_id: nil, token_file: '/private/token'
    }
    @binding_digest = @source_bridge.binding_sha256(@metadata)
    rows = @source_bridge.parse_rows('0:7:0')
    stamp = Time.current.utc.iso8601
    digest = @source_bridge.result_sha256(@metadata, SOURCE_RUN_ID, 'open', 1, stamp, rows)
    @source_bridge.persist(@metadata, SOURCE_RUN_ID, 'open', 1, stamp, rows, @binding_digest, digest)
  end

  teardown do
    @connection&.destroy! if @connection&.persisted?
    @repository&.destroy! if @repository&.persisted?
  end

  def test_same_run_id_from_two_database_connections_creates_one_row
    args = persist_arguments
    starts = Queue.new
    threads = Array.new(2) do
      Thread.new do
        ActiveRecord::Base.connection_pool.with_connection do
          starts.pop
          @bridge.persist(*args)
        end
      end
    end
    2.times { starts << true }
    receipts = threads.map { |thread| Timeout.timeout(10) { thread.value[:receipt] } }
    assert_equal 1, receipts.count { |receipt| receipt[:replayed] }
    assert_equal 1, receipts.count { |receipt| !receipt[:replayed] }
    assert_equal 1, GitHostChangeRequestDiscoveredStateObservation.where(git_host_connection_id: @connection.id).count
  end

  def test_signed_event_committed_on_another_connection_before_recheck_is_observed
    writer = Thread.new do
      ActiveRecord::Base.connection_pool.with_connection { add_event }
    end
    Timeout.timeout(10) { writer.value }
    receipt = @bridge.persist(*persist_arguments)[:receipt]
    assert_equal 'observed', receipt[:journal_status]
    assert_equal 'same', receipt[:comparison]
  end

  def test_database_lock_wait_is_bounded_and_has_no_partial_row
    held = Queue.new
    release = Queue.new
    holder = Thread.new do
      ActiveRecord::Base.connection_pool.with_connection do
        GitHostConnection.transaction do
          GitHostConnection.find(@connection.id).update_column(:active, true)
          held << true
          release.pop
        end
      end
    end
    Timeout.timeout(10) { held.pop }

    started = Process.clock_gettime(Process::CLOCK_MONOTONIC)
    assert_raises(ActiveRecord::StatementInvalid) { @bridge.persist(*persist_arguments) }
    assert_operator Process.clock_gettime(Process::CLOCK_MONOTONIC) - started, :<, 5
    assert_equal 0, GitHostChangeRequestDiscoveredStateObservation.where(git_host_connection_id: @connection.id).count
  ensure
    release << true if holder&.alive?
    Timeout.timeout(10) { holder&.value }
  end

  private

  def persist_arguments
    stamp = Time.current.utc.iso8601
    input = @bridge.provider_input_sha256(@metadata, SOURCE_RUN_ID, RUN_ID, 7, 'open', stamp)
    [@metadata, SOURCE_RUN_ID, RUN_ID, 7, 'open', stamp, @binding_digest, input]
  end

  def add_event
    delivery_id = "synthetic-discovered-race-#{SecureRandom.hex(8)}"
    hash = Digest::SHA256.hexdigest(delivery_id)
    delivery = @connection.deliveries.create!(
      delivery_id: delivery_id, body_sha256: hash,
      replay_key: "body:#{hash}", received_at: Time.current
    )
    @connection.change_request_events.create!(
      git_host_delivery: delivery, number: 7, title: 'Private title', state: 'open',
      action: 'opened', url: 'https://github.com/example/sync/pull/7', event_at: Time.current
    )
  end
end
