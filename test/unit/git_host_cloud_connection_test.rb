# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../test_helper'

class GitHostCloudConnectionTest < ActiveSupport::TestCase
  setup do
    @project = Project.find('ecookbook')
  end

  def test_bitbucket_binding_requires_cloud_instance_and_canonical_uuid
    skip 'Git host sync activation is Linux-only' if Redmine::Platform.mswin?
    assert_equal 64, GitHostConnection.columns_hash.fetch('external_repository_id').limit

    repository = git_repository('bitbucket')
    connection = build_connection(
      repository, 'bitbucket', '{673a6070-3421-46c9-9d48-90745f7bfe8e}', 'bitbucket.org'
    )
    Redmine::GitHost::RepositoryLock.with_lock(repository.id) do
      assert connection.valid?, connection.errors.full_messages.join(', ')
      assert connection.save!, connection.errors.full_messages.join(', ')
      assert_equal '{673a6070-3421-46c9-9d48-90745f7bfe8e}', connection.reload.external_repository_id
      connection.provider_instance = 'bitbucket.example'
      assert_not connection.valid?
      connection.provider_instance = 'bitbucket.org'
      connection.external_repository_id = '673a6070-3421-46c9-9d48-90745f7bfe8e'
      assert_not connection.valid?
      connection.external_repository_id = 'x' * 65
      assert_not connection.valid?
      assert connection.errors.details.fetch(:external_repository_id).any? { |detail| detail[:error] == :too_long }
    end
  end

  def test_azure_binding_requires_cloud_organization_and_canonical_guid
    skip 'Git host sync activation is Linux-only' if Redmine::Platform.mswin?

    repository = git_repository('azure')
    connection = build_connection(
      repository, 'azure_devops', 'f5f5f5f5-aaaa-bbbb-cccc-d6d6d6d6d6d6', 'dev.azure.com/example'
    )
    connection.secret = 'user:synthetic-password'
    Redmine::GitHost::RepositoryLock.with_lock(repository.id) do
      assert connection.valid?, connection.errors.full_messages.join(', ')
      assert connection.save!, connection.errors.full_messages.join(', ')
      assert_equal 'f5f5f5f5-aaaa-bbbb-cccc-d6d6d6d6d6d6', connection.reload.external_repository_id
      connection.provider_instance = 'example.visualstudio.com'
      assert_not connection.valid?
      connection.provider_instance = 'dev.azure.com/example'
      connection.external_repository_id = 'not-a-guid'
      assert_not connection.valid?
    end
  end

  private

  def git_repository(identifier)
    Repository::Git.create!(
      project: @project, identifier: "#{identifier}-cloud", url: "/tmp/#{identifier}-cloud.git"
    )
  end

  def build_connection(repository, provider, external_id, instance)
    GitHostConnection.new(
      project: @project, repository: repository, provider: provider,
      external_repository_id: external_id, provider_instance: instance, sync_enabled: true
    ).tap { |connection| connection.secret = 'synthetic-secret' }
  end
end
