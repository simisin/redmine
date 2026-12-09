# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class IssueBoardsController < ApplicationController
  ISSUE_LIMIT = 100

  menu_item :issues
  before_action :find_project_by_project_id
  before_action :authorize

  def show
    visible_issues = @project.issues.visible(User.current)
    @wip_issue_counts = visible_issues.group(:status_id).count
    @sprints = ProjectSprint.where(:project_id => @project.id).order(:starts_on, :id).to_a
    board_issues = issues_for_selected_sprint(visible_issues)
    return if performed?

    @status_issue_counts = @selected_sprint == '' ? @wip_issue_counts : board_issues.group(:status_id).count
    @issue_count = @status_issue_counts.values.sum
    @issues = board_issues.order(:id => :desc).limit(ISSUE_LIMIT).to_a
    @issues_by_status = @issues.group_by(&:status_id)
    @status_limits = IssueBoardLimit.where(:project_id => @project.id).pluck(:issue_status_id, :maximum_issues).to_h
    @statuses = IssueStatus.sorted.to_a
  end

  private

  def issues_for_selected_sprint(visible_issues)
    selected = params[:sprint]
    case selected
    when nil, ''
      @selected_sprint = ''
      visible_issues
    when 'unassigned'
      @selected_sprint = selected
      assigned_ids = IssueSprintAssignment.joins(:project_sprint).
        where(:project_sprints => {:project_id => @project.id}).select(:issue_id)
      visible_issues.where.not(:id => assigned_ids)
    when String
      unless /\A[1-9]\d{0,18}\z/.match?(selected)
        render_404
        return
      end

      sprint = @sprints.find {|item| item.id == selected.to_i}
      unless sprint
        render_404
        return
      end

      @selected_sprint = selected
      assigned_ids = IssueSprintAssignment.where(:project_sprint_id => sprint.id).select(:issue_id)
      visible_issues.where(:id => assigned_ids)
    else
      render_404
      nil
    end
  end
end
