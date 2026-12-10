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

class GroupsController < ApplicationController
  layout 'admin'
  self.main_menu = false

  before_action :require_admin, :except => [:show]
  before_action :find_group, :except => [:index, :new, :create]
  accept_api_auth :index, :show, :create, :update, :destroy, :add_users, :remove_users, :remove_user

  require_sudo_mode :add_users, :remove_users, :remove_user, :create, :update, :destroy, :edit_membership, :destroy_membership

  helper :custom_fields
  helper :principal_memberships

  def index
    return if python_groups_preflight?

    respond_to do |format|
      format.html do
        scope = Group.sorted
        scope = scope.like(params[:name]) if params[:name].present?

        @group_count = scope.count
        @group_pages = Paginator.new @group_count, per_page_option, params['page']
        @groups = scope.limit(@group_pages.per_page).offset(@group_pages.offset).to_a
        @user_count_by_group_id = user_count_by_group_id
      end
      format.api do
        scope = Group.sorted
        scope = scope.givable unless params[:builtin] == '1'
        @groups = scope.to_a
      end
    end
  end

  def show
    respond_to do |format|
      format.html do
        render :layout => 'base'
      end
      format.api do
        return if python_group_detail_preflight?
      end
    end
  end

  def new
    @group = Group.new
  end

  def create
    @group = Group.new
    @group.safe_attributes = params[:group]

    respond_to do |format|
      if @group.save
        format.html do
          flash[:notice] = l(:notice_successful_create)
          redirect_to(params[:continue] ? new_group_path : groups_path)
        end
        format.api do
          render(:action => 'show', :status => :created,
                 :location => group_url(@group))
        end
      else
        format.html {render :action => "new"}
        format.api  {render_validation_errors(@group)}
      end
    end
  end

  def edit
  end

  def update
    @group.safe_attributes = params[:group]

    respond_to do |format|
      if @group.save
        flash[:notice] = l(:notice_successful_update)
        format.html {redirect_to_referer_or(groups_path)}
        format.api  {render_api_ok}
      else
        format.html {render :action => "edit"}
        format.api  {render_validation_errors(@group)}
      end
    end
  end

  def destroy
    @group.destroy

    respond_to do |format|
      format.html {redirect_to_referer_or(groups_path)}
      format.api  {render_api_ok}
    end
  end

  def new_users
  end

  def add_users
    @users = User.not_in_group(@group).where(:id => (params[:user_id] || params[:user_ids])).to_a
    @group.users << @users
    respond_to do |format|
      format.html do
        flash[:notice] = l(:notice_successful_update)
        redirect_back_or_default edit_group_path(@group, :tab => 'users')
      end
      format.js
      format.api do
        if @users.any?
          render_api_ok
        else
          render_api_errors "#{l(:label_user)} #{l('activerecord.errors.messages.invalid')}"
        end
      end
    end
  end

  def remove_users
    @users = @group.users.where(:id => (params[:user_id] || params[:user_ids])).to_a

    if @users.empty?
      render_404
      return
    end

    if request.delete? && (api_request? || params[:confirm] == I18n.t(:general_text_Yes))
      @group.users.delete(@users)
      respond_to do |format|
        format.html do
          flash[:notice] = l(:notice_successful_delete)
          redirect_back_or_default edit_group_path(@group, :tab => 'users')
        end
        format.api {render_api_ok}
      end
    end
  end

  def remove_user
    Rails.application.deprecators[:redmine].warn "GroupsController#remove_user is deprecated and will be removed in Redmine 8.0. Please use #remove_users instead."
    remove_users
  end

  def autocomplete_for_user
    respond_to do |format|
      format.js
    end
  end

  private

  def python_groups_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_GROUPS_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Groups-Preflight']
    return false unless request.get? && request.path == '/groups.json' && request.query_string.empty?
    return false unless request.format.json? && token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker

    plugin_directories = Redmine::PluginLoader.directories
    return false unless plugin_directories.is_a?(Array) && plugin_directories.empty?
    return false unless Redmine::Plugin.registered_plugins.empty?
    return false if GroupCustomField.exists?
    return false unless ActiveSupport::SecurityUtils.secure_compare(token, marker)

    head :no_content, 'X-Redmine-Python-Groups-Preflight' => 'approved'
    true
  end

  def python_group_detail_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_GROUP_DETAIL_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Group-Detail-Preflight']
    return false unless request.get? && request.format.json? && request.query_string.empty?
    return false unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    return false unless Setting.rest_api_enabled? && User.current.admin?
    return false unless @group.instance_of?(Group) && @group.type == 'Group'
    return false unless request.path == "/groups/#{@group.id}.json" && params[:id].to_s == @group.id.to_s
    return false unless token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker

    plugin_directories = Redmine::PluginLoader.directories
    return false unless plugin_directories.is_a?(Array) && plugin_directories.empty?
    return false unless Redmine::Plugin.registered_plugins.empty?
    return false if GroupCustomField.exists?
    return false unless ActiveSupport::SecurityUtils.secure_compare(token, marker)

    head :no_content, 'X-Redmine-Python-Group-Detail-Preflight' => 'approved'
    true
  end

  def find_group
    @group = Group.visible.find(params[:id])
  rescue ActiveRecord::RecordNotFound
    render_404
  end

  def user_count_by_group_id
    User.joins(:groups).group(:group_id).count.transform_keys(&:to_i)
  end
end
