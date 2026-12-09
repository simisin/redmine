# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class GitHostDelivery < ApplicationRecord
  SYNC_STATUSES = %w[ignored pending completed failed].freeze
  ERROR_CODES = %w[
    mirror_unavailable ref_missing commit_missing not_ancestor git_failed
    bridge_failed import_failed timeout capacity_exceeded sha_missing head_mismatch
    mirror_scope
  ].freeze
  MAX_ATTEMPTS = 12

  belongs_to :git_host_connection
  has_one :change_request_event, class_name: 'GitHostChangeRequestEvent', dependent: :delete

  validates :delivery_id, presence: true, length: {maximum: 128}, format: {with: /\A[!-~]+\z/}
  validates :body_sha256, format: {with: /\A[0-9a-f]{64}\z/}
  validates :replay_key, presence: true, length: {maximum: 69}
  validates :received_at, presence: true
  validates :sync_status, inclusion: {in: SYNC_STATUSES}
  validates :ref, format: {with: /\Arefs\/heads\/[A-Za-z0-9][A-Za-z0-9._\/-]{0,200}\z/}, allow_nil: true
  validates :after_sha, format: {with: /\A[0-9a-f]{40}\z/}, allow_nil: true
  validates :before_sha, format: {with: /\A[0-9a-f]{40}\z/}, allow_nil: true
  validates :attempt_count, numericality: {only_integer: true, greater_than_or_equal_to: 0, less_than_or_equal_to: MAX_ATTEMPTS}
  validates :last_error_code, inclusion: {in: ERROR_CODES}, allow_nil: true
  validate :pending_requires_target

  scope :ready, -> {where(sync_status: 'pending').where('next_retry_at IS NULL OR next_retry_at <= ?', Time.current)}

  private

  def pending_requires_target
    errors.add(:sync_status, :invalid) if sync_status == 'pending' && (ref.blank? || after_sha.blank?)
    if sync_status == 'pending' && %w[gitlab bitbucket azure_devops].include?(git_host_connection&.provider) && before_sha.blank?
      errors.add(:before_sha, :blank)
    end
  end
end
