# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class IndexGitHostChangeRequestObservations < ActiveRecord::Migration[8.0]
  def change
    add_index :git_host_change_request_events,
              [:git_host_connection_id, :number, :event_at, :id],
              name: 'index_git_host_change_request_observations'
  end
end
