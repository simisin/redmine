# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class AddDbIdentityToGitHostProviderSnapshotRuns < ActiveRecord::Migration[8.0]
  def change
    add_column :git_host_change_request_provider_snapshot_runs,
               :db_identity_sha256, :string, limit: 64
  end
end
