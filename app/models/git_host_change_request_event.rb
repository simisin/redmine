# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class GitHostChangeRequestEvent < ApplicationRecord
  STATES = %w[open merged closed].freeze
  ACTIONS = %w[opened updated merged closed].freeze

  belongs_to :git_host_connection
  belongs_to :git_host_delivery

  before_validation :capture_latest_signal_at, on: :create

  validates :number, numericality: {only_integer: true, greater_than: 0}
  validates :title, presence: true, length: {maximum: 255}
  validates :state, inclusion: {in: STATES}
  validates :action, inclusion: {in: ACTIONS}
  validates :url, presence: true, length: {maximum: 2048}
  validates :event_at, presence: true
  validates :latest_signal_at, presence: true, on: :create
  validate :same_connection_as_delivery

  private

  def capture_latest_signal_at
    return unless event_at && git_host_delivery&.received_at

    self.latest_signal_at = [event_at, git_host_delivery.received_at].max
  end

  def same_connection_as_delivery
    return unless git_host_connection && git_host_delivery

    errors.add(:git_host_delivery, :invalid) unless git_host_delivery.git_host_connection_id == git_host_connection_id
  end
end
