# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class ExtendGitHostChangeRequestDiscoveryRunsForTwoPages < ActiveRecord::Migration[8.0]
  def change
    add_column :git_host_change_request_discovery_runs, :second_page_listed_count, :integer
    add_column :git_host_change_request_discovery_runs, :second_page_request_sha256, :string, limit: 64
  end
end
