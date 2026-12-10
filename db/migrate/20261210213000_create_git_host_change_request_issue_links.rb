# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class CreateGitHostChangeRequestIssueLinks < ActiveRecord::Migration[8.0]
  def change
    create_table :git_host_change_request_issue_links do |t|
      t.integer :project_id, null: false
      t.integer :git_host_connection_id, null: false
      t.integer :issue_id, null: false
      t.bigint :number, null: false
      t.boolean :active, null: false, default: false
      t.bigint :version, null: false
      t.bigint :last_move_version, null: false, default: 0
      t.string :db_identity_sha256, limit: 64, null: false
      t.integer :last_actor_id, null: false
      t.timestamps null: false
    end

    add_index :git_host_change_request_issue_links,
              [:git_host_connection_id, :number, :issue_id], unique: true,
              name: 'idx_gh_cr_issue_links_on_connection_number_issue'
    add_index :git_host_change_request_issue_links, [:issue_id, :project_id, :id],
              name: 'idx_gh_cr_issue_links_on_issue_id'
    add_foreign_key :git_host_change_request_issue_links, :projects, on_delete: :cascade
    add_foreign_key :git_host_change_request_issue_links, :git_host_connections, on_delete: :cascade
    add_foreign_key :git_host_change_request_issue_links, :issues, on_delete: :cascade
  end
end
