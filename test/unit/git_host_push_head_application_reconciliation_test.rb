# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../test_helper'
require Rails.root.join('db/migrate/20261215020000_create_git_host_push_head_application_reconciliations').to_s

# Rails schema loads do not serialize triggers.
reconciliation_migration = CreateGitHostPushHeadApplicationReconciliations.new
unless reconciliation_migration.guards_installed?
  reconciliation_migration.send(:install_guards)
end
raise 'Reconciliation evidence guards unavailable' unless reconciliation_migration.guards_installed?

class GitHostPushHeadApplicationReconciliationTest < ActiveSupport::TestCase
  setup do
    @repository = Repository::Git.create!(project: Project.find('ecookbook'),
                                          identifier: "reconciliation-#{SecureRandom.hex(4)}",
                                          url: '/tmp/reconciliation-model-test.git')
    @connection = GitHostConnection.new(project: @repository.project, provider: 'github')
    @connection.secret = 'synthetic-reconciliation-model-secret'
    @connection.save!
    @audit = create_audit
    @application = GitHostPushHeadApplication.create!(
      run_id: @audit.run_id, git_host_connection: @connection, repository: @repository,
      ref: 'refs/heads/main', checkpoint_sha: 'a' * 40,
      observed_head_sha: 'b' * 40, provider_observed_at: Time.current,
      recorded_at: Time.current, policy_deployment_id: SecureRandom.uuid,
      policy_generation: 1, policy_sha256: 'c' * 64, provider_uid: 2001,
      binding_digest: 'd' * 64, intent_digest: 'e' * 64,
      audit_binding_config_sha256: 'c' * 64,
      audit_binding_file_identity_sha256: 'e' * 64,
      audit_mirror_config_sha256: 'd' * 64,
      audit_mirror_file_identity_sha256: 'f' * 64,
      provider_binding_config_sha256: 'a' * 64,
      provider_binding_file_identity_sha256: 'c' * 64,
      provider_mirror_config_sha256: 'a' * 64,
      provider_mirror_file_identity_sha256: 'b' * 64,
      observation_fingerprint: 'f' * 64, target_digest: 'a' * 64,
      status: 'blocked', attempt_count: 3, last_error_code: 'preimport_retryable'
    )
    @fresh_audit = create_audit
    @accepted_at = Time.current
    @entry = GitHostPushHeadApplicationReconciliation.create!(valid_attributes)
  end

  def test_evidence_is_readonly_and_direct_sql_update_and_delete_are_rejected
    assert @entry.readonly?
    assert_raises(ActiveRecord::ReadOnlyRecord) { @entry.update!(operator_id: 'other') }
    db = ActiveRecord::Base.connection
    ['UPDATE', 'DELETE'].each do |verb|
      sql = if verb == 'UPDATE'
              "UPDATE git_host_push_head_application_reconciliations " \
                "SET operator_id = 'other' WHERE id = #{@entry.id}"
            else
              "DELETE FROM git_host_push_head_application_reconciliations WHERE id = #{@entry.id}"
            end
      error = assert_raises(ActiveRecord::StatementInvalid) do
        ActiveRecord::Base.transaction(requires_new: true) { db.execute(sql) }
      end
      assert_match(/reconciliation evidence immutable/, error.message)
    end
    assert GitHostPushHeadApplicationReconciliation.exists?(@entry.id)
  end

  def test_unique_ticket_audit_proof_and_archive_are_database_enforced
    %w[ticket_id ticket_sha256 fresh_audit_id proof_run_id archive_id].each do |column|
      values = distinct_values
      values[column] = @entry.public_send(column)
      assert_raises(ActiveRecord::StatementInvalid, "#{column} must be unique") do
        ActiveRecord::Base.transaction(requires_new: true) do
          GitHostPushHeadApplicationReconciliation.insert_all!([values])
        end
      end
    end
  end

  def test_numeric_foreign_keys_reject_missing_application_and_audit
    %w[application_id fresh_audit_id].each do |column|
      values = distinct_values
      values[column] = 9_999_999_999
      assert_raises(ActiveRecord::StatementInvalid, "#{column} must reference an existing row") do
        ActiveRecord::Base.transaction(requires_new: true) do
          GitHostPushHeadApplicationReconciliation.insert_all!([values])
        end
      end
    end
  end

  def test_only_fixed_reason_and_bounded_window_are_accepted
    row = GitHostPushHeadApplicationReconciliation.new(valid_attributes)
    row.reason_code = 'retry_after_expired_window'
    assert_not row.valid?
    row = GitHostPushHeadApplicationReconciliation.new(valid_attributes)
    row.prior_attempt_count = 2
    assert_not row.valid?
    row = GitHostPushHeadApplicationReconciliation.new(valid_attributes)
    row.valid_until = @accepted_at + 126.seconds
    assert_not row.valid?
    row = GitHostPushHeadApplicationReconciliation.new(valid_attributes)
    row.provider_gid = '2002'
    assert_not row.valid?
    row = GitHostPushHeadApplicationReconciliation.new(valid_attributes)
    row.archive_id = '../unsafe'
    assert_not row.valid?
  end

  def test_nonempty_migration_down_refuses_evidence_loss
    error = assert_raises(ActiveRecord::MigrationError) do
      CreateGitHostPushHeadApplicationReconciliations.new.down
    end
    assert_match(/Cannot discard Git-host reconciliation evidence/, error.message)
    assert GitHostPushHeadApplicationReconciliation.exists?(@entry.id)
  end

  private

  def create_audit
    GitHostPushHeadAuditRun.create!(
      run_id: SecureRandom.uuid, deployment_id: SecureRandom.uuid,
      git_host_connection: @connection, repository: @repository,
      policy_generation: 1, provider: 'github', ref: 'refs/heads/main',
      request_fingerprint: 'a' * 64, binding_digest: 'b' * 64,
      binding_config_sha256: 'c' * 64, mirror_config_sha256: 'd' * 64,
      binding_file_identity_sha256: 'e' * 64, mirror_file_identity_sha256: 'f' * 64,
      checkpoint_sha: '1' * 40, provider_head_sha: '2' * 40,
      work_present: false, classification: 'head_diverged_at_read',
      checked_at: Time.current, config_checked_at: Time.current,
      recorded_at: Time.current, authoritative: false
    )
  end

  def valid_attributes
    {
      application_id: @application.id, fresh_audit_id: @fresh_audit.id,
      ticket_id: SecureRandom.uuid, ticket_sha256: 'a' * 64,
      proof_run_id: SecureRandom.uuid, proof_fingerprint: 'b' * 64,
      proof_record_sha256: 'c' * 64, archive_id: "#{SecureRandom.uuid}-#{SecureRandom.hex(8)}",
      archive_sha256: 'd' * 64, observation_output_sha256: 'e' * 64,
      provider_observed_at: @accepted_at - 1.second, observed_head_sha: 'b' * 40,
      provider_uid: 2001, provider_gid: 2002, binding_digest: 'f' * 64,
      provider_binding_config_sha256: 'a' * 64,
      provider_binding_file_identity_sha256: 'b' * 64,
      provider_mirror_config_sha256: 'c' * 64,
      provider_mirror_file_identity_sha256: 'd' * 64,
      provider_binding_metadata_sha256: 'e' * 64,
      provider_mirror_metadata_sha256: 'f' * 64,
      provider_token_metadata_sha256: 'a' * 64,
      reason_code: 'retry_after_transient', operator_id: 'operator-1',
      prior_status: 'blocked', prior_error_code: 'preimport_retryable',
      prior_attempt_count: 3, accepted_at: @accepted_at,
      valid_until: @accepted_at + 60.seconds
    }
  end

  def distinct_values
    values = @entry.attributes.except('id')
    values['fresh_audit_id'] = create_audit.id
    values['ticket_id'] = SecureRandom.uuid
    values['ticket_sha256'] = SecureRandom.hex(32)
    values['proof_run_id'] = SecureRandom.uuid
    values['archive_id'] = "#{SecureRandom.uuid}-#{SecureRandom.hex(8)}"
    values
  end
end
