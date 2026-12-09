# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class IssueBoardLimit < ApplicationRecord
  MAXIMUM_ISSUES = 10_000
  CapacityExceeded = Class.new(StandardError)
  UnsupportedIsolation = Class.new(StandardError)

  def self.with_capacity_for(issue, raise_on_failure: false)
    return yield unless issue.new_record? || issue.will_save_change_to_status_id? || issue.will_save_change_to_project_id?
    return yield if issue.project_id.nil? || issue.status_id.nil?
    if connection.adapter_name == 'PostgreSQL' && connection.select_value('SHOW transaction_isolation') != 'read committed'
      raise UnsupportedIsolation
    end

    destination = {:project_id => issue.project_id, :status_id => issue.status_id}
    selector = where(:project_id => destination[:project_id], :issue_status_id => destination[:status_id])
    Project.find(issue.project_id).with_lock(:requires_new => true) do
      limit = selector.lock(true).first
      if limit
        occupied = Issue.where(destination).
          where.not(:id => issue.id).limit(limit.maximum_issues).lock(true).pluck(:id).size
        raise CapacityExceeded if occupied >= limit.maximum_issues
      end
      saved = yield
      if saved && limit
        occupied = Issue.where(destination).limit(limit.maximum_issues + 1).lock(true).pluck(:id).size
        raise CapacityExceeded if occupied > limit.maximum_issues
      end
      saved
    end
  rescue CapacityExceeded
    issue.errors.add(:status, I18n.t(:error_kanban_wip_limit_reached))
    raise ActiveRecord::RecordInvalid.new(issue) if raise_on_failure

    false
  rescue UnsupportedIsolation
    issue.errors.add(:base, I18n.t(:error_kanban_wip_isolation_unsupported))
    raise ActiveRecord::RecordInvalid.new(issue) if raise_on_failure

    false
  end

  belongs_to :project
  belongs_to :issue_status

  validates :issue_status_id, :uniqueness => {:scope => :project_id}
  validates :maximum_issues,
            :numericality => {:only_integer => true, :greater_than => 0,
                              :less_than_or_equal_to => MAXIMUM_ISSUES}
end
