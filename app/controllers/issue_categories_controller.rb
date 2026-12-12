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

require 'digest'

class IssueCategoriesController < ApplicationController
  self.model_object = IssueCategory

  menu_item :settings
  before_action :find_model_object, :except => [:index, :new, :create]
  before_action :find_project_from_association, :except => [:index, :new, :create]
  before_action :find_project_by_project_id, :only => [:index, :new, :create]
  before_action :authorize
  accept_api_auth :index, :show, :create, :update, :destroy

  def index
    respond_to do |format|
      format.html {redirect_to_settings_in_projects}
      format.api do
        return if python_issue_categories_preflight?

        @categories = @project.issue_categories.to_a
      end
    end
  end

  def show
    return if api_request? && python_issue_category_detail_preflight?

    respond_to do |format|
      format.html {redirect_to_settings_in_projects}
      format.api
    end
  end

  def new
    @category = @project.issue_categories.build
    @category.safe_attributes = params[:issue_category]

    respond_to do |format|
      format.html
      format.js
    end
  end

  def create
    @category = @project.issue_categories.build
    @category.safe_attributes = params[:issue_category]
    if @category.save
      respond_to do |format|
        format.html do
          flash[:notice] = l(:notice_successful_create)
          redirect_to_settings_in_projects
        end
        format.js
        format.api do
          render(:action => 'show', :status => :created,
                 :location => issue_category_path(@category))
        end
      end
    else
      respond_to do |format|
        format.html {render :action => 'new'}
        format.js   {render :action => 'new'}
        format.api  {render_validation_errors(@category)}
      end
    end
  end

  def edit
  end

  def update
    @category.safe_attributes = params[:issue_category]
    if @category.save
      respond_to do |format|
        format.html do
          flash[:notice] = l(:notice_successful_update)
          redirect_to_settings_in_projects
        end
        format.api {render_api_ok}
      end
    else
      respond_to do |format|
        format.html {render :action => 'edit'}
        format.api {render_validation_errors(@category)}
      end
    end
  end

  def destroy
    @issue_count = @category.issues.size
    if @issue_count == 0 || params[:todo] || api_request?
      reassign_to = nil
      if params[:reassign_to_id] && (params[:todo] == 'reassign' || params[:todo].blank?)
        reassign_to = @project.issue_categories.find_by_id(params[:reassign_to_id])
      end
      @category.destroy(reassign_to)
      respond_to do |format|
        format.html {redirect_to_settings_in_projects}
        format.api {render_api_ok}
      end
      return
    end
    @categories = @project.issue_categories - [@category]
  end

  private

  def python_issue_category_detail_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_ISSUE_CATEGORY_DETAIL_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Issue-Category-Detail-Preflight']
    return false unless token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker
    return false unless @category && @project && @category.project_id == @project.id

    user = User.current
    return false unless [@category.id, @project.id, user&.id].all? {|id| id.is_a?(Integer) && id.positive?}
    return false unless request.get? && request.format.json? && request.query_string.empty?
    return false unless request.path == "/issue_categories/#{@category.id}.json" && params[:id].to_s == @category.id.to_s
    return false unless request.content_length.to_i.zero?

    if (body = request.body)
      return false unless body.respond_to?(:pos) && body.respond_to?(:seek) && body.respond_to?(:rewind)

      begin
        position = body.pos
        begin
          body.rewind
          has_body = !body.read(1).to_s.empty?
        ensure
          body.seek(position)
        end
      rescue SystemCallError, IOError
        return false
      end
      return false if has_body
    end
    return false unless user.instance_of?(User) && user.active? && user.admin?
    return false unless request.headers['X-Redmine-API-Key'].present? ||
                        /\A(?:Basic|Bearer) /i.match?(request.authorization.to_s)

    unsupported_headers = %w[If-Match If-None-Match If-Modified-Since If-Unmodified-Since If-Range Range X-Redmine-Nometa]
    return false if unsupported_headers.any? {|name| !request.headers[name].nil?}
    return false unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    return false unless Setting.rest_api_enabled?
    return false unless @project.active? && @project.is_public? && @project.enabled_module('issue_tracking')
    return false unless @category.assigned_to_id.nil?
    return false unless @category.name.is_a?(String) && @category.name.valid_encoding?
    return false unless @project.name.is_a?(String) && @project.name.valid_encoding?

    plugin_directories = Redmine::PluginLoader.directories
    return false unless plugin_directories.is_a?(Array) && plugin_directories.empty?
    return false unless Redmine::Plugin.registered_plugins.empty?
    return false unless ActiveSupport::SecurityUtils.secure_compare(token, marker)

    head :no_content,
         'X-Redmine-Python-Issue-Category-Detail-Preflight' => 'approved',
         'X-Redmine-Python-Issue-Category-Detail-Category-ID' => @category.id.to_s,
         'X-Redmine-Python-Issue-Category-Detail-Project-ID' => @project.id.to_s,
         'X-Redmine-Python-Issue-Category-Detail-Admin-ID' => user.id.to_s,
         'X-Redmine-Python-Issue-Category-Detail-Category-Name-SHA256' => Digest::SHA256.hexdigest(@category.name.encode('UTF-8')),
         'X-Redmine-Python-Issue-Category-Detail-Project-Name-SHA256' => Digest::SHA256.hexdigest(@project.name.encode('UTF-8'))
    true
  end

  def python_issue_categories_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_ISSUE_CATEGORIES_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Issue-Categories-Preflight']
    return false unless @project && @project.id.to_s == params[:project_id]
    return false unless request.get? && request.path == "/projects/#{@project.id}/issue_categories.json"
    return false unless request.query_string.empty? && request.headers['X-Redmine-Nometa'].nil?
    return false unless token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker

    plugin_directories = Redmine::PluginLoader.directories
    return false unless plugin_directories.is_a?(Array) && plugin_directories.empty?
    return false unless Redmine::Plugin.registered_plugins.empty?
    return false unless ActiveSupport::SecurityUtils.secure_compare(token, marker)

    head :no_content, 'X-Redmine-Python-Issue-Categories-Preflight' => 'approved'
    true
  end

  def redirect_to_settings_in_projects
    redirect_to settings_project_path(@project, :tab => 'categories')
  end

  # Wrap ApplicationController's find_model_object method to set
  # @category instead of just @issue_category
  def find_model_object
    super
    @category = @object
  end
end
