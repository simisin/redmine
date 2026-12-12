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

class ProjectsController < ApplicationController
  PYTHON_PROJECTS_INDEX_ROLE_BYTES = 16_384

  prepend_before_action :guard_python_projects_index_builtins
  prepend_around_action :track_python_projects_index_sql
  menu_item :overview
  menu_item :settings, :only => :settings
  menu_item :projects, :only => [:index, :new, :copy, :create]

  before_action :find_project,
                :except => [:index, :autocomplete, :list, :new, :create, :copy, :bulk_destroy]
  before_action :authorize,
                :except => [:index, :autocomplete, :list, :new, :create, :copy,
                            :archive, :unarchive,
                            :destroy, :bulk_destroy]
  before_action :authorize_global, :only => [:new, :create]
  before_action :require_admin, :only => [:copy, :archive, :unarchive, :bulk_destroy]
  accept_atom_auth :index
  accept_api_auth :index, :show, :create, :update, :destroy, :archive, :unarchive, :close, :reopen
  require_sudo_mode :destroy, :bulk_destroy

  helper :custom_fields
  helper :issues
  helper :queries
  include QueriesHelper
  helper :projects_queries
  include ProjectsQueriesHelper
  helper :repositories
  helper :members
  helper :trackers

  # Lists visible projects
  def index
    # try to redirect to the requested menu item
    if params[:jump] && redirect_to_menu_item(params[:jump])
      return
    end

    retrieve_default_query
    retrieve_project_query

    respond_to do |format|
      format.html do
        # TODO: see what to do with the board view and pagination
        if @query.display_type == 'board'
          @entries = project_scope.to_a
        else
          @entry_count = @query.result_count
          @entry_pages = Paginator.new @entry_count, per_page_option, params['page']
          @entries = project_scope(:offset => @entry_pages.offset, :limit => @entry_pages.per_page).to_a
        end
      end
      format.api do
        @offset, @limit = api_offset_and_limit
        @project_count = @query.result_count
        @projects = project_scope(:offset => @offset, :limit => @limit)
        return if python_projects_index_preflight?
      end
      format.atom do
        projects = project_scope(:order => {:created_on => :desc}, :limit => Setting.feeds_limit.to_i).to_a
        render_feed(projects, :title => "#{Setting.app_title}: #{l(:label_project_latest)}")
      end
      format.csv do
        # Export all entries
        entries = project_scope.to_a
        send_data(query_to_csv(entries, @query, params), :type => 'text/csv; header=present', :filename => 'projects.csv')
      end
    end
  end

  def autocomplete
    respond_to do |format|
      format.js do
        if params[:q].present?
          @projects = Project.visible.like(params[:q]).to_a
        else
          @projects = User.current.projects.to_a
        end
      end
    end
  end

  def new
    @issue_custom_fields = IssueCustomField.sorted.to_a
    @trackers = Tracker.sorted.to_a
    @project = Project.new
    @project.safe_attributes = params[:project]
  end

  def create
    @issue_custom_fields = IssueCustomField.sorted.to_a
    @trackers = Tracker.sorted.to_a
    @project = Project.new
    @project.safe_attributes = params[:project]

    if @project.save
      unless User.current.admin?
        @project.add_default_member(User.current)
      end
      respond_to do |format|
        format.html do
          flash[:notice] = l(:notice_successful_create)
          if params[:continue]
            attrs = {:parent_id => @project.parent_id}.compact
            redirect_to new_project_path(attrs)
          else
            redirect_to settings_project_path(@project)
          end
        end
        format.api do
          render(
            :action => 'show',
            :status => :created,
            :location => url_for(:controller => 'projects',
                                 :action => 'show', :id => @project.id)
          )
        end
      end
    else
      respond_to do |format|
        format.html {render :action => 'new'}
        format.api  {render_validation_errors(@project)}
      end
    end
  end

  def copy
    @issue_custom_fields = IssueCustomField.sorted.to_a
    @trackers = Tracker.sorted.to_a
    @source_project = Project.find(params[:id])
    if request.get?
      @project = Project.copy_from(@source_project)
      @project.identifier = Project.next_identifier if Setting.sequential_project_identifiers?
    else
      Mailer.with_deliveries(params[:notifications] == '1') do
        @project = Project.new
        @project.safe_attributes = params[:project]
        if @project.copy(@source_project, :only => params[:only])
          flash[:notice] = l(:notice_successful_create)
          redirect_to settings_project_path(@project)
        elsif !@project.new_record?
          # Project was created
          # But some objects were not copied due to validation failures
          # (eg. issues from disabled trackers)
          # TODO: inform about that
          redirect_to settings_project_path(@project)
        end
      end
    end
  rescue ActiveRecord::RecordNotFound
    # source_project not found
    render_404
  end

  # Show @project
  def show
    # try to redirect to the requested menu item
    if params[:jump] && redirect_to_project_menu_item(@project, params[:jump])
      return
    end

    respond_to do |format|
      format.html do
        @principals_by_role = @project.principals_by_role
        @subprojects = @project.leaf? ? [] : @project.children.visible.to_a
        @news = @project.news.limit(5).includes(:author, :project).reorder("#{News.table_name}.created_on DESC").to_a
        with_subprojects = Setting.display_subprojects_issues?
        @trackers = @project.rolled_up_trackers(with_subprojects).visible

        cond = @project.project_condition(with_subprojects)

        @open_issues_by_tracker = Issue.visible.open.where(cond).group(:tracker).count
        @total_issues_by_tracker = Issue.visible.where(cond).group(:tracker).count

        if User.current.allowed_to_view_all_time_entries?(@project)
          @total_hours = TimeEntry.visible.where(cond).sum(:hours).to_f
          @total_estimated_hours = Issue.visible.where(cond).sum(:estimated_hours).to_f
        end

        @key = User.current.atom_key
      end
      format.api do
        return if python_project_detail_preflight?
      end
    end
  end

  def settings
    @issue_custom_fields = IssueCustomField.sorted.to_a
    @issue_category ||= IssueCategory.new
    @member ||= @project.members.new
    @trackers = Tracker.sorted.to_a

    @version_status = params[:version_status] || 'open'
    @version_name = params[:version_name]
    @versions = @project.shared_versions.status(@version_status).like(@version_name).sorted
  end

  def edit
  end

  def update
    @project.safe_attributes = params[:project]
    if @project.save
      respond_to do |format|
        format.html do
          flash[:notice] = l(:notice_successful_update)
          redirect_to settings_project_path(@project, params[:tab])
        end
        format.api {render_api_ok}
      end
    else
      respond_to do |format|
        format.html do
          settings
          render :action => 'settings'
        end
        format.api {render_validation_errors(@project)}
      end
    end
  end

  def archive
    unless @project.archive
      error = l(:error_can_not_archive_project)
    end
    respond_to do |format|
      format.html do
        flash[:error] = error if error
        redirect_to_referer_or admin_projects_path(:status => params[:status])
      end
      format.api do
        if error
          render_api_errors error
        else
          render_api_ok
        end
      end
    end
  end

  def unarchive
    unless @project.active?
      @project.unarchive
    end
    respond_to do |format|
      format.html{ redirect_to_referer_or admin_projects_path(:status => params[:status]) }
      format.api{ render_api_ok }
    end
  end

  def bookmark
    jump_box = Redmine::ProjectJumpBox.new User.current
    if request.delete?
      jump_box.delete_project_bookmark @project
    elsif request.post?
      jump_box.bookmark_project @project
    end
    respond_to do |format|
      format.js
      format.html {redirect_to project_path(@project)}
    end
  end

  def close
    @project.close
    respond_to do |format|
      format.html { redirect_to project_path(@project) }
      format.api { render_api_ok }
    end
  end

  def reopen
    @project.reopen
    respond_to do |format|
      format.html { redirect_to project_path(@project) }
      format.api { render_api_ok }
    end
  end

  # Delete @project
  def destroy
    unless @project.deletable?
      deny_access
      return
    end

    @project_to_destroy = @project
    if api_request? || params[:confirm] == @project_to_destroy.identifier
      DestroyProjectJob.schedule(@project_to_destroy)
      flash[:notice] = l(:notice_successful_delete)
      respond_to do |format|
        format.html do
          redirect_to(
            User.current.admin? ? admin_projects_path : projects_path
          )
        end
        format.api  {render_api_ok}
      end
    end
    # hide project in layout
    @project = nil
  end

  # Delete selected projects
  def bulk_destroy
    @projects = Project.where(id: params[:ids]).
      where.not(status: Project::STATUS_SCHEDULED_FOR_DELETION).to_a

    if @projects.empty?
      render_404
      return
    end

    if params[:confirm] == I18n.t(:general_text_Yes)
      DestroyProjectsJob.schedule @projects
      flash[:notice] = l(:notice_successful_delete)
      redirect_to admin_projects_path
    end
  end

  private

  def python_projects_index_marked?
    action_name == 'index' && request.get? && request.path == '/projects.json' &&
      request.headers['X-Redmine-Python-Projects-Index-Preflight'].present?
  end

  def track_python_projects_index_sql
    return yield unless python_projects_index_marked?

    @python_projects_index_sql_wrote = false
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      @python_projects_index_sql_wrote = true unless /\ASELECT\b/i.match?(payload[:sql].to_s.lstrip)
    end
    begin
      yield
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def guard_python_projects_index_builtins
    return unless python_projects_index_marked?

    anonymous = Principal.unscoped.where(type: 'AnonymousUser', lastname: 'Anonymous').
      limit(2).pluck(:id, :status)
    roles = Role.unscoped.where(builtin: Role::BUILTIN_ANONYMOUS).limit(2).pluck(:id)
    groups = Principal.unscoped.where(type: 'GroupAnonymous').limit(2).pluck(:id)
    return unless anonymous.length == 1 && anonymous.first.second == Principal::STATUS_ANONYMOUS &&
                  roles.length == 1 && groups.length == 1

    ids = [anonymous.first.first, roles.first, groups.first]
    return unless ids.all? {|id| id.is_a?(Integer) && id.positive? && id <= 2**63 - 1}
    return if Member.where(user_id: [ids.first, ids.third]).exists?

    @python_projects_index_builtins = ids
  end

  def python_projects_index_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_PROJECTS_INDEX_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Projects-Index-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_PROJECTS_INDEX_OWNER'] == '1'
    return false unless token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String)
    return false unless request.get? && request.format.json? && request.path == '/projects.json' &&
                        request.query_string.empty? && request.content_length.to_i.zero?
    return false if request.authorization.present? || request.headers['Proxy-Authorization'].present? ||
                    request.headers['Cookie'].present? || request.headers['X-Redmine-API-Key'].present? ||
                    request.headers['X-Redmine-Switch-User'].present? ||
                    request.headers['X-Auth-Request-User'].present? || request.headers['X-Remote-User'].present? ||
                    request.headers['Forwarded'].present?

    forwarded_headers = request.headers.env.keys.grep(/\AHTTP_X_FORWARDED_/)
    return false if (forwarded_headers - %w[HTTP_X_FORWARDED_FOR HTTP_X_FORWARDED_HOST
                                            HTTP_X_FORWARDED_PORT HTTP_X_FORWARDED_PROTO]).any?

    unsupported = %w[If-Match If-None-Match If-Modified-Since If-Unmodified-Since If-Range Range X-Redmine-Nometa]
    return false if unsupported.any? {|name| !request.headers[name].nil?}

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
    return false unless @python_projects_index_builtins.is_a?(Array) &&
                        @python_projects_index_builtins.length == 3 && @python_projects_index_sql_wrote == false
    return false unless ActiveSupport::SecurityUtils.secure_compare(token, marker)
    return false unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    return false unless ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero?
    return false unless Setting.rest_api_enabled? && !Setting.login_required?
    return false unless Redmine::PluginLoader.directories.empty? && Redmine::Plugin.registered_plugins.empty?

    anonymous = User.current
    anonymous_id, role_id, group_id = @python_projects_index_builtins
    return false unless anonymous.instance_of?(AnonymousUser) && anonymous.id == anonymous_id &&
                        anonymous.status == Principal::STATUS_ANONYMOUS &&
                        anonymous.builtin_role.id == role_id

    role = Role.find_by(id: role_id, builtin: Role::BUILTIN_ANONYMOUS)
    return false unless role&.allowed_to?(:view_project)
    return false if Member.where(user_id: [anonymous_id, group_id]).exists?
    return false unless @query.instance_of?(ProjectQuery) && @query.new_record? &&
                        @query.filters == {'status' => {operator: '=', values: ['1']}} &&
                        @query.sort_criteria.blank? && @query.group_by.blank?
    return false unless @offset == 0 && @limit == 25 && @project_count.is_a?(Integer) &&
                        @project_count.between?(0, 25)

    @projects = @projects.to_a
    return false unless @projects.length == @project_count
    return false if ProjectCustomField.exists?

    ids = @projects.map(&:id)
    return false unless ids.uniq.length == ids.length &&
                        ids.all? {|id| id.is_a?(Integer) && id.positive? && id <= 2**63 - 1}
    return false unless Project.unscoped.where(status: Project::STATUS_ACTIVE, is_public: true).
                        limit(26).pluck(:id).sort == ids.sort
    return false if CustomValue.where(customized_type: 'Project', customized_id: ids).exists?

    eligible_projects = @projects.all? do |project|
      project.instance_of?(Project) && project.active? && project.is_public? &&
        project.parent_id.nil? && project.lft.is_a?(Integer) && project.lft.positive?
    end
    return false unless eligible_projects

    settings_rows = Setting.where(name: %w[rest_api_enabled login_required]).pluck(:name, :value)
    return false unless settings_rows.group_by(&:first).values.all? {|rows| rows.length == 1}

    settings = settings_rows.to_h
    return false unless settings['rest_api_enabled'] == '1' && settings.fetch('login_required', '0') == '0'

    size_sql = 'SELECT length(CAST(permissions AS BLOB)) FROM roles WHERE id = ?'
    raw_permission_bytes = ActiveRecord::Base.connection.select_value(
      ActiveRecord::Base.send(:sanitize_sql_array, [size_sql, role_id])
    )
    return false unless raw_permission_bytes.nil? ||
                        raw_permission_bytes.is_a?(Integer) && raw_permission_bytes <= PYTHON_PROJECTS_INDEX_ROLE_BYTES

    raw_permissions = ActiveRecord::Base.connection.select_value(
      ActiveRecord::Base.send(:sanitize_sql_array, ['SELECT permissions FROM roles WHERE id = ?', role_id])
    )
    return false unless raw_permissions.nil? || raw_permissions.is_a?(String) &&
                        raw_permissions.valid_encoding? && raw_permissions.bytesize <= PYTHON_PROJECTS_INDEX_ROLE_BYTES
    return false unless role.permissions_before_type_cast == raw_permissions && role.allowed_to?(:view_project)

    values = ['projects-index-v1', anonymous_id, role_id, group_id, raw_permissions,
              'rest_api_enabled=1', 'login_required=0', @project_count, 0, 25, *ids]
    @projects.each do |project|
      fields = [project.name, project.identifier, project.description, project.homepage]
      valid_fields = fields.all? do |value|
        value.nil? || value.is_a?(String) && value.valid_encoding? && value.bytesize <= 4096
      end
      return false unless fields.first(2).all?(String) && valid_fields

      dates = [project.created_on, project.updated_on]
      return false unless dates.all? {|value| value.nil? || value.usec.zero?}

      values.push(project.id, project.lft, *fields, project.status,
                  project.is_public? ? 1 : 0, project.inherit_members? ? 1 : 0,
                  *dates.map {|value| value&.utc&.iso8601}, nil)
    end
    values.push('anonymous_memberships=0', 'group_anonymous_memberships=0',
                'project_custom_fields=0', 'project_custom_values=0')
    return false if @python_projects_index_sql_wrote

    digest_input = values.map do |value|
      case value
      when Integer then "I#{value}:".b
      when String
        encoded = value.encode(Encoding::UTF_8).b
        "S#{encoded.bytesize}:".b + encoded
      when NilClass then 'N:'.b
      end
    end.join
    ids_header = ids.empty? ? '0' : ids.join(',')
    return false if ids_header.bytesize > 499

    head :no_content,
         'X-Redmine-Python-Projects-Index-Preflight' => 'approved',
         'X-Redmine-Python-Projects-Index-IDs' => ids_header,
         'X-Redmine-Python-Projects-Index-Count' => @project_count.to_s,
         'X-Redmine-Python-Projects-Index-Digest' => Digest::SHA256.hexdigest(digest_input)
    true
  rescue ArgumentError, EncodingError, TypeError, ActiveRecord::ActiveRecordError
    false
  end

  def python_project_detail_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_PROJECT_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Project-Preflight']
    return false unless @project && @project.id.is_a?(Integer) && @project.id.positive?
    return false unless request.get? && request.format.json? && request.query_string.empty?
    return false unless request.path == "/projects/#{@project.id}.json" && params[:id].to_s == @project.id.to_s

    unsupported_headers = %w[If-Match If-None-Match If-Modified-Since If-Unmodified-Since If-Range Range X-Redmine-Nometa]
    return false if unsupported_headers.any? {|name| !request.headers[name].nil?}
    return false unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    return false unless Setting.rest_api_enabled? && ENV['TZ'] == 'UTC' && Time.now.getlocal.utc_offset.zero?
    return false unless @project.active? && @project.is_public?
    return false unless @project.parent.nil? && @project.default_version.nil? && @project.default_assigned_to.nil?
    return false if ProjectCustomField.exists?
    return false unless token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker

    plugin_directories = Redmine::PluginLoader.directories
    return false unless plugin_directories.is_a?(Array) && plugin_directories.empty?
    return false unless Redmine::Plugin.registered_plugins.empty?
    return false unless ActiveSupport::SecurityUtils.secure_compare(token, marker)

    head :no_content, 'X-Redmine-Python-Project-Preflight' => 'approved'
    true
  end

  # Returns the ProjectEntry scope for index
  def project_scope(options={})
    @query.results_scope(options)
  end

  def retrieve_project_query
    retrieve_query(ProjectQuery, false, :defaults => @default_columns_names)
  end

  def retrieve_default_query
    return if params[:query_id].present?
    return if api_request?
    return if params[:set_filter]

    if params[:without_default].present?
      params[:set_filter] = 1
      return
    end

    if default_query = ProjectQuery.default
      params[:query_id] = default_query.id
    end
  end
end
