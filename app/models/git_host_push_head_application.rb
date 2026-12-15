# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class GitHostPushHeadApplication < ApplicationRecord
  UUID4 = /\A[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\z/
  SHA256 = /\A[0-9a-f]{64}\z/
  SHA1 = /\A(?!0{40}\z)[0-9a-f]{40}\z/
  REF = /\Arefs\/heads\/[A-Za-z0-9][A-Za-z0-9._\/-]{0,200}\z/
  STATUSES = %w[pending completed blocked failed].freeze
  MAX_ATTEMPTS = 3
  IMMUTABLE = %w[run_id git_host_connection_id repository_id ref checkpoint_sha
                 observed_head_sha provider_observed_at policy_deployment_id
                 policy_generation policy_sha256 provider_uid binding_digest intent_digest
                 observation_fingerprint target_digest recorded_at created_at
                 audit_binding_config_sha256 audit_binding_file_identity_sha256
                 audit_mirror_config_sha256 audit_mirror_file_identity_sha256
                 provider_binding_config_sha256 provider_binding_file_identity_sha256
                 provider_mirror_config_sha256 provider_mirror_file_identity_sha256].freeze

  belongs_to :git_host_connection
  belongs_to :repository

  validates :run_id, :policy_deployment_id, format: {with: UUID4}
  validates :policy_sha256, :binding_digest, :intent_digest,
            :observation_fingerprint, :target_digest,
            :audit_binding_config_sha256, :audit_binding_file_identity_sha256,
            :audit_mirror_config_sha256, :audit_mirror_file_identity_sha256,
            :provider_binding_config_sha256, :provider_binding_file_identity_sha256,
            :provider_mirror_config_sha256, :provider_mirror_file_identity_sha256,
            format: {with: SHA256}
  validates :checkpoint_sha, :observed_head_sha, format: {with: SHA1}
  validates :ref, format: {with: REF}
  validates :status, inclusion: {in: STATUSES}
  validates :attempt_count,
            numericality: {only_integer: true, greater_than_or_equal_to: 0, less_than_or_equal_to: MAX_ATTEMPTS}
  validates :policy_generation,
            numericality: {only_integer: true, greater_than: 0, less_than_or_equal_to: (2**63) - 1}
  validates :provider_uid,
            numericality: {only_integer: true, greater_than: 0, less_than: 2**31}
  validates :provider_observed_at, :recorded_at, presence: true
  validate :immutable_after_insert, on: :update

  def receipt
    {
      status: status, run_id: run_id, application_id: id,
      connection_id: git_host_connection_id, repository_id: repository_id,
      ref: ref, checkpoint_sha: checkpoint_sha, observed_head_sha: observed_head_sha,
      intent_digest: intent_digest, target_digest: target_digest,
      provider_uid: provider_uid,
      audit_binding_config_sha256: audit_binding_config_sha256,
      audit_binding_file_identity_sha256: audit_binding_file_identity_sha256,
      audit_mirror_config_sha256: audit_mirror_config_sha256,
      audit_mirror_file_identity_sha256: audit_mirror_file_identity_sha256,
      provider_binding_config_sha256: provider_binding_config_sha256,
      provider_binding_file_identity_sha256: provider_binding_file_identity_sha256,
      provider_mirror_config_sha256: provider_mirror_config_sha256,
      provider_mirror_file_identity_sha256: provider_mirror_file_identity_sha256,
      provider_observed_at: provider_observed_at.utc.iso8601(6),
      recorded_at: recorded_at.utc.iso8601(6)
    }
  end

  private

  def immutable_after_insert
    errors.add(:base, :invalid) if IMMUTABLE.any? { |column| will_save_change_to_attribute?(column) }
  end
end
