# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class AddIssueBoardWipLookupIndex < ActiveRecord::Migration[8.1]
  def change
    add_index :issues, [:project_id, :status_id, :id], :name => 'index_issues_on_project_status_id_for_wip'
  end
end
