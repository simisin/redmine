# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'base64'
require 'ipaddr'
require 'securerandom'
require 'redmine/git_host/azure_push'
require 'redmine/git_host/bitbucket_push'
require 'redmine/git_host/repository_lock'

class GitHostConnection < ApplicationRecord
  PROVIDERS = %w[github gitlab bitbucket azure_devops].freeze
  MAX_SECRET_BYTES = Redmine::GitHost::WebhookVerification::MAX_HEADER_BYTES
  MAX_AZURE_SECRET_BYTES = ((MAX_SECRET_BYTES - 'Basic '.bytesize) / 4) * 3

  belongs_to :project
  belongs_to :repository, optional: true
  has_many :deliveries, class_name: 'GitHostDelivery', dependent: :delete_all
  has_many :change_request_events, class_name: 'GitHostChangeRequestEvent', dependent: :delete_all
  has_many :provider_snapshot_runs, class_name: 'GitHostChangeRequestProviderSnapshotRun', dependent: :delete_all
  has_many :issue_links, class_name: 'GitHostChangeRequestIssueLink', dependent: :delete_all
  has_many :issue_link_commands, class_name: 'GitHostChangeRequestIssueLinkCommand', dependent: :delete_all
  has_many :push_head_applications, class_name: 'GitHostPushHeadApplication', dependent: :restrict_with_error
  has_one :push_head_apply_policy, class_name: 'GitHostPushHeadApplyPolicy', dependent: :restrict_with_error

  before_validation :assign_public_id, on: :create
  before_create :lock_repository_for_sync, if: :sync_enabled?
  after_create :protect_repository_issue_actions, if: :sync_enabled?
  before_update :enforce_immutable_sync_binding

  validates :provider, inclusion: {in: PROVIDERS}
  validates :public_id, presence: true, uniqueness: true, format: {with: /\A[0-9a-f]{48}\z/}
  validates :secret_ciphertext, presence: true
  validates :external_repository_id, length: {maximum: 64}, allow_nil: true
  validate :validate_secret
  validate :validate_sync_binding
  validate :immutable_sync_binding, on: :update

  scope :active, -> {where(active: true)}

  def secret=(value)
    self.secret_ciphertext = if value.is_a?(String) && !value.empty? && value.bytesize <= MAX_SECRET_BYTES
                               self.class.encrypt_secret(value)
                             end
  end

  def secret
    return if secret_ciphertext.blank?

    self.class.decrypt_secret(secret_ciphertext)
  rescue ActiveSupport::MessageEncryptor::InvalidMessage
    nil
  end

  def self.encrypt_secret(value)
    secret_encryptor.encrypt_and_sign(value)
  end

  def self.decrypt_secret(value)
    secret_encryptor.decrypt_and_verify(value)
  end

  def self.secret_encryptor
    key = Rails.application.key_generator.generate_key('redmine-git-host-secret-v1', 32)
    ActiveSupport::MessageEncryptor.new(key, cipher: 'aes-256-gcm', serializer: JSON)
  end

  private

  def assign_public_id
    self.public_id ||= SecureRandom.hex(24)
  end

  def validate_secret
    value = secret
    if value.blank? || value.bytesize > MAX_SECRET_BYTES
      errors.add(:secret, :blank)
    elsif provider == 'gitlab'
      validate_gitlab_secret(value)
    elsif provider == 'azure_devops'
      username, password = value.split(':', 2)
      errors.add(:secret, :invalid) if username.to_s.empty? || password.to_s.empty? || value.bytesize > MAX_AZURE_SECRET_BYTES
    end
  end

  def validate_gitlab_secret(value)
    return errors.add(:secret, :invalid) unless value.start_with?('whsec_')

    key = Base64.strict_decode64(value.delete_prefix('whsec_'))
    errors.add(:secret, :invalid) if key.empty?
  rescue ArgumentError
    errors.add(:secret, :invalid)
  end

  def validate_sync_binding
    if sync_enabled?
      errors.add(:sync_enabled, :invalid) if Redmine::Platform.mswin?
      errors.add(:sync_enabled, :invalid) unless Redmine::GitHost::RepositoryLock.held?(repository_id)
      case provider
      when 'github'
        errors.add(:provider_instance, :invalid) unless provider_instance == 'github.com'
      when 'gitlab'
        errors.add(:provider_instance, :invalid) unless valid_gitlab_instance?
      when 'bitbucket'
        errors.add(:provider_instance, :invalid) unless provider_instance == 'bitbucket.org'
      when 'azure_devops'
        errors.add(:provider_instance, :invalid) unless valid_azure_instance?
      else
        errors.add(:provider, :invalid)
      end
      valid_id = case provider
                 when 'github', 'gitlab'
                   external_repository_id.to_s.match?(/\A[1-9][0-9]{0,19}\z/)
                 when 'bitbucket'
                   Redmine::GitHost::BitbucketPush::UUID.match?(external_repository_id.to_s)
                 when 'azure_devops'
                   Redmine::GitHost::AzurePush::GUID.match?(external_repository_id.to_s)
                 end
      errors.add(:external_repository_id, :invalid) unless valid_id
      if repository.is_a?(Repository::Git) && repository.project_id == project_id && project&.active? && project.module_enabled?('repository')
        validate_repository_sync_state
      else
        errors.add(:repository, :invalid)
      end
    elsif repository_id.present? || external_repository_id.present? || provider_instance.present?
      errors.add(:sync_enabled, :invalid)
    end
  end

  def immutable_sync_binding
    errors.add(:sync_enabled, :invalid) if sync_binding_changed?
  end

  def enforce_immutable_sync_binding
    return unless sync_binding_changed?

    errors.add(:sync_enabled, :invalid)
    throw :abort
  end

  def sync_binding_changed?
    repository_id_changed? || external_repository_id_changed? || provider_instance_changed? ||
      sync_enabled_changed? || ((sync_enabled? || sync_enabled_was) && (project_id_changed? || provider_changed?))
  end

  def protect_repository_issue_actions
    updated = Repository.where(id: repository_id).update_all(git_host_reference_only: true)
    raise ActiveRecord::RecordNotFound, 'Git repository disappeared during sync activation' unless updated == 1
  end

  def lock_repository_for_sync
    raise Redmine::GitHost::RepositoryLock::UnsafeLock, 'Git host sync is unavailable on Windows' if Redmine::Platform.mswin?

    raise Redmine::GitHost::RepositoryLock::UnsafeLock, 'Repository lock is required for sync activation' unless
      Redmine::GitHost::RepositoryLock.held?(repository_id)

    repository.lock! if repository.is_a?(Repository::Git)
    # Recheck every binding invariant under the row lock, including validation-skipping saves.
    throw :abort unless valid?
  end

  def validate_repository_sync_state
    occupied = GitHostConnection.where(repository_id: repository_id, sync_enabled: true)
    occupied = occupied.where.not(id: id) if persisted?
    errors.add(:repository, :taken) if occupied.exists?

    checkpoint_ref = repository.git_host_checkpoint_ref
    checkpoint_sha = repository.git_host_checkpoint_sha
    if checkpoint_ref.blank? && checkpoint_sha.blank?
      errors.add(:repository, :invalid) if repository.changesets.exists?
    elsif checkpoint_ref.blank? || checkpoint_sha.blank? ||
          !checkpoint_sha.match?(/\A[0-9a-f]{40}\z/) ||
          !repository.changesets.exists?(scmid: checkpoint_sha)
      errors.add(:repository, :invalid)
    end
  end

  def valid_gitlab_instance?
    host = provider_instance
    return false unless host.is_a?(String) && host.bytesize <= 253 && host.include?('.') && host == host.downcase
    return false if host.match?(/\A[0-9.]+\z/)
    return false unless host.split('.', -1).all? { |label| label.match?(/\A[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\z/) }

    IPAddr.new(host)
    false
  rescue IPAddr::InvalidAddressError
    true
  end

  def valid_azure_instance?
    prefix = 'dev.azure.com/'
    provider_instance.is_a?(String) && provider_instance.start_with?(prefix) &&
      Redmine::GitHost::AzurePush::ORGANIZATION.match?(provider_instance.delete_prefix(prefix))
  end
end
