# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class IssueBoardLimitsController < ApplicationController
  menu_item :issues
  before_action :find_project_by_project_id
  before_action :authorize
  before_action :require_issue_board_access
  before_action :find_status, :only => :update

  def edit
    load_limits
  end

  def update
    unless params[:maximum_issues].is_a?(String)
      head :bad_request
      return
    end

    value = params[:maximum_issues].strip
    if value.empty?
      @project.with_lock do
        IssueBoardLimit.where(:project_id => @project.id, :issue_status_id => @status.id).delete_all
      end
    elsif /\A[1-9]\d{0,4}\z/.match?(value) && value.to_i <= IssueBoardLimit::MAXIMUM_ISSUES
      @project.with_lock do
        limit = IssueBoardLimit.find_or_initialize_by(:project_id => @project.id, :issue_status_id => @status.id)
        limit.maximum_issues = value.to_i
        limit.save!
      end
    else
      @submitted_status_id = @status.id
      @submitted_value = params[:maximum_issues]
      @limit_error = l(:error_kanban_wip_limit_invalid)
      load_limits
      render :edit, :status => :unprocessable_content
      return
    end

    redirect_to project_issue_board_limits_path(@project), :notice => l(:notice_successful_update)
  end

  private

  def require_issue_board_access
    render_403 unless @project.module_enabled?(:issue_tracking) && User.current.allowed_to?(:view_issues, @project)
  end

  def find_status
    unless /\A[1-9]\d*\z/.match?(params[:status_id].to_s)
      render_404
      return
    end

    @status = IssueStatus.find(params[:status_id])
  rescue ActiveRecord::RecordNotFound
    render_404
  end

  def load_limits
    @statuses = IssueStatus.sorted.to_a
    @limits = IssueBoardLimit.where(:project_id => @project.id).index_by(&:issue_status_id)
  end
end
