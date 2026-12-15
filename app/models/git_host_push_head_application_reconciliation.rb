# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class GitHostPushHeadApplicationReconciliation < ApplicationRecord
  UUID4 = /\A[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\z/
  SHA256 = /\A[0-9a-f]{64}\z/
  SHA1 = /\A(?!0{40}\z)[0-9a-f]{40}\z/
  ARCHIVE_ID = /\A[a-z0-9][a-z0-9_-]{0,127}\z/
  OPERATOR_ID = /\A[A-Za-z0-9][A-Za-z0-9._@-]{0,63}\z/
  PROVENANCE = %w[provider_binding_config_sha256 provider_binding_file_identity_sha256
                  provider_mirror_config_sha256 provider_mirror_file_identity_sha256
                  provider_binding_metadata_sha256 provider_mirror_metadata_sha256
                  provider_token_metadata_sha256].freeze
  HASHES = (%w[ticket_sha256 proof_fingerprint proof_record_sha256 archive_sha256
               observation_output_sha256 binding_digest] + PROVENANCE).freeze
  INTEGER_FIELDS = %w[application_id fresh_audit_id provider_uid provider_gid
                      prior_attempt_count].freeze
  TIME_FIELDS = %w[provider_observed_at accepted_at valid_until].freeze
  REASONS = {
    'preimport_retryable' => 'retry_after_transient',
    'reconciliation_expired' => 'retry_after_expired_window'
  }.freeze

  belongs_to :application, class_name: 'GitHostPushHeadApplication', inverse_of: false
  belongs_to :fresh_audit, class_name: 'GitHostPushHeadAuditRun', inverse_of: false

  validates :ticket_id, :proof_run_id, format: {with: UUID4}
  validates(*HASHES, format: {with: SHA256})
  validates :observed_head_sha, format: {with: SHA1}
  validates :archive_id, format: {with: ARCHIVE_ID}
  validates :operator_id, format: {with: OPERATOR_ID}
  validates :prior_status, inclusion: {in: ['blocked']}
  validates :prior_error_code, inclusion: {in: REASONS.keys}
  validates :reason_code, inclusion: {in: REASONS.values}
  validates :application_id, :fresh_audit_id,
            numericality: {only_integer: true, greater_than: 0}
  validates :provider_uid, :provider_gid,
            numericality: {only_integer: true, greater_than: 0, less_than: 2**31}
  validates :prior_attempt_count,
            numericality: {only_integer: true, greater_than: 0,
                           less_than_or_equal_to: GitHostPushHeadApplication::MAX_ATTEMPTS}
  validates(*TIME_FIELDS, presence: true)
  validate :exact_input_types
  validate :reason_and_window

  def readonly?
    persisted? || super
  end

  private

  def exact_input_types
    INTEGER_FIELDS.each do |field|
      errors.add(field, :invalid) unless attribute_before_type_cast(field).instance_of?(Integer)
    end
    (HASHES + %w[ticket_id proof_run_id observed_head_sha archive_id operator_id
                 prior_status prior_error_code reason_code]).each do |field|
      errors.add(field, :invalid) unless attribute_before_type_cast(field).instance_of?(String)
    end
    TIME_FIELDS.each do |field|
      value = attribute_before_type_cast(field)
      errors.add(field, :invalid) unless value.is_a?(Time) || value.is_a?(DateTime) ||
                                         value.is_a?(ActiveSupport::TimeWithZone)
    end
  end

  def reason_and_window
    return unless accepted_at && valid_until

    errors.add(:reason_code, :invalid) if REASONS[prior_error_code] != reason_code
    if prior_error_code == 'preimport_retryable' &&
       prior_attempt_count != GitHostPushHeadApplication::MAX_ATTEMPTS
      errors.add(:prior_attempt_count, :invalid)
    end
    errors.add(:valid_until, :invalid) unless valid_until > accepted_at &&
                                              valid_until <= accepted_at + 125.seconds
    errors.add(:provider_observed_at, :invalid) if provider_observed_at &&
                                                    provider_observed_at > accepted_at + 5.seconds
  end
end
