# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class GitHostChangeRequestIssueLinkCommand < ApplicationRecord
  MAX_ID = (2**63) - 1
  UUID_V4 = /\A[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\z/

  belongs_to :project
  belongs_to :git_host_connection
  belongs_to :git_host_change_request_issue_link, inverse_of: :commands

  validates :command_id, format: {with: UUID_V4}
  validates :payload_sha256, format: {with: /\A[0-9a-f]{64}\z/}
  validates :actor_id, numericality: {only_integer: true, greater_than: 0}
  validates :result_version, numericality: {only_integer: true, greater_than: 0, less_than_or_equal_to: MAX_ID}
  validates :result_active, inclusion: {in: [true, false]}
  validates :recorded_at, presence: true
end
