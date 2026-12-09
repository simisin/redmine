# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class CreateGitHostChangeRequestEvents < ActiveRecord::Migration[8.0]
  def change
    create_table :git_host_change_request_events do |t|
      t.integer :git_host_connection_id, null: false
      t.bigint :git_host_delivery_id, null: false
      t.bigint :number, null: false
      t.string :title, limit: 255, null: false
      t.string :state, limit: 16, null: false
      t.string :action, limit: 16, null: false
      t.string :url, limit: 2048, null: false
      t.datetime :event_at, null: false
    end
    add_index :git_host_change_request_events, [:git_host_connection_id, :id], name: 'index_git_host_change_requests_for_listing'
    add_index :git_host_change_request_events, :git_host_delivery_id, unique: true, name: 'index_git_host_change_requests_on_delivery'
    add_foreign_key :git_host_change_request_events, :git_host_connections, on_delete: :cascade
    add_foreign_key :git_host_change_request_events, :git_host_deliveries, on_delete: :cascade
  end
end
