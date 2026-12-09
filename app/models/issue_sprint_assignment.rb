# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class IssueSprintAssignment < ApplicationRecord
  belongs_to :issue
  belongs_to :project_sprint

  validates :issue_id, :uniqueness => true
  validate :sprint_matches_issue_project

  private

  def sprint_matches_issue_project
    if issue && project_sprint && issue.project_id != project_sprint.project_id
      errors.add(:project_sprint, :invalid)
    end
  end
end
