# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class GitHostChangeRequestDiscoveryItem < ApplicationRecord
  belongs_to :discovery_run, class_name: 'GitHostChangeRequestDiscoveryRun', inverse_of: :items

  validates :ordinal, numericality: {only_integer: true, greater_than_or_equal_to: 0, less_than: 20}
  validates :number, numericality: {only_integer: true, greater_than: 0, less_than_or_equal_to: 2**63 - 1}
  validates :journal_event_present, inclusion: {in: [true, false]}
  validate :ordinal_in_run

  private

  def ordinal_in_run
    return unless discovery_run && ordinal

    total = discovery_run.provider_page_listed_count.to_i + discovery_run.second_page_listed_count.to_i
    errors.add(:ordinal, :invalid) unless ordinal < total
  end
end
