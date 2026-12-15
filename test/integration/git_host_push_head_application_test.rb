# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../test_helper'
require 'redmine/git_host/sync_bridge'
require Rails.root.join('db/migrate/20261215010000_create_git_host_push_head_applications').to_s

unless Redmine::GitHost::PushHeadApplyBridge.guards_installed?
  CreateGitHostPushHeadApplications.new.send(:install_guards)
end
raise 'Stage C test database guards unavailable' unless Redmine::GitHost::PushHeadApplyBridge.guards_installed?

class GitHostPushHeadApplicationTest < ActiveSupport::TestCase
  setup do
    @bridge = Redmine::GitHost::SyncBridge
    @repository = Repository::Git.create!(project: Project.find('ecookbook'),
                                          identifier: "apply-route-#{SecureRandom.hex(4)}",
                                          url: '/tmp/apply-route-test.git')
    @connection = GitHostConnection.new(project: @repository.project, provider: 'github')
    @connection.secret = 'synthetic-apply-route-secret'
    @connection.save!
    @run_id = SecureRandom.uuid
    @deployment_id = SecureRandom.uuid
    audit = GitHostPushHeadAuditRun.create!(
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
    observed_at = Time.current.change(usec: 0)
    provenance = {
      'audit_binding_config_sha256' => audit.binding_config_sha256,
      'audit_binding_file_identity_sha256' => audit.binding_file_identity_sha256,
      'audit_mirror_config_sha256' => audit.mirror_config_sha256,
      'audit_mirror_file_identity_sha256' => audit.mirror_file_identity_sha256,
      'provider_binding_config_sha256' => '8' * 64,
      'provider_binding_file_identity_sha256' => '9' * 64,
      'provider_mirror_config_sha256' => 'a' * 64,
      'provider_mirror_file_identity_sha256' => 'b' * 64
    }
    intent_data = {'deployment_id' => @deployment_id, 'generation' => 7,
                   'policy_sha256' => '3' * 64, 'provider_uid' => 2001,
                   'observed_head_sha' => audit.provider_head_sha,
                   'provider_observed_at' => observed_at.utc.iso8601}.merge(provenance)
    intent = Redmine::GitHost::PushHeadApplyBridge.intent_digest(audit, intent_data)
    fingerprint = Redmine::GitHost::PushHeadApplyBridge.digest(
      'observation', [intent, audit.provider_head_sha, observed_at.utc.iso8601(6)]
    )
    @row = GitHostPushHeadApplication.create!(
      run_id: @run_id, git_host_connection: @connection, repository: @repository,
      ref: audit.ref, checkpoint_sha: audit.checkpoint_sha,
      observed_head_sha: audit.provider_head_sha,
      provider_observed_at: observed_at, recorded_at: Time.current,
      policy_deployment_id: @deployment_id, policy_generation: 7,
      policy_sha256: '3' * 64, provider_uid: 2001,
      binding_digest: audit.binding_digest,
      **provenance.transform_keys(&:to_sym),
      intent_digest: intent, observation_fingerprint: fingerprint,
      target_digest: '5' * 64,
      status: 'pending', attempt_count: 0
    )
  end

  def test_dispatch_receipt_is_historical_but_disabled_policy_blocks_import
    receipt = @bridge.dispatch(['application_receipt', @run_id,
                                @connection.id.to_s, @repository.id.to_s])
    assert_equal @row.id, receipt[:application_id]
    before = [@row.reload.attributes, @repository.reload.attributes, Changeset.count]
    Repository::Git.any_instance.expects(:fetch_changesets).never
    assert_raises(Redmine::GitHost::PushHeadApplyBridge::Refused) do
      @bridge.dispatch(['application_target', @row.id.to_s])
    end
    assert_raises(Redmine::GitHost::PushHeadApplyBridge::Refused) do
      @bridge.dispatch(['application_import', @row.id.to_s, @row.checkpoint_sha])
    end
    assert_equal before, [@row.reload.attributes, @repository.reload.attributes, Changeset.count]
  end

  def test_invalid_application_id_is_rejected_before_database_access
    %w[0 01 -1 9223372036854775808].each do |value|
      assert_raises(ArgumentError) { @bridge.dispatch(['application_target', value]) }
    end
  end
end
