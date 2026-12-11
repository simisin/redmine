# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../../../test_helper'
require 'digest'
require 'timeout'
require 'redmine/git_host/change_request_discovery_snapshot_bridge'

class Redmine::GitHost::ChangeRequestDiscoverySnapshotBridgeTest < ActiveSupport::TestCase
  RUN_ID = '12345678-1234-4234-8234-123456789abc'

  setup do
    @project = Project.find('ecookbook')
    @bridge = Redmine::GitHost::ChangeRequestDiscoverySnapshotBridge
  end

  def test_two_page_digest_matches_python_golden_vector
    metadata = {
      connection_id: 41, project_id: 5, provider: 'github', provider_instance: 'github.com',
      external_repository_id: '12345', repository_path: 'example/sync',
      external_project_id: nil, token_file: '/unused/token'
    }
    rows = (0...11).map { |ordinal| {ordinal: ordinal, number: ordinal + 1, present: false} }
    digest = @bridge.result_sha256_two(metadata, RUN_ID, 10, 1, 'a' * 64, '2026-12-11T00:00:00Z', rows)
    assert_equal '60dc38de096ba49298a3244c4fce40a557828b88accf7678e96e698afcda314e', digest
  end

  def test_persists_historical_presence_in_provider_order_and_replays_without_new_rows
    connection = sync_connection
    add_event(connection, 7)
    args = arguments_for(connection, 'merged', 3, [[0, 9, false], [2, 7, true]])

    created = @bridge.persist(*args)
    assert_equal 'ready', created[:status]
    assert_equal false, created[:receipt][:authoritative]
    assert_equal [9], created[:receipt][:possible_missing_event_numbers]
    assert_equal [0, 2], created[:receipt][:requests].pluck(:ordinal)
    assert_equal 3, created[:receipt][:provider_page_listed_count]
    assert_equal false, created[:receipt][:provider_page_full]
    assert_equal 1, GitHostChangeRequestDiscoveryRun.where(git_host_connection_id: connection.id).count
    assert_equal 2, GitHostChangeRequestDiscoveryItem.count
    assert_equal Redmine::GitHost::DbIdentity.sha256(connection),
                 GitHostChangeRequestDiscoveryRun.find_by!(git_host_connection_id: connection.id).db_identity_sha256

    replay = @bridge.lookup(args[0], RUN_ID, 'merged', args[6])
    assert_equal true, replay[:receipt][:replayed]
    assert_equal created[:receipt][:requests], replay[:receipt][:requests]
    assert_equal 1, GitHostChangeRequestDiscoveryRun.where(git_host_connection_id: connection.id).count
    assert_not_includes JSON.generate(replay), 'synthetic-test-only-secret'
  end

  def test_full_terminal_page_with_no_selected_rows_is_not_empty_provider_page
    connection = sync_connection
    result = @bridge.persist(*arguments_for(connection, 'merged', 10, []))[:receipt]
    assert_equal 10, result[:provider_page_listed_count]
    assert_equal true, result[:provider_page_full]
    assert_empty result[:requests]
    assert_equal 'first_provider_filter_page_only', result[:coverage]
  end

  def test_new_journal_presence_refuses_without_partial_write
    connection = sync_connection
    args = arguments_for(connection, 'open', 1, [[0, 7, false]])
    add_event(connection, 7)
    assert_raises(@bridge::Refused) { @bridge.persist(*args) }
    assert_equal 0, GitHostChangeRequestDiscoveryRun.where(git_host_connection_id: connection.id).count
    assert_equal 0, GitHostChangeRequestDiscoveryItem.count
  end

  def test_reused_run_id_binding_change_and_invalid_order_refuse
    connection = sync_connection
    args = arguments_for(connection, 'open', 1, [[0, 7, false]])
    @bridge.persist(*args)
    different = arguments_for(connection, 'merged', 1, [[0, 7, false]])
    assert_raises(@bridge::Refused) { @bridge.lookup(different[0], RUN_ID, 'merged', different[6]) }
    assert_raises(@bridge::Refused) { @bridge.persist(*different) }
    assert_raises(@bridge::Refused) { @bridge.parse_rows('2:7:0,1:8:0') }
    assert_raises(@bridge::Refused) { @bridge.parse_rows('0:7:0,1:7:0') }
    assert_equal 1, GitHostChangeRequestDiscoveryRun.where(git_host_connection_id: connection.id).count

    connection.update_columns(active: false)
    assert_raises(@bridge::Refused) { @bridge.lookup(args[0], RUN_ID, 'open', args[6]) }
  end

  def test_capacity_and_child_failure_roll_back_header
    connection = sync_connection
    args = arguments_for(connection, 'open', 1, [[0, 7, false]])
    with_max_stored(0) do
      assert_raises(@bridge::Refused) { @bridge.persist(*args) }
    end
    assert_equal 0, GitHostChangeRequestDiscoveryRun.where(git_host_connection_id: connection.id).count
    assert_equal 0, GitHostChangeRequestDiscoveryItem.count

    GitHostChangeRequestDiscoveryItem.any_instance.stubs(:save!).raises(ActiveRecord::RecordNotSaved)
    assert_raises(ActiveRecord::RecordNotSaved) { @bridge.persist(*args) }
    assert_equal 0, GitHostChangeRequestDiscoveryRun.where(git_host_connection_id: connection.id).count
    assert_equal 0, GitHostChangeRequestDiscoveryItem.count
  end

  def test_repository_file_lock_wait_is_bounded
    connection = sync_connection
    args = arguments_for(connection, 'open', 0, [])
    held = Queue.new
    release = Queue.new
    holder = Thread.new do
      Redmine::GitHost::RepositoryLock.with_lock(connection.repository_id) do
        held << true
        release.pop
      end
    end
    Timeout.timeout(5) { held.pop }

    started = Process.clock_gettime(Process::CLOCK_MONOTONIC)
    assert_raises(Redmine::GitHost::RepositoryLock::UnsafeLock) do
      @bridge.lookup(args[0], RUN_ID, 'open', args[6])
    end
    assert_operator Process.clock_gettime(Process::CLOCK_MONOTONIC) - started, :<, 2
  ensure
    release << true if holder&.alive?
    Timeout.timeout(5) { holder&.value }
  end

  def test_two_open_pages_persist_twenty_ordered_items_and_replay_exact_receipt
    connection = sync_connection
    args = two_page_arguments_for(connection, 10, 10)
    created = @bridge.persist(*args, pages: 2, second_count: 10,
                              continuation_digest: 'a' * 64)[:receipt]
    assert_equal 'bounded_two_provider_pages_only', created[:coverage]
    assert_equal 20, created[:count]
    assert_equal (0...20).to_a, created[:requests].pluck(:ordinal)
    assert_equal 10, created[:second_page_listed_count]
    assert_equal 'a' * 64, created[:second_page_request_sha256]
    assert_equal false, created[:authoritative]
    assert_equal 20, GitHostChangeRequestDiscoveryItem.count

    replay = @bridge.lookup(args[0], RUN_ID, 'open', args[6], pages: 2)[:receipt]
    assert_equal created.except(:replayed), replay.except(:replayed)
    assert_equal true, replay[:replayed]
    assert_raises(@bridge::Refused) { @bridge.lookup(args[0], RUN_ID, 'open', args[6]) }
    assert_equal 1, GitHostChangeRequestDiscoveryRun.where(git_host_connection_id: connection.id).count
  end

  def test_two_page_empty_second_page_and_invalid_rows_refuse_without_partial_write
    connection = sync_connection
    args = two_page_arguments_for(connection, 10, 0)
    receipt = @bridge.persist(*args, pages: 2, second_count: 0,
                              continuation_digest: 'a' * 64)[:receipt]
    assert_equal 10, receipt[:count]
    assert_equal 0, receipt[:second_page_listed_count]
    assert_raises(@bridge::Refused) do
      @bridge.persist(*args, pages: 2, second_count: 1, continuation_digest: 'a' * 64)
    end
    assert_raises(@bridge::Refused) { @bridge.parse_rows('0:7:0,1:7:0', pages: 2) }
    assert_raises(@bridge::Refused) { @bridge.parse_rows('2:7:0,1:8:0', pages: 2) }

    other = two_page_arguments_for(connection, 10, 1, run_id: '12345678-1234-4234-8234-123456789abd')
    GitHostChangeRequestDiscoveryItem.any_instance.stubs(:save!).raises(ActiveRecord::RecordNotSaved)
    assert_raises(ActiveRecord::RecordNotSaved) do
      @bridge.persist(*other, pages: 2, second_count: 1, continuation_digest: 'a' * 64)
    end
    assert_equal 1, GitHostChangeRequestDiscoveryRun.where(git_host_connection_id: connection.id).count
    assert_equal 10, GitHostChangeRequestDiscoveryItem.count
  end

  private

  def with_max_stored(limit)
    original = @bridge::MAX_STORED
    @bridge.send(:remove_const, :MAX_STORED)
    @bridge.const_set(:MAX_STORED, limit)
    yield
  ensure
    @bridge.send(:remove_const, :MAX_STORED)
    @bridge.const_set(:MAX_STORED, original)
  end

  def arguments_for(connection, state, listed_count, values, run_id: RUN_ID)
    metadata = {
      connection_id: connection.id, project_id: @project.id,
      provider: 'github', provider_instance: 'github.com',
      external_repository_id: '12345', repository_path: 'example/sync',
      external_project_id: nil, token_file: '/private/token'
    }
    entries = values.map do |ordinal, number, present|
      "#{ordinal}:#{number}:#{present ? 1 : 0}"
    end
    rows = @bridge.parse_rows(entries.join(','))
    stamp = Time.current.utc.iso8601
    [metadata, run_id, state, listed_count, stamp, rows,
     @bridge.binding_sha256(metadata), @bridge.result_sha256(metadata, run_id, state, listed_count, stamp, rows)]
  end

  def two_page_arguments_for(connection, first_count, second_count, run_id: RUN_ID)
    metadata = arguments_for(connection, 'open', 0, [], run_id: run_id)[0]
    rows = @bridge.parse_rows((0...(first_count + second_count)).map do |ordinal|
      "#{ordinal}:#{ordinal + 1}:0"
    end.join(','), pages: 2)
    stamp = Time.current.utc.iso8601
    [metadata, run_id, 'open', first_count, stamp, rows,
     @bridge.binding_sha256(metadata),
     @bridge.result_sha256_two(metadata, run_id, first_count, second_count, 'a' * 64, stamp, rows)]
  end

  def add_event(connection, number)
    delivery_id = "synthetic-discovery-#{SecureRandom.hex(8)}"
    hash = Digest::SHA256.hexdigest(delivery_id)
    delivery = connection.deliveries.create!(
      delivery_id: delivery_id, body_sha256: hash,
      replay_key: "body:#{hash}", received_at: Time.current
    )
    connection.change_request_events.create!(
      git_host_delivery: delivery, number: number, title: 'Private title', state: 'open',
      action: 'opened', url: "https://github.com/example/sync/pull/#{number}", event_at: Time.current
    )
  end

  def sync_connection
    repository = Repository::Git.create!(
      project: @project, identifier: "discovery-#{SecureRandom.hex(4)}", url: '/tmp/discovery.git'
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

class Redmine::GitHost::ChangeRequestDiscoverySnapshotRaceTest < ActiveSupport::TestCase
  self.use_transactional_tests = false
  RUN_ID = '87654321-1234-4234-8234-123456789abc'

  setup do
    skip 'Git host sync is Linux-only' if Redmine::Platform.mswin?

    User.current = nil
    @project = Project.find('ecookbook')
    @repository = Repository::Git.create!(
      project: @project, identifier: "discovery-race-#{SecureRandom.hex(4)}", url: '/tmp/discovery-race.git'
    )
    @connection = GitHostConnection.new(
      project: @project, provider: 'github', repository: @repository,
      external_repository_id: '12345', provider_instance: 'github.com', sync_enabled: true
    )
    @connection.secret = 'synthetic-test-only-secret'
    Redmine::GitHost::RepositoryLock.with_lock(@repository.id) { @connection.save! }
    @bridge = Redmine::GitHost::ChangeRequestDiscoverySnapshotBridge
  end

  teardown do
    @connection&.destroy! if @connection&.persisted?
    @repository&.destroy! if @repository&.persisted?
  end

  def test_event_committed_by_another_connection_before_recheck_refuses
    args = arguments_for(false)
    baseline = [Issue.count, Changeset.count]
    writer = Thread.new do
      ActiveRecord::Base.connection_pool.with_connection do
        add_event(GitHostConnection.find(@connection.id), 7)
      end
    end
    Timeout.timeout(10) { writer.value }

    assert_raises(@bridge::Refused) { @bridge.persist(*args) }
    assert_equal 0, GitHostChangeRequestDiscoveryRun.where(git_host_connection_id: @connection.id).count
    assert_equal baseline, [Issue.count, Changeset.count]
  end

  def test_event_after_saved_recheck_leaves_historical_absence
    args = arguments_for(false)
    saved = @bridge.persist(*args)
    writer = Thread.new do
      ActiveRecord::Base.connection_pool.with_connection do
        add_event(GitHostConnection.find(@connection.id), 7)
      end
    end
    Timeout.timeout(10) { writer.value }

    replay = @bridge.lookup(args[0], RUN_ID, 'open', args[6])
    assert_equal false, saved[:receipt][:requests].sole[:journal_event_present]
    assert_equal false, replay[:receipt][:requests].sole[:journal_event_present]
    assert_equal false, replay[:receipt][:authoritative]
    assert @connection.change_request_events.exists?(number: 7)
  end

  def test_database_lock_wait_is_bounded_on_supported_adapters
    args = arguments_for(false)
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
    assert_raises(ActiveRecord::StatementInvalid) { @bridge.persist(*args) }
    assert_operator Process.clock_gettime(Process::CLOCK_MONOTONIC) - started, :<, 5
    assert_equal 0, GitHostChangeRequestDiscoveryRun.where(git_host_connection_id: @connection.id).count
  ensure
    release << true if holder&.alive?
    Timeout.timeout(10) { holder&.value }
  end

  def test_two_page_event_before_database_recheck_refuses_without_header
    args = arguments_for_two
    writer = Thread.new do
      ActiveRecord::Base.connection_pool.with_connection do
        add_event(GitHostConnection.find(@connection.id), 11)
      end
    end
    Timeout.timeout(10) { writer.value }

    assert_raises(@bridge::Refused) do
      @bridge.persist(*args, pages: 2, second_count: 1, continuation_digest: 'a' * 64)
    end
    assert_equal 0, GitHostChangeRequestDiscoveryRun.where(git_host_connection_id: @connection.id).count
    assert_equal 0, GitHostChangeRequestDiscoveryItem.where(number: 11).count
  end

  def test_two_page_same_run_id_from_two_database_connections_creates_one_header
    args = arguments_for_two
    starts = Queue.new
    threads = Array.new(2) do
      Thread.new do
        ActiveRecord::Base.connection_pool.with_connection do
          starts.pop
          @bridge.persist(*args, pages: 2, second_count: 1, continuation_digest: 'a' * 64)
        end
      end
    end
    2.times { starts << true }
    receipts = threads.map { |thread| Timeout.timeout(10) { thread.value[:receipt] } }
    assert_equal 1, receipts.count { |receipt| receipt[:replayed] }
    assert_equal 1, receipts.count { |receipt| !receipt[:replayed] }
    assert_equal 1, GitHostChangeRequestDiscoveryRun.where(git_host_connection_id: @connection.id).count
    assert_equal 11, GitHostChangeRequestDiscoveryItem.count
  end

  private

  def arguments_for(present)
    metadata = {
      connection_id: @connection.id, project_id: @project.id,
      provider: 'github', provider_instance: 'github.com',
      external_repository_id: '12345', repository_path: 'example/sync',
      external_project_id: nil, token_file: '/private/token'
    }
    rows = @bridge.parse_rows("0:7:#{present ? 1 : 0}")
    stamp = Time.current.utc.iso8601
    [metadata, RUN_ID, 'open', 1, stamp, rows,
     @bridge.binding_sha256(metadata), @bridge.result_sha256(metadata, RUN_ID, 'open', 1, stamp, rows)]
  end

  def arguments_for_two
    metadata = arguments_for(false)[0]
    rows = @bridge.parse_rows((0...11).map { |ordinal| "#{ordinal}:#{ordinal + 1}:0" }.join(','), pages: 2)
    stamp = Time.current.utc.iso8601
    [metadata, RUN_ID, 'open', 10, stamp, rows,
     @bridge.binding_sha256(metadata),
     @bridge.result_sha256_two(metadata, RUN_ID, 10, 1, 'a' * 64, stamp, rows)]
  end

  def add_event(connection, number)
    delivery_id = "synthetic-discovery-race-#{SecureRandom.hex(8)}"
    hash = Digest::SHA256.hexdigest(delivery_id)
    delivery = connection.deliveries.create!(
      delivery_id: delivery_id, body_sha256: hash,
      replay_key: "body:#{hash}", received_at: Time.current
    )
    connection.change_request_events.create!(
      git_host_delivery: delivery, number: number, title: 'Private title', state: 'open',
      action: 'opened', url: "https://github.com/example/sync/pull/#{number}", event_at: Time.current
    )
  end
end
