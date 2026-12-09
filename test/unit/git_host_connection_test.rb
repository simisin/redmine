# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../test_helper'

class GitHostConnectionTest < ActiveSupport::TestCase
  setup do
    @project = Project.find('ecookbook')
  end

  def test_encrypts_secret_and_uses_an_opaque_public_id
    connection = build_connection('github', 'synthetic-secret-value')

    assert connection.save, connection.errors.full_messages.join(', ')
    assert_match(/\A[0-9a-f]{48}\z/, connection.public_id)
    assert_not_equal 'synthetic-secret-value', connection.read_attribute(:secret_ciphertext)
    assert_not_includes connection.read_attribute(:secret_ciphertext), 'synthetic-secret-value'
    assert_equal 'synthetic-secret-value', connection.reload.secret
  end

  def test_rejects_invalid_provider_and_secret_formats
    assert_not build_connection('unknown', 'synthetic-secret-value').valid?
    assert_not build_connection('github', '').valid?
    assert_not build_connection('gitlab', 'plain-token').valid?
    assert_not build_connection('azure_devops', 'no-colon').valid?
    assert build_connection('azure_devops', 'user:synthetic-password').valid?
    assert build_connection('azure_devops', 'u:' + 'p' * (GitHostConnection::MAX_AZURE_SECRET_BYTES - 2)).valid?
    assert_not build_connection('azure_devops', 'u:' + 'p' * (GitHostConnection::MAX_AZURE_SECRET_BYTES - 1)).valid?
  end

  def test_tampered_ciphertext_does_not_return_a_secret
    connection = build_connection('github', 'synthetic-secret-value')
    assert connection.save!

    connection.update_column(:secret_ciphertext, 'tampered')
    assert_nil connection.reload.secret
  end

  def test_secret_parameters_are_filtered
    filtered = ActiveSupport::ParameterFilter.new(Rails.application.config.filter_parameters).filter(
      'secret' => 'synthetic-secret-value',
      'secret_ciphertext' => 'encrypted-data'
    )

    assert_equal '[FILTERED]', filtered['secret']
    assert_equal '[FILTERED]', filtered['secret_ciphertext']
  end

  def test_sync_binding_requires_a_git_repository_in_the_same_project
    skip 'Git host sync activation is Linux-only' if Redmine::Platform.mswin?

    git = Repository::Git.create!(project: @project, identifier: 'host-sync', url: '/tmp/host-sync.git')
    connection = build_connection('github', 'synthetic-secret-value')
    connection.repository = git
    connection.external_repository_id = '12345'
    connection.provider_instance = 'github.com'
    connection.sync_enabled = true

    assert_not connection.save
    assert Redmine::GitHost::RepositoryLock.with_lock(git.id) { connection.save! }, connection.errors.full_messages.join(', ')
    assert git.reload.git_host_reference_only?
    assert_equal git.id, connection.reload.repository_id

    connection.destroy!
    assert git.reload.git_host_reference_only?

    wrong_project = Repository::Git.create!(project: Project.find('subproject1'), identifier: 'wrong-project-sync', url: '/tmp/other.git')
    connection = build_connection('github', 'synthetic-secret-value')
    connection.assign_attributes(repository: wrong_project, external_repository_id: '12345', provider_instance: 'github.com', sync_enabled: true)
    assert_not connection.valid?
  end

  def test_sync_binding_rejects_untrusted_provider_and_changes
    skip 'Git host sync activation is Linux-only' if Redmine::Platform.mswin?

    git = Repository::Git.create!(project: @project, identifier: 'host-sync', url: '/tmp/host-sync.git')
    connection = build_connection('github', 'synthetic-secret-value')
    connection.assign_attributes(repository: git, external_repository_id: '12345', provider_instance: 'github.com', sync_enabled: true)
    assert Redmine::GitHost::RepositoryLock.with_lock(git.id) { connection.save! }

    connection.external_repository_id = '54321'
    assert_not connection.save
    connection.reload

    connection.provider_instance = 'github.example'
    assert_not connection.valid?

    connection = build_connection('gitlab', 'whsec_AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8=')
    connection.assign_attributes(repository: git, external_repository_id: '12345', provider_instance: 'github.com', sync_enabled: true)
    assert_not connection.valid?
  end

  def test_first_sync_activation_rejects_existing_changesets_without_checkpoint
    skip 'Git host sync activation is Linux-only' if Redmine::Platform.mswin?

    git = Repository::Git.create!(project: @project, identifier: 'existing-history', url: '/tmp/existing-history.git')
    Changeset.create!(
      repository: git, revision: 'a' * 40, scmid: 'a' * 40,
      comments: 'Existing history', committed_on: Time.current
    )
    connection = build_connection('github', 'synthetic-secret-value')
    connection.assign_attributes(
      repository: git, external_repository_id: '12345',
      provider_instance: 'github.com', sync_enabled: true
    )

    Redmine::GitHost::RepositoryLock.with_lock(git.id) do
      assert_not connection.save
      assert_includes connection.errors.attribute_names, :repository
      assert_raises(ActiveRecord::RecordNotSaved) { connection.save!(validate: false) }
    end
    assert_not GitHostConnection.exists?(public_id: connection.public_id)
    assert_not git.reload.git_host_reference_only?
  end

  def test_gitlab_sync_binding_requires_canonical_instance_and_one_repository_owner
    skip 'Git host sync activation is Linux-only' if Redmine::Platform.mswin?

    git = Repository::Git.create!(project: @project, identifier: 'gitlab-host-sync', url: '/tmp/gitlab-host-sync.git')
    token = 'whsec_' + Base64.strict_encode64('synthetic-gitlab-test-key')
    connection = build_connection('gitlab', token)
    connection.assign_attributes(
      repository: git, external_repository_id: '12345',
      provider_instance: 'gitlab.example.test', sync_enabled: true
    )
    ['127.0.0.1', 'gitlab.example.test.', 'GitLab.example.test', 'gitlab.example.test:8443'].each do |instance|
      connection.provider_instance = instance
      Redmine::GitHost::RepositoryLock.with_lock(git.id) do
        assert_not connection.valid?
        assert_includes connection.errors.attribute_names, :provider_instance
      end
    end
    connection.provider_instance = 'gitlab.example.test'
    assert Redmine::GitHost::RepositoryLock.with_lock(git.id) { connection.save! }
    assert git.reload.git_host_reference_only?

    pending_without_before = connection.deliveries.build(
      delivery_id: 'missing-before', body_sha256: 'a' * 64, replay_key: 'id:' + 'a' * 64,
      received_at: Time.current, sync_status: 'pending', ref: 'refs/heads/main', after_sha: 'b' * 40
    )
    assert_not pending_without_before.valid?
    assert_includes pending_without_before.errors.attribute_names, :before_sha

    connection.provider = 'github'
    assert_raises(ActiveRecord::RecordNotSaved) { connection.save!(validate: false) }
    connection.reload

    duplicate = build_connection('github', 'synthetic-secret-value')
    duplicate.assign_attributes(
      repository: git, external_repository_id: '67890',
      provider_instance: 'github.com', sync_enabled: true
    )
    Redmine::GitHost::RepositoryLock.with_lock(git.id) do
      assert_not duplicate.save
      assert_includes duplicate.errors.attribute_names, :repository
      assert_raises(ActiveRecord::RecordNotSaved) { duplicate.save!(validate: false) }
    end
  end

  def test_only_one_sync_binding_and_checkpoint_survives_connection_replacement
    skip 'Git host sync activation is Linux-only' if Redmine::Platform.mswin?

    git = Repository::Git.create!(project: @project, identifier: 'one-binding', url: '/tmp/one-binding.git')
    first = build_connection('github', 'synthetic-secret-value')
    first.assign_attributes(
      repository: git, external_repository_id: '12345',
      provider_instance: 'github.com', sync_enabled: true
    )
    Redmine::GitHost::RepositoryLock.with_lock(git.id) { first.save! }

    duplicate = build_connection('github', 'synthetic-secret-value')
    duplicate.assign_attributes(
      repository: git, external_repository_id: '67890',
      provider_instance: 'github.com', sync_enabled: true
    )
    Redmine::GitHost::RepositoryLock.with_lock(git.id) do
      assert_not duplicate.save
      assert_includes duplicate.errors.attribute_names, :repository
      assert_raises(ActiveRecord::RecordNotSaved) { duplicate.save!(validate: false) }
    end
    assert_equal 1, GitHostConnection.where(repository_id: git.id, sync_enabled: true).count

    Changeset.create!(
      repository: git, revision: 'b' * 40, scmid: 'b' * 40,
      comments: 'Verified history', committed_on: Time.current
    )
    git.update_columns(git_host_checkpoint_ref: 'refs/heads/main', git_host_checkpoint_sha: 'b' * 40)
    first.destroy!
    replacement = build_connection('github', 'synthetic-secret-value')
    replacement.assign_attributes(
      repository: git, external_repository_id: '12345',
      provider_instance: 'github.com', sync_enabled: true
    )
    assert Redmine::GitHost::RepositoryLock.with_lock(git.id) { replacement.save! }
    assert_equal 'refs/heads/main', git.reload.git_host_checkpoint_ref
    assert_equal 'b' * 40, git.git_host_checkpoint_sha
  end

  def test_existing_connection_cannot_bypass_sync_activation_with_validate_false
    skip 'Git host sync activation is Linux-only' if Redmine::Platform.mswin?

    git = Repository::Git.create!(project: @project, identifier: 'bypass-guard', url: '/tmp/bypass-guard.git')
    connection = build_connection('github', 'synthetic-secret-value')
    connection.save!
    connection.assign_attributes(
      repository: git, external_repository_id: '12345',
      provider_instance: 'github.com', sync_enabled: true
    )

    Redmine::GitHost::RepositoryLock.with_lock(git.id) do
      assert_raises(ActiveRecord::RecordNotSaved) { connection.save!(validate: false) }
    end
    assert_not connection.reload.sync_enabled?
    assert_nil connection.repository_id
    assert_not git.reload.git_host_reference_only?
  end

  def test_new_sync_connection_cannot_bypass_binding_validation
    skip 'Git host sync activation is Linux-only' if Redmine::Platform.mswin?

    git = Repository::Git.create!(project: @project, identifier: 'invalid-binding', url: '/tmp/invalid-binding.git')
    connection = build_connection('github', 'synthetic-secret-value')
    connection.assign_attributes(
      repository: git, external_repository_id: '12345',
      provider_instance: 'github.example', sync_enabled: true
    )
    Redmine::GitHost::RepositoryLock.with_lock(git.id) do
      assert_raises(ActiveRecord::RecordNotSaved) { connection.save!(validate: false) }
    end
    assert_not GitHostConnection.exists?(public_id: connection.public_id)
    assert_not git.reload.git_host_reference_only?
  end

  def test_sync_provider_and_project_cannot_change_with_validate_false
    skip 'Git host sync activation is Linux-only' if Redmine::Platform.mswin?

    git = Repository::Git.create!(project: @project, identifier: 'immutable-binding', url: '/tmp/immutable-binding.git')
    connection = build_connection('github', 'synthetic-secret-value')
    connection.assign_attributes(
      repository: git, external_repository_id: '12345',
      provider_instance: 'github.com', sync_enabled: true
    )
    Redmine::GitHost::RepositoryLock.with_lock(git.id) { connection.save! }

    connection.provider = 'gitlab'
    assert_raises(ActiveRecord::RecordNotSaved) { connection.save!(validate: false) }
    assert_equal 'github', connection.reload.provider

    connection.project = Project.find('subproject1')
    assert_raises(ActiveRecord::RecordNotSaved) { connection.save!(validate: false) }
    assert_equal @project.id, connection.reload.project_id
  end

  def test_sync_activation_cannot_bypass_the_repository_lock
    git = Repository::Git.create!(project: @project, identifier: 'lock-guard', url: '/tmp/lock-guard.git')
    connection = build_connection('github', 'synthetic-secret-value')
    connection.assign_attributes(repository: git, external_repository_id: '12345', provider_instance: 'github.com', sync_enabled: true)

    assert_raises(Redmine::GitHost::RepositoryLock::UnsafeLock) { connection.save!(validate: false) }
    assert_not git.reload.git_host_reference_only?
    assert_not GitHostConnection.exists?(public_id: connection.public_id)
  end

  def test_windows_sync_activation_is_rejected_with_and_without_validations
    skip 'Windows-only integration test' unless Redmine::Platform.mswin?

    git = Repository::Git.create!(project: @project, identifier: 'windows-host-sync', url: 'C:/synthetic.git')
    connection = build_connection('github', 'synthetic-secret-value')
    connection.assign_attributes(repository: git, external_repository_id: '12345', provider_instance: 'github.com', sync_enabled: true)

    assert_not connection.save
    assert_includes connection.errors.attribute_names, :sync_enabled
    assert_raises(Redmine::GitHost::RepositoryLock::UnsafeLock) { connection.save!(validate: false) }
    assert_not git.reload.git_host_reference_only?
    assert_not GitHostConnection.exists?(public_id: connection.public_id)
  end

  private

  def build_connection(provider, secret)
    GitHostConnection.new(project: @project, provider: provider).tap { |connection| connection.secret = secret }
  end
end
