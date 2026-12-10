# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../../../test_helper'
require 'digest'
require 'redmine/git_host/change_request_provider_snapshot_bridge'

class Redmine::GitHost::ChangeRequestProviderSnapshotBridgeTest < ActiveSupport::TestCase
  RUN_ID = '12345678-1234-4234-8234-123456789abc'

  setup do
    @project = Project.find('ecookbook')
    @bridge = Redmine::GitHost::ChangeRequestProviderSnapshotBridge
  end

  def test_persists_state_only_and_replays_original_receipt
    connection = sync_connection
    add_event(connection, 7, 'snapshot-event-one', 'open')
    arguments = arguments_for(connection, [[7, 'closed']])

    created = @bridge.persist(*arguments)
    assert_equal 'ready', created[:status]
    assert_equal false, created[:receipt][:replayed]
    assert_equal [7], created[:receipt][:possible_missed_state_transition_numbers]
    assert_equal 'closed', created[:receipt][:requests].sole[:provider_state]
    assert_equal 'different', created[:receipt][:requests].sole[:comparison]
    assert_equal 1, connection.provider_snapshot_runs.count
    assert_equal Redmine::GitHost::DbIdentity.sha256(connection),
                 connection.provider_snapshot_runs.sole.db_identity_sha256
    assert_equal 1, GitHostChangeRequestProviderSnapshot.count
    assert_equal connection.id, GitHostChangeRequestProviderSnapshot.sole.git_host_connection_id
    wrong_binding = GitHostChangeRequestProviderSnapshot.sole.dup
    wrong_binding.git_host_connection_id = connection.id + 1
    assert_not wrong_binding.valid?

    replay = @bridge.lookup(arguments[0], RUN_ID, arguments[5])
    assert_equal true, replay[:receipt][:replayed]
    assert_equal created[:receipt][:checked_at], replay[:receipt][:checked_at]
    assert_equal created[:receipt][:requests], replay[:receipt][:requests]
    assert_equal replay, @bridge.persist(*arguments)
    assert_equal 1, connection.provider_snapshot_runs.count
    assert_equal 1, connection.change_request_events.count
    assert_not_includes JSON.generate(replay), 'snapshot-event-one'
    assert_not_includes JSON.generate(replay), 'synthetic-secret-value'
  end

  def test_empty_run_header_and_conflicting_cursor
    connection = sync_connection
    arguments = arguments_for(connection, [])
    created = @bridge.persist(*arguments)
    assert_equal 0, created[:receipt][:count]
    assert_equal 1, connection.provider_snapshot_runs.count
    assert_equal 0, GitHostChangeRequestProviderSnapshot.count
    assert_equal true, @bridge.lookup(arguments[0], RUN_ID, arguments[5])[:receipt][:replayed]

    changed = arguments_for(connection, [], after_number: 1)
    assert_raises(@bridge::Refused) { @bridge.persist(*changed) }
    assert_equal 1, connection.provider_snapshot_runs.count
  end

  def test_changed_page_or_failed_child_insert_rolls_back_entire_run
    connection = sync_connection
    add_event(connection, 7, 'snapshot-event-two', 'open')
    arguments = arguments_for(connection, [[7, 'open']])
    changed = Redmine::GitHost::ChangeRequestReadbackBridge.known_page(connection.id, 0)
    changed[:numbers] = [8]
    with_known_page(changed) do
      assert_raises(@bridge::Refused) { @bridge.persist(*arguments) }
    end
    assert_equal 0, connection.provider_snapshot_runs.count

    invalid = Redmine::GitHost::ChangeRequestReadbackBridge.known_page(connection.id, 0)
    invalid[:observations].first[:state] = 'unsupported'
    with_known_page(invalid) do
      assert_raises(ActiveRecord::RecordInvalid) { @bridge.persist(*arguments) }
    end
    assert_equal 0, connection.provider_snapshot_runs.count
    assert_equal 0, GitHostChangeRequestProviderSnapshot.count
  end

  def test_revoked_binding_prevents_lookup_and_new_write
    connection = sync_connection
    arguments = arguments_for(connection, [])
    @bridge.persist(*arguments)
    connection.update_columns(active: false)
    assert_raises(@bridge::Refused) { @bridge.lookup(arguments[0], RUN_ID, arguments[5]) }
    assert_raises(@bridge::Refused) { @bridge.persist(*arguments) }
    assert_equal 1, connection.provider_snapshot_runs.count
  end

  def test_invalid_rows_and_digests_are_refused_before_write
    connection = sync_connection
    add_event(connection, 7, 'snapshot-event-three', 'open')
    arguments = arguments_for(connection, [[7, 'open']])
    arguments[-1] = '0' * 64
    assert_raises(@bridge::Refused) { @bridge.persist(*arguments) }
    assert_raises(@bridge::Refused) { @bridge.parse_rows('7:open:20260230T000000Z') }
    stamp = Time.current.utc.strftime('%Y%m%dT%H%M%SZ')
    assert_raises(@bridge::Refused) { @bridge.parse_rows("7:open:#{stamp},7:closed:#{stamp}") }
    assert_equal 0, connection.provider_snapshot_runs.count
  end

  def test_replay_rejects_current_database_binding_reassignment
    connection = sync_connection
    arguments = arguments_for(connection, [])
    @bridge.persist(*arguments)
    connection.update_columns(
      provider: 'gitlab', provider_instance: 'gitlab.example.test', external_repository_id: '67890'
    )
    assert_raises(@bridge::Refused) { @bridge.lookup(arguments[0], RUN_ID, arguments[5]) }
    assert_equal 1, connection.provider_snapshot_runs.count
  end

  def test_connection_run_capacity_refuses_new_header_without_partial_rows
    connection = sync_connection
    @bridge.persist(*arguments_for(connection, []))
    limited = arguments_for(connection, [], run_id: '87654321-1234-4234-8234-123456789abc')
    with_max_stored(1) do
      assert_raises(@bridge::Refused) { @bridge.persist(*limited) }
    end
    assert_equal 1, connection.provider_snapshot_runs.count
    assert_equal 0, GitHostChangeRequestProviderSnapshot.count
  end

  private

  def with_known_page(payload)
    target = Redmine::GitHost::ChangeRequestReadbackBridge.singleton_class
    original = target.instance_method(:known_page)
    target.send(:define_method, :known_page) { |_connection_id, _after_number| payload }
    yield
  ensure
    target.send(:define_method, :known_page, original)
  end

  def with_max_stored(limit)
    original = @bridge::MAX_STORED
    @bridge.send(:remove_const, :MAX_STORED)
    @bridge.const_set(:MAX_STORED, limit)
    yield
  ensure
    @bridge.send(:remove_const, :MAX_STORED)
    @bridge.const_set(:MAX_STORED, original)
  end

  def arguments_for(connection, states, after_number: 0, has_more: false, run_id: RUN_ID)
    metadata = {
      connection_id: connection.id, project_id: @project.id,
      provider: 'github', provider_instance: 'github.com',
      external_repository_id: '12345', repository_path: 'example/sync', external_project_id: nil
    }
    stamp = Time.current.utc.strftime('%Y%m%dT%H%M%SZ')
    rows = @bridge.parse_rows(states.map { |number, state| "#{number}:#{state}:#{stamp}" }.join(','))
    [metadata, run_id, after_number, has_more, rows,
     @bridge.binding_sha256(metadata), @bridge.page_sha256(metadata, run_id, after_number, has_more, rows)]
  end

  def add_event(connection, number, delivery_id, state)
    hash = Digest::SHA256.hexdigest(delivery_id)
    delivery = connection.deliveries.create!(
      delivery_id: delivery_id, body_sha256: hash,
      replay_key: "body:#{hash}", received_at: Time.current
    )
    connection.change_request_events.create!(
      git_host_delivery: delivery, number: number, title: 'Private title', state: state,
      action: 'opened', url: "https://github.com/example/sync/pull/#{number}", event_at: Time.current
    )
  end

  def sync_connection
    repository = Repository::Git.create!(project: @project, identifier: 'snapshot', url: '/tmp/snapshot.git')
    connection = GitHostConnection.new(
      project: @project, provider: 'github', repository: repository,
      external_repository_id: '12345', provider_instance: 'github.com', sync_enabled: true
    )
    connection.secret = 'synthetic-secret-value'
    Redmine::GitHost::RepositoryLock.with_lock(repository.id) { connection.save! }
    connection
  end
end
