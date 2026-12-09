# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class AddProjectSprintLifecycle < ActiveRecord::Migration[8.1]
  def change
    add_column :project_sprints, :state, :string, :null => false, :default => 'planned', :limit => 16
    add_index :project_sprints, [:project_id, :state]
    add_check_constraint :project_sprints, "state IN ('planned', 'active', 'closed')",
                         :name => 'check_project_sprints_state'

    create_table :project_sprint_events do |table|
      table.integer :project_sprint_id, :null => false
      table.integer :actor_id
      table.string :actor_login, :null => false, :limit => 255
      table.string :event_type, :null => false, :limit => 16
      table.text :changes_json, :null => false
      table.timestamps
    end

    add_index :project_sprint_events, [:project_sprint_id, :id]
    add_index :project_sprint_events, :actor_id
    add_check_constraint :project_sprint_events,
                         "event_type IN ('created', 'edited', 'started', 'closed', 'reopened')",
                         :name => 'check_project_sprint_events_type'
    add_foreign_key :project_sprint_events, :project_sprints, :on_delete => :cascade
    add_foreign_key :project_sprint_events, :users, :column => :actor_id, :on_delete => :nullify
  end
end
