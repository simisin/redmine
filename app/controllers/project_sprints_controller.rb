# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class ProjectSprintsController < ApplicationController
  menu_item :issues
  before_action :find_project_by_project_id
  before_action :authorize
  before_action :require_issue_tracking_and_view_permission
  before_action :find_sprint, :only => [:show, :edit, :update, :start, :close, :reopen]

  def new
    @sprint = ProjectSprint.new(:project => @project)
  end

  def create
    unless params[:project_sprint].is_a?(ActionController::Parameters)
      head :bad_request
      return
    end

    @sprint = ProjectSprint.new(params.require(:project_sprint).permit(:name, :starts_on, :ends_on))
    @sprint.project = @project

    created = @project.with_lock do
      if @sprint.save
        @sprint.record_event!('created', User.current, {})
        true
      else
        false
      end
    end

    if created
      redirect_to project_scrum_backlog_path(@project), :notice => l(:notice_successful_create)
    else
      render :new, :status => :unprocessable_content
    end
  end

  def show
    events = ProjectSprintEvent.where(:project_sprint_id => @sprint.id)
    @event_count = events.count
    @events = events.order(:id => :desc).limit(100).to_a
  end

  def edit
    render_403 if @sprint.state == 'closed'
  end

  def update
    unless params[:project_sprint].is_a?(ActionController::Parameters)
      head :bad_request
      return
    end

    attributes = params.require(:project_sprint).permit(:name, :starts_on, :ends_on)
    result = @project.with_lock do
      @sprint.with_lock do
        if @sprint.project_id != @project.id
          :not_found
        elsif @sprint.state == 'closed'
          :forbidden
        else
          previous = @sprint.audit_snapshot
          @sprint.assign_attributes(attributes)
          if @sprint.save
            @sprint.record_event!('edited', User.current, previous) if previous != @sprint.audit_snapshot
            :updated
          else
            :invalid
          end
        end
      end
    end

    case result
    when :not_found then render_404
    when :forbidden then render_403
    when :invalid then render :edit, :status => :unprocessable_content
    else redirect_to project_sprint_path(@project, @sprint), :notice => l(:notice_successful_update)
    end
  end

  def start
    transition('planned', 'active', 'started')
  end

  def close
    transition('active', 'closed', 'closed')
  end

  def reopen
    transition('closed', 'active', 'reopened')
  end

  private

  def find_sprint
    unless /\A[1-9]\d*\z/.match?(params[:id].to_s)
      render_404
      return
    end

    @sprint = ProjectSprint.find_by!(:project_id => @project.id, :id => params[:id])
  rescue ActiveRecord::RecordNotFound
    render_404
  end

  def transition(expected_state, next_state, event_type)
    result = @sprint.with_lock do
      if @sprint.project_id != @project.id
        :not_found
      elsif @sprint.state == expected_state
        previous = @sprint.audit_snapshot
        @sprint.update!(:state => next_state)
        @sprint.record_event!(event_type, User.current, previous)
        :updated
      else
        :conflict
      end
    end

    if result == :updated
      redirect_to project_sprint_path(@project, @sprint), :notice => l(:notice_successful_update)
    elsif result == :not_found
      render_404
    else
      render_error :status => 409, :message => l(:error_scrum_invalid_transition)
    end
  end

  def require_issue_tracking_and_view_permission
    render_403 unless @project.module_enabled?(:issue_tracking) && User.current.allowed_to?(:view_issues, @project)
  end
end
