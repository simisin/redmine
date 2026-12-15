# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../test_helper'

class GitHostPushHeadAuditModelsTest < ActiveSupport::TestCase
  setup do
    project = Project.find('ecookbook')
    @repository = Repository::Git.create!(project: project, identifier: 'audit-model-test',
                                          url: '/tmp/audit-model-test.git')
    @connection = GitHostConnection.new(project: project, provider: 'github')
    @connection.secret = 'synthetic-audit-model-secret'
    @connection.save!
  end

  def test_fence_requires_exact_identity_and_cannot_be_changed_through_model
    fence = GitHostPushHeadAuditFence.create!(
      run_id: SecureRandom.uuid, request_fingerprint: 'a' * 64,
      deployment_id: SecureRandom.uuid, policy_generation: 1, status: 'reserved'
    )
    assert_not GitHostPushHeadAuditFence.new(
      run_id: fence.run_id, request_fingerprint: 'A' * 64,
      deployment_id: fence.deployment_id, policy_generation: 1, status: 'reserved'
    ).valid?
    assert_raises(ActiveRecord::ReadOnlyRecord) { fence.update!(status: 'committed') }
  end

  def test_audit_row_stays_historical_and_rejects_invalid_ref_or_head_class
    attributes = {
      run_id: SecureRandom.uuid, deployment_id: SecureRandom.uuid,
      git_host_connection: @connection, repository: @repository,
      policy_generation: 1, provider: 'github', ref: 'refs/heads/main',
      request_fingerprint: 'a' * 64, binding_digest: 'b' * 64,
      binding_config_sha256: 'c' * 64, mirror_config_sha256: 'd' * 64,
      binding_file_identity_sha256: 'e' * 64, mirror_file_identity_sha256: 'f' * 64,
      checkpoint_sha: '1' * 40, provider_head_sha: '1' * 40,
      work_present: false, classification: 'matching_at_read',
      checked_at: Time.current, config_checked_at: Time.current,
      recorded_at: Time.current, authoritative: false
    }
    row = GitHostPushHeadAuditRun.create!(attributes)
    assert_not row.authoritative?
    assert_raises(ActiveRecord::ReadOnlyRecord) { row.update!(recorded_at: Time.current) }
    assert_not GitHostPushHeadAuditRun.new(attributes.merge(ref: 'refs/heads/a..b')).valid?
    assert_not GitHostPushHeadAuditRun.new(attributes.merge(provider_head_sha: '2' * 40)).valid?
    assert_not GitHostPushHeadAuditRun.new(attributes.merge(authoritative: true)).valid?
  end
end
