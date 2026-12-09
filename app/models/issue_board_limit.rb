# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class IssueBoardLimit < ApplicationRecord
  MAXIMUM_ISSUES = 10_000

  belongs_to :project
  belongs_to :issue_status

  validates :issue_status_id, :uniqueness => {:scope => :project_id}
  validates :maximum_issues,
            :numericality => {:only_integer => true, :greater_than => 0,
                              :less_than_or_equal_to => MAXIMUM_ISSUES}
end
