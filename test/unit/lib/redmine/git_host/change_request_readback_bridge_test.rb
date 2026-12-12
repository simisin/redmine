# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../../../test_helper'
require 'digest'
require 'redmine/git_host/change_request_readback_bridge'

class Redmine::GitHost::ChangeRequestReadbackBridgeTest < ActiveSupport::TestCase
  setup do
    @project = Project.find('ecookbook')
  end

  def test_returns_bound_metadata_and_journal_observation_without_secret
    connection = sync_connection
    delivery = connection.deliveries.create!(
      delivery_id: 'readback-one', body_sha256: 'a' * 64,
      replay_key: 'body:' + 'a' * 64, received_at: Time.current
    )
    connection.change_request_events.create!(
      git_host_delivery: delivery, number: 7, title: 'Original', state: 'open',
      action: 'opened', url: 'https://github.com/example/sync/pull/7', event_at: Time.current
    )

    result = Redmine::GitHost::ChangeRequestReadbackBridge.details(connection.id, 7)
    assert_equal 'ready', result[:status]
    assert_equal @project.id, result[:project_id]
    assert_equal '12345', result[:external_repository_id]
    assert_equal false, result[:observation][:authoritative]
    assert_equal 'Original', result[:observation][:title]
    assert_not_includes JSON.generate(result), 'synthetic-secret-value'
    assert_equal 1, connection.change_request_events.count
  end

  def test_rejects_unbound_receipt_only_inactive_and_bad_numbers
    connection = sync_connection
    assert_equal 'unavailable', Redmine::GitHost::ChangeRequestReadbackBridge.details(connection.id, 0)[:status]
    assert_equal 'unavailable', Redmine::GitHost::ChangeRequestReadbackBridge.details(connection.id, 2**63)[:status]
    assert_equal 'unavailable', Redmine::GitHost::ChangeRequestReadbackBridge.details(-1, 7)[:status]
    connection.update_columns(active: false)
    assert_equal 'unavailable', Redmine::GitHost::ChangeRequestReadbackBridge.details(connection.id, 7)[:status]

    receipt = GitHostConnection.new(project: @project, provider: 'github')
    receipt.secret = 'synthetic-secret-value'
    receipt.save!
    assert_equal 'unavailable', Redmine::GitHost::ChangeRequestReadbackBridge.details(receipt.id, 7)[:status]
  end

  def test_binding_and_bounded_journal_presence_are_read_only
    connection = sync_connection
    delivery = connection.deliveries.create!(
      delivery_id: 'discovery-one', body_sha256: 'b' * 64,
      replay_key: 'body:' + 'b' * 64, received_at: Time.current
    )
    connection.change_request_events.create!(
      git_host_delivery: delivery, number: 7, title: 'Original', state: 'open',
      action: 'opened', url: 'https://github.com/example/sync/pull/7', event_at: Time.current
    )

    binding = Redmine::GitHost::ChangeRequestReadbackBridge.binding_details(connection.id)
    result = Redmine::GitHost::ChangeRequestReadbackBridge.observed_numbers(connection.id, [7, 8])
    assert_equal 'ready', binding[:status]
    assert_equal binding, result.except(:observed_numbers)
    assert_equal [7], result[:observed_numbers]
    assert_equal [], Redmine::GitHost::ChangeRequestReadbackBridge.observed_numbers(connection.id, [])[:observed_numbers]
    assert_not_includes JSON.generate(result), 'Original'
    assert_not_includes JSON.generate(result), 'synthetic-secret-value'
    assert_equal 1, connection.change_request_events.count
    assert_equal 1, connection.deliveries.count
  end

  def test_discovery_bridge_rejects_unbound_and_invalid_batches
    connection = sync_connection
    bridge = Redmine::GitHost::ChangeRequestReadbackBridge
    assert_equal 'unavailable', bridge.binding_details(0)[:status]
    assert_equal 'unavailable', bridge.observed_numbers(connection.id, [7, 7])[:status]
    assert_equal 'unavailable', bridge.observed_numbers(connection.id, [0])[:status]
    assert_equal 'unavailable', bridge.observed_numbers(connection.id, [2**63])[:status]
    assert_equal 'unavailable', bridge.observed_numbers(connection.id, (1..11).to_a)[:status]
    assert_equal 'ready', bridge.observed_numbers(connection.id, (1..10).to_a)[:status]
    connection.update_columns(active: false)
    assert_equal 'unavailable', bridge.binding_details(connection.id)[:status]
    assert_equal 'unavailable', bridge.observed_numbers(connection.id, [7])[:status]
  end

  def test_sync_binding_returns_only_bound_identity_and_consistent_checkpoint
    connection = sync_connection
    repository = connection.repository
    bridge = Redmine::GitHost::ChangeRequestReadbackBridge
    before = [connection.reload.attributes, repository.reload.attributes, Changeset.count]

    result = bridge.sync_binding(connection.id, repository.id)
    assert_equal 'ready', result[:status]
    assert_equal connection.id, result[:connection_id]
    assert_equal repository.id, result[:repository_id]
    assert_equal @project.id, result[:project_id]
    assert_equal '12345', result[:external_repository_id]
    assert_nil result[:checkpoint_ref]
    assert_nil result[:checkpoint_sha]
    assert_match(/\A[0-9a-f]{64}\z/, result[:binding_sha256])
    assert_equal false, result[:work_present]
    assert_equal before, [connection.reload.attributes, repository.reload.attributes, Changeset.count]
    assert_not_includes JSON.generate(result), 'synthetic-secret-value'

    Changeset.create!(
      repository: repository, revision: 'b' * 40, scmid: 'b' * 40,
      comments: 'Imported commit', committed_on: Time.current
    )
    repository.update_columns(git_host_checkpoint_ref: 'refs/heads/main', git_host_checkpoint_sha: 'b' * 40)
    result = bridge.sync_binding(connection.id, repository.id)
    assert_equal 'refs/heads/main', result[:checkpoint_ref]
    assert_equal 'b' * 40, result[:checkpoint_sha]
  end

  def test_sync_binding_rejects_wrong_unbound_duplicate_and_inconsistent_state
    connection = sync_connection
    repository = connection.repository
    bridge = Redmine::GitHost::ChangeRequestReadbackBridge
    assert_equal 'unavailable', bridge.sync_binding(connection.id, repository.id + 1)[:status]
    assert_equal 'unavailable', bridge.sync_binding(connection.id, 0)[:status]
    assert_equal 'unavailable', bridge.sync_binding(0, repository.id)[:status]
    repository.update_column(:git_host_checkpoint_ref, 'refs/heads/main')
    assert_equal 'unavailable', bridge.sync_binding(connection.id, repository.id)[:status]
    repository.update_columns(git_host_checkpoint_ref: 'refs/heads/main', git_host_checkpoint_sha: 'b' * 40)
    assert_equal 'unavailable', bridge.sync_binding(connection.id, repository.id)[:status]
    repository.update_columns(git_host_checkpoint_ref: nil, git_host_checkpoint_sha: nil)

    duplicate = GitHostConnection.new(project: @project, provider: 'github')
    duplicate.secret = 'synthetic-secret-value'
    duplicate.save!
    assert_equal 'unavailable', bridge.sync_binding(duplicate.id, repository.id)[:status]
    duplicate.update_columns(repository_id: repository.id, sync_enabled: true)
    assert_equal 'unavailable', bridge.sync_binding(connection.id, repository.id)[:status]
    duplicate.update_columns(repository_id: nil, sync_enabled: false)
    connection.update_column(:active, false)
    assert_equal 'unavailable', bridge.sync_binding(connection.id, repository.id)[:status]
  end

  def test_known_page_is_bounded_distinct_and_projects_only_state
    connection = sync_connection
    1.upto(12) do |number|
      add_change_request_event(connection, number, "known-#{number}")
    end
    add_change_request_event(connection, 7, 'known-duplicate', title: 'Poisoned private title')
    original_count = connection.change_request_events.count
    bridge = Redmine::GitHost::ChangeRequestReadbackBridge

    first = bridge.known_page(connection.id, 0)
    assert_equal 'ready', first[:status]
    assert_equal (1..10).to_a, first[:numbers]
    assert_equal true, first[:has_more]
    assert_equal (1..10).to_a, first[:observations].pluck(:number)
    assert_equal [:number, :status, :state, :event_at], first[:observations].first.keys
    assert_equal 'observed', first[:observations].first[:status]
    assert_equal 'open', first[:observations].first[:state]
    assert_not_includes JSON.generate(first), 'Poisoned private title'
    assert_not_includes JSON.generate(first), 'https://github.com/'
    assert_not_includes JSON.generate(first), 'synthetic-secret-value'

    second = bridge.known_page(connection.id, 10)
    assert_equal [11, 12], second[:numbers]
    assert_equal false, second[:has_more]
    empty = bridge.known_page(connection.id, 12)
    assert_equal [], empty[:numbers]
    assert_equal [], empty[:observations]
    assert_equal false, empty[:has_more]
    assert_equal original_count, connection.change_request_events.count
  end

  def test_known_page_conflict_invalid_cursor_and_revocation
    connection = sync_connection
    when_at = Time.current
    add_change_request_event(connection, 7, 'known-conflict-one', state: 'open', event_at: when_at)
    add_change_request_event(connection, 7, 'known-conflict-two', state: 'closed', event_at: when_at)
    bridge = Redmine::GitHost::ChangeRequestReadbackBridge

    entry = bridge.known_page(connection.id, 0)[:observations].sole
    assert_equal 'conflict', entry[:status]
    assert_nil entry[:state]
    assert entry[:event_at].is_a?(String)
    [-1, 2**63, '0', true].each do |cursor|
      assert_equal 'unavailable', bridge.known_page(connection.id, cursor)[:status]
    end
    connection.update_columns(active: false)
    assert_equal 'unavailable', bridge.known_page(connection.id, 0)[:status]
  end

  private

  def add_change_request_event(connection, number, delivery_id, title: 'Original', state: 'open', event_at: Time.current)
    hash = Digest::SHA256.hexdigest(delivery_id)
    delivery = connection.deliveries.create!(
      delivery_id: delivery_id, body_sha256: hash,
      replay_key: "body:#{hash}", received_at: Time.current
    )
    connection.change_request_events.create!(
      git_host_delivery: delivery, number: number, title: title, state: state,
      action: state == 'open' ? 'opened' : 'closed',
      url: "https://github.com/example/sync/pull/#{number}", event_at: event_at
    )
  end

  def sync_connection
    repository = Repository::Git.create!(project: @project, identifier: 'readback', url: '/tmp/readback.git')
    connection = GitHostConnection.new(
      project: @project, provider: 'github', repository: repository,
      external_repository_id: '12345', provider_instance: 'github.com', sync_enabled: true
    )
    connection.secret = 'synthetic-secret-value'
    Redmine::GitHost::RepositoryLock.with_lock(repository.id) { connection.save! }
    connection
  end
end
