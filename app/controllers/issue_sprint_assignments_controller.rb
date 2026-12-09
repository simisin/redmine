# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class IssueSprintAssignmentsController < ApplicationController
  menu_item :issues
  before_action :find_project_by_project_id
  before_action :authorize
  before_action :find_editable_issue

  def update
    unless params[:project_sprint_id].is_a?(String)
      head :bad_request
      return
    end

    sprint_id = params[:project_sprint_id].strip
    unless sprint_id.empty? || /\A[1-9]\d*\z/.match?(sprint_id)
      head :bad_request
      return
    end

    result = @issue.with_lock do
      if @issue.project_id != @project.id || !@issue.visible?(User.current)
        :not_found
      elsif @issue.closed? || !@issue.attributes_editable?(User.current)
        :forbidden
      else
        assignment = IssueSprintAssignment.find_by(:issue_id => @issue.id)
        target_id = sprint_id.empty? ? nil : sprint_id.to_i
        sprint_ids = [assignment&.project_sprint_id, target_id].compact.uniq
        locked_sprints = ProjectSprint.where(:project_id => @project.id, :id => sprint_ids).
          order(:id).lock(true).to_a.index_by(&:id)

        if locked_sprints.size != sprint_ids.size
          :not_found
        elsif locked_sprints.values.any? {|sprint| sprint.state == 'closed'}
          :forbidden
        elsif target_id.nil?
          assignment&.destroy!
          :updated
        else
          assignment ||= IssueSprintAssignment.new(:issue_id => @issue.id)
          assignment.project_sprint = locked_sprints.fetch(target_id)
          assignment.save!
          :updated
        end
      end
    end

    case result
    when :not_found then render_404
    when :forbidden then render_403
    else redirect_to project_scrum_backlog_path(@project), :notice => l(:notice_successful_update)
    end
  end

  private

  def find_editable_issue
    unless /\A[1-9]\d*\z/.match?(params[:issue_id].to_s)
      render_404
      return
    end

    @issue = @project.issues.visible(User.current).find(params[:issue_id])
    render_403 if @issue.closed? || !@issue.attributes_editable?(User.current)
  rescue ActiveRecord::RecordNotFound
    render_404
  end
end
