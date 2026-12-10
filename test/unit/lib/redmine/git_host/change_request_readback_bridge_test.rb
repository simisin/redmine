# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../../../test_helper'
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

  private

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
