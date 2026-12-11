# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class CreateGitHostChangeRequestDiscoveredStateObservations < ActiveRecord::Migration[8.0]
  def change
    create_table :git_host_change_request_discovered_state_observations do |t|
      t.integer :git_host_connection_id, null: false
      t.integer :repository_id, null: false
      t.bigint :discovery_run_id, null: false
      t.string :run_id, limit: 36, null: false
      t.bigint :number, null: false
      t.string :provider_state, limit: 16, null: false
      t.datetime :provider_fetched_at, precision: 6, null: false
      t.string :journal_status, limit: 16, null: false
      t.string :journal_state, limit: 16
      t.datetime :journal_event_at, precision: 6
      t.string :comparison, limit: 32, null: false
      t.string :operator_binding_sha256, limit: 64, null: false
      t.string :db_identity_sha256, limit: 64, null: false
      t.string :provider_input_sha256, limit: 64, null: false
      t.string :result_sha256, limit: 64, null: false
      t.datetime :recorded_at, precision: 6, null: false
    end
    add_index :git_host_change_request_discovered_state_observations,
              [:git_host_connection_id, :run_id], unique: true,
              name: 'index_git_host_discovered_state_on_connection_and_run'
    add_index :git_host_change_request_discovered_state_observations,
              [:git_host_connection_id, :recorded_at],
              name: 'index_git_host_discovered_state_for_listing'
    add_foreign_key :git_host_change_request_discovered_state_observations,
                    :git_host_connections, on_delete: :cascade
    add_foreign_key :git_host_change_request_discovered_state_observations,
                    :repositories, on_delete: :cascade
    add_foreign_key :git_host_change_request_discovered_state_observations,
                    :git_host_change_request_discovery_runs,
                    column: :discovery_run_id, on_delete: :cascade
  end
end
