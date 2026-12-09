# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class ExpandGitHostExternalRepositoryId < ActiveRecord::Migration[8.0]
  def up
    change_column :git_host_connections, :external_repository_id, :string, limit: 64
  end

  def down
    if select_value('SELECT 1 FROM git_host_connections WHERE LENGTH(external_repository_id) > 32 LIMIT 1')
      raise ActiveRecord::IrreversibleMigration, 'External repository IDs exceed the previous 32-character limit'
    end

    change_column :git_host_connections, :external_repository_id, :string, limit: 32
  end
end
