# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class GitHostRecoveryRun < ApplicationRecord
  belongs_to :git_host_connection
  belongs_to :repository

  validates :deployment_id, format: {with: /\A[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\z/}
  validates :nonce, :challenge, format: {with: /\A[0-9a-f]{32}\z/}
  validates :grant_sha256, :signer_fingerprint, :snapshot_before_sha256,
            :snapshot_after_sha256, :observation_sha256, format: {with: /\A[0-9a-f]{64}\z/}
  validates :old_sha, :target_sha, format: {with: /\A[0-9a-f]{40}\z/}
  validates :ref, format: {with: /\Arefs\/heads\/[A-Za-z0-9][A-Za-z0-9._\/-]{0,200}\z/}
  validates :status, inclusion: {in: %w[completed]}
  validates :changeset_count, :issue_link_count,
            numericality: {only_integer: true, greater_than_or_equal_to: 0, less_than_or_equal_to: 1_000}
  validates :issued_at, :completed_at, presence: true

  def readonly?
    persisted? || super
  end
end
