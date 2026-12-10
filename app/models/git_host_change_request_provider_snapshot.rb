# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class GitHostChangeRequestProviderSnapshot < ApplicationRecord
  STATES = %w[open closed merged].freeze
  JOURNAL_STATUSES = %w[observed conflict indeterminate].freeze
  COMPARISONS = %w[same different indeterminate].freeze

  belongs_to :provider_snapshot_run, class_name: 'GitHostChangeRequestProviderSnapshotRun', inverse_of: :snapshots

  validates :number, numericality: {only_integer: true, greater_than: 0}
  validates :provider_state, inclusion: {in: STATES}
  validates :journal_status, inclusion: {in: JOURNAL_STATUSES}
  validates :journal_state, inclusion: {in: STATES}, allow_nil: true
  validates :comparison, inclusion: {in: COMPARISONS}
  validates :fetched_at, presence: true
end
