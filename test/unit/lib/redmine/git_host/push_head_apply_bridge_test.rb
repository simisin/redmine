# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../../../test_helper'
require 'open3'
require 'tmpdir'
require 'redmine/git_host/push_head_apply_bridge'
require Rails.root.join('db/migrate/20261215010000_create_git_host_push_head_applications').to_s

unless Redmine::GitHost::PushHeadApplyBridge.guards_installed?
  CreateGitHostPushHeadApplications.new.send(:install_guards)
end
raise 'Stage C test database guards unavailable' unless Redmine::GitHost::PushHeadApplyBridge.guards_installed?

class Redmine::GitHost::PushHeadApplyBridgeTest < ActiveSupport::TestCase
  def test_observation_output_sha_matches_fixed_python_canonical_fixture
    value = {
      'authoritative' => false,
      'binding_semantic' => {'connection_id' => 3, 'external_project_id' => nil,
                             'provider' => 'github'},
      'checked_at' => '2026-12-15T00:00:00Z', 'connection_id' => 3,
      'mirror_semantic' => {'mirror' => '/synthetic/mirror.git',
                            'ref' => 'refs/heads/main'},
      'persisted' => false, 'provider_head_sha' => 'b' * 40,
      'source' => 'provider_api'
    }
    assert_equal 'bc271f2c37632b6e94cd8e9526bfe20f1273d126eabf48d83d5c7a8b532c3e18',
                 Digest::SHA256.hexdigest("#{@bridge.policy_canonical_json(value)}\n")
  end

  def test_root_policy_v2_requires_pinned_private_paths_and_digest_shape
    record = {
      'connection_id' => 3, 'project_id' => 5, 'repository_id' => 4,
      'provider' => 'github', 'provider_instance' => 'github.com',
      'external_project_id' => nil, 'external_repository_id' => '123',
      'repository_path' => 'org/repo', 'mirror' => '/synthetic/mirror.git',
      'remote' => 'https://github.com/org/repo.git', 'ref' => 'refs/heads/main',
      'binding_config_path' => '/provider/binding.json',
      'mirror_config_path' => '/provider/mirror.json',
      'token_file_path' => '/provider/token',
      'binding_config_sha256' => 'a' * 64, 'binding_metadata_sha256' => 'b' * 64,
      'mirror_config_sha256' => 'c' * 64, 'mirror_metadata_sha256' => 'd' * 64,
      'token_metadata_sha256' => 'e' * 64
    }
    bridge = Redmine::GitHost::PushHeadApplyBridge
    assert bridge.valid_policy_binding?(record)
    assert_not bridge.valid_policy_binding?(record.merge('token_file_path' => '../other-token'))
    assert_not bridge.valid_policy_binding?(record.merge('token_file_path' => '/provider/token/'))
    assert_not bridge.valid_policy_binding?(record.merge('token_metadata_sha256' => 'g' * 64))
    assert_not bridge.valid_policy_binding?(record.merge('token_file_path' => record['binding_config_path']))
  end

  setup do
    @bridge = Redmine::GitHost::PushHeadApplyBridge
    @repository = Repository::Git.create!(project: Project.find('ecookbook'),
                                          identifier: "apply-bridge-#{SecureRandom.hex(4)}",
                                          url: '/tmp/apply-bridge-test.git')
    @connection = GitHostConnection.new(project: @repository.project, provider: 'github')
    @connection.secret = 'synthetic-apply-bridge-secret'
    @connection.save!
    @run_id = SecureRandom.uuid
    @deployment_id = SecureRandom.uuid
    @audit = GitHostPushHeadAuditRun.create!(
      run_id: @run_id, deployment_id: @deployment_id,
      git_host_connection: @connection, repository: @repository,
      policy_generation: 7, provider: 'github', ref: 'refs/heads/main',
      request_fingerprint: 'a' * 64, binding_digest: 'b' * 64,
      binding_config_sha256: 'c' * 64, mirror_config_sha256: 'd' * 64,
      binding_file_identity_sha256: 'e' * 64, mirror_file_identity_sha256: 'f' * 64,
      checkpoint_sha: '1' * 40, provider_head_sha: '2' * 40,
      work_present: false, classification: 'head_diverged_at_read',
      checked_at: Time.current, config_checked_at: Time.current,
      recorded_at: Time.current, authoritative: false
    )
  end

  def provenance(audit)
    {
      'audit_binding_config_sha256' => audit.binding_config_sha256,
      'audit_binding_file_identity_sha256' => audit.binding_file_identity_sha256,
      'audit_mirror_config_sha256' => audit.mirror_config_sha256,
      'audit_mirror_file_identity_sha256' => audit.mirror_file_identity_sha256,
      'provider_binding_config_sha256' => '8' * 64,
      'provider_binding_file_identity_sha256' => '9' * 64,
      'provider_mirror_config_sha256' => 'a' * 64,
      'provider_mirror_file_identity_sha256' => 'b' * 64
    }
  end

  def intent_data(audit, observed_at)
    {'deployment_id' => audit.deployment_id, 'generation' => audit.policy_generation,
     'policy_sha256' => '3' * 64, 'provider_uid' => 2001,
     'observed_head_sha' => audit.provider_head_sha,
     'provider_observed_at' => observed_at.utc.iso8601}.merge(provenance(audit))
  end

  def pending_application
    observed_at = Time.current.change(usec: 0)
    data = intent_data(@audit, observed_at)
    intent = @bridge.intent_digest(@audit, data)
    fingerprint = @bridge.digest('observation', [intent, @audit.provider_head_sha,
                                                 observed_at.utc.iso8601(6)])
    GitHostPushHeadApplication.create!(
      run_id: @run_id, git_host_connection: @connection, repository: @repository,
      ref: @audit.ref, checkpoint_sha: @audit.checkpoint_sha,
      observed_head_sha: @audit.provider_head_sha,
      provider_observed_at: observed_at, recorded_at: Time.current,
      policy_deployment_id: @deployment_id, policy_generation: 7,
      policy_sha256: '3' * 64, provider_uid: 2001,
      binding_digest: @audit.binding_digest,
      **provenance(@audit).transform_keys(&:to_sym),
      intent_digest: intent, observation_fingerprint: fingerprint,
      target_digest: '5' * 64, status: 'pending', attempt_count: 0
    )
  end

  def test_target_proven_policy_drift_blocks_exact_row_before_import
    row = pending_application
    GitHostPushHeadApplyPolicy.create!(git_host_connection: @connection,
                                       deployment_id: @deployment_id, generation: 7,
                                       policy_sha256: '3' * 64, enabled: true)
    @bridge.stubs(:root_policy).returns(
      deployment_id: @deployment_id, generation: 7, provider_uid: 2001,
      connection_ids: [@connection.id], sha256: '4' * 64
    )
    Repository::Git.any_instance.expects(:fetch_changesets).never
    assert_equal({status: 'blocked', application_id: row.id}, @bridge.target(row.id))
    assert_equal ['blocked', 'policy_changed', 1],
                 row.reload.attributes.values_at('status', 'last_error_code', 'attempt_count')
    assert_equal @audit.checkpoint_sha, row.checkpoint_sha
  end

  def test_unavailable_policy_keeps_pending_then_retryable_failure_caps_at_blocked
    row = pending_application
    @bridge.stubs(:root_policy).raises(@bridge::Refused)
    assert_raises(@bridge::Refused) { @bridge.target(row.id) }
    assert_equal 'pending', row.reload.status
    2.times do |index|
      assert_equal({status: 'pending', application_id: row.id},
                   @bridge.fail_application(row.id, 'preimport_retryable'))
      assert_equal index + 1, row.reload.attempt_count
    end
    assert_equal({status: 'blocked', application_id: row.id},
                 @bridge.fail_application(row.id, 'preimport_retryable'))
    assert_equal ['blocked', 'preimport_retryable', 3],
                 row.reload.attributes.values_at('status', 'last_error_code', 'attempt_count')
    assert_equal({status: 'blocked', application_id: row.id},
                 @bridge.fail_application(row.id, 'preimport_retryable'))
    assert_equal 3, row.reload.attempt_count
    assert_not GitHostPushHeadApplication.where(git_host_connection_id: @connection.id,
                                                status: %w[pending failed]).exists?
  end

  def test_target_proven_binding_drift_blocks_before_mirror_or_import
    row = pending_application
    GitHostPushHeadApplyPolicy.create!(git_host_connection: @connection,
                                       deployment_id: @deployment_id, generation: 7,
                                       policy_sha256: '3' * 64, enabled: true)
    @bridge.stubs(:root_policy).returns(
      deployment_id: @deployment_id, generation: 7, provider_uid: 2001,
      connection_ids: [@connection.id], sha256: '3' * 64
    )
    @bridge.stubs(:current_binding?).returns(false)
    Redmine::GitHost::MirrorRegistry.expects(:new).never
    Repository::Git.any_instance.expects(:fetch_changesets).never
    assert_equal({status: 'blocked', application_id: row.id}, @bridge.target(row.id))
    assert_equal ['blocked', 'preimport_drift', 1],
                 row.reload.attributes.values_at('status', 'last_error_code', 'attempt_count')
  end

  def test_local_mirror_head_and_ancestry_reject_advanced_ref
    Dir.mktmpdir('stagec-local-git-') do |mirror|
      git = lambda do |*args, input: ''|
        output, _error, status = Open3.capture3(
          {'GIT_AUTHOR_NAME' => 'Synthetic', 'GIT_AUTHOR_EMAIL' => 'synthetic@example.invalid',
           'GIT_COMMITTER_NAME' => 'Synthetic', 'GIT_COMMITTER_EMAIL' => 'synthetic@example.invalid'},
          '/usr/bin/git', *args, stdin_data: input
        )
        assert status.success?
        output.strip
      end
      git.call('init', '--bare', '-q', mirror)
      tree = git.call("--git-dir=#{mirror}", 'mktree')
      checkpoint = git.call("--git-dir=#{mirror}", 'commit-tree', tree, '-m', 'checkpoint')
      observed = git.call("--git-dir=#{mirror}", 'commit-tree', tree, '-p', checkpoint, '-m', 'observed')
      git.call("--git-dir=#{mirror}", 'update-ref', 'refs/heads/main', observed)
      target = Struct.new(:ref, :checkpoint_sha, :observed_head_sha).new('refs/heads/main', checkpoint, observed)
      assert_nil @bridge.verify_local_mirror!(mirror, target)
      advanced = git.call("--git-dir=#{mirror}", 'commit-tree', tree, '-p', observed, '-m', 'advanced')
      git.call("--git-dir=#{mirror}", 'update-ref', 'refs/heads/main', advanced)
      assert_raises(@bridge::Refused) { @bridge.verify_local_mirror!(mirror, target) }
    end
  end

  def test_receipt_first_returns_original_after_commit_even_without_live_policy
    observed_at = Time.current.change(usec: 0)
    data = intent_data(@audit, observed_at)
    intent = @bridge.intent_digest(@audit, data)
    fingerprint = @bridge.digest('observation', [intent, @audit.provider_head_sha,
                                                 observed_at.utc.iso8601(6)])
    row = GitHostPushHeadApplication.create!(
      run_id: @run_id, git_host_connection: @connection, repository: @repository,
      ref: @audit.ref, checkpoint_sha: @audit.checkpoint_sha,
      observed_head_sha: @audit.provider_head_sha,
      provider_observed_at: observed_at, recorded_at: Time.current,
      policy_deployment_id: @deployment_id, policy_generation: 7,
      policy_sha256: '3' * 64, provider_uid: 2001,
      binding_digest: @audit.binding_digest,
      **provenance(@audit).transform_keys(&:to_sym),
      intent_digest: intent, observation_fingerprint: fingerprint,
      target_digest: '5' * 64, status: 'pending', attempt_count: 0
    )
    first = @bridge.receipt(@run_id, @connection.id, @repository.id)
    assert_equal row.id, first[:application_id]
    assert_equal first, @bridge.receipt(@run_id, @connection.id, @repository.id)
    assert_equal 'pending', first[:status]
    assert_raises(@bridge::Refused) { @bridge.receipt(@run_id, @connection.id + 1, @repository.id) }
    assert_equal 1, GitHostPushHeadApplication.where(run_id: @run_id).count
  end

  def test_absent_receipt_and_default_off_application_refusal
    assert_equal({status: 'absent', run_id: @run_id},
                 @bridge.receipt(@run_id, @connection.id, @repository.id))
    data = {
      'run_id' => @run_id, 'connection_id' => @connection.id,
      'repository_id' => @repository.id, 'observed_head_sha' => '2' * 40,
      'provider_observed_at' => Time.current.utc.iso8601,
      'deployment_id' => @deployment_id, 'generation' => 7,
      'policy_sha256' => '3' * 64, 'provider_uid' => 2001
    }.merge(provenance(@audit))
    assert_raises(@bridge::Refused) { @bridge.apply(data) }
    assert_nil GitHostPushHeadApplication.find_by(run_id: @run_id)
  end

  def test_enabled_fixture_inserts_once_and_lost_response_replays_without_new_observation
    repository = Repository::Git.create!(project: Project.find('ecookbook'),
                                         identifier: "apply-positive-#{SecureRandom.hex(4)}",
                                         url: '/tmp/apply-positive-test.git')
    connection = GitHostConnection.new(
      project: repository.project, repository: repository, provider: 'github',
      external_repository_id: '12345', provider_instance: 'github.com', sync_enabled: true
    )
    connection.secret = 'synthetic-apply-positive-secret'
    Redmine::GitHost::RepositoryLock.with_lock(repository.id) { connection.save! }
    checkpoint = '1' * 40
    Changeset.create!(repository: repository, revision: checkpoint, scmid: checkpoint,
                      comments: 'Synthetic checkpoint', committed_on: Time.current)
    repository.update_columns(git_host_checkpoint_ref: 'refs/heads/main', git_host_checkpoint_sha: checkpoint)
    run_id = SecureRandom.uuid
    deployment = SecureRandom.uuid
    db_now = @bridge.db_utc_now
    audit = GitHostPushHeadAuditRun.create!(
      run_id: run_id, deployment_id: deployment,
      git_host_connection: connection, repository: repository,
      policy_generation: 7, provider: 'github', ref: 'refs/heads/main',
      request_fingerprint: 'a' * 64, binding_digest: 'b' * 64,
      binding_config_sha256: 'c' * 64, mirror_config_sha256: 'd' * 64,
      binding_file_identity_sha256: 'e' * 64, mirror_file_identity_sha256: 'f' * 64,
      checkpoint_sha: checkpoint, provider_head_sha: '2' * 40,
      work_present: false, classification: 'head_diverged_at_read',
      checked_at: db_now - 5.seconds, config_checked_at: db_now,
      recorded_at: db_now, authoritative: false
    )
    GitHostPushHeadApplyPolicy.create!(
      git_host_connection: connection, deployment_id: deployment,
      generation: 7, policy_sha256: '3' * 64, enabled: true
    )
    Redmine::GitHost::ChangeRequestReadbackBridge.stubs(:sync_binding).returns(
      status: 'ready', binding_sha256: audit.binding_digest,
      checkpoint_ref: audit.ref, checkpoint_sha: checkpoint, work_present: false
    )
    registry = mock('mirror registry')
    registry.stubs(:validate_repository!).returns('/tmp/apply-positive-test.git')
    Redmine::GitHost::MirrorRegistry.stubs(:new).returns(registry)
    observed_at = db_now
    data = {
      'run_id' => run_id, 'connection_id' => connection.id,
      'repository_id' => repository.id, 'observed_head_sha' => '2' * 40,
      'provider_observed_at' => observed_at.utc.iso8601,
      'deployment_id' => deployment, 'generation' => 7,
      'policy_sha256' => '3' * 64, 'provider_uid' => 2001
    }.merge(provenance(audit))
    @bridge.stubs(:root_policy).returns(
      deployment_id: deployment, generation: 7, provider_uid: 2001,
      connection_ids: [connection.id], sha256: '3' * 64
    )
    before = [Issue.count, Changeset.count, GitHostDelivery.count]
    first = @bridge.apply(data)
    assert_equal 'pending', first[:status]
    assert_equal first, @bridge.receipt(run_id, connection.id, repository.id)
    assert_equal first, @bridge.apply(data)
    assert_equal 1, GitHostPushHeadApplication.where(run_id: run_id).count
    competing_audit = audit.dup
    competing_audit.run_id = SecureRandom.uuid
    competing_audit.save!
    assert_raises(@bridge::Refused) do
      @bridge.preflight(competing_audit.run_id, connection.id, repository.id)
    end
    @bridge.stubs(:current_binding?).returns(true)
    @bridge.stubs(:local_git_output).returns("#{audit.ref}\n", "#{'3' * 40}\n")
    Repository::Git.any_instance.expects(:fetch_changesets).never
    assert_raises(@bridge::Refused) { @bridge.import(first[:application_id], checkpoint) }
    assert_equal 'pending', GitHostPushHeadApplication.find(first[:application_id]).status
    assert_equal checkpoint, repository.reload.git_host_checkpoint_sha
    assert_equal before, [Issue.count, Changeset.count, GitHostDelivery.count]
    assert_equal checkpoint, repository.reload.git_host_checkpoint_sha

    winner = GitHostPushHeadApplication.find(first[:application_id])
    2.times do
      assert_equal 'pending', @bridge.fail_application(winner.id, 'preimport_retryable')[:status]
    end
    assert_equal 'blocked', @bridge.fail_application(winner.id, 'preimport_retryable')[:status]
    assert_equal 'blocked', winner.reload.status
    Redmine::GitHost::DbIdentity.stubs(:sha256).returns(audit.binding_digest)
    assert_equal 'ready', @bridge.preflight(competing_audit.run_id, connection.id, repository.id)[:status]
    assert_raises(@bridge::Refused) do
      @bridge.apply(data.merge('run_id' => competing_audit.run_id))
    end

    different_audit = audit.dup
    different_audit.run_id = SecureRandom.uuid
    different_audit.provider_head_sha = '4' * 40
    different_audit.save!
    different_data = data.merge('run_id' => different_audit.run_id,
                                'observed_head_sha' => different_audit.provider_head_sha)
    second = @bridge.apply(different_data)
    assert_equal 'pending', second[:status]
    GitHostPushHeadApplication.find(second[:application_id]).update!(status: 'completed')

    locked = mock('application lock lookup')
    locked.stubs(:find_by).returns(nil)
    GitHostPushHeadApplication.stubs(:lock).returns(locked)
    GitHostPushHeadApplication.stubs(:create!).raises(ActiveRecord::RecordNotUnique)
    assert_equal winner.receipt, @bridge.apply(data)
    conflicting = data.merge('provider_binding_config_sha256' => 'd' * 64)
    assert_raises(@bridge::Refused) { @bridge.apply(conflicting) }
  end

  def test_same_policy_blocked_application_reopens_once_with_fresh_audit_and_proof
    now = @bridge.db_utc_now
    Changeset.create!(repository: @repository, revision: @audit.checkpoint_sha,
                      scmid: @audit.checkpoint_sha, comments: 'Synthetic checkpoint',
                      committed_on: now)
    @repository.update_columns(git_host_checkpoint_ref: @audit.ref,
                               git_host_checkpoint_sha: @audit.checkpoint_sha)
    row = pending_application
    row.update!(status: 'blocked', attempt_count: 3,
                last_error_code: 'preimport_retryable')
    fresh = @audit.dup
    fresh.run_id = SecureRandom.uuid
    fresh.checked_at = now - 2.seconds
    fresh.recorded_at = now
    fresh.save!
    GitHostPushHeadApplyPolicy.create!(git_host_connection: @connection,
                                       deployment_id: @deployment_id, generation: 7,
                                       policy_sha256: '3' * 64, enabled: true)
    selected = {
      'connection_id' => @connection.id, 'repository_id' => @repository.id,
      'project_id' => @repository.project_id, 'provider' => 'github',
      'provider_instance' => @connection.provider_instance,
      'external_project_id' => nil,
      'external_repository_id' => @connection.external_repository_id,
      'repository_path' => 'org/repo', 'mirror' => '/synthetic/mirror.git',
      'remote' => 'https://github.com/org/repo.git', 'ref' => @audit.ref,
      'binding_config_sha256' => '8' * 64,
      'mirror_config_sha256' => 'a' * 64,
      'binding_metadata_sha256' => 'c' * 64,
      'mirror_metadata_sha256' => 'd' * 64,
      'token_metadata_sha256' => 'e' * 64
    }
    observed = {
      'connection_id' => @connection.id, 'repository_id' => @repository.id,
      'provider' => 'github', 'ref' => @audit.ref,
      'provider_head_sha' => @audit.provider_head_sha,
      'checked_at' => now.iso8601, 'source' => 'provider_api',
      'authoritative' => false, 'persisted' => false,
      'binding_semantic' => selected.slice('connection_id', 'project_id', 'provider',
                                            'provider_instance', 'external_project_id',
                                            'external_repository_id', 'repository_path'),
      'mirror_semantic' => selected.slice('mirror', 'provider', 'remote', 'ref'),
      'provider_binding_config_sha256' => '8' * 64,
      'provider_binding_file_identity_sha256' => '9' * 64,
      'provider_mirror_config_sha256' => 'a' * 64,
      'provider_mirror_file_identity_sha256' => 'b' * 64,
      'provider_binding_metadata_sha256' => 'c' * 64,
      'provider_mirror_metadata_sha256' => 'd' * 64,
      'provider_token_metadata_sha256' => 'e' * 64
    }
    ticket_id = SecureRandom.uuid
    proof_run_id = SecureRandom.uuid
    ticket = {
      'ticket_id' => ticket_id, 'application_id' => row.id,
      'run_id' => row.run_id, 'target_digest' => row.target_digest,
      'last_error_code' => 'preimport_retryable', 'attempt_count' => 3,
      'fresh_audit_run_id' => fresh.run_id,
      'reason' => 'retry_after_transient', 'operator_id' => 'operator1'
    }
    @bridge.stubs(:reconciliation_ticket).returns([ticket, 'f' * 64, now + 100.seconds])
    @bridge.stubs(:root_policy).returns(
      deployment_id: @deployment_id, generation: 7, provider_uid: 2001,
      connection_ids: [@connection.id], sha256: '3' * 64, bindings: [selected]
    )
    @bridge.stubs(:current_binding?).returns(true)
    Redmine::GitHost::ChangeRequestReadbackBridge.stubs(:sync_binding).returns(
      status: 'ready', binding_sha256: row.binding_digest,
      checkpoint_ref: row.ref, checkpoint_sha: row.checkpoint_sha,
      work_present: false
    )
    registry = mock('mirror registry')
    registry.stubs(:validate_repository!).returns('/synthetic/mirror.git')
    Redmine::GitHost::MirrorRegistry.stubs(:new).returns(registry)
    @bridge.stubs(:verify_local_mirror!).returns(nil)
    @bridge.expects(:reconciliation_archive).twice.returns({})
    data = {
      'ticket_id' => ticket_id, 'application_id' => row.id,
      'fresh_audit_id' => fresh.id, 'provider_uid' => 2001, 'provider_gid' => 2002,
      'observed' => observed, 'proof_run_id' => proof_run_id,
      'proof_fingerprint' => 'a' * 64, 'proof_record_sha256' => 'b' * 64,
      'archive_id' => "#{proof_run_id}-#{'c' * 32}",
      'archive_sha256' => 'd' * 64, 'observation_output_sha256' => 'e' * 64
    }
    assert_raises(@bridge::Refused) do
      @bridge.reconcile_commit(data.merge('fresh_audit_id' => @audit.id))
    end
    assert_raises(@bridge::Refused) do
      @bridge.reconcile_commit(data.merge('observed' =>
        observed.merge('provider_head_sha' => '4' * 40)))
    end
    assert_equal 'blocked', row.reload.status
    assert_not GitHostPushHeadApplicationReconciliation.exists?(application_id: row.id)
    result = @bridge.reconcile_commit(data)
    assert_equal 'reopened', result[:status]
    assert_equal row.id, result[:application_id]
    assert_equal ['pending', 0, nil],
                 row.reload.attributes.values_at('status', 'attempt_count', 'last_error_code')
    assert_equal row.run_id, @audit.run_id
    ledger = GitHostPushHeadApplicationReconciliation.find(result[:reconciliation_id])
    assert_equal [row.id, fresh.id, 3, 'preimport_retryable'],
                 ledger.attributes.values_at('application_id', 'fresh_audit_id',
                                             'prior_attempt_count', 'prior_error_code')
    assert_equal 'already_recorded', @bridge.reconcile_receipt(ticket_id, row.id)[:status]
  end

  def test_reconciliation_archive_checks_full_canonical_root_record_and_output
    ticket_id = SecureRandom.uuid
    proof_run_id = SecureRandom.uuid
    nonce = 'a' * 32
    archive_id = "#{proof_run_id}-#{nonce}"
    observed = {'status' => 'synthetic'}
    output_sha = Digest::SHA256.hexdigest("#{@bridge.policy_canonical_json(observed)}\n")
    record = {
      'state' => 'reaped', 'run_id' => proof_run_id, 'fingerprint' => 'b' * 64,
      'nonce' => nonce, 'broker_instance' => SecureRandom.uuid,
      'launcher_instance' => SecureRandom.uuid, 'boot_id' => SecureRandom.uuid,
      'child_pid' => 123, 'pidfd_inode' => 456,
      'cgroup_path' => "/sys/fs/cgroup/redmine-git-host-rails-launcher/#{archive_id}",
      'exit_code' => 0, 'cgroup_dev' => 2, 'cgroup_inode' => 3,
      'output_sha256' => output_sha, 'target_uid' => 2001, 'target_gid' => 2002
    }
    record['record_sha256'] = Digest::SHA256.hexdigest(@bridge.policy_canonical_json(record))
    archive = {
      'version' => 1, 'ticket_id' => ticket_id, 'application_id' => 17,
      'proof_run_id' => proof_run_id, 'proof_nonce' => nonce, 'attestation' => record
    }
    archive['archive_sha256'] = Digest::SHA256.hexdigest(@bridge.policy_canonical_json(archive))
    raw = "#{@bridge.policy_canonical_json(archive)}\n"
    @bridge.stubs(:root_reconciliation_file).returns(raw)
    args = [archive_id, archive['archive_sha256'], ticket_id, 17,
            proof_run_id, record['fingerprint'], record['record_sha256'],
            output_sha, 2001, 2002, observed]
    assert_equal record, @bridge.reconciliation_archive(*args)
    assert_raises(@bridge::Refused) do
      @bridge.reconciliation_archive(*args[0...-1], {'status' => 'changed'})
    end
    assert_raises(@bridge::Refused) do
      @bridge.reconciliation_archive(*args[0...-3], 0, 2002, observed)
    end
  end

  def test_expired_reconciliation_blocks_target_and_prevents_import
    row = pending_application
    fresh = @audit.dup
    fresh.run_id = SecureRandom.uuid
    fresh.save!
    accepted = 90.seconds.ago
    GitHostPushHeadApplicationReconciliation.create!(
      application_id: row.id, fresh_audit_id: fresh.id,
      ticket_id: SecureRandom.uuid, ticket_sha256: 'a' * 64,
      proof_run_id: SecureRandom.uuid, proof_fingerprint: 'b' * 64,
      proof_record_sha256: 'c' * 64, archive_id: "#{SecureRandom.uuid}-#{'d' * 32}",
      archive_sha256: 'e' * 64, observation_output_sha256: 'f' * 64,
      provider_observed_at: accepted, observed_head_sha: row.observed_head_sha,
      provider_uid: row.provider_uid, provider_gid: 2002,
      binding_digest: row.binding_digest,
      provider_binding_config_sha256: row.provider_binding_config_sha256,
      provider_binding_file_identity_sha256: row.provider_binding_file_identity_sha256,
      provider_mirror_config_sha256: row.provider_mirror_config_sha256,
      provider_mirror_file_identity_sha256: row.provider_mirror_file_identity_sha256,
      provider_binding_metadata_sha256: '1' * 64,
      provider_mirror_metadata_sha256: '2' * 64,
      provider_token_metadata_sha256: '3' * 64,
      reason_code: 'retry_after_transient', operator_id: 'operator1',
      prior_status: 'blocked', prior_error_code: 'preimport_retryable',
      prior_attempt_count: 3, accepted_at: accepted, valid_until: accepted + 80.seconds
    )
    @bridge.stubs(:reconciliation_archive).returns({})
    Repository::Git.any_instance.expects(:fetch_changesets).never
    assert_equal({status: 'blocked', application_id: row.id}, @bridge.target(row.id))
    assert_equal ['blocked', 'reconciliation_expired', 1],
                 row.reload.attributes.values_at('status', 'last_error_code', 'attempt_count')
    row.update!(status: 'pending', attempt_count: 0, last_error_code: nil)
    @bridge.stubs(:active_policy?).returns(true)
    assert_raises(@bridge::Refused) { @bridge.import(row.id, row.checkpoint_sha) }
    assert_equal({status: 'blocked', application_id: row.id},
                 @bridge.fail_application(row.id, 'bridge_failed'))
  end
end
