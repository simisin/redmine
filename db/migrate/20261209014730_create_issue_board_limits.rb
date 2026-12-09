# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class CreateIssueBoardLimits < ActiveRecord::Migration[8.1]
  def change
    create_table :issue_board_limits do |table|
      table.integer :project_id, :null => false
      table.integer :issue_status_id, :null => false
      table.integer :maximum_issues, :null => false
      table.timestamps
    end

    add_index :issue_board_limits, [:project_id, :issue_status_id],
              :unique => true, :name => 'index_issue_board_limits_on_project_and_status'
    add_index :issue_board_limits, :issue_status_id
    add_foreign_key :issue_board_limits, :projects, :on_delete => :cascade
    add_foreign_key :issue_board_limits, :issue_statuses, :on_delete => :cascade
    add_check_constraint :issue_board_limits, 'maximum_issues BETWEEN 1 AND 10000',
                         :name => 'check_issue_board_limits_maximum_issues'
  end
end
