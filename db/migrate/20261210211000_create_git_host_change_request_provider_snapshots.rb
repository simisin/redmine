# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class CreateGitHostChangeRequestProviderSnapshots < ActiveRecord::Migration[8.0]
  def change
    create_table :git_host_change_request_provider_snapshots do |t|
      t.bigint :provider_snapshot_run_id, null: false
      t.bigint :number, null: false
      t.string :provider_state, limit: 16, null: false
      t.datetime :fetched_at, null: false
      t.string :journal_status, limit: 16, null: false
      t.string :journal_state, limit: 16
      t.datetime :journal_event_at
      t.string :comparison, limit: 16, null: false
    end
    add_index :git_host_change_request_provider_snapshots,
              [:provider_snapshot_run_id, :number], unique: true,
              name: 'index_git_host_provider_snapshots_on_run_and_number'
    add_index :git_host_change_request_provider_snapshots,
              [:number, :provider_snapshot_run_id],
              name: 'index_git_host_provider_snapshots_for_number'
    add_foreign_key :git_host_change_request_provider_snapshots,
                    :git_host_change_request_provider_snapshot_runs,
                    column: :provider_snapshot_run_id, on_delete: :cascade
  end
end
