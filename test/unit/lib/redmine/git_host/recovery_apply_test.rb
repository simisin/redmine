# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../../../test_helper'
require 'fileutils'
require 'open3'
require 'tmpdir'
require 'redmine/git_host/recovery_apply'

class Redmine::GitHost::RecoveryApplyTest < ActiveSupport::TestCase
  setup do
    @previous_commit_settings = {
      commit_ref_keywords: Setting.commit_ref_keywords,
      commit_update_keywords: Setting.commit_update_keywords,
      commit_logtime_enabled: Setting.commit_logtime_enabled
    }
    Setting.commit_ref_keywords = 'refs'
    Setting.commit_update_keywords = [{'keywords' => 'fixes', 'status_id' => '5'}]
    Setting.commit_logtime_enabled = '1'
    project = Project.find('ecookbook')
    @issue = Issue.generate!(project: project, status_id: 1)
    @baseline_time_entries = TimeEntry.count
    @baseline_status = @issue.status_id

    @directory = Dir.mktmpdir('git-host-recovery-', Rails.root.join('tmp'))
    @working = File.join(@directory, 'working')
    @mirror = File.join(@directory, 'mirror.git')
    git!('init', '-b', 'main', @working)
    git!('init', '--bare', @mirror)
    revisions = %w[first middle checkpoint between target].map do |label|
      File.write(File.join(@working, 'tracked.txt'), "#{label}\n")
      git!('-C', @working, 'add', 'tracked.txt')
      message = label == 'target' ? "Fixes ##{@issue.id} @2h" : label.capitalize
      git!('-C', @working, '-c', 'user.name=Synthetic', '-c', 'user.email=synthetic@example.test',
           'commit', '-m', message)
      git!('-C', @working, 'rev-parse', 'HEAD').strip
    end
    @first_sha, @middle_sha, @old_sha, @between_sha, @target_sha = revisions
    git!('-C', @working, 'remote', 'add', 'origin', @mirror)
    git!('-C', @working, 'push', 'origin', 'main:main')
    git!('--git-dir=' + @mirror, 'symbolic-ref', 'HEAD', 'refs/heads/main')

    @repository = Repository::Git.create!(project: project, identifier: 'recovery-synthetic', url: @mirror)
    @connection = GitHostConnection.new(
      project: project, provider: 'github', repository: @repository,
      external_repository_id: '12345', provider_instance: 'github.com', sync_enabled: true
    )
    @connection.secret = 'synthetic-secret-value'
    Redmine::GitHost::RepositoryLock.with_lock(@repository.id) { @connection.save! }
    Changeset.create!(repository: @repository, revision: @old_sha, scmid: @old_sha,
                      comments: 'First', committed_on: Time.current)
    @repository.update_columns(git_host_checkpoint_ref: 'refs/heads/main', git_host_checkpoint_sha: @old_sha)
    @repository.merge_extra_info('heads' => [@old_sha])
    @repository.save!(validate: false)

    @payload = {
      'version' => 1, 'connection_id' => @connection.id, 'repository_id' => @repository.id,
      'project_id' => project.id, 'provider' => 'github', 'provider_instance' => 'github.com',
      'external_repository_id' => '12345',
      'binding_sha256' => Redmine::GitHost::DbIdentity.sha256(@connection),
      'deployment_id' => '00000000-0000-4000-8000-000000000001',
      'ref' => 'refs/heads/main', 'old_sha' => @old_sha, 'target_sha' => @target_sha,
      'key_id' => 'synthetic', 'key_fingerprint' => 'a' * 64,
      'nonce' => 'b' * 32, 'issued_at' => Time.now.to_i, 'expires_at' => Time.now.to_i + 300,
      'challenge' => 'e' * 32, 'snapshot_before_sha256' => 'f' * 64,
      'snapshot_after_sha256' => 'a' * 64, 'observation_sha256' => 'b' * 64
    }
    @grant = mock('recovery grant')
    @grant.stubs(:payload).returns(@payload)
    @grant.stubs(:digest).returns('c' * 64)
    @grant.stubs(:fingerprint).returns('a' * 64)
    @grant.stubs(:verifier_unchanged!).returns(true)
    Redmine::GitHost::RecoveryGrant.stubs(:load!).returns(@grant)
    @launch = [{'env' => Redmine::GitHost::RecoveryConfiguration::BOOT_KEYS.index_with { |key| ENV[key] }.compact},
               ['d' * 64]]
    Redmine::GitHost::RecoveryConfiguration.stubs(:read_launch!).returns(@launch)
    Redmine::GitHost::RecoveryApply.stubs(:plugin_free?).returns(true)
    registry = mock('mirror registry')
    registry.stubs(:validate_repository!).returns(@mirror)
    Redmine::GitHost::MirrorRegistry.stubs(:new).returns(registry)
  end

  teardown do
    FileUtils.remove_entry(@directory) if @directory && File.exist?(@directory)
    @previous_commit_settings&.each { |name, value| Setting.public_send("#{name}=", value) }
  end

  def test_completed_recovery_is_audited_and_idempotent
    before = Changeset.where(repository_id: @repository.id).count
    result = Redmine::GitHost::RecoveryApply.call('/synthetic/grant', 'c' * 64, 'd' * 64)
    assert_equal 'completed', result[:status]
    assert_equal @target_sha, @repository.reload.git_host_checkpoint_sha
    assert Changeset.exists?(repository_id: @repository.id, scmid: @target_sha)
    assert_equal before + 2, Changeset.where(repository_id: @repository.id).count
    assert_equal [@issue.id], Changeset.find_by!(repository_id: @repository.id, scmid: @target_sha).issue_ids
    assert_equal @baseline_status, @issue.reload.status_id
    assert_equal @baseline_time_entries, TimeEntry.count
    run = GitHostRecoveryRun.find_by!(grant_sha256: 'c' * 64)
    assert_equal 'completed', run.status
    assert_equal 2, run.changeset_count
    assert_equal 'completed', Redmine::GitHost::RecoveryApply.call('/synthetic/grant', 'c' * 64, 'd' * 64)[:status]
    assert_equal 1, GitHostRecoveryRun.where(grant_sha256: 'c' * 64).count
    assert_equal 0, @connection.deliveries.count
    assert_equal [@issue.id], Changeset.find_by!(repository_id: @repository.id, scmid: @target_sha).issue_ids
    assert_equal 1, Changeset.joins(:issues).where(repository_id: @repository.id).count
    assert_equal @baseline_status, @issue.reload.status_id
    assert_equal @baseline_time_entries, TimeEntry.count
    assert_raises(ActiveRecord::ReadOnlyRecord) { run.update!(changeset_count: 2) }
  end

  def test_failed_import_rolls_back_changeset_checkpoint_and_audit
    @grant.stubs(:verifier_unchanged!).raises(StandardError, 'synthetic verifier rotation after import')
    assert_raises(StandardError) { Redmine::GitHost::RecoveryApply.call('/synthetic/grant', 'c' * 64, 'd' * 64) }
    assert_equal @old_sha, @repository.reload.git_host_checkpoint_sha
    assert_not Changeset.exists?(repository_id: @repository.id, scmid: @target_sha)
    assert_equal 0, GitHostRecoveryRun.where(grant_sha256: 'c' * 64).count
    assert_equal 0, @connection.deliveries.count
  end

  def test_corrupted_audit_cannot_be_replayed
    Redmine::GitHost::RecoveryApply.call('/synthetic/grant', 'c' * 64, 'd' * 64)
    row = GitHostRecoveryRun.find_by!(grant_sha256: 'c' * 64)
    corruptions = {
      ref: 'refs/heads/other', old_sha: 'd' * 40, target_sha: 'e' * 40,
      signer_fingerprint: 'f' * 64, issued_at: Time.at(@payload['issued_at'] - 10),
      deployment_id: '00000000-0000-4000-8000-000000000002',
      challenge: 'f' * 32, snapshot_before_sha256: 'e' * 64,
      snapshot_after_sha256: 'f' * 64, observation_sha256: 'c' * 64
    }
    corruptions.each do |field, value|
      original = row.public_send(field)
      GitHostRecoveryRun.where(id: row.id).update_all(field => value)
      assert_raises(Redmine::GitHost::RecoveryApply::Refused) do
        Redmine::GitHost::RecoveryApply.call('/synthetic/grant', 'c' * 64, 'd' * 64)
      end
      GitHostRecoveryRun.where(id: row.id).update_all(field => original)
    end
  end

  def test_completed_replay_refuses_moved_mirror_head
    Redmine::GitHost::RecoveryApply.call('/synthetic/grant', 'c' * 64, 'd' * 64)
    moved = append_commit('Moved')
    assert_not_equal @target_sha, moved
    assert_raises(Redmine::GitHost::RecoveryApply::Refused) do
      Redmine::GitHost::RecoveryApply.call('/synthetic/grant', 'c' * 64, 'd' * 64)
    end
    assert_equal @target_sha, @repository.reload.git_host_checkpoint_sha
    assert_equal 1, GitHostRecoveryRun.count
  end

  def test_superseded_replay_requires_signed_checkpoint_and_mirror_head
    Redmine::GitHost::RecoveryApply.call('/synthetic/grant', 'c' * 64, 'd' * 64)
    moved = append_commit('Signed later')
    Changeset.create!(repository: @repository, revision: moved, scmid: moved,
                      comments: 'Signed later', committed_on: Time.current)
    @repository.update_columns(git_host_checkpoint_sha: moved)
    @connection.deliveries.create!(delivery_id: 'later-signed-push', body_sha256: 'e' * 64,
                                   replay_key: 'body:' + 'e' * 64, received_at: Time.current,
                                   processed_at: Time.current + 1, sync_status: 'completed',
                                   ref: 'refs/heads/main', after_sha: moved)
    assert_equal 'superseded', Redmine::GitHost::RecoveryApply.call('/synthetic/grant', 'c' * 64, 'd' * 64)[:status]
    git!('-C', @working, 'reset', '--hard', @first_sha)
    git!('-C', @working, 'push', '--force', 'origin', 'main:main')
    assert_raises(Redmine::GitHost::RecoveryApply::Refused) do
      Redmine::GitHost::RecoveryApply.call('/synthetic/grant', 'c' * 64, 'd' * 64)
    end
  end

  def test_stale_git_heads_cannot_import_outside_signed_range
    @repository.merge_extra_info('heads' => [@first_sha])
    @repository.save!(validate: false)
    assert_raises(Redmine::GitHost::RecoveryApply::Refused) do
      Redmine::GitHost::RecoveryApply.call('/synthetic/grant', 'c' * 64, 'd' * 64)
    end
    assert_equal @old_sha, @repository.reload.git_host_checkpoint_sha
    assert_not Changeset.exists?(repository_id: @repository.id, scmid: @middle_sha)
    assert_not Changeset.exists?(repository_id: @repository.id, scmid: @target_sha)
    assert_equal 0, GitHostRecoveryRun.count
  end

  def test_silent_intermediate_changeset_failure_rolls_back_everything
    original = Changeset.method(:create)
    missing_sha = @between_sha
    skip_intermediate = lambda do |attributes|
      attributes[:scmid] == missing_sha ? Changeset.new(attributes) : original.call(attributes)
    end
    Changeset.define_singleton_method(:create, skip_intermediate)
    begin
      assert_raises(Redmine::GitHost::RecoveryApply::Refused) do
        Redmine::GitHost::RecoveryApply.call('/synthetic/grant', 'c' * 64, 'd' * 64)
      end
    ensure
      Changeset.define_singleton_method(:create, original)
    end
    assert_equal @old_sha, @repository.reload.git_host_checkpoint_sha
    assert_not Changeset.exists?(repository_id: @repository.id, scmid: @between_sha)
    assert_not Changeset.exists?(repository_id: @repository.id, scmid: @target_sha)
    assert_equal 0, GitHostRecoveryRun.count
  end

  def test_missing_old_changeset_blocks_recovery
    Changeset.where(repository_id: @repository.id, scmid: @old_sha).delete_all
    assert_raises(Redmine::GitHost::RecoveryApply::Refused) do
      Redmine::GitHost::RecoveryApply.call('/synthetic/grant', 'c' * 64, 'd' * 64)
    end
    assert_equal @old_sha, @repository.reload.git_host_checkpoint_sha
    assert_not Changeset.exists?(repository_id: @repository.id, scmid: @target_sha)
    assert_equal 0, GitHostRecoveryRun.count
  end

  def test_launch_swap_after_import_rolls_back_everything
    changed = [@launch.first, ['e' * 64]]
    Redmine::GitHost::RecoveryConfiguration.stubs(:read_launch!).returns(@launch, changed)
    assert_raises(Redmine::GitHost::RecoveryApply::Refused) do
      Redmine::GitHost::RecoveryApply.call('/synthetic/grant', 'c' * 64, 'd' * 64)
    end
    assert_equal @old_sha, @repository.reload.git_host_checkpoint_sha
    assert_not Changeset.exists?(repository_id: @repository.id, scmid: @between_sha)
    assert_not Changeset.exists?(repository_id: @repository.id, scmid: @target_sha)
    assert_equal 0, GitHostRecoveryRun.count
    assert_equal 0, Changeset.joins(:issues).where(repository_id: @repository.id).count
  end

  def test_launch_swap_during_audit_insert_rolls_back_everything
    changed = [@launch.first, ['e' * 64]]
    Redmine::GitHost::RecoveryConfiguration.stubs(:read_launch!).returns(@launch, @launch, changed)
    inserted = false
    with_audit_insert_hook(->(_row) { inserted = true }) do
      assert_raises(Redmine::GitHost::RecoveryApply::Refused) do
        Redmine::GitHost::RecoveryApply.call('/synthetic/grant', 'c' * 64, 'd' * 64)
      end
    end
    assert inserted
    assert_recovery_rolled_back
  end

  def test_verifier_rotation_during_audit_insert_rolls_back_everything
    inserted = false
    grant = @grant
    hook = lambda do |_row|
      inserted = true
      grant.stubs(:verifier_unchanged!).raises(Redmine::GitHost::RecoveryGrant::Invalid, 'Synthetic key rotation')
    end
    with_audit_insert_hook(hook) do
      assert_raises(Redmine::GitHost::RecoveryGrant::Invalid) do
        Redmine::GitHost::RecoveryApply.call('/synthetic/grant', 'c' * 64, 'd' * 64)
      end
    end
    assert inserted
    assert_recovery_rolled_back
  end

  def test_expiry_during_audit_insert_rolls_back_everything
    inserted = false
    payload = @payload
    hook = lambda do |_row|
      inserted = true
      payload['expires_at'] = Time.now.to_i - 1
    end
    with_audit_insert_hook(hook) do
      assert_raises(Redmine::GitHost::RecoveryApply::Refused) do
        Redmine::GitHost::RecoveryApply.call('/synthetic/grant', 'c' * 64, 'd' * 64)
      end
    end
    assert inserted
    assert_recovery_rolled_back
  end

  def test_plugin_runtime_blocks_recovery
    Redmine::GitHost::RecoveryApply.stubs(:plugin_free?).returns(false)
    assert_raises(Redmine::GitHost::RecoveryApply::Refused) do
      Redmine::GitHost::RecoveryApply.call('/synthetic/grant', 'c' * 64, 'd' * 64)
    end
    assert_equal @old_sha, @repository.reload.git_host_checkpoint_sha
    assert_equal 0, GitHostRecoveryRun.count
  end

  def test_moved_mirror_branch_blocks_recovery
    File.write(File.join(@working, 'tracked.txt'), "moved\n")
    git!('-C', @working, 'add', 'tracked.txt')
    git!('-C', @working, '-c', 'user.name=Synthetic', '-c', 'user.email=synthetic@example.test',
         'commit', '-m', 'Moved')
    git!('-C', @working, 'push', 'origin', 'main:main')
    assert_raises(Redmine::GitHost::RecoveryApply::Refused) do
      Redmine::GitHost::RecoveryApply.call('/synthetic/grant', 'c' * 64, 'd' * 64)
    end
    assert_equal @old_sha, @repository.reload.git_host_checkpoint_sha
    assert_equal 0, GitHostRecoveryRun.count
  end

  def test_pending_signed_delivery_blocks_recovery
    @connection.deliveries.create!(delivery_id: 'signed-push', body_sha256: 'd' * 64,
                                   replay_key: 'body:' + 'd' * 64, received_at: Time.current,
                                   sync_status: 'pending', ref: 'refs/heads/main', after_sha: @target_sha)
    assert_raises(Redmine::GitHost::RecoveryApply::Refused) do
      Redmine::GitHost::RecoveryApply.call('/synthetic/grant', 'c' * 64, 'd' * 64)
    end
    assert_equal @old_sha, @repository.reload.git_host_checkpoint_sha
    assert_equal 0, GitHostRecoveryRun.count
  end

  private

  def with_audit_insert_hook(callback)
    GitHostRecoveryRun.set_callback(:create, :after, callback)
    yield
  ensure
    GitHostRecoveryRun.skip_callback(:create, :after, callback) if callback
  end

  def assert_recovery_rolled_back
    assert_equal @old_sha, @repository.reload.git_host_checkpoint_sha
    assert_not Changeset.exists?(repository_id: @repository.id, scmid: @between_sha)
    assert_not Changeset.exists?(repository_id: @repository.id, scmid: @target_sha)
    assert_equal 0, GitHostRecoveryRun.count
    assert_equal 0, Changeset.joins(:issues).where(repository_id: @repository.id).count
    assert_equal 0, @connection.deliveries.count
    assert_equal @baseline_status, @issue.reload.status_id
    assert_equal @baseline_time_entries, TimeEntry.count
  end

  def append_commit(label)
    File.write(File.join(@working, 'tracked.txt'), "#{label}\n")
    git!('-C', @working, 'add', 'tracked.txt')
    git!('-C', @working, '-c', 'user.name=Synthetic', '-c', 'user.email=synthetic@example.test',
         'commit', '-m', label)
    git!('-C', @working, 'push', 'origin', 'main:main')
    git!('-C', @working, 'rev-parse', 'HEAD').strip
  end

  def git!(*)
    output, error, status = Open3.capture3('/usr/bin/git', *)
    raise "Synthetic Git setup failed: #{error}" unless status.success?

    output
  end
end
