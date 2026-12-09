# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class ProjectSprint < ApplicationRecord
  STATES = %w(planned active closed).freeze

  belongs_to :project
  has_many :issue_sprint_assignments, :dependent => :destroy
  has_many :project_sprint_events, :dependent => :restrict_with_error

  before_validation :normalize_name

  validates :name, :presence => true, :length => {:maximum => 100},
                   :uniqueness => {:scope => :project_id, :case_sensitive => false}
  validates :starts_on, :ends_on, :presence => true
  validates :state, :inclusion => {:in => STATES}
  validate :ends_on_follows_starts_on

  def audit_snapshot
    {'name' => name, 'starts_on' => starts_on&.iso8601,
     'ends_on' => ends_on&.iso8601, 'state' => state}
  end

  def record_event!(event_type, actor, before_snapshot)
    after_snapshot = audit_snapshot
    changes = after_snapshot.each_with_object({}) do |(field, value), result|
      old_value = before_snapshot[field]
      result[field] = [old_value, value] unless old_value == value
    end

    project_sprint_events.create!(:event_type => event_type, :actor => actor,
                                  :actor_login => actor.login, :changes_json => JSON.generate(changes))
  end

  private

  def normalize_name
    self.name = name.to_s.strip
  end

  def ends_on_follows_starts_on
    errors.add(:ends_on, :invalid) if starts_on && ends_on && ends_on < starts_on
  end
end
