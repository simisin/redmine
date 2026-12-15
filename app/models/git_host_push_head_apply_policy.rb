# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class GitHostPushHeadApplyPolicy < ApplicationRecord
  UUID4 = /\A[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\z/
  SHA256 = /\A[0-9a-f]{64}\z/

  belongs_to :git_host_connection

  validates :deployment_id, format: {with: UUID4}
  validates :policy_sha256, format: {with: SHA256}
  validates :generation,
            numericality: {only_integer: true, greater_than: 0, less_than_or_equal_to: (2**63) - 1}
  validates :enabled, inclusion: {in: [true, false]}
  validates :git_host_connection_id, uniqueness: true
  validate :monotonic_generation, on: :update

  private

  def monotonic_generation
    return unless will_save_change_to_generation? || will_save_change_to_enabled? ||
                  will_save_change_to_deployment_id? || will_save_change_to_policy_sha256?

    if generation <= generation_in_database ||
       (enabled? && !enabled_in_database && generation <= generation_in_database)
      errors.add(:generation, :invalid)
    end
  end
end
