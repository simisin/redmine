# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../test_helper'

class IssueSprintAssignmentTest < ActiveSupport::TestCase
  def test_rejects_cross_project_assignment_and_duplicate_issue
    sprint = ProjectSprint.create!(:project_id => 1, :name => 'Sprint A',
                                   :starts_on => Date.current, :ends_on => Date.current + 14)
    IssueSprintAssignment.create!(:issue_id => 1, :project_sprint => sprint)

    duplicate = IssueSprintAssignment.new(:issue_id => 1, :project_sprint => sprint)
    assert_not duplicate.valid?

    cross_project = IssueSprintAssignment.new(:issue_id => 4, :project_sprint => sprint)
    assert_not cross_project.valid?
  end

  def test_project_move_clears_sprint_assignment
    sprint = ProjectSprint.create!(:project_id => 1, :name => 'Sprint A',
                                   :starts_on => Date.current, :ends_on => Date.current + 14)
    IssueSprintAssignment.create!(:issue_id => 1, :project_sprint => sprint)

    issue = Issue.find(1)
    issue.project = Project.find(2)
    assert issue.save

    assert_nil IssueSprintAssignment.find_by(:issue_id => 1)
    assert_equal 2, issue.reload.project_id
  end
end
