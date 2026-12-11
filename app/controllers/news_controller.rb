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

class NewsController < ApplicationController
  self.model_object = News

  default_search_scope :news
  before_action :find_model_object, :except => [:new, :create, :index]
  before_action :find_project_from_association, :except => [:new, :create, :index]
  before_action :find_project_by_project_id, :only => :create
  before_action :authorize, :except => [:index, :new]
  before_action :find_optional_project, :only => [:index, :new]
  accept_atom_auth :index
  accept_api_auth :index, :show, :create, :update, :destroy

  helper :watchers
  helper :attachments

  def index
    return if api_request? && python_news_index_preflight?

    case params[:format]
    when 'xml', 'json'
      @offset, @limit = api_offset_and_limit
    else
      @limit =  10
    end

    scope = @project ? @project.news.visible : News.visible

    @news_count = scope.count
    @news_pages = Paginator.new @news_count, @limit, params['page']
    @offset ||= @news_pages.offset
    @newss = scope.includes([:author, :project]).
                      order("#{News.table_name}.created_on DESC").
                      limit(@limit).
                      offset(@offset).
                      to_a
    respond_to do |format|
      format.html do
        @news = News.new # for adding news inline
        render :layout => false if request.xhr?
      end
      format.api
      format.atom do
        render_feed(
          @newss,
          :title =>
            (@project ? @project.name : Setting.app_title) +
              ": #{l(:label_news_plural)}"
        )
      end
    end
  end

  def show
    return if api_request? && python_news_detail_preflight?

    @comments = @news.comments.preload(:commented).to_a
    @comments.reverse! if User.current.wants_comments_in_reverse_order?

    Comment.preload_reaction_details(@comments)
  end

  def new
    raise ::Unauthorized unless User.current.allowed_to?(:manage_news, @project, :global => true)

    @news = News.new(:project => @project, :author => User.current)
  end

  def create
    @news = News.new(:project => @project, :author => User.current)
    @news.safe_attributes = params[:news]
    @news.save_attachments(params[:attachments] || (params[:news] && params[:news][:uploads]))
    if @news.save
      respond_to do |format|
        format.html do
          render_attachment_warning_if_needed(@news)
          flash[:notice] = l(:notice_successful_create)
          redirect_to params[:cross_project] ? news_index_path : project_news_index_path(@project)
        end
        format.api  {render_api_ok}
      end
    else
      respond_to do |format|
        format.html {render :action => 'new'}
        format.api  {render_validation_errors(@news)}
      end
    end
  end

  def edit
  end

  def update
    @news.safe_attributes = params[:news]
    @news.save_attachments(params[:attachments] || (params[:news] && params[:news][:uploads]))
    if @news.save
      respond_to do |format|
        format.html do
          render_attachment_warning_if_needed(@news)
          flash[:notice] = l(:notice_successful_update)
          redirect_to news_path(@news)
        end
        format.api  {render_api_ok}
      end
    else
      respond_to do |format|
        format.html {render :action => 'edit'}
        format.api  {render_validation_errors(@news)}
      end
    end
  end

  def destroy
    @news.destroy
    respond_to do |format|
      format.html do
        flash[:notice] = l(:notice_successful_delete)
        redirect_to project_news_index_path(@project)
      end
      format.api  {render_api_ok}
    end
  end

  private

  def python_news_index_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_NEWS_INDEX_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-News-Index-Preflight']
    user = User.current
    return false unless @project && @project.id.is_a?(Integer) && @project.id.positive?
    return false unless request.get? && request.format.json? && request.query_string.empty?
    return false unless request.path == "/projects/#{@project.id}/news.json" && params[:project_id].to_s == @project.id.to_s
    return false unless user.instance_of?(AnonymousUser) && user.id.is_a?(Integer) && user.id.positive?

    unsupported_headers = %w[If-Match If-None-Match If-Modified-Since If-Unmodified-Since If-Range Range X-Redmine-Nometa]
    return false if unsupported_headers.any? {|name| !request.headers[name].nil?}
    return false unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    return false unless Setting.rest_api_enabled? && !Setting.login_required? && Setting.user_format == :firstname_lastname
    return false unless ENV['TZ'] == 'UTC' && Time.now.getlocal.utc_offset.zero?
    return false unless @project.active? && @project.is_public? && @project.enabled_module('news')

    group_ids = GroupAnonymous.unscoped.where(:type => 'GroupAnonymous').limit(2).pluck(:id)
    roles = Role.unscoped.where(:builtin => Role::BUILTIN_ANONYMOUS).limit(2).to_a
    return false unless group_ids.one? && roles.one?

    group_id, role = group_ids.first, roles.first
    return false unless group_id.is_a?(Integer) && group_id.positive? && role.id.is_a?(Integer) && role.id.positive?
    return false if Member.where(:project_id => @project.id, :user_id => [user.id, group_id]).exists?
    return false unless user.allowed_to?(:view_news, @project) && role.allowed_to?(:view_news)

    raw_permissions = role.read_attribute_before_type_cast(:permissions)
    return false unless raw_permissions.is_a?(String)
    return false unless token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker

    plugin_directories = Redmine::PluginLoader.directories
    return false unless plugin_directories.is_a?(Array) && plugin_directories.empty?
    return false unless Redmine::Plugin.registered_plugins.empty?
    return false unless ActiveSupport::SecurityUtils.secure_compare(token, marker)

    head :no_content,
         'X-Redmine-Python-News-Index-Preflight' => 'approved',
         'X-Redmine-Python-News-Index-Project-ID' => @project.id.to_s,
         'X-Redmine-Python-News-Index-Anonymous-ID' => user.id.to_s,
         'X-Redmine-Python-News-Index-Group-ID' => group_id.to_s,
         'X-Redmine-Python-News-Index-Role-ID' => role.id.to_s,
         'X-Redmine-Python-News-Index-Role-Digest' => Digest::SHA256.hexdigest(raw_permissions)
    true
  end

  def python_news_detail_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_NEWS_DETAIL_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-News-Detail-Preflight']
    return false unless @news && @project && @news.id.is_a?(Integer) && @news.id.positive?
    return false unless request.get? && request.format.json? && request.query_string.empty?
    return false unless request.path == "/news/#{@news.id}.json" && params[:id].to_s == @news.id.to_s
    return false unless @news.project_id == @project.id && @news.author.instance_of?(User)
    return false unless @news.author_id == @news.author.id && @news.author_id.is_a?(Integer) && @news.author_id.positive?

    unsupported_headers = %w[If-Match If-None-Match If-Modified-Since If-Unmodified-Since If-Range Range X-Redmine-Nometa]
    return false if unsupported_headers.any? {|name| !request.headers[name].nil?}
    return false unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    return false unless Setting.rest_api_enabled? && Setting.user_format == :firstname_lastname
    return false unless ENV['TZ'] == 'UTC' && Time.now.getlocal.utc_offset.zero?
    return false unless @project.active? && @project.is_public? && @project.enabled_module('news')
    return false unless token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker

    plugin_directories = Redmine::PluginLoader.directories
    return false unless plugin_directories.is_a?(Array) && plugin_directories.empty?
    return false unless Redmine::Plugin.registered_plugins.empty?
    return false unless ActiveSupport::SecurityUtils.secure_compare(token, marker)

    head :no_content,
         'X-Redmine-Python-News-Detail-Preflight' => 'approved',
         'X-Redmine-Python-News-Detail-Project-ID' => @project.id.to_s,
         'X-Redmine-Python-News-Detail-Author-ID' => @news.author_id.to_s
    true
  end
end
