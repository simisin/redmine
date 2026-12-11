# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class GitHostChangeRequestDiscoveredStateObservation < ApplicationRecord
  STATES = %w[open closed merged].freeze
  JOURNAL_STATUSES = %w[missing observed conflict indeterminate].freeze
  COMPARISONS = %w[missing_from_journal same different indeterminate].freeze

  belongs_to :git_host_connection
  belongs_to :repository
  belongs_to :discovery_run, class_name: 'GitHostChangeRequestDiscoveryRun'

  validates :run_id, format: {with: /\A[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\z/}
  validates :number, numericality: {only_integer: true, greater_than: 0, less_than_or_equal_to: 2**63 - 1}
  validates :provider_state, inclusion: {in: STATES}
  validates :journal_status, inclusion: {in: JOURNAL_STATUSES}
  validates :journal_state, inclusion: {in: STATES}, allow_nil: true
  validates :comparison, inclusion: {in: COMPARISONS}
  validates :operator_binding_sha256, :db_identity_sha256, :provider_input_sha256, :result_sha256,
            format: {with: /\A[0-9a-f]{64}\z/}
  validates :provider_fetched_at, :recorded_at, presence: true
  validate :journal_fields

  private

  def journal_fields
    case journal_status
    when 'missing'
      errors.add(:journal_status, :invalid) unless journal_state.nil? && journal_event_at.nil? &&
                                                   comparison == 'missing_from_journal'
    when 'observed'
      expected = journal_state == provider_state ? 'same' : 'different'
      errors.add(:journal_status, :invalid) unless journal_state && journal_event_at && comparison == expected
    when 'conflict', 'indeterminate'
      errors.add(:journal_status, :invalid) unless journal_state.nil? && journal_event_at &&
                                                   comparison == 'indeterminate'
    end
  end
end
