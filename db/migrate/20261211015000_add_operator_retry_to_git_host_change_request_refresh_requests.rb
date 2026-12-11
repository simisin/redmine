# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class AddOperatorRetryToGitHostChangeRequestRefreshRequests < ActiveRecord::Migration[8.0]
  def change
    change_table :git_host_change_request_refresh_requests do |t|
      t.integer :operator_retry_count, null: false, default: 0
      t.string :previous_run_id, limit: 36
      t.string :previous_error_code, limit: 32
      t.datetime :operator_retried_at
    end
    add_check_constraint :git_host_change_request_refresh_requests,
                         'operator_retry_count BETWEEN 0 AND 1',
                         name: 'git_host_refresh_operator_retry_count_range'
    add_index :git_host_change_request_refresh_requests,
              [:git_host_connection_id, :previous_run_id], unique: true,
              name: 'index_git_host_refresh_requests_on_previous_run'
  end
end
