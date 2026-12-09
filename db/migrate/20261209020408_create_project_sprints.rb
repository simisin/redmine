# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class CreateProjectSprints < ActiveRecord::Migration[8.1]
  def change
    create_table :project_sprints, :id => :integer do |table|
      table.integer :project_id, :null => false
      table.string :name, :null => false, :limit => 100
      table.date :starts_on, :null => false
      table.date :ends_on, :null => false
      table.timestamps
    end

    add_index :project_sprints, [:project_id, :name], :unique => true
    add_check_constraint :project_sprints, 'ends_on >= starts_on', :name => 'check_project_sprints_date_order'
    add_foreign_key :project_sprints, :projects, :on_delete => :cascade

    create_table :issue_sprint_assignments do |table|
      table.integer :issue_id, :null => false
      table.integer :project_sprint_id, :null => false
      table.timestamps
    end

    add_index :issue_sprint_assignments, :issue_id, :unique => true
    add_index :issue_sprint_assignments, :project_sprint_id
    add_foreign_key :issue_sprint_assignments, :issues, :on_delete => :cascade
    add_foreign_key :issue_sprint_assignments, :project_sprints, :on_delete => :cascade
  end
end
