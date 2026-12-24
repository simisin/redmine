# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../../../test_helper'
require 'redmine/git_host/push_head_audit_bridge'
require 'timeout'

class Redmine::GitHost::PushHeadAuditBridgeTest < ActiveSupport::TestCase
  self.use_transactional_tests = false

  setup do
    @bridge = Redmine::GitHost::PushHeadAuditBridge
    @run_id = SecureRandom.uuid
    @deployment_id = SecureRandom.uuid
    @fingerprint = 'a' * 64
    @repository = Repository::Git.create!(project: Project.find('ecookbook'),
                                          identifier: "push-audit-#{SecureRandom.hex(4)}",
                                          url: '/tmp/push-audit-test.git')
  end

  teardown do
    if @cleanup_workers&.any?(&:alive?)
      warn 'Skipping fixture cleanup while a test worker is still live'
      next
    end

    GitHostPushHeadAuditRun.where(run_id: @run_id).delete_all
    GitHostPushHeadAuditFence.where(run_id: @run_id).delete_all
    @connection&.delete
    @repository&.destroy! if @repository&.persisted?
  end

  def test_final_insert_records_historical_uninitialized_receipt_atomically
    data = final_data
    @bridge.reserve(*identity)
    before = [Changeset.count, Issue.count, GitHostDelivery.count,
              @repository.reload.attributes]

    receipt = @bridge.final_insert(*identity, data)
    assert_equal 'committed', receipt[:status]
    assert_equal 'uninitialized', receipt[:classification]
    assert_equal false, receipt[:authoritative]
    assert_equal 1, GitHostPushHeadAuditRun.where(run_id: @run_id).count
    assert_equal 'committed', GitHostPushHeadAuditFence.find_by!(run_id: @run_id).status
    assert_equal before, [Changeset.count, Issue.count, GitHostDelivery.count,
                          @repository.reload.attributes]
    assert_equal receipt, @bridge.receipt(*identity)
    assert_raises(@bridge::Refused) { @bridge.final_insert(*identity, data) }
    assert_raises(@bridge::Refused) { @bridge.abort(*identity, @repository.id) }
  end

  def test_request_fingerprint_agrees_with_python_22_field_fixture
    data = final_data.merge('connection_id' => 41, 'repository_id' => 42, 'project_id' => 43,
                            'binding_sha256' => 'a' * 64)
    run_id = '12345678-1234-4234-8234-123456789abc'
    assert_equal '126954f784ba01320e18be2076497caa628d22d0bfb90c4fa61c35453373a609',
                 @bridge.request_fingerprint(run_id, run_id, 1, data)
  end

  def test_signed_generation_boundary_rejects_before_fence_write
    maximum = (2**63) - 1
    invalid_run_id = SecureRandom.uuid
    assert @bridge.valid_identity?(@run_id, @fingerprint, @deployment_id, maximum)
    assert_equal 'reserved',
                 @bridge.reserve(@run_id, @fingerprint, @deployment_id, maximum)[:status]
    assert_equal 'aborted',
                 @bridge.abort(@run_id, @fingerprint, @deployment_id,
                               maximum, @repository.id)[:status]
    assert_not @bridge.valid_identity?(invalid_run_id, @fingerprint, @deployment_id, 2**63)
    assert_raises(@bridge::Refused) do
      @bridge.reserve(invalid_run_id, @fingerprint, @deployment_id, 2**63)
    end
    assert_nil GitHostPushHeadAuditFence.find_by(run_id: invalid_run_id)
    assert_nil GitHostPushHeadAuditRun.find_by(run_id: invalid_run_id)
  end

  def test_final_insert_refuses_changed_signed_work_and_rolls_back_fence
    data = final_data
    @bridge.reserve(*identity)
    @connection.deliveries.create!(
      delivery_id: 'signed-push', body_sha256: 'b' * 64, replay_key: 'body:' + 'b' * 64,
      received_at: Time.current, sync_status: 'pending', ref: 'refs/heads/main', after_sha: 'c' * 40
    )

    assert_raises(@bridge::Refused) { @bridge.final_insert(*identity, data) }
    assert_equal 'reserved', GitHostPushHeadAuditFence.find_by!(run_id: @run_id).status
    assert_equal 0, GitHostPushHeadAuditRun.where(run_id: @run_id).count
  ensure
    @connection&.deliveries&.delete_all
  end

  def test_final_insert_records_matching_and_diverged_provider_heads
    %w[matching_at_read head_diverged_at_read].each_with_index do |classification, index|
      @run_id = SecureRandom.uuid
      data = final_data
      checkpoint = 'a' * 40
      Changeset.create!(repository: @repository, revision: checkpoint, scmid: checkpoint,
                        comments: 'Imported commit', committed_on: Time.current)
      @repository.update_columns(git_host_checkpoint_ref: 'refs/heads/main',
                                 git_host_checkpoint_sha: checkpoint)
      data['checkpoint_ref'] = 'refs/heads/main'
      data['checkpoint_sha'] = checkpoint
      data['classification'] = classification
      data['provider_head_sha'] = index.zero? ? checkpoint : 'b' * 40
      data['checked_at'] = '2026-12-14T00:00:01Z'
      @fingerprint = @bridge.request_fingerprint(@run_id, @deployment_id, 1, data)
      @bridge.reserve(*identity)
      assert_equal classification, @bridge.final_insert(*identity, data)[:classification]
      receipt = @bridge.receipt(*identity)
      assert_equal data['provider_head_sha'], receipt[:provider_head_sha]
      assert_equal data['checked_at'], receipt[:checked_at]
      assert_equal data['config_checked_at'], receipt[:config_checked_at]
      GitHostPushHeadAuditRun.where(run_id: @run_id).delete_all
      GitHostPushHeadAuditFence.where(run_id: @run_id).delete_all
      Changeset.where(repository_id: @repository.id).delete_all
      @repository.update_columns(git_host_checkpoint_ref: nil, git_host_checkpoint_sha: nil)
      @connection.delete
      @connection = nil
    end
  end

  def test_final_insert_refuses_changed_checkpoint_and_wrong_class
    data = final_data
    @bridge.reserve(*identity)
    data['classification'] = 'matching_at_read'
    assert_raises(@bridge::Refused) { @bridge.final_insert(*identity, data) }
    assert_equal 'reserved', GitHostPushHeadAuditFence.find_by!(run_id: @run_id).status

    data['classification'] = 'uninitialized'
    @repository.update_column(:git_host_checkpoint_ref, 'refs/heads/main')
    assert_raises(@bridge::Refused) { @bridge.final_insert(*identity, data) }
    assert_equal 'reserved', GitHostPushHeadAuditFence.find_by!(run_id: @run_id).status
    assert_equal 0, GitHostPushHeadAuditRun.where(run_id: @run_id).count
  ensure
    @repository&.update_columns(git_host_checkpoint_ref: nil, git_host_checkpoint_sha: nil)
  end

  def test_final_insert_refuses_same_run_with_changed_config_digest
    data = final_data
    @bridge.reserve(*identity)
    data['binding_config_sha256'] = '1' * 64

    assert_raises(@bridge::Refused) { @bridge.final_insert(*identity, data) }
    assert_equal 'reserved', GitHostPushHeadAuditFence.find_by!(run_id: @run_id).status
    assert_equal 0, GitHostPushHeadAuditRun.where(run_id: @run_id).count
  end

  def test_final_insert_and_abort_race_has_one_permanent_fence_outcome
    data = final_data
    @bridge.reserve(*identity)
    ready = Queue.new
    start = Queue.new
    jobs = [
      -> { @bridge.final_insert(*identity, data) },
      -> { @bridge.abort(*identity, @repository.id) }
    ].map do |job|
      Thread.new do
        ActiveRecord::Base.connection_pool.with_connection do
          ready << true
          start.pop
          begin
            job.call[:status]
          rescue @bridge::Refused
            'refused'
          end
        end
      end
    end
    jobs.length.times { ready.pop }
    jobs.length.times { start << true }
    outcomes = jobs.map(&:value)
    assert_equal 1, outcomes.count { |status| status != 'refused' }
    fence = GitHostPushHeadAuditFence.find_by!(run_id: @run_id)
    assert_includes %w[committed aborted], fence.status
    assert_equal fence.status == 'committed' ? 1 : 0,
                 GitHostPushHeadAuditRun.where(run_id: @run_id).count
  end

  def test_signed_ingress_cannot_commit_between_final_work_read_and_audit_commit
    data = final_data
    @bridge.reserve(*identity)
    delivery_id = 'signed-later'
    replay_key = 'body:' + 'b' * 64
    before = race_snapshot(delivery_id, replay_key)
    assert_equal 0, before[:delivery_count]
    assert_nil before[:run]
    assert_equal 'reserved', before[:fence]['status']

    adapter = ActiveRecord::Base.connection.adapter_name
    work_read = Queue.new
    finish_audit = Queue.new
    ingress_started = Queue.new
    lock_entered = Queue.new
    commit_mutex = Mutex.new
    commit_events = []
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |_name, _start, _finish, _id, payload|
      if Thread.current[:push_audit_final] && payload[:sql].match?(/\ASELECT .*git_host_deliveries/i)
        work_read << true
        finish_audit.pop
      end
    end
    lock_listener = Object.new
    lock_listener.define_singleton_method(:start) do |_name, _id, payload|
      sql = payload[:sql]
      next unless sql.is_a?(String)
      next unless Thread.current[:push_audit_ingress]

      if sql.match?(/\ACOMMIT(?: TRANSACTION)?\z/i)
        commit_mutex.synchronize { commit_events << [commit_events.length + 1, :ingress_start] }
      end

      sqlite_lock = adapter == 'SQLite' && sql == 'BEGIN immediate TRANSACTION'
      server_lock = adapter != 'SQLite' && sql.lstrip.start_with?('SELECT') &&
                    sql.include?('git_host_connections') && sql.match?(/\bFOR UPDATE\b/i)
      lock_entered << true if sqlite_lock || server_lock
    end
    lock_listener.define_singleton_method(:finish) do |_name, _id, payload|
      next unless Thread.current[:push_audit_final] &&
                  payload[:sql].is_a?(String) &&
                  payload[:sql].match?(/\ACOMMIT(?: TRANSACTION)?\z/i)

      role = payload[:exception_object] ? :audit_failed_finish : :audit_finish
      commit_mutex.synchronize { commit_events << [commit_events.length + 1, role] }
    end
    lock_subscriber = ActiveSupport::Notifications.subscribe('sql.active_record', lock_listener)
    audit = Thread.new do
      ActiveRecord::Base.connection_pool.with_connection do
        Thread.current[:push_audit_final] = true
        @bridge.final_insert(*identity, data)
      end
    end
    (@cleanup_workers ||= []) << audit
    Timeout.timeout(10) { work_read.pop }
    ingress = Thread.new do
      ActiveRecord::Base.connection_pool.with_connection do
        with_race_session_timeout(ActiveRecord::Base.connection) do |settings|
          ingress_started << settings
          Thread.current[:push_audit_ingress] = true
          create_race_delivery(delivery_id, replay_key)
        end
        {status: 'committed'}
      rescue StandardError => e
        {status: 'error', error: e}
      ensure
        Thread.current[:push_audit_ingress] = false
      end
    end
    @cleanup_workers << ingress
    settings = Timeout.timeout(10) { ingress_started.pop }
    assert_equal adapter, settings[:adapter]
    if adapter == 'SQLite'
      assert_equal 'wal', settings[:journal_mode].downcase
      assert_equal 0, settings[:busy_timeout]
    end
    Timeout.timeout(10) { lock_entered.pop }
    early = ingress.join(0.2)&.value
    assert_not_equal 'committed', early[:status] if early
    paused = race_snapshot(delivery_id, replay_key)
    assert_equal 0, paused[:delivery_count]
    assert_equal 0, paused[:replay_count]
    assert_nil paused[:run]
    assert_equal 'reserved', paused[:fence]['status']
    assert_equal before[:connection], paused[:connection]

    finish_audit << true
    receipt = Timeout.timeout(10) { audit.value }
    assert_equal 'committed', receipt[:status]
    assert_equal false, receipt[:work_present]
    after_audit = race_snapshot(delivery_id, replay_key)
    assert_equal 1, after_audit[:run_count]
    assert_equal 'committed', after_audit[:fence]['status']
    assert_equal false, after_audit[:run]['work_present']
    assert_equal before[:connection], after_audit[:connection]

    outcome = Timeout.timeout(10) { ingress.value }
    retry_count = 0
    if outcome[:status] == 'error'
      assert_equal 'SQLite', adapter
      assert_instance_of ActiveRecord::StatementTimeout, outcome[:error]
      assert_instance_of SQLite3::BusyException, outcome[:error].cause
      refused = race_snapshot(delivery_id, replay_key)
      assert_equal 0, refused[:delivery_count]
      assert_equal 0, refused[:replay_count]
      create_race_delivery(delivery_id, replay_key)
      retry_count += 1
    else
      assert_equal 'committed', outcome[:status]
    end
    assert_audit_commit_order(commit_mutex.synchronize { commit_events.dup },
                              ingress_committed: outcome[:status] == 'committed')
    assert_equal outcome[:status] == 'committed' ? 0 : 1, retry_count
    completed = race_snapshot(delivery_id, replay_key)
    assert_equal 1, completed[:delivery_count]
    assert_equal 1, completed[:replay_count]
    assert_equal after_audit[:run], completed[:run]
    assert_equal after_audit[:fence], completed[:fence]
    assert_equal before[:connection], completed[:connection]
    assert_equal receipt, @bridge.receipt(*identity)
  ensure
    primary_error = $!
    failures = []
    capture_cleanup(failures, 'audit release') { finish_audit << true if finish_audit && audit&.alive? }
    ([audit, ingress] + (@race_observers || [])).compact.each do |worker|
      capture_cleanup(failures, 'worker join') { worker.join(5) }
      failures << ['worker live', RuntimeError.new('test worker remained live after bounded join')] if worker.alive?
    end
    capture_cleanup(failures, 'audit subscription') do
      ActiveSupport::Notifications.unsubscribe(subscriber) if subscriber
    end
    capture_cleanup(failures, 'lock subscription') do
      ActiveSupport::Notifications.unsubscribe(lock_subscriber) if lock_subscriber
    end
    capture_cleanup(failures, 'delivery cleanup') do
      @connection&.deliveries&.delete_all if (@cleanup_workers || []).none?(&:alive?)
    end
    finish_cleanup(failures, primary_error)
  end

  def test_exact_fence_reservation_then_abort_is_a_permanent_commit_barrier
    assert_equal 'reserved', @bridge.reserve(*identity)[:status]
    assert_equal 'existing', @bridge.reserve(*identity)[:status]
    assert_raises(@bridge::Refused) { @bridge.reserve(@run_id, 'b' * 64, @deployment_id, 1) }
    assert_equal 'reserved', @bridge.receipt(*identity)[:status]

    assert_equal 'aborted', @bridge.abort(*identity, @repository.id)[:status]
    assert_equal 'aborted', @bridge.receipt(*identity)[:status]
    assert_equal 0, GitHostPushHeadAuditRun.where(run_id: @run_id).count
    assert_raises(@bridge::Refused) do
      @bridge.fence_transaction { @bridge.claim_fence!(*identity, 'committed') }
    end
    assert_equal 'aborted', GitHostPushHeadAuditFence.find_by!(run_id: @run_id).status
  end

  def test_nested_transaction_and_unknown_receipt_refuse_without_mutation
    @bridge.reserve(*identity)
    assert_raises(@bridge::Refused) do
      GitHostPushHeadAuditFence.transaction { @bridge.abort(*identity, @repository.id) }
    end
    assert_raises(@bridge::Refused) { @bridge.receipt(@run_id, 'b' * 64, @deployment_id, 1) }
    assert_equal 'reserved', GitHostPushHeadAuditFence.find_by!(run_id: @run_id).status
  end

  def test_sqlite_fence_claim_begins_with_immediate_writer_lock
    skip 'SQLite-specific transaction assertion' unless ActiveRecord::Base.connection.adapter_name == 'SQLite'

    @bridge.reserve(*identity)
    statements = []
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |_name, _start, _finish, _id, payload|
      statements << payload[:sql] unless payload[:name] == 'SCHEMA'
    end
    begin
      @bridge.abort(*identity, @repository.id)
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
    assert_equal 'BEGIN immediate TRANSACTION', statements.first
    assert_match(/\AUPDATE "?git_host_push_head_audit_fences"? /, statements.second)
  end

  def test_sqlite_busy_writer_refuses_without_audit_row
    skip 'SQLite-specific busy assertion' unless ActiveRecord::Base.connection.adapter_name == 'SQLite'

    data = final_data
    @bridge.reserve(*identity)
    connection_before = @connection.reload.attributes
    ready = Queue.new
    release = Queue.new
    locker = Thread.new do
      ActiveRecord::Base.connection_pool.with_connection do
        GitHostPushHeadAuditFence.transaction do
          GitHostPushHeadAuditFence.where(run_id: @run_id).update_all(status: 'reserved')
          ready << true
          release.pop
        end
      end
    end
    (@cleanup_workers ||= []) << locker
    Timeout.timeout(10) { ready.pop }
    connection = ActiveRecord::Base.connection
    original_timeout = Integer(connection.select_value('PRAGMA busy_timeout'))
    connection.execute('PRAGMA busy_timeout = 100')
    assert_equal 100, Integer(connection.select_value('PRAGMA busy_timeout'))
    error = assert_raises(ActiveRecord::StatementTimeout) { @bridge.final_insert(*identity, data) }
    assert_instance_of SQLite3::BusyException, error.cause
    assert_equal 0, GitHostPushHeadAuditRun.where(run_id: @run_id).count
    assert_equal 0, @connection.deliveries.count
    assert_equal connection_before, @connection.reload.attributes
    assert_equal 'reserved', GitHostPushHeadAuditFence.find_by!(run_id: @run_id).status
  ensure
    finish_lock_refusal_cleanup(release, locker, connection, original_timeout, 'SQLite', $!) do
      assert_equal 0, GitHostPushHeadAuditRun.where(run_id: @run_id).count if locker
      assert_equal 0, @connection.deliveries.count if @connection
      assert_equal connection_before, @connection.reload.attributes if connection_before
      assert_equal 'reserved', GitHostPushHeadAuditFence.find_by!(run_id: @run_id).status if locker
    end
  end

  def test_server_adapter_fence_lock_timeout_refuses_without_audit_row
    adapter = ActiveRecord::Base.connection.adapter_name
    skip 'Server-adapter lock assertion' unless %w[PostgreSQL Mysql2 Trilogy].include?(adapter)

    data = final_data
    @bridge.reserve(*identity)
    ready = Queue.new
    release = Queue.new
    locker = Thread.new do
      ActiveRecord::Base.connection_pool.with_connection do
        GitHostPushHeadAuditFence.transaction do
          GitHostPushHeadAuditFence.where(run_id: @run_id).update_all(status: 'reserved')
          ready << true
          release.pop
        end
      end
    end
    (@cleanup_workers ||= []) << locker
    Timeout.timeout(10) { ready.pop }
    connection = ActiveRecord::Base.connection
    if adapter == 'PostgreSQL'
      original_timeout = connection.select_value('SHOW lock_timeout')
      connection.execute("SET lock_timeout = '100ms'")
      assert_equal '100ms', connection.select_value('SHOW lock_timeout')
    else
      original_timeout = Integer(connection.select_value('SELECT @@SESSION.innodb_lock_wait_timeout'))
      connection.execute('SET SESSION innodb_lock_wait_timeout = 1')
      assert_equal 1, Integer(connection.select_value('SELECT @@SESSION.innodb_lock_wait_timeout'))
    end
    error = assert_raises(ActiveRecord::LockWaitTimeout) { @bridge.final_insert(*identity, data) }
    case adapter
    when 'PostgreSQL'
      assert_instance_of PG::LockNotAvailable, error.cause
      assert_equal '55P03', error.cause.result.error_field(PG::Result::PG_DIAG_SQLSTATE)
    when 'Mysql2'
      assert_kind_of Mysql2::Error, error.cause
      assert_equal 1205, error.cause.error_number
      assert_equal 'HY000', error.cause.sql_state if error.cause.respond_to?(:sql_state)
    when 'Trilogy'
      assert_kind_of Trilogy::Error, error.cause
      assert_equal 1205, error.cause.error_code
      assert_equal 'HY000', error.cause.sql_state if error.cause.respond_to?(:sql_state)
    end
    assert_equal 0, GitHostPushHeadAuditRun.where(run_id: @run_id).count
    assert_equal 'reserved', GitHostPushHeadAuditFence.find_by!(run_id: @run_id).status
  ensure
    finish_lock_refusal_cleanup(release, locker, connection, original_timeout, adapter, $!) do
      assert_equal 'reserved', GitHostPushHeadAuditFence.find_by!(run_id: @run_id).status if locker
    end
  end

  def test_commit_order_rejects_a_synthetic_early_ingress_commit
    invalid_events = [
      [[1, :ingress_start], [2, :audit_finish]],
      [[1, :audit_finish]],
      [[1, :audit_finish], [2, :audit_finish], [3, :ingress_start]],
      [[1, :audit_finish], [2, :ingress_start], [3, :unknown]],
      [[1, :audit_failed_finish], [2, :ingress_start]]
    ]
    invalid_events.each do |events|
      assert_raises(Minitest::Assertion) do
        assert_audit_commit_order(events, ingress_committed: true)
      end
    end
    assert_audit_commit_order([[1, :audit_finish]], ingress_committed: false)
  end

  def test_locker_cleanup_releases_before_a_synthetic_restoration_failure
    release = Queue.new
    ready = Queue.new
    locker = Thread.new { ready << true; release.pop }
    (@cleanup_workers ||= []) << locker
    Timeout.timeout(5) { ready.pop }
    restore_calls = []
    connection = Object.new
    connection.define_singleton_method(:execute) do |_sql|
      restore_calls << true
      raise 'synthetic restoration failure'
    end

    error = assert_raises(RuntimeError) do
      finish_lock_refusal_cleanup(release, locker, connection, 100, 'SQLite', nil)
    end
    assert_equal 'synthetic restoration failure', error.message
    assert_equal [true], restore_calls
    assert_not locker.alive?
  ensure
    release << true if release && locker&.alive?
    locker&.join(5)
  end

  def test_locker_cleanup_releases_after_a_synthetic_child_exception
    release = Queue.new
    ready = Queue.new
    locker = Thread.new { ready << true; release.pop; raise 'synthetic child failure' }
    locker.report_on_exception = false
    (@cleanup_workers ||= []) << locker
    Timeout.timeout(5) { ready.pop }
    restore_calls = []
    connection = Object.new
    connection.define_singleton_method(:execute) do |_sql|
      restore_calls << true
      raise 'synthetic restoration failure'
    end

    error = assert_raises(RuntimeError) do
      finish_lock_refusal_cleanup(release, locker, connection, 100, 'SQLite', nil)
    end
    assert_equal 'synthetic child failure', error.message
    assert_equal [true], restore_calls
    assert_not locker.alive?
  ensure
    release << true if release && locker&.alive?
    begin
      locker&.join(5)
    rescue RuntimeError => e
      raise unless e.message == 'synthetic child failure'
    end
  end

  def test_snapshot_timeout_retains_observer_until_safe_join
    final_data
    ready = Queue.new
    release = Queue.new
    assert_raises(Timeout::Error) do
      race_snapshot('synthetic-delivery', 'synthetic-replay', timeout: 0.05,
                    before_read: -> { ready << true; release.pop })
    end
    assert_equal true, Timeout.timeout(5) { ready.pop }
    assert_equal 1, @race_observers.length
    assert @race_observers.first.alive?
  ensure
    release << true if release
    @race_observers&.each { |observer| observer.join(5) }
    assert @race_observers.none?(&:alive?) if @race_observers
  end

  private

  def create_race_delivery(delivery_id, replay_key)
    GitHostDelivery.transaction do
      GitHostConnection.find(@connection.id).lock!
      GitHostDelivery.create!(
        git_host_connection_id: @connection.id,
        delivery_id: delivery_id, body_sha256: 'b' * 64,
        replay_key: replay_key, received_at: Time.current,
        sync_status: 'pending', ref: 'refs/heads/main', after_sha: 'c' * 40
      )
    end
  end

  def race_snapshot(delivery_id, replay_key, timeout: 10, before_read: nil)
    connection_id = @connection.id
    observer = Thread.new do
      ActiveRecord::Base.connection_pool.with_connection do
        before_read&.call
        raise 'observer transaction is open' unless ActiveRecord::Base.connection.open_transactions.zero?

        ActiveRecord::Base.uncached do
          deliveries = GitHostDelivery.where(git_host_connection_id: connection_id)
          {
            delivery_count: deliveries.where(delivery_id: delivery_id).count,
            replay_count: deliveries.where(replay_key: replay_key).count,
            run_count: GitHostPushHeadAuditRun.where(run_id: @run_id).count,
            run: GitHostPushHeadAuditRun.find_by(run_id: @run_id)&.attributes,
            fence: GitHostPushHeadAuditFence.find_by(run_id: @run_id)&.attributes,
            connection: GitHostConnection.find(connection_id).attributes
          }
        end
      end
    end
    (@race_observers ||= []) << observer
    (@cleanup_workers ||= []) << observer
    Timeout.timeout(timeout) { observer.value }
  end

  def assert_audit_commit_order(events, ingress_committed:)
    assert_equal (1..events.length).to_a, events.map(&:first)
    audit_commits = events.select { |_sequence, role| role == :audit_finish }
    ingress_commits = events.select { |_sequence, role| role == :ingress_start }
    assert_equal events.length, audit_commits.length + ingress_commits.length
    assert_equal 1, audit_commits.length
    assert_equal ingress_committed ? 1 : 0, ingress_commits.length
    assert_operator audit_commits.first.first, :<, ingress_commits.first.first if ingress_committed
  end

  def capture_cleanup(failures, stage)
    yield
  rescue Minitest::Assertion, StandardError => e
    failures << [stage, e]
  end

  def finish_cleanup(failures, primary_error)
    failures.each { |stage, error| warn "#{stage} cleanup failed: #{error.class}" }
    raise failures.first.last if failures.any? && primary_error.nil?
  end

  def finish_lock_refusal_cleanup(release, locker, connection, original_timeout, adapter, primary_error)
    failures = []
    capture_cleanup(failures, 'locker release') { release << true if release && locker&.alive? }
    capture_cleanup(failures, 'locker join') { locker&.join(5) }
    locker_stopped = !locker || !locker.alive?
    failures << ['locker live', RuntimeError.new('locker remained live after bounded join')] unless locker_stopped
    capture_cleanup(failures, 'locker result') { locker.value if locker && locker_stopped }
    if connection && !original_timeout.nil?
      capture_cleanup(failures, 'session timeout restoration') do
        case adapter
        when 'SQLite'
          connection.execute("PRAGMA busy_timeout = #{Integer(original_timeout)}")
          assert_equal original_timeout, Integer(connection.select_value('PRAGMA busy_timeout'))
        when 'PostgreSQL'
          connection.execute("SET lock_timeout = #{connection.quote(original_timeout)}")
          assert_equal original_timeout, connection.select_value('SHOW lock_timeout')
        when 'Mysql2', 'Trilogy'
          connection.execute("SET SESSION innodb_lock_wait_timeout = #{Integer(original_timeout)}")
          assert_equal original_timeout,
                       Integer(connection.select_value('SELECT @@SESSION.innodb_lock_wait_timeout'))
        end
      end
    end
    capture_cleanup(failures, 'post-lock state') { yield if locker_stopped && block_given? }
    finish_cleanup(failures, primary_error)
  end

  def with_race_session_timeout(connection)
    adapter = connection.adapter_name
    case adapter
    when 'SQLite'
      settings = {adapter: adapter, journal_mode: connection.select_value('PRAGMA journal_mode').to_s,
                  busy_timeout: Integer(connection.select_value('PRAGMA busy_timeout'))}
      yield settings
    when 'PostgreSQL'
      original_timeout = connection.select_value('SHOW lock_timeout')
      begin
        connection.execute("SET lock_timeout = '5s'")
        raise 'normal lock timeout was not set' unless connection.select_value('SHOW lock_timeout') == '5s'

        yield({adapter: adapter})
      ensure
        connection.execute("SET lock_timeout = #{connection.quote(original_timeout)}")
        raise 'normal lock timeout was not restored' unless
          connection.select_value('SHOW lock_timeout') == original_timeout
      end
    when 'Mysql2', 'Trilogy'
      original_timeout = Integer(connection.select_value('SELECT @@SESSION.innodb_lock_wait_timeout'))
      begin
        connection.execute('SET SESSION innodb_lock_wait_timeout = 5')
        raise 'normal lock timeout was not set' unless
          Integer(connection.select_value('SELECT @@SESSION.innodb_lock_wait_timeout')) == 5

        yield({adapter: adapter})
      ensure
        connection.execute("SET SESSION innodb_lock_wait_timeout = #{original_timeout}")
        raise 'normal lock timeout was not restored' unless
          Integer(connection.select_value('SELECT @@SESSION.innodb_lock_wait_timeout')) == original_timeout
      end
    else
      raise "unsupported adapter: #{adapter}"
    end
  end

  def identity
    [@run_id, @fingerprint, @deployment_id, 1]
  end

  def final_data
    project = @repository.project
    @connection = GitHostConnection.new(
      project: project, provider: 'github', repository: @repository,
      external_repository_id: '12345', provider_instance: 'github.com', sync_enabled: true
    )
    @connection.secret = 'synthetic-secret-value'
    Redmine::GitHost::RepositoryLock.with_lock(@repository.id) { @connection.save! }
    binding = Redmine::GitHost::ChangeRequestReadbackBridge.sync_binding(@connection.id, @repository.id)
    data = {
      'policy_sha256' => 'f' * 64,
      'connection_id' => @connection.id, 'repository_id' => @repository.id,
      'project_id' => project.id, 'provider' => 'github', 'provider_instance' => 'github.com',
      'external_project_id' => nil, 'external_repository_id' => '12345',
      'repository_path' => 'owner/repository',
      'remote' => 'https://github.com/owner/repository.git', 'ref' => 'refs/heads/main',
      'binding_sha256' => binding[:binding_sha256], 'checkpoint_ref' => nil,
      'checkpoint_sha' => nil, 'work_present' => false,
      'binding_config_sha256' => 'b' * 64, 'mirror_config_sha256' => 'c' * 64,
      'binding_file_identity_sha256' => 'd' * 64,
      'mirror_file_identity_sha256' => 'e' * 64,
      'classification' => 'uninitialized', 'provider_head_sha' => nil,
      'checked_at' => nil,
      'config_checked_at' => '2026-12-14T00:00:00.000001Z'
    }
    @fingerprint = @bridge.request_fingerprint(@run_id, @deployment_id, 1, data)
    data
  end
end
