# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class ProjectSprintEvent < ApplicationRecord
  EVENT_TYPES = %w(created edited started closed reopened).freeze

  belongs_to :project_sprint
  belongs_to :actor, :class_name => 'User', :optional => true

  validates :event_type, :inclusion => {:in => EVENT_TYPES}
  validates :actor_login, :changes_json, :presence => true

  def readonly?
    persisted? || super
  end

  def recorded_changes
    JSON.parse(changes_json)
  end
end
