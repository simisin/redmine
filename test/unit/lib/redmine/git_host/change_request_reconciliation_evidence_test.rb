# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../../../test_helper'
require 'digest'
require 'securerandom'
require 'redmine/git_host/change_request_reconciliation_evidence'

class Redmine::GitHost::ChangeRequestReconciliationEvidenceTest < ActiveSupport::TestCase
  setup do
    @project = Project.find('ecookbook')
    @actor = User.find_by_login('jsmith')
    @service = Redmine::GitHost::ChangeRequestReconciliationEvidence
  end

  def test_four_providers_expose_only_historical_saved_state
    %w[github gitlab bitbucket azure_devops].each_with_index do |provider, index|
      connection = sync_connection(provider, index)
      event = signed_event(connection, 7)
      fetched_at = Time.current.change(usec: 0)
      snapshot = saved_snapshot(connection, event, provider_state: index.even? ? 'open' : 'closed', fetched_at: fetched_at)

      before = [GitHostChangeRequestEvent.count, GitHostChangeRequestProviderSnapshot.count,
                GitHostChangeRequestIssueLink.count, Issue.find(1).journals.count]
      result = evidence(connection)
      assert_equal index.even? ? 'observed_match' : 'possible_missed_transition', result[:evidence_status]
      assert_equal index.even? ? 'same' : 'different', result[:comparison]
      assert_equal snapshot.provider_state, result[:provider_state]
      assert_equal snapshot.provider_snapshot_run.recorded_at.utc.iso8601(6), result[:checked_at]
      assert_equal fetched_at.utc.iso8601(6), result[:provider_fetched_at]
      assert_not_equal result[:checked_at], result[:provider_fetched_at]
      assert_equal 'historical_db_identity_only', result[:binding_scope]
      assert_equal false, result[:operator_config_verified]
      assert_equal false, result[:authoritative]
      assert_not_includes result.to_json, 'Synthetic request'
      assert_not_includes result.to_json, 'synthetic-secret-value'
      assert_equal before, [GitHostChangeRequestEvent.count, GitHostChangeRequestProviderSnapshot.count,
                            GitHostChangeRequestIssueLink.count, Issue.find(1).journals.count]
    end
  end

  def test_not_polled_and_unknown_number
    connection = sync_connection('github', 20)
    event = signed_event(connection, 7)
    result = evidence(connection)
    assert_equal 'not_polled', result[:evidence_status]
    assert_nil result[:checked_at]
    assert_nil result[:provider_state]
    assert_equal event.event_at.utc.iso8601(6), result[:journal_event_at]
    assert_refused(:not_found) { evidence(connection, number: 8) }
  end

  def test_existing_event_edit_and_snapshot_event_time_edit_fail_closed
    connection = sync_connection('github', 21)
    event = signed_event(connection, 7)
    snapshot = saved_snapshot(connection, event)
    event.update_columns(state: 'merged')
    assert_refused(:conflict) { evidence(connection) }
    event.update_columns(state: 'open')
    snapshot.update_columns(journal_event_at: event.event_at - 1.second)
    assert_refused(:conflict) { evidence(connection) }
  end

  def test_existing_event_deletion_does_not_show_old_provider_state
    connection = sync_connection('github', 22)
    event = signed_event(connection, 7)
    saved_snapshot(connection, event)
    event.destroy!
    assert_refused(:not_found) { evidence(connection) }
  end

  def test_invalid_comparison_and_missing_db_digest_are_unavailable
    connection = sync_connection('github', 23)
    event = signed_event(connection, 7)
    snapshot = saved_snapshot(connection, event)
    snapshot.update_columns(comparison: 'different')
    result = evidence(connection)
    assert_equal 'unavailable', result[:evidence_status]
    assert_nil result[:provider_state]
    snapshot.update_columns(comparison: 'same')
    snapshot.provider_snapshot_run.update_columns(db_identity_sha256: nil)
    result = evidence(connection)
    assert_equal 'unavailable', result[:evidence_status]
    assert_nil result[:checked_at]
  end

  def test_legacy_null_history_and_rebound_database_identity_hide_provider_state
    connection = sync_connection('github', 26)
    event = signed_event(connection, 7)
    snapshot = saved_snapshot(connection, event)
    event.update_columns(latest_signal_at: nil)
    assert_equal 'unavailable', evidence(connection)[:evidence_status]
    event.update_columns(latest_signal_at: event.event_at)
    snapshot.update_columns(git_host_connection_id: nil)
    assert_equal 'unavailable', evidence(connection)[:evidence_status]
    snapshot.update_columns(git_host_connection_id: connection.id)
    connection.update_columns(external_repository_id: '98765')
    result = evidence(connection)
    assert_equal 'unavailable', result[:evidence_status]
    assert_nil result[:provider_state]
  end

  def test_equal_time_conflict_is_indeterminate_without_provider_state
    connection = sync_connection('github', 27)
    event = signed_event(connection, 7)
    saved_snapshot(connection, event)
    other = signed_event(connection, 7, at: event.event_at)
    other.update_columns(title: 'Different signed title')
    result = evidence(connection)
    assert_equal 'conflict', result[:journal_status]
    assert_equal 'indeterminate', result[:evidence_status]
    assert_nil result[:journal_state]
    assert_nil result[:provider_state]
    assert_nil result[:comparison]
  end

  def test_same_snapshot_id_change_between_reads_returns_data_free_conflict
    connection = sync_connection('github', 28)
    event = signed_event(connection, 7)
    snapshot = saved_snapshot(connection, event)
    original_id = snapshot.id
    singleton = @service.singleton_class
    original = singleton.instance_method(:collect)
    reads = 0
    singleton.define_method(:collect) do |*args|
      result = original.bind_call(self, *args)
      reads += 1
      snapshot.update_columns(journal_event_at: event.event_at - 1.second) if reads == 1
      result
    end
    assert_refused(:conflict) { evidence(connection) }
    assert_equal original_id, snapshot.reload.id
  ensure
    singleton.define_method(:collect, original) if singleton && original
  end

  def test_later_signal_and_stale_snapshot_suppress_provider_fields
    connection = sync_connection('github', 24)
    event_at = Time.current.change(usec: 0) - 12.minutes
    event = signed_event(connection, 7, at: event_at)
    snapshot = saved_snapshot(connection, event, fetched_at: event_at + 1.minute)
    result = evidence(connection)
    assert_equal 'stale', result[:evidence_status]
    assert_nil result[:provider_state]
    assert result[:checked_at]

    fresh_fetch = Time.current
    snapshot.update_columns(fetched_at: fresh_fetch)
    signed_event(connection, 7, at: event_at, received_at: fresh_fetch + 2.seconds)
    result = evidence(connection)
    assert_equal 'needs_refresh', result[:evidence_status]
    assert_nil result[:provider_state]
  end

  def test_repository_binding_and_project_authorization_fail_closed
    connection = sync_connection('github', 25)
    event = signed_event(connection, 7)
    saved_snapshot(connection, event)
    assert_refused(:not_found) do
      @service.read(project_id: Project.find('onlinestore').id, connection_id: connection.id,
                    number: 7, actor_id: User.find(1).id)
    end
    assert_refused(:forbidden) do
      @service.read(project_id: @project.id, connection_id: connection.id,
                    number: 7, actor_id: User.find_by_login('dlopper').id)
    end
    connection.update_columns(active: false)
    assert_refused(:not_found) { evidence(connection) }
  end

  private

  def evidence(connection, number: 7)
    @service.read(project_id: @project.id, connection_id: connection.id, number: number, actor_id: @actor.id)
  end

  def assert_refused(status, &)
    error = assert_raises(@service::Refused, &)
    assert_equal status, error.status
  end

  def sync_connection(provider, index)
    repository = Repository::Git.create!(
      project: @project, identifier: "evidence-#{provider}-#{index}",
      url: "/tmp/evidence-#{provider}-#{index}.git"
    )
    instance, external_id, secret = case provider
                                    when 'github'
                                      ['github.com', '12345', 'synthetic-secret-value']
                                    when 'gitlab'
                                      ['gitlab.example.test', '12345', 'whsec_' + Base64.strict_encode64('synthetic-gitlab-key')]
                                    when 'bitbucket'
                                      ['bitbucket.org', '{12345678-1234-4234-8234-123456789abc}', 'synthetic-secret-value']
                                    when 'azure_devops'
                                      ['dev.azure.com/example', '12345678-1234-4234-8234-123456789abc', 'username:synthetic-password']
                                    end
    connection = GitHostConnection.new(
      project: @project, provider: provider, repository: repository,
      provider_instance: instance, external_repository_id: external_id, sync_enabled: true
    )
    connection.secret = secret
    Redmine::GitHost::RepositoryLock.with_lock(repository.id) { connection.save! }
    connection
  end

  def signed_event(connection, number, at: Time.current.change(usec: 0) - 2.seconds, received_at: at)
    delivery_id = SecureRandom.uuid
    digest = Digest::SHA256.hexdigest(delivery_id)
    delivery = connection.deliveries.create!(
      delivery_id: delivery_id, body_sha256: digest, replay_key: "id:#{digest}", received_at: received_at
    )
    connection.change_request_events.create!(
      git_host_delivery: delivery, number: number, title: 'Synthetic request', state: 'open',
      action: 'opened', url: 'https://example.test/request/7', event_at: at
    )
  end

  def saved_snapshot(connection, event, provider_state: 'open', fetched_at: Time.current.change(usec: 0))
    run = connection.provider_snapshot_runs.create!(
      repository: connection.repository, run_id: SecureRandom.uuid,
      binding_sha256: 'a' * 64, page_sha256: 'b' * 64,
      db_identity_sha256: Redmine::GitHost::DbIdentity.sha256(connection),
      after_number: 0, has_more: false, item_count: 1,
      recorded_at: fetched_at + 1.second
    )
    run.snapshots.create!(
      git_host_connection_id: connection.id, number: event.number,
      provider_state: provider_state, fetched_at: fetched_at,
      journal_status: 'observed', journal_state: event.state,
      journal_event_at: event.event_at,
      comparison: event.state == provider_state ? 'same' : 'different'
    )
  end
end
