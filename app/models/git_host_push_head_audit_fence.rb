# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class GitHostPushHeadAuditFence < ApplicationRecord
  UUID4 = /\A[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\z/
  SHA256 = /\A[0-9a-f]{64}\z/
  STATUSES = %w[reserved committed aborted].freeze

  validates :run_id, :deployment_id, format: {with: UUID4}
  validates :request_fingerprint, format: {with: SHA256}
  validates :policy_generation,
            numericality: {only_integer: true, greater_than: 0, less_than_or_equal_to: (2**63) - 1}
  validates :status, inclusion: {in: STATUSES}

  def readonly?
    persisted? || super
  end
end
