# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class GitHostChangeRequestIssueLink < ApplicationRecord
  MAX_ID = (2**63) - 1

  belongs_to :project
  belongs_to :git_host_connection
  belongs_to :issue
  has_many :commands, class_name: 'GitHostChangeRequestIssueLinkCommand',
                      inverse_of: :git_host_change_request_issue_link,
                      dependent: :delete_all

  validates :number, numericality: {only_integer: true, greater_than: 0, less_than_or_equal_to: MAX_ID}
  validates :version, numericality: {only_integer: true, greater_than: 0, less_than_or_equal_to: MAX_ID}
  validates :last_move_version, numericality: {only_integer: true, greater_than_or_equal_to: 0,
                                              less_than_or_equal_to: MAX_ID}
  validates :db_identity_sha256, format: {with: /\A[0-9a-f]{64}\z/}
  validates :last_actor_id, numericality: {only_integer: true, greater_than: 0}
  validates :active, inclusion: {in: [true, false]}
end
