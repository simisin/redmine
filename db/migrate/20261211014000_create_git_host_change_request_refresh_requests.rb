# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class CreateGitHostChangeRequestRefreshRequests < ActiveRecord::Migration[8.0]
  def change
    create_table :git_host_change_request_refresh_requests do |t|
      t.integer :git_host_connection_id, null: false
      t.bigint :git_host_change_request_event_id, null: false
      t.bigint :number, null: false
      t.string :run_id, limit: 36, null: false
      t.string :db_identity_sha256, limit: 64, null: false
      t.string :status, limit: 16, null: false, default: 'pending'
      t.integer :attempt_count, null: false, default: 0
      t.datetime :next_retry_at
      t.string :last_error_code, limit: 32
      t.datetime :enqueued_at, null: false
      t.datetime :processed_at
    end
    add_index :git_host_change_request_refresh_requests, :git_host_change_request_event_id,
              unique: true, name: 'index_git_host_refresh_requests_on_event'
    add_index :git_host_change_request_refresh_requests, [:git_host_connection_id, :run_id],
              unique: true, name: 'index_git_host_refresh_requests_on_connection_and_run'
    add_index :git_host_change_request_refresh_requests,
              [:git_host_connection_id, :status, :next_retry_at, :id],
              name: 'index_git_host_refresh_requests_for_due_work'
    add_foreign_key :git_host_change_request_refresh_requests,
                    :git_host_connections, on_delete: :cascade
    add_foreign_key :git_host_change_request_refresh_requests,
                    :git_host_change_request_events, on_delete: :cascade
  end
end
