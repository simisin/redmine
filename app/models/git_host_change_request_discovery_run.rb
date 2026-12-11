# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class GitHostChangeRequestDiscoveryRun < ApplicationRecord
  STATES = %w[open closed merged].freeze

  belongs_to :git_host_connection
  belongs_to :repository
  has_many :items, class_name: 'GitHostChangeRequestDiscoveryItem', foreign_key: :discovery_run_id,
                   inverse_of: :discovery_run, dependent: :delete_all

  validates :run_id, format: {with: /\A[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\z/}
  validates :requested_state, inclusion: {in: STATES}
  validates :coverage, inclusion: {in: %w[first_page_only first_provider_filter_page_only]}
  validates :operator_binding_sha256, :db_identity_sha256, :result_sha256,
            format: {with: /\A[0-9a-f]{64}\z/}
  validates :item_count, :provider_page_listed_count,
            numericality: {only_integer: true, greater_than_or_equal_to: 0, less_than_or_equal_to: 10}
  validates :provider_checked_at, :recorded_at, presence: true
  validate :coverage_and_count

  private

  def coverage_and_count
    expected = requested_state == 'open' ? 'first_page_only' : 'first_provider_filter_page_only'
    errors.add(:coverage, :invalid) unless coverage == expected
    errors.add(:item_count, :invalid) if item_count && provider_page_listed_count && item_count > provider_page_listed_count
    errors.add(:provider_page_full, :invalid) unless provider_page_full == (provider_page_listed_count == 10)
    errors.add(:item_count, :invalid) if requested_state == 'open' && item_count != provider_page_listed_count
  end
end
