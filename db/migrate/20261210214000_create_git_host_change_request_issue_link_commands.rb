# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class CreateGitHostChangeRequestIssueLinkCommands < ActiveRecord::Migration[8.0]
  def change
    create_table :git_host_change_request_issue_link_commands do |t|
      t.integer :project_id, null: false
      t.integer :git_host_connection_id, null: false
      t.bigint :git_host_change_request_issue_link_id, null: false
      t.string :command_id, limit: 36, null: false
      t.integer :actor_id, null: false
      t.string :payload_sha256, limit: 64, null: false
      t.boolean :result_active, null: false, default: false
      t.bigint :result_version, null: false
      t.datetime :recorded_at, null: false
    end

    add_index :git_host_change_request_issue_link_commands,
              [:project_id, :command_id], unique: true,
              name: 'idx_gh_cr_issue_link_commands_on_project_command'
    add_index :git_host_change_request_issue_link_commands,
              [:git_host_connection_id, :id],
              name: 'idx_gh_cr_issue_link_commands_on_connection'
    add_foreign_key :git_host_change_request_issue_link_commands, :projects, on_delete: :cascade
    add_foreign_key :git_host_change_request_issue_link_commands,
                    :git_host_connections, on_delete: :cascade
    add_foreign_key :git_host_change_request_issue_link_commands,
                    :git_host_change_request_issue_links,
                    column: :git_host_change_request_issue_link_id, on_delete: :cascade
  end
end
