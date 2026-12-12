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

  def test_inspect_reads_a_bound_checkpoint_and_delivery_state_without_writes
    registry = mock('mirror registry')
    registry.stubs(:validate_repository!).returns('/tmp/bridge-sync.git')
    Redmine::GitHost::MirrorRegistry.stubs(:new).returns(registry)
    before = [@repository.reload.attributes, @delivery.reload.attributes, Changeset.count]

    result = Redmine::GitHost::SyncBridge.dispatch(['inspect', @connection.id.to_s, @repository.id.to_s])
    assert_equal @connection.id, result[:connection_id]
    assert_equal @repository.id, result[:repository_id]
    assert_equal 'github', result[:provider]
    assert_match(/\A[0-9a-f]{64}\z/, result[:identity])
    assert_nil result[:checkpoint_ref]
    assert_nil result[:checkpoint_sha]
    assert_equal @delivery.id, result[:delivery_cursor]
    assert_equal true, result[:work_present]
    assert_not_includes result.keys, :secret
    assert_equal before, [@repository.reload.attributes, @delivery.reload.attributes, Changeset.count]

    @delivery.update!(sync_status: 'completed')
    assert_equal false, Redmine::GitHost::SyncBridge.inspect_mirror(@connection.id, @repository.id)[:work_present]
    Changeset.create!(
      repository: @repository, revision: 'b' * 40, scmid: 'b' * 40,
      comments: 'Imported commit', committed_on: Time.current
    )
    @repository.update_columns(git_host_checkpoint_ref: 'refs/heads/main', git_host_checkpoint_sha: 'b' * 40)
    result = Redmine::GitHost::SyncBridge.inspect_mirror(@connection.id, @repository.id)
    assert_equal 'refs/heads/main', result[:checkpoint_ref]
    assert_equal 'b' * 40, result[:checkpoint_sha]
    @delivery.update!(sync_status: 'failed')
    assert_equal true, Redmine::GitHost::SyncBridge.inspect_mirror(@connection.id, @repository.id)[:work_present]
  end

  def test_inspect_rejects_noncanonical_ids_and_inconsistent_history
    %w[0 01 -1 +1 1.0 9223372036854775808].push(" 1", "1 ", "\u0661").each do |value|
      assert_raises(ArgumentError) { Redmine::GitHost::SyncBridge.dispatch(['inspect', value, @repository.id.to_s]) }
      assert_raises(ArgumentError) { Redmine::GitHost::SyncBridge.dispatch(['inspect', @connection.id.to_s, value]) }
    end
    assert_raises(ArgumentError) { Redmine::GitHost::SyncBridge.dispatch(['inspect', @connection.id.to_s]) }

    registry = mock('mirror registry')
    registry.stubs(:validate_repository!).returns('/tmp/bridge-sync.git')
    Redmine::GitHost::MirrorRegistry.stubs(:new).returns(registry)
    assert_raises(ArgumentError) { Redmine::GitHost::SyncBridge.inspect_mirror(@connection.id + 10_000, @repository.id) }
    assert_raises(ArgumentError) { Redmine::GitHost::SyncBridge.inspect_mirror(@connection.id, @repository.id + 10_000) }
    @repository.update_column(:git_host_checkpoint_ref, 'refs/heads/main')
    assert_raises(ArgumentError) { Redmine::GitHost::SyncBridge.inspect_mirror(@connection.id, @repository.id) }
    @repository.update_columns(git_host_checkpoint_ref: 'refs/heads/main', git_host_checkpoint_sha: 'b' * 40)
    assert_raises(ArgumentError) { Redmine::GitHost::SyncBridge.inspect_mirror(@connection.id, @repository.id) }
    @repository.update_columns(git_host_checkpoint_ref: nil, git_host_checkpoint_sha: nil)
    Changeset.create!(
      repository: @repository, revision: 'b' * 40, scmid: 'b' * 40,
      comments: 'Uncheckpointed commit', committed_on: Time.current
    )
    assert_raises(ArgumentError) { Redmine::GitHost::SyncBridge.inspect_mirror(@connection.id, @repository.id) }
  end

  def test_inspect_requires_active_unique_binding_and_allows_private_project
    registry = mock('mirror registry')
    registry.stubs(:validate_repository!).returns('/tmp/bridge-sync.git')
    Redmine::GitHost::MirrorRegistry.stubs(:new).returns(registry)
    @repository.project.update_column(:is_public, false)
    assert_equal 'github', Redmine::GitHost::SyncBridge.inspect_mirror(@connection.id, @repository.id)[:provider]
    @connection.update_column(:active, false)
    assert_raises(ArgumentError) { Redmine::GitHost::SyncBridge.inspect_mirror(@connection.id, @repository.id) }
    @connection.update_column(:active, true)
    @repository.project.disable_module!('repository')
    assert_raises(ArgumentError) { Redmine::GitHost::SyncBridge.inspect_mirror(@connection.id, @repository.id) }
  end

  def test_inspect_rejects_receipt_only_and_duplicate_enabled_binding
    registry = mock('mirror registry')
    registry.stubs(:validate_repository!).returns('/tmp/bridge-sync.git')
    Redmine::GitHost::MirrorRegistry.stubs(:new).returns(registry)
    receipt = GitHostConnection.new(project: @repository.project, provider: 'github')
    receipt.secret = 'synthetic-receipt-secret'
    receipt.save!
    assert_raises(ArgumentError) { Redmine::GitHost::SyncBridge.inspect_mirror(receipt.id, @repository.id) }

    attributes = @connection.attributes.except('id').merge('public_id' => 'f' * 48)
    GitHostConnection.insert_all!([attributes])
    assert_raises(ArgumentError) { Redmine::GitHost::SyncBridge.inspect_mirror(@connection.id, @repository.id) }
  end

  def test_inspect_accepts_each_cloud_provider_identity
    registry = mock('mirror registry')
    registry.stubs(:validate_repository!).returns('/tmp/bridge-sync.git')
    Redmine::GitHost::MirrorRegistry.stubs(:new).returns(registry)
    cases = {
      'gitlab' => ['gitlab.example.test', '45678', 'whsec_' + Base64.strict_encode64('synthetic-gitlab-key')],
      'bitbucket' => ['bitbucket.org', '{a8d2eb16-f8d4-4c65-9008-602f5b12a422}', 'synthetic-secret-value'],
      'azure_devops' => ['dev.azure.com/example', 'a8d2eb16-f8d4-4c65-9008-602f5b12a422', 'user:synthetic-password']
    }
    cases.each do |provider, (instance, external_id, secret)|
      repository = Repository::Git.create!(
        project: @repository.project, identifier: "inspect-#{provider.tr('_', '-')}",
        url: "/tmp/inspect-#{provider}.git"
      )
      connection = GitHostConnection.new(
        project: @repository.project, repository: repository, provider: provider,
        provider_instance: instance, external_repository_id: external_id, sync_enabled: true
      )
      connection.secret = secret
      Redmine::GitHost::RepositoryLock.with_lock(repository.id) { connection.save! }
      result = Redmine::GitHost::SyncBridge.inspect_mirror(connection.id, repository.id)
      assert_equal provider, result[:provider]
      assert_match(/\A[0-9a-f]{64}\z/, result[:identity])
    end
  end

  def test_target_observes_exact_ready_delivery_without_writing
    registry = mock('mirror registry')
    registry.stubs(:validate_repository!).returns('/tmp/bridge-sync.git')
    Redmine::GitHost::MirrorRegistry.stubs(:new).returns(registry)
    second = @connection.deliveries.create!(
      delivery_id: 'delivery-2', body_sha256: 'c' * 64, replay_key: 'body:' + 'c' * 64,
      received_at: Time.current, sync_status: 'pending', ref: 'refs/heads/main', after_sha: 'd' * 40
    )
    before = [@repository.reload.attributes, @connection.reload.attributes,
              @delivery.reload.attributes, second.reload.attributes, Changeset.count]

    result = Redmine::GitHost::SyncBridge.dispatch(
      ['target', @connection.id.to_s, @repository.id.to_s, @delivery.id.to_s]
    )
    assert_equal 'ready', result[:status]
    assert_equal @connection.id, result[:connection_id]
    assert_equal @repository.id, result[:repository_id]
    assert_equal @delivery.id, result[:delivery_id]
    assert_equal 'github', result[:provider]
    assert_equal 'refs/heads/main', result[:ref]
    assert_nil result[:before]
    assert_equal 'b' * 40, result[:after]
    assert_equal false, result[:authoritative]
    assert_match(/\A[0-9a-f]{64}\z/, result[:identity])
    assert_match(/\A\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\z/, result[:observed_at])
    assert_not_includes result.keys, :secret
    assert_equal before, [@repository.reload.attributes, @connection.reload.attributes,
                          @delivery.reload.attributes, second.reload.attributes, Changeset.count]
  end

  def test_next_selects_only_the_oldest_retry_ready_bound_delivery
    registry = mock('mirror registry')
    registry.stubs(:validate_repository!).returns('/tmp/bridge-sync.git')
    Redmine::GitHost::MirrorRegistry.stubs(:new).returns(registry)
    Changeset.create!(repository: @repository, revision: 'c' * 40, scmid: 'c' * 40,
                      comments: 'Checkpoint', committed_on: Time.current)
    @repository.update_columns(git_host_checkpoint_ref: 'refs/heads/main', git_host_checkpoint_sha: 'c' * 40)
    second = @connection.deliveries.create!(
      delivery_id: 'delivery-next', body_sha256: 'd' * 64, replay_key: 'body:' + 'd' * 64,
      received_at: Time.current, sync_status: 'pending', ref: 'refs/heads/main', after_sha: 'e' * 40
    )
    before = [@repository.reload.attributes, @delivery.reload.attributes, second.reload.attributes, Changeset.count]
    command = ['next', @connection.id.to_s, @repository.id.to_s]

    selected = Redmine::GitHost::SyncBridge.dispatch(command)
    assert_equal @delivery.id, selected[:delivery_id]
    assert_equal false, selected[:already_imported]
    assert_not_includes Redmine::GitHost::SyncBridge.target(@connection.id, @repository.id, @delivery.id).keys, :already_imported
    @delivery.update_column(:next_retry_at, 1.hour.from_now)
    assert_equal second.id, Redmine::GitHost::SyncBridge.dispatch(command)[:delivery_id]
    second.update_column(:sync_status, 'completed')
    assert_equal({status: 'empty'}, Redmine::GitHost::SyncBridge.dispatch(command))
    assert_raises(ArgumentError) do
      Redmine::GitHost::SyncBridge.dispatch(['next', (@connection.id + 1000).to_s, @repository.id.to_s])
    end
    assert_raises(ArgumentError) { Redmine::GitHost::SyncBridge.dispatch(['next', '01', @repository.id.to_s]) }
    assert_raises(ArgumentError) { Redmine::GitHost::SyncBridge.dispatch(['next', @connection.id.to_s, '0']) }
    assert_equal before.first, @repository.reload.attributes
    assert_equal before.last, Changeset.count
  end

  def test_next_skips_older_other_ref_and_preserves_it_when_no_main_delivery_remains
    registry = mock('mirror registry')
    registry.stubs(:validate_repository!).returns('/tmp/bridge-sync.git')
    Redmine::GitHost::MirrorRegistry.stubs(:new).returns(registry)
    Changeset.create!(repository: @repository, revision: 'c' * 40, scmid: 'c' * 40,
                      comments: 'Checkpoint', committed_on: Time.current)
    @repository.update_columns(git_host_checkpoint_ref: 'refs/heads/main', git_host_checkpoint_sha: 'c' * 40)
    @delivery.update_column(:ref, 'refs/heads/other')
    main = @connection.deliveries.create!(
      delivery_id: 'delivery-main', body_sha256: 'd' * 64, replay_key: 'body:' + 'd' * 64,
      received_at: Time.current, sync_status: 'pending', ref: 'refs/heads/main', after_sha: 'e' * 40
    )
    before = [@repository.reload.attributes, @delivery.reload.attributes, main.reload.attributes, Changeset.count]
    command = ['next', @connection.id.to_s, @repository.id.to_s]

    Redmine::GitHost::SyncBridge.expects(:target).never
    selected = Redmine::GitHost::SyncBridge.dispatch(command)
    assert_equal main.id, selected[:delivery_id]
    assert_equal 'refs/heads/main', selected[:ref]
    assert_equal 'c' * 40, selected[:checkpoint_sha]
    assert_equal false, selected[:already_imported]
    assert_equal before, [@repository.reload.attributes, @delivery.reload.attributes, main.reload.attributes, Changeset.count]

    main.update_column(:sync_status, 'completed')
    assert_equal({status: 'empty'}, Redmine::GitHost::SyncBridge.dispatch(command))
    assert_equal 'pending', @delivery.reload.sync_status
    assert_equal 0, @delivery.attempt_count
  end

  def test_next_returns_empty_without_an_established_checkpoint
    registry = mock('mirror registry')
    registry.stubs(:validate_repository!).returns('/tmp/bridge-sync.git')
    Redmine::GitHost::MirrorRegistry.stubs(:new).returns(registry)
    before = [@repository.reload.attributes, @delivery.reload.attributes]

    assert_equal({status: 'empty'}, Redmine::GitHost::SyncBridge.next_target(@connection.id, @repository.id))
    assert_equal before, [@repository.reload.attributes, @delivery.reload.attributes]
  end

  def test_next_holds_repository_lock_while_building_the_selected_target
    registry = mock('mirror registry')
    registry.stubs(:validate_repository!).returns('/tmp/bridge-sync.git')
    Redmine::GitHost::MirrorRegistry.stubs(:new).returns(registry)
    Changeset.create!(repository: @repository, revision: 'c' * 40, scmid: 'c' * 40,
                      comments: 'Checkpoint', committed_on: Time.current)
    @repository.update_columns(git_host_checkpoint_ref: 'refs/heads/main', git_host_checkpoint_sha: 'c' * 40)
    bridge = Redmine::GitHost::SyncBridge
    bridge.expects(:target).never
    bridge.expects(:build_target).once.with do |connection, repository, checkpoint_ref, checkpoint_sha, delivery, **|
      assert_equal @connection.id, connection.id
      assert_equal @repository.id, repository.id
      assert_equal 'refs/heads/main', checkpoint_ref
      assert_equal 'c' * 40, checkpoint_sha
      assert_equal @delivery.id, delivery.id
      assert Redmine::GitHost::RepositoryLock.held?(@repository.id)
      assert Repository.connection.transaction_open?
      mutation = Thread.new do
        Redmine::GitHost::RepositoryLock.with_lock(@repository.id, wait_timeout: 0) do
          @repository.update_column(:git_host_checkpoint_sha, 'd' * 40)
          :changed
        end
      rescue Redmine::GitHost::RepositoryLock::UnsafeLock
        :blocked
      end
      assert_equal :blocked, mutation.value
      true
    end.returns(status: 'ready', delivery_id: @delivery.id)

    assert_equal({status: 'ready', delivery_id: @delivery.id}, bridge.next_target(@connection.id, @repository.id))
    assert_equal 'c' * 40, @repository.reload.git_host_checkpoint_sha
  end

  def test_next_refuses_invalid_oldest_same_ref_instead_of_selecting_later_delivery
    registry = mock('mirror registry')
    registry.stubs(:validate_repository!).returns('/tmp/bridge-sync.git')
    Redmine::GitHost::MirrorRegistry.stubs(:new).returns(registry)
    Changeset.create!(repository: @repository, revision: 'c' * 40, scmid: 'c' * 40,
                      comments: 'Checkpoint', committed_on: Time.current)
    @repository.update_columns(git_host_checkpoint_ref: 'refs/heads/main', git_host_checkpoint_sha: 'c' * 40)
    @delivery.update_column(:after_sha, '0' * 40)
    later = @connection.deliveries.create!(
      delivery_id: 'delivery-later', body_sha256: 'd' * 64, replay_key: 'body:' + 'd' * 64,
      received_at: Time.current, sync_status: 'pending', ref: 'refs/heads/main', after_sha: 'e' * 40
    )

    assert_raises(ArgumentError) { Redmine::GitHost::SyncBridge.next_target(@connection.id, @repository.id) }
    assert_equal 'pending', @delivery.reload.sync_status
    assert_equal 'pending', later.reload.sync_status
  end

  def test_next_reports_only_repository_scoped_existing_changeset
    registry = mock('mirror registry')
    registry.stubs(:validate_repository!).returns('/tmp/bridge-sync.git')
    Redmine::GitHost::MirrorRegistry.stubs(:new).returns(registry)
    Changeset.create!(repository: @repository, revision: 'c' * 40, scmid: 'c' * 40,
                      comments: 'Checkpoint', committed_on: Time.current)
    @repository.update_columns(git_host_checkpoint_ref: 'refs/heads/main', git_host_checkpoint_sha: 'c' * 40)
    other = Repository::Git.create!(project: @repository.project, identifier: 'unrelated-import', url: '/tmp/unrelated-import.git')
    Changeset.create!(repository: other, revision: 'b' * 40, scmid: 'b' * 40,
                      comments: 'Other repository', committed_on: Time.current)

    command = ['next', @connection.id.to_s, @repository.id.to_s]
    assert_equal false, Redmine::GitHost::SyncBridge.dispatch(command)[:already_imported]
    Changeset.create!(repository: @repository, revision: 'b' * 40, scmid: 'b' * 40,
                      comments: 'Already imported', committed_on: Time.current)
    assert_equal true, Redmine::GitHost::SyncBridge.dispatch(command)[:already_imported]
    assert_equal 'pending', @delivery.reload.sync_status
    assert_equal 0, @delivery.attempt_count
  end

  def test_target_rejects_wrong_binding_status_retry_and_checkpoint
    registry = mock('mirror registry')
    registry.stubs(:validate_repository!).returns('/tmp/bridge-sync.git')
    Redmine::GitHost::MirrorRegistry.stubs(:new).returns(registry)
    target = -> { Redmine::GitHost::SyncBridge.target(@connection.id, @repository.id, @delivery.id) }

    assert_raises(ArgumentError) { Redmine::GitHost::SyncBridge.target(@connection.id + 1000, @repository.id, @delivery.id) }
    assert_raises(ArgumentError) { Redmine::GitHost::SyncBridge.target(@connection.id, @repository.id + 1000, @delivery.id) }
    assert_raises(ArgumentError) { Redmine::GitHost::SyncBridge.target(@connection.id, @repository.id, @delivery.id + 1000) }
    @delivery.update!(next_retry_at: 1.hour.from_now)
    assert_raises(ArgumentError, &target)
    @delivery.update!(next_retry_at: nil, sync_status: 'failed')
    assert_raises(ArgumentError, &target)
    @delivery.update!(sync_status: 'completed')
    assert_raises(ArgumentError, &target)
    @delivery.update!(sync_status: 'pending')
    @repository.update_column(:git_host_checkpoint_ref, 'refs/heads/main')
    assert_raises(ArgumentError, &target)
    @repository.update_columns(git_host_checkpoint_ref: nil, git_host_checkpoint_sha: nil)
    @connection.update_column(:active, false)
    assert_raises(ArgumentError, &target)
    @connection.update_column(:active, true)
    Changeset.create!(
      repository: @repository, revision: 'c' * 40, scmid: 'c' * 40,
      comments: 'Imported commit', committed_on: Time.current
    )
    @repository.update_columns(git_host_checkpoint_ref: 'refs/heads/other', git_host_checkpoint_sha: 'c' * 40)
    assert_raises(ArgumentError, &target)
  end

  def test_target_accepts_ready_pushes_from_all_cloud_hosts
    registry = mock('mirror registry')
    registry.stubs(:validate_repository!).returns('/tmp/bridge-sync.git')
    Redmine::GitHost::MirrorRegistry.stubs(:new).returns(registry)
    cases = {
      'gitlab' => ['gitlab.example.test', '45678', 'whsec_' + Base64.strict_encode64('synthetic-gitlab-key')],
      'bitbucket' => ['bitbucket.org', '{a8d2eb16-f8d4-4c65-9008-602f5b12a422}', 'synthetic-secret-value'],
      'azure_devops' => ['dev.azure.com/example', 'a8d2eb16-f8d4-4c65-9008-602f5b12a422', 'user:synthetic-password']
    }
    assert_equal 'github', Redmine::GitHost::SyncBridge.target(@connection.id, @repository.id, @delivery.id)[:provider]
    cases.each do |provider, (instance, external_id, secret)|
      repository = Repository::Git.create!(
        project: @repository.project, identifier: "target-#{provider.tr('_', '-')}",
        url: "/tmp/target-#{provider}.git"
      )
      connection = GitHostConnection.new(
        project: @repository.project, repository: repository, provider: provider,
        provider_instance: instance, external_repository_id: external_id, sync_enabled: true
      )
      connection.secret = secret
      Redmine::GitHost::RepositoryLock.with_lock(repository.id) { connection.save! }
      delivery = connection.deliveries.create!(
        delivery_id: "target-#{provider}", body_sha256: 'e' * 64,
        replay_key: 'body:' + 'e' * 64, received_at: Time.current,
        sync_status: 'pending', ref: 'refs/heads/main', before_sha: 'a' * 40,
        after_sha: 'b' * 40
      )
      result = Redmine::GitHost::SyncBridge.target(connection.id, repository.id, delivery.id)
      assert_equal provider, result[:provider]
      assert_equal delivery.id, result[:delivery_id]
      assert_equal 'a' * 40, result[:before]
    end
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
