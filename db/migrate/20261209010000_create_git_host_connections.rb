# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class CreateGitHostConnections < ActiveRecord::Migration[8.0]
  def change
    create_table :git_host_connections, id: :integer do |t|
      t.integer :project_id, null: false
      t.string :provider, limit: 32, null: false
      t.string :public_id, limit: 48, null: false
      t.text :secret_ciphertext, null: false
      t.boolean :active, null: false, default: true
      t.timestamps
    end
    add_index :git_host_connections, :project_id
    add_index :git_host_connections, :public_id, unique: true
    add_foreign_key :git_host_connections, :projects, on_delete: :cascade

    create_table :git_host_deliveries do |t|
      t.integer :git_host_connection_id, null: false
      t.string :delivery_id, limit: 128, null: false
      t.string :body_sha256, limit: 64, null: false
      t.string :replay_key, limit: 69, null: false
      t.datetime :received_at, null: false
    end
    add_index :git_host_deliveries, [:git_host_connection_id, :delivery_id], unique: true, name: 'index_git_host_deliveries_on_connection_and_delivery'
    add_index :git_host_deliveries, [:git_host_connection_id, :replay_key], unique: true, name: 'index_git_host_deliveries_on_connection_and_replay'
    add_foreign_key :git_host_deliveries, :git_host_connections, on_delete: :cascade
  end
end
