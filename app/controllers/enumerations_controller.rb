# frozen_string_literal: true

# Redmine - project management software
# Copyright (C) 2006-  Jean-Philippe Lang
#
# This program is free software; you can redistribute it and/or
# modify it under the terms of the GNU General Public License
# as published by the Free Software Foundation; either version 2
# of the License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program; if not, write to the Free Software
# Foundation, Inc., 51 Franklin Street, Fifth Floor, Boston, MA  02110-1301, USA.

class EnumerationsController < ApplicationController
  layout 'admin'
  self.main_menu = false

  before_action :require_admin, :except => :index
  before_action :require_admin_or_api_request, :only => :index
  before_action :build_new_enumeration, :only => [:new, :create]
  before_action :find_enumeration, :only => [:edit, :update, :destroy]
  accept_api_auth :index

  helper :custom_fields

  def index
    respond_to do |format|
      format.html
      format.api do
        @klass = Enumeration.get_subclass(params[:type])
        if @klass
          return if python_issue_priorities_preflight?
          return if python_time_entry_activities_preflight?
          return if python_document_categories_preflight?

          @enumerations = @klass.shared.sorted.to_a
        else
          render_404
        end
      end
    end
  end

  def new
  end

  def create
    if request.post? && @enumeration.save
      flash[:notice] = l(:notice_successful_create)
      redirect_to enumerations_path
    else
      render :action => 'new'
    end
  end

  def edit
  end

  def update
    if @enumeration.update(enumeration_params)
      respond_to do |format|
        format.html do
          flash[:notice] = l(:notice_successful_update)
          redirect_to enumerations_path
        end
        format.js {head :ok}
      end
    else
      respond_to do |format|
        format.html {render :action => 'edit'}
        format.js {head :unprocessable_content}
      end
    end
  end

  def destroy
    if !@enumeration.in_use?
      # No associated objects
      @enumeration.destroy
      redirect_to enumerations_path
      return
    elsif params[:reassign_to_id].present? && (reassign_to = @enumeration.class.find_by_id(params[:reassign_to_id].to_i))
      @enumeration.destroy(reassign_to)
      redirect_to enumerations_path
      return
    end
    @enumerations = @enumeration.class.system.to_a - [@enumeration]
  end

  private

  def python_issue_priorities_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_ISSUE_PRIORITIES_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Issue-Priorities-Preflight']
    return false unless @klass == IssuePriority
    return false unless request.get? && request.path == '/enumerations/issue_priorities.json' && request.query_string.empty?
    return false unless token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker

    plugin_directories = Redmine::PluginLoader.directories
    return false unless plugin_directories.is_a?(Array) && plugin_directories.empty?
    return false unless Redmine::Plugin.registered_plugins.empty?
    return false if IssuePriorityCustomField.exists?
    return false unless ActiveSupport::SecurityUtils.secure_compare(token, marker)

    head :no_content, 'X-Redmine-Python-Issue-Priorities-Preflight' => 'approved'
    true
  end

  def python_time_entry_activities_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_TIME_ENTRY_ACTIVITIES_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Time-Entry-Activities-Preflight']
    return false unless @klass == TimeEntryActivity
    return false unless request.get? && request.path == '/enumerations/time_entry_activities.json' && request.query_string.empty?
    return false unless token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker

    plugin_directories = Redmine::PluginLoader.directories
    return false unless plugin_directories.is_a?(Array) && plugin_directories.empty?
    return false unless Redmine::Plugin.registered_plugins.empty?
    return false if TimeEntryActivityCustomField.exists?
    return false unless ActiveSupport::SecurityUtils.secure_compare(token, marker)

    head :no_content, 'X-Redmine-Python-Time-Entry-Activities-Preflight' => 'approved'
    true
  end

  def python_document_categories_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_DOCUMENT_CATEGORIES_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Document-Categories-Preflight']
    return false unless @klass == DocumentCategory
    return false unless request.get? && request.path == '/enumerations/document_categories.json' && request.query_string.empty?
    return false unless token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker

    plugin_directories = Redmine::PluginLoader.directories
    return false unless plugin_directories.is_a?(Array) && plugin_directories.empty?
    return false unless Redmine::Plugin.registered_plugins.empty?
    return false if DocumentCategoryCustomField.exists?
    return false unless ActiveSupport::SecurityUtils.secure_compare(token, marker)

    head :no_content, 'X-Redmine-Python-Document-Categories-Preflight' => 'approved'
    true
  end

  def build_new_enumeration
    class_name = params[:enumeration] && params[:enumeration][:type] || params[:type]
    @enumeration = Enumeration.new_subclass_instance(class_name)
    if @enumeration
      @enumeration.attributes = enumeration_params || {}
    else
      render_404
    end
  end

  def find_enumeration
    @enumeration = Enumeration.find(params[:id])
  rescue ActiveRecord::RecordNotFound
    render_404
  end

  def enumeration_params
    # can't require enumeration on #new action
    cf_ids = @enumeration.available_custom_fields.map {|c| c.multiple? ? {c.id.to_s => []} : c.id.to_s}
    params.permit(:enumeration => [:name, :active, :is_default, :position, {:custom_field_values => cf_ids}])[:enumeration]
  end
end
