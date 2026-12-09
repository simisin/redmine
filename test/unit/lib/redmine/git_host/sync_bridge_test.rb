# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../../../test_helper'

class Redmine::GitHost::SyncBridgeTest < ActiveSupport::TestCase
  setup do
    project = Project.find('ecookbook')
    @repository = Repository::Git.create!(project: project, identifier: 'bridge-sync', url: '/tmp/bridge-sync.git')
    @connection = GitHostConnection.new(
      project: project, provider: 'github', repository: @repository,
      external_repository_id: '12345', provider_instance: 'github.com', sync_enabled: true
    )
    @connection.secret = 'synthetic-secret-value'
    Redmine::GitHost::RepositoryLock.with_lock(@repository.id) { @connection.save! }
    @delivery = @connection.deliveries.create!(
      delivery_id: 'delivery-1', body_sha256: 'a' * 64, replay_key: 'body:' + 'a' * 64,
      received_at: Time.current, sync_status: 'pending', ref: 'refs/heads/main', after_sha: 'b' * 40
    )
  end

  def test_list_returns_bounded_ids_and_cursors_without_secrets
    result = Redmine::GitHost::SyncBridge.dispatch(%w[list 0 0])
    assert_equal [{
      id: @delivery.id, connection_id: @connection.id, repository_id: @repository.id,
      provider: 'github', ref: 'refs/heads/main', before: nil, after: 'b' * 40,
      checkpoint_ref: nil, checkpoint_sha: nil
    }], result[:pending]
    assert_equal [], result[:repositories]
    assert_nil result[:next_pending_cursor]
    assert_nil result[:next_repository_cursor]
    assert_equal [], Redmine::GitHost::SyncBridge.dispatch(['list', @delivery.id.to_s, @repository.id.to_s])[:pending]
    assert_raises(ArgumentError) { Redmine::GitHost::SyncBridge.dispatch(%w[list -1 0]) }
    assert_raises(ArgumentError) { Redmine::GitHost::SyncBridge.dispatch(['import', @delivery.id.to_s, 'bad']) }
  end

  def test_gitlab_pending_delivery_is_listed_without_unverified_reconciliation
    project = @repository.project
    repository = Repository::Git.create!(project: project, identifier: 'gitlab-bridge', url: '/tmp/gitlab-bridge.git')
    connection = GitHostConnection.new(
      project: project, provider: 'gitlab', repository: repository,
      external_repository_id: '45678', provider_instance: 'gitlab.example.test', sync_enabled: true
    )
    connection.secret = 'whsec_' + Base64.strict_encode64('synthetic-gitlab-test-key')
    Redmine::GitHost::RepositoryLock.with_lock(repository.id) { connection.save! }
    delivery = connection.deliveries.create!(
      delivery_id: 'gitlab-delivery-1', body_sha256: 'c' * 64, replay_key: 'id:' + 'd' * 64,
      received_at: Time.current, sync_status: 'pending', ref: 'refs/heads/main',
      before_sha: 'a' * 40, after_sha: 'b' * 40
    )

    result = Redmine::GitHost::SyncBridge.list(0, 0)
    assert_includes result[:pending], {
      id: delivery.id, connection_id: connection.id, repository_id: repository.id,
      provider: 'gitlab', ref: 'refs/heads/main', before: 'a' * 40, after: 'b' * 40,
      checkpoint_ref: nil, checkpoint_sha: nil
    }
    assert_equal [], result[:repositories]
    Repository::Git.any_instance.expects(:fetch_changesets).never
    assert_equal 'skipped', Redmine::GitHost::SyncBridge.reconcile(repository.id)[:status]
  end

  def test_import_requires_expected_changeset_in_bound_repository
    registry = Object.new
    Redmine::GitHost::MirrorRegistry.stubs(:new).returns(registry)
    Repository::Git.any_instance.expects(:fetch_changesets).
      with(max_new_revisions: Repository::Git::MAX_SYNC_REVISIONS, registry: registry).twice

    assert_equal 'pending', Redmine::GitHost::SyncBridge.import(@delivery.id, nil)[:status]
    assert_equal 'pending', @delivery.reload.sync_status
    assert_nil @repository.reload.git_host_checkpoint_sha

    Changeset.create!(
      repository: @repository, revision: 'b' * 40, scmid: 'b' * 40,
      comments: 'Imported commit', committed_on: Time.current
    )
    assert_equal 'completed', Redmine::GitHost::SyncBridge.dispatch(['import', @delivery.id.to_s, '-'])[:status]
    assert_equal 'completed', @delivery.reload.sync_status
    assert @delivery.processed_at
    assert_equal 'refs/heads/main', @repository.reload.git_host_checkpoint_ref
    assert_equal 'b' * 40, @repository.git_host_checkpoint_sha
  end

  def test_import_creates_changesets_from_the_real_git_fixture
    path = Rails.root.join('tmp/test/git_repository').to_s
    assert File.directory?(path), 'The Git fixture must be prepared before running this test'

    expected_sha = '7234cb2750b63f47bff735edc50a1c0a433c2518'
    @repository.update!(url: path)
    @delivery.update!(after_sha: expected_sha)

    registry = mock('mirror registry')
    registry.expects(:validate_repository!).with(@repository).returns(path)
    Redmine::GitHost::MirrorRegistry.stubs(:new).returns(registry)

    assert_equal 'completed', Redmine::GitHost::SyncBridge.import(@delivery.id, nil)[:status]
    assert_equal 'completed', @delivery.reload.sync_status
    assert_equal expected_sha, @repository.changesets.find_by!(scmid: expected_sha).revision
    assert_equal expected_sha, @repository.reload.git_host_checkpoint_sha
    imported_count = @repository.changesets.count
    assert_operator imported_count, :>, 0

    assert_equal 'completed', Redmine::GitHost::SyncBridge.import(@delivery.id, expected_sha)[:status]
    assert_equal imported_count, @repository.changesets.count
  end

  def test_import_rolls_back_partial_changesets_and_missing_delivery_head
    path = Rails.root.join('tmp/test/git_repository').to_s
    assert File.directory?(path), 'The Git fixture must be prepared before running this test'

    @repository.update!(url: path)
    registry = mock('mirror registry')
    registry.stubs(:validate_repository!).returns(path)
    Redmine::GitHost::MirrorRegistry.stubs(:new).returns(registry)

    @delivery.update!(after_sha: 'f' * 40)
    assert_equal 'pending', Redmine::GitHost::SyncBridge.import(@delivery.id, nil)[:status]
    assert_equal 0, @repository.changesets.count
    assert_nil @repository.reload.git_host_checkpoint_sha

    @delivery.update!(after_sha: '7234cb2750b63f47bff735edc50a1c0a433c2518')
    original = Repository::Git.instance_method(:save_revision)
    Repository::Git.define_method(:save_revision) do |revision|
      original.bind_call(self, revision)
      raise 'injected partial import failure'
    end
    assert_raises(RuntimeError) { Redmine::GitHost::SyncBridge.import(@delivery.id, nil) }
    assert_equal 0, @repository.changesets.count
    assert_equal 'pending', @delivery.reload.sync_status
    assert_nil @repository.reload.git_host_checkpoint_sha
  ensure
    if original
      Repository::Git.define_method(:save_revision, original)
      Repository::Git.send(:private, :save_revision)
    end
  end

  def test_checkpoint_mismatch_skips_import_and_stale_satisfaction_does_not_regress_it
    @repository.update_columns(git_host_checkpoint_ref: 'refs/heads/main', git_host_checkpoint_sha: 'c' * 40)
    Repository::Git.any_instance.expects(:fetch_changesets).never
    assert_equal 'skipped', Redmine::GitHost::SyncBridge.import(@delivery.id, nil)[:status]
    assert_equal 'pending', @delivery.reload.sync_status

    @repository.update_column(:git_host_checkpoint_ref, 'refs/heads/other')
    assert_equal 'skipped', Redmine::GitHost::SyncBridge.import(@delivery.id, 'c' * 40)[:status]
    @repository.update_column(:git_host_checkpoint_ref, 'refs/heads/main')

    assert_equal 'pending', Redmine::GitHost::SyncBridge.satisfy(@delivery.id)[:status]
    Changeset.create!(
      repository: @repository, revision: 'b' * 40, scmid: 'b' * 40,
      comments: 'Previously imported commit', committed_on: Time.current
    )
    assert_equal 'completed', Redmine::GitHost::SyncBridge.dispatch(['satisfy', @delivery.id.to_s])[:status]
    assert_equal 'completed', @delivery.reload.sync_status
    assert_equal 'c' * 40, @repository.reload.git_host_checkpoint_sha
    assert_equal 'refs/heads/main', @repository.git_host_checkpoint_ref
  end

  def test_failures_have_bounded_retries_and_operator_retry
    assert_raises(ArgumentError) { Redmine::GitHost::SyncBridge.fail_delivery(@delivery.id, 'unknown') }
    assert_equal 'pending', Redmine::GitHost::SyncBridge.fail_delivery(@delivery.id, 'head_mismatch')[:status]
    assert_equal 'head_mismatch', @delivery.reload.last_error_code
    @delivery.update!(attempt_count: 0, next_retry_at: nil, last_error_code: nil)
    assert_equal 'pending', Redmine::GitHost::SyncBridge.fail_delivery(@delivery.id, 'mirror_scope')[:status]
    assert_equal 'mirror_scope', @delivery.reload.last_error_code
    @delivery.update!(attempt_count: 0, next_retry_at: nil, last_error_code: nil)

    GitHostDelivery::MAX_ATTEMPTS.times do
      result = Redmine::GitHost::SyncBridge.fail_delivery(@delivery.id, 'mirror_unavailable')
      assert_includes %w[pending failed], result[:status]
    end
    assert_equal 'failed', @delivery.reload.sync_status
    assert_equal GitHostDelivery::MAX_ATTEMPTS, @delivery.attempt_count
    assert_nil @delivery.next_retry_at
    assert_equal 'mirror_unavailable', @delivery.last_error_code
    assert_equal [], Redmine::GitHost::SyncBridge.list(0, 0)[:pending]

    assert_equal 'pending', Redmine::GitHost::SyncBridge.retry_delivery(@delivery.id)[:status]
    assert_equal 0, @delivery.reload.attempt_count
    assert_nil @delivery.next_retry_at
  end
end
