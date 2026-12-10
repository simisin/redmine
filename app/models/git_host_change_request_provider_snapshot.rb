# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class GitHostChangeRequestProviderSnapshot < ApplicationRecord
  STATES = %w[open closed merged].freeze
  JOURNAL_STATUSES = %w[observed conflict indeterminate].freeze
  COMPARISONS = %w[same different indeterminate].freeze

  belongs_to :provider_snapshot_run, class_name: 'GitHostChangeRequestProviderSnapshotRun', inverse_of: :snapshots

  validates :git_host_connection_id, numericality: {only_integer: true, greater_than: 0}, on: :create
  validates :number, numericality: {only_integer: true, greater_than: 0}
  validates :provider_state, inclusion: {in: STATES}
  validates :journal_status, inclusion: {in: JOURNAL_STATUSES}
  validates :journal_state, inclusion: {in: STATES}, allow_nil: true
  validates :comparison, inclusion: {in: COMPARISONS}
  validates :fetched_at, presence: true
  validate :connection_matches_run, on: :create

  private

  def connection_matches_run
    return unless provider_snapshot_run && git_host_connection_id

    errors.add(:git_host_connection_id, :invalid) unless
      provider_snapshot_run.git_host_connection_id == git_host_connection_id
  end
end
