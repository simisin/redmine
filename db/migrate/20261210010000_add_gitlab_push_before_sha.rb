# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class AddGitlabPushBeforeSha < ActiveRecord::Migration[8.0]
  def change
    add_column :git_host_deliveries, :before_sha, :string, limit: 40
  end
end
