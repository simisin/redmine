# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class CreateGitHostChangeRequestDiscoveryRuns < ActiveRecord::Migration[8.0]
  def change
    create_table :git_host_change_request_discovery_runs do |t|
      t.integer :git_host_connection_id, null: false
      t.integer :repository_id, null: false
      t.string :run_id, limit: 36, null: false
      t.string :requested_state, limit: 16, null: false
      t.string :coverage, limit: 40, null: false
      t.string :operator_binding_sha256, limit: 64, null: false
      t.string :db_identity_sha256, limit: 64, null: false
      t.datetime :provider_checked_at, null: false
      t.datetime :recorded_at, null: false
      t.integer :item_count, null: false
      t.integer :provider_page_listed_count, null: false
      t.boolean :provider_page_full, null: false, default: false
      t.string :result_sha256, limit: 64, null: false
    end
    add_index :git_host_change_request_discovery_runs,
              [:git_host_connection_id, :run_id], unique: true,
              name: 'index_git_host_discovery_runs_on_connection_and_run'
    add_index :git_host_change_request_discovery_runs,
              [:git_host_connection_id, :recorded_at],
              name: 'index_git_host_discovery_runs_for_listing'
    add_foreign_key :git_host_change_request_discovery_runs,
                    :git_host_connections, on_delete: :cascade
    add_foreign_key :git_host_change_request_discovery_runs,
                    :repositories, on_delete: :cascade
  end
end
