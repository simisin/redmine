# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class GitHostChangeRequestRefreshRequest < ApplicationRecord
  STATUSES = %w[pending completed failed].freeze
  ERROR_CODES = %w[snapshot_failed timeout binding_mismatch lock_unavailable bridge_failed].freeze
  MAX_ATTEMPTS = 4
  UUID_V4 = /\A[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\z/

  belongs_to :git_host_connection
  belongs_to :git_host_change_request_event

  validates :number, numericality: {only_integer: true, greater_than: 0, less_than_or_equal_to: (2**63) - 1}
  validates :run_id, presence: true, format: {with: UUID_V4}
  validates :db_identity_sha256, presence: true, format: {with: /\A[0-9a-f]{64}\z/}
  validates :status, inclusion: {in: STATUSES}
  validates :attempt_count, numericality: {only_integer: true, greater_than_or_equal_to: 0, less_than_or_equal_to: MAX_ATTEMPTS}
  validates :operator_retry_count, numericality: {only_integer: true, greater_than_or_equal_to: 0, less_than_or_equal_to: 1}
  validates :previous_run_id, format: {with: UUID_V4}, allow_nil: true
  validates :previous_error_code, inclusion: {in: ERROR_CODES}, allow_nil: true
  validates :last_error_code, inclusion: {in: ERROR_CODES}, allow_nil: true
  validates :enqueued_at, presence: true
  validate :event_membership

  scope :ready, -> {where(status: 'pending').where('next_retry_at IS NULL OR next_retry_at <= ?', Time.current)}

  private

  def event_membership
    event = git_host_change_request_event
    return unless event && git_host_connection

    errors.add(:git_host_change_request_event, :invalid) unless event.git_host_connection_id == git_host_connection_id &&
                                                               event.number == number
  end
end
