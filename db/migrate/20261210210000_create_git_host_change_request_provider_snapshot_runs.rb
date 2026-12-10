# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class CreateGitHostChangeRequestProviderSnapshotRuns < ActiveRecord::Migration[8.0]
  def change
    create_table :git_host_change_request_provider_snapshot_runs do |t|
      t.integer :git_host_connection_id, null: false
      t.integer :repository_id, null: false
      t.string :run_id, limit: 36, null: false
      t.string :binding_sha256, limit: 64, null: false
      t.bigint :after_number, null: false
      t.boolean :has_more, null: false, default: false
      t.integer :item_count, null: false
      t.string :page_sha256, limit: 64, null: false
      t.datetime :recorded_at, null: false
    end
    add_index :git_host_change_request_provider_snapshot_runs,
              [:git_host_connection_id, :run_id], unique: true,
              name: 'index_git_host_provider_snapshot_runs_on_connection_and_run'
    add_index :git_host_change_request_provider_snapshot_runs,
              [:git_host_connection_id, :recorded_at],
              name: 'index_git_host_provider_snapshot_runs_for_listing'
    add_foreign_key :git_host_change_request_provider_snapshot_runs,
                    :git_host_connections, on_delete: :cascade
    add_foreign_key :git_host_change_request_provider_snapshot_runs,
                    :repositories, on_delete: :cascade
  end
end
