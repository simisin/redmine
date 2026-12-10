# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../../../test_helper'
require 'redmine/git_host/db_identity'

class Redmine::GitHost::DbIdentityTest < ActiveSupport::TestCase
  Identity = Struct.new(
    :id, :project_id, :repository_id, :provider, :provider_instance,
    :external_repository_id, keyword_init: true
  )

  def test_digest_binds_every_database_field_and_distinguishes_null
    binding = Identity.new(
      id: 1, project_id: 2, repository_id: 3,
      provider: 'github', provider_instance: 'github.com',
      external_repository_id: '12345'
    )
    digest = Redmine::GitHost::DbIdentity.sha256(binding)
    assert_match(/\A[0-9a-f]{64}\z/, digest)

    {
      id: 4, project_id: 4, repository_id: 4, provider: 'gitlab',
      provider_instance: 'gitlab.com', external_repository_id: '12346'
    }.each do |field, value|
      changed = binding.dup
      changed[field] = value
      assert_not_equal digest, Redmine::GitHost::DbIdentity.sha256(changed), field.to_s
    end

    missing = binding.dup
    missing.provider_instance = nil
    assert_not_equal digest, Redmine::GitHost::DbIdentity.sha256(missing)
  end

  def test_invalid_ids_provider_and_encoding_fail_closed
    binding = Identity.new(
      id: 1, project_id: 2, repository_id: 3,
      provider: 'github', provider_instance: 'github.com',
      external_repository_id: '12345'
    )
    [0, -1, 2**63, '1'].each do |value|
      changed = binding.dup
      changed.id = value
      assert_raises(Redmine::GitHost::DbIdentity::InvalidIdentity) do
        Redmine::GitHost::DbIdentity.sha256(changed)
      end
    end
    binding.provider = 'unknown'
    assert_raises(Redmine::GitHost::DbIdentity::InvalidIdentity) do
      Redmine::GitHost::DbIdentity.sha256(binding)
    end
    binding.provider = 'github'
    binding.provider_instance = "\xFF".b.force_encoding(Encoding::UTF_8)
    assert_raises(Redmine::GitHost::DbIdentity::InvalidIdentity) do
      Redmine::GitHost::DbIdentity.sha256(binding)
    end
  end
end
