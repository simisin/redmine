# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class ProjectBacklogsController < ApplicationController
  ISSUE_LIMIT = 100

  menu_item :issues
  before_action :find_project_by_project_id
  before_action :authorize

  def show
    visible_issues = @project.issues.visible(User.current)
    assigned_issue_ids = IssueSprintAssignment.joins(:project_sprint).
      where(:project_sprints => {:project_id => @project.id}).select(:issue_id)
    open_status_ids = IssueStatus.where(:is_closed => false).select(:id)
    visible_work = visible_issues.where(:status_id => open_status_ids).
      or(visible_issues.where(:id => assigned_issue_ids))

    @issue_count = visible_work.count
    @issues = visible_work.order(:id => :desc).limit(ISSUE_LIMIT).preload(:author, :project, :status).to_a
    @sprints = ProjectSprint.where(:project_id => @project.id).order(:starts_on, :id).to_a
    @assignable_sprints = @sprints.reject {|sprint| sprint.state == 'closed'}
    @assignable_sprint_ids = @assignable_sprints.map(&:id)

    @assignments = IssueSprintAssignment.joins(:project_sprint).
      where(:issue_id => @issues.map(&:id), :project_sprints => {:project_id => @project.id}).
      index_by(&:issue_id)
    @issues_by_sprint = @issues.group_by {|issue| @assignments[issue.id]&.project_sprint_id}

    @sprint_issue_counts = IssueSprintAssignment.joins(:project_sprint).
      where(:project_sprints => {:project_id => @project.id}, :issue_id => visible_work.select(:id)).
      group(:project_sprint_id).count
    @backlog_count = @issue_count - @sprint_issue_counts.values.sum
  end
end
