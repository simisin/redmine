# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class CreateGitHostPushHeadAuditTables < ActiveRecord::Migration[8.0]
  def change
    create_table :git_host_push_head_audit_fences do |t|
      t.string :run_id, limit: 36, null: false
      t.string :request_fingerprint, limit: 64, null: false
      t.string :deployment_id, limit: 36, null: false
      t.bigint :policy_generation, null: false
      t.string :status, limit: 12, null: false
      t.timestamps
    end
    add_index :git_host_push_head_audit_fences, :run_id, unique: true,
              name: 'index_git_host_push_head_fences_on_run_id'
    add_check_constraint :git_host_push_head_audit_fences,
                         "status IN ('reserved', 'committed', 'aborted')",
                         name: 'git_host_push_head_fence_status'
    add_check_constraint :git_host_push_head_audit_fences, 'policy_generation > 0',
                         name: 'git_host_push_head_fence_generation'

    create_table :git_host_push_head_audit_runs do |t|
      t.string :run_id, limit: 36, null: false
      t.integer :git_host_connection_id, null: false
      t.integer :repository_id, null: false
      t.string :deployment_id, limit: 36, null: false
      t.bigint :policy_generation, null: false
      t.string :provider, limit: 20, null: false
      t.string :ref, limit: 255, null: false
      t.string :request_fingerprint, limit: 64, null: false
      t.string :binding_digest, limit: 64, null: false
      t.string :binding_config_sha256, limit: 64, null: false
      t.string :mirror_config_sha256, limit: 64, null: false
      t.string :binding_file_identity_sha256, limit: 64, null: false
      t.string :mirror_file_identity_sha256, limit: 64, null: false
      t.string :checkpoint_sha, limit: 40
      t.string :provider_head_sha, limit: 40
      # Audit classification requires an explicit value from the caller.
      # rubocop:disable Rails/ThreeStateBooleanColumn
      t.boolean :work_present, null: false
      # rubocop:enable Rails/ThreeStateBooleanColumn
      t.string :classification, limit: 24, null: false
      t.datetime :checked_at
      t.datetime :config_checked_at, null: false
      t.datetime :recorded_at, null: false
      t.boolean :authoritative, null: false, default: false
      t.timestamps
    end
    add_index :git_host_push_head_audit_runs, :run_id, unique: true,
              name: 'index_git_host_push_head_runs_on_run_id'
    add_index :git_host_push_head_audit_runs, [:git_host_connection_id, :recorded_at],
              name: 'index_git_host_push_head_runs_on_connection_time'
    add_foreign_key :git_host_push_head_audit_runs, :git_host_connections, on_delete: :restrict
    add_foreign_key :git_host_push_head_audit_runs, :repositories, on_delete: :restrict
    add_check_constraint :git_host_push_head_audit_runs, 'authoritative = FALSE',
                         name: 'git_host_push_head_run_non_authoritative'
    add_check_constraint :git_host_push_head_audit_runs, 'policy_generation > 0',
                         name: 'git_host_push_head_run_generation'
    add_check_constraint :git_host_push_head_audit_runs,
                         "classification IN ('queued_work', 'uninitialized', " \
                         "'matching_at_read', 'head_diverged_at_read')",
                         name: 'git_host_push_head_run_classification'
  end
end
