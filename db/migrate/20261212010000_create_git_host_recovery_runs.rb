# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class CreateGitHostRecoveryRuns < ActiveRecord::Migration[8.0]
  def change
    create_table :git_host_recovery_runs do |t|
      t.integer :git_host_connection_id, null: false
      t.integer :repository_id, null: false
      t.string :deployment_id, limit: 36, null: false
      t.string :nonce, limit: 32, null: false
      t.string :grant_sha256, limit: 64, null: false
      t.string :signer_fingerprint, limit: 64, null: false
      t.string :challenge, limit: 32, null: false
      t.string :snapshot_before_sha256, limit: 64, null: false
      t.string :snapshot_after_sha256, limit: 64, null: false
      t.string :observation_sha256, limit: 64, null: false
      t.string :ref, limit: 255, null: false
      t.string :old_sha, limit: 40, null: false
      t.string :target_sha, limit: 40, null: false
      t.string :status, limit: 20, null: false
      t.integer :changeset_count, null: false
      t.integer :issue_link_count, null: false
      t.datetime :issued_at, null: false
      t.datetime :completed_at, null: false
      t.timestamps
    end
    add_index :git_host_recovery_runs, [:deployment_id, :nonce], unique: true,
              name: 'index_git_host_recovery_runs_on_deployment_and_nonce'
    add_index :git_host_recovery_runs, :grant_sha256, unique: true,
              name: 'index_git_host_recovery_runs_on_grant'
    add_foreign_key :git_host_recovery_runs, :git_host_connections, on_delete: :restrict
    add_foreign_key :git_host_recovery_runs, :repositories, on_delete: :restrict
  end
end
