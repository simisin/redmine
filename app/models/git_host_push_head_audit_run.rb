# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class GitHostPushHeadAuditRun < ApplicationRecord
  UUID4 = /\A[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\z/
  SHA256 = /\A[0-9a-f]{64}\z/
  SHA1 = /\A(?!0{40}\z)[0-9a-f]{40}\z/
  REF = /\Arefs\/heads\/[A-Za-z0-9][A-Za-z0-9._\/-]{0,200}\z/
  CLASSES = %w[queued_work uninitialized matching_at_read head_diverged_at_read].freeze
  HEAD_CLASSES = %w[matching_at_read head_diverged_at_read].freeze

  belongs_to :git_host_connection
  belongs_to :repository

  validates :run_id, :deployment_id, format: {with: UUID4}
  validates :request_fingerprint, :binding_digest, :binding_config_sha256,
            :mirror_config_sha256, :binding_file_identity_sha256,
            :mirror_file_identity_sha256, format: {with: SHA256}
  validates :checkpoint_sha, :provider_head_sha, format: {with: SHA1}, allow_nil: true
  validates :provider, inclusion: {in: GitHostConnection::PROVIDERS}
  validates :ref, format: {with: REF}
  validates :classification, inclusion: {in: CLASSES}
  validates :policy_generation,
            numericality: {only_integer: true, greater_than: 0, less_than_or_equal_to: (2**63) - 1}
  validates :work_present, inclusion: {in: [true, false]}
  validates :authoritative, inclusion: {in: [false]}
  validates :config_checked_at, :recorded_at, presence: true
  validate :safe_ref_and_classification

  def readonly?
    persisted? || super
  end

  private

  def safe_ref_and_classification
    if ref.is_a?(String) && (ref.include?('..') || ref.include?('//') || ref.end_with?('.', '/') ||
        ref.split('/').any? { |part| part.end_with?('.lock') || part.start_with?('.') })
      errors.add(:ref, :invalid)
    end
    if HEAD_CLASSES.include?(classification)
      errors.add(:provider_head_sha, :blank) if provider_head_sha.nil?
      errors.add(:checked_at, :blank) if checked_at.nil?
      errors.add(:checkpoint_sha, :blank) if checkpoint_sha.nil?
      errors.add(:work_present, :invalid) if work_present != false
      if checkpoint_sha.is_a?(String) && provider_head_sha.is_a?(String)
        matching = checkpoint_sha == provider_head_sha
        errors.add(:provider_head_sha, :invalid) if (classification == 'matching_at_read') != matching
      end
    else
      errors.add(:provider_head_sha, :invalid) unless provider_head_sha.nil?
      errors.add(:checked_at, :invalid) unless checked_at.nil?
    end
    errors.add(:work_present, :invalid) if classification == 'queued_work' && work_present != true
    errors.add(:work_present, :invalid) if classification == 'uninitialized' && work_present != false
    errors.add(:checkpoint_sha, :invalid) if classification == 'uninitialized' && !checkpoint_sha.nil?
  end
end
