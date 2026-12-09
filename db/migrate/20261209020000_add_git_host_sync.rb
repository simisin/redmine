# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class AddGitHostSync < ActiveRecord::Migration[8.0]
  def change
    add_column :repositories, :git_host_reference_only, :boolean, null: false, default: false

    add_reference :git_host_connections, :repository, type: :integer, foreign_key: {on_delete: :nullify}
    add_column :git_host_connections, :external_repository_id, :string, limit: 32
    add_column :git_host_connections, :provider_instance, :string, limit: 255
    add_column :git_host_connections, :sync_enabled, :boolean, null: false, default: false

    add_column :git_host_deliveries, :sync_status, :string, limit: 16, null: false, default: 'ignored'
    add_column :git_host_deliveries, :ref, :string, limit: 255
    add_column :git_host_deliveries, :after_sha, :string, limit: 40
    add_column :git_host_deliveries, :attempt_count, :integer, null: false, default: 0
    add_column :git_host_deliveries, :next_retry_at, :datetime
    add_column :git_host_deliveries, :last_error_code, :string, limit: 32
    add_column :git_host_deliveries, :processed_at, :datetime
    add_index :git_host_deliveries, [:sync_status, :next_retry_at, :id], name: 'index_git_host_deliveries_for_sync'
  end
end
