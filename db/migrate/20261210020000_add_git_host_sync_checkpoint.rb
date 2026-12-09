# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class AddGitHostSyncCheckpoint < ActiveRecord::Migration[8.0]
  def change
    add_column :repositories, :git_host_checkpoint_ref, :string, limit: 255
    add_column :repositories, :git_host_checkpoint_sha, :string, limit: 40
  end
end
