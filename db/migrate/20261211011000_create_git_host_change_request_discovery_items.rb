# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class CreateGitHostChangeRequestDiscoveryItems < ActiveRecord::Migration[8.0]
  def change
    create_table :git_host_change_request_discovery_items do |t|
      t.bigint :discovery_run_id, null: false
      t.integer :ordinal, null: false
      t.bigint :number, null: false
      t.boolean :journal_event_present, null: false, default: false
    end
    add_index :git_host_change_request_discovery_items,
              [:discovery_run_id, :ordinal], unique: true,
              name: 'index_git_host_discovery_items_on_run_and_ordinal'
    add_index :git_host_change_request_discovery_items,
              [:discovery_run_id, :number], unique: true,
              name: 'index_git_host_discovery_items_on_run_and_number'
    add_foreign_key :git_host_change_request_discovery_items,
                    :git_host_change_request_discovery_runs,
                    column: :discovery_run_id, on_delete: :cascade
  end
end
