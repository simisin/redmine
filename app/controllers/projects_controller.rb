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
require 'ipaddr'
require 'redmine/projects_xml_owner_guard'
require 'redmine/project_detail_xml_owner_guard'

class ProjectsController < ApplicationController
  PYTHON_PROJECTS_INDEX_ROLE_BYTES = 16_384
  PYTHON_PROJECT_VERSION_VIEW_SHA256 = 'b9cff1f02825a4765cb2d338f7f024207ba25d75d467a47f24a77ab340ebaa03'
  PYTHON_PROJECT_VERSION_AS_ENCODING_SHA256 = '429aa42e84467324d7bdef291fc6e1e695dceb2882a3826e43170a6a4fef765f'
  PYTHON_PROJECT_VERSION_AS_OBJECT_JSON_SHA256 = 'fb318589f6f1c6fe97bbafaf0b2e93528f53aa518f359fc83ffeda01521cae1c'
  PYTHON_PROJECT_VERSION_JSON_221_COMMON_SHA256 = '4517bbea2ec577573dae3b065171e9c2fb73c2b47952a0359c7ae13e8c9dafb1'
  PYTHON_PROJECT_VERSION_JSON_221_STATE_SHA256 = '4eb20f9738d4be3df512b1e7adfef44e6dc72c47167c340b2eb27d1a79ff679f'
  PYTHON_PROJECT_VERSION_JSON_330_COMMON_SHA256 = 'f8567b712f3bfada3c3a49c5795c98f515a0b0e39f10d46f2982b469526df0de'
  PYTHON_PROJECT_VERSION_JSON_330_STATE_SHA256 = '103dae0b2e13aa9dd5e9985f83480c3db34522f4a6601b4ccc3b4108de0b4ec3'
  PYTHON_PROJECT_VERSION_STRUCTURE_SHA256 = '33fd36e7993d53b0adff93b1c65790befeb625bfbe372a79adb75499bb88981b'
  PYTHON_PROJECT_VERSION_BUILDER_JSON_SHA256 = '119d4369ff99807077bc78684be8270d61d88e10ae302405a5697f8a7dee5fd9'
  PYTHON_PROJECT_VERSION_APPLICATION_HELPER_SHA256 = '46d0656476f8373d51f0fb5162a18790e7ae21fd8d9ce5b16fa14574e6a24947'
  PYTHON_PROJECT_VERSION_CUSTOM_FIELDS_HELPER_SHA256 = '30d135fe40ed69d9a04373c2f40942b2db9537cdbd96fef65adc4d82ebe88a02'
  PYTHON_PROJECT_VERSION_PROJECTS_HELPER_SHA256 = '1941fa6b9c2673152e28557c4c0297bd72cb82c572b8b68420a168711706a184'

  prepend_before_action :guard_python_projects_index_builtins
  prepend_around_action :track_python_projects_index_sql
  prepend_before_action :guard_python_projects_xml_builtins, :only => :index
  prepend_around_action :track_python_projects_xml_sql, :only => :index
  prepend_around_action :track_python_project_detail_xml_sql, :only => :show
  prepend_before_action :guard_python_project_detail_xml_builtins, :only => :show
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
        return if python_projects_xml_preflight?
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
        return if python_project_detail_xml_preflight?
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

  def project_detail_xml_marked?
    action_name == 'show' && request.get? &&
      request.headers['X-Redmine-Python-Project-Detail-Xml-Preflight'].present?
  end

  def track_python_project_detail_xml_sql
    return yield unless project_detail_xml_marked?

    @python_project_detail_xml_sql_wrote = false
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      sql = payload[:sql].to_s.lstrip
      readonly_schema = %w[users roles settings projects members member_roles custom_fields
                           custom_values versions enabled_modules].any? do |table|
        sql == %(PRAGMA table_xinfo("#{table}"))
      end
      readonly_select = /\ASELECT\b/i.match?(sql) && !/;|--|\/\*|\*\//.match?(sql)
      @python_project_detail_xml_sql_wrote = true unless readonly_select || readonly_schema
    end
    begin
      yield
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def guard_python_project_detail_xml_builtins
    return unless project_detail_xml_marked?

    anonymous = Principal.unscoped.where(:type => 'AnonymousUser', :lastname => 'Anonymous').
                limit(2).pluck(:id, :status)
    roles = Role.unscoped.where(:builtin => Role::BUILTIN_ANONYMOUS).limit(2).pluck(:id)
    groups = Principal.unscoped.where(:type => 'GroupAnonymous').limit(2).pluck(:id)
    if anonymous.length == 1 && anonymous.first.second == Principal::STATUS_ANONYMOUS &&
       [roles, groups].all? {|ids| ids.length == 1 && ids.first.is_a?(Integer)}
      @python_project_detail_xml_builtins = [anonymous.first.first, roles.first, groups.first]
    end
  end

  def python_project_detail_xml_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_PROJECT_DETAIL_XML_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Project-Detail-Xml-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_PROJECT_DETAIL_XML_OWNER'] == '1' &&
                        token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String) &&
                        ActiveSupport::SecurityUtils.secure_compare(token, marker)
    return false unless request.get? && request.format.xml? && @project.instance_of?(Project) &&
                        @project.id.is_a?(Integer) && @project.id.between?(1, 2**63 - 1) &&
                        request.path == "/projects/#{@project.id}.xml" &&
                        params[:id].to_s == @project.id.to_s && request.query_string.empty? &&
                        request.content_length.to_i.zero? &&
                        request.headers['Accept-Encoding'] == 'identity'

    identity_headers = %w[Authorization Proxy-Authorization Cookie X-Redmine-API-Key
                          X-Redmine-Switch-User X-Auth-Request-User X-Remote-User Remote-User
                          Forwarded X-Real-IP X-Redmine-Nometa]
    return false unless identity_headers.all? {|name| request.headers[name].blank?}
    return false if %w[If-Match If-None-Match If-Modified-Since If-Unmodified-Since
                       If-Range Range].any? {|name| request.headers[name].present?}
    return false unless request.env.keys.grep(/\AHTTP_X_FORWARDED_/).sort == %w[
      HTTP_X_FORWARDED_FOR HTTP_X_FORWARDED_HOST HTTP_X_FORWARDED_PORT HTTP_X_FORWARDED_PROTO
    ]

    expected_host = ENV['REDMINE_PYTHON_FRONT_PROJECT_DETAIL_XML_PUBLIC_HOST'].to_s
    return false unless expected_host.match?(/\A[a-z0-9.-]+(?::[0-9]{1,5})?\z/i) &&
                        request.get_header('HTTP_HOST') == expected_host &&
                        request.get_header('HTTP_X_FORWARDED_HOST') == expected_host &&
                        request.get_header('HTTP_X_FORWARDED_PROTO') == 'https' &&
                        request.get_header('HTTP_X_FORWARDED_PORT') ==
                          (expected_host.split(':', 2)[1] || '443')

    peer = request.get_header('HTTP_X_FORWARDED_FOR').to_s
    return false unless peer.bytesize.between?(3, 45) && !peer.match?(/[\s,]/) && IPAddr.new(peer).to_s

    if (body = request.body)
      return false unless body.respond_to?(:pos) && body.respond_to?(:seek) && body.respond_to?(:rewind)

      position = body.pos
      begin
        body.rewind
        return false unless body.read(1).to_s.empty?
      ensure
        body.seek(position)
      end
    end
    return false unless @python_project_detail_xml_builtins.is_a?(Array) &&
                        @python_project_detail_xml_builtins.length == 3 &&
                        @python_project_detail_xml_sql_wrote == false &&
                        ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i) &&
                        ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero? &&
                        Setting.rest_api_enabled? && !Setting.login_required? &&
                        Redmine::PluginLoader.directories == [] &&
                        Redmine::Plugin.registered_plugins.empty? &&
                        Redmine::ProjectDetailXmlOwnerGuard.current?(self)

    anonymous = User.current
    anonymous_id, role_id, group_id = @python_project_detail_xml_builtins
    return false unless anonymous.instance_of?(AnonymousUser) && anonymous.persisted? &&
                        !anonymous.logged? && !anonymous.admin? &&
                        anonymous.id == anonymous_id &&
                        anonymous.status == Principal::STATUS_ANONYMOUS &&
                        anonymous.lastname == 'Anonymous' &&
                        Principal.unscoped.where(:type => 'AnonymousUser', :lastname => 'Anonymous').
                          limit(2).pluck(:id, :status) == [[anonymous_id, Principal::STATUS_ANONYMOUS]] &&
                        Role.unscoped.where(:builtin => Role::BUILTIN_ANONYMOUS).limit(2).pluck(:id) == [role_id] &&
                        Principal.unscoped.where(:type => 'GroupAnonymous').limit(2).pluck(:id) == [group_id]

    role = Role.find_by(:id => role_id, :builtin => Role::BUILTIN_ANONYMOUS)
    return false unless role && anonymous.builtin_role.id == role_id &&
                        role.allowed_to?(:view_project) &&
                        anonymous.allowed_to?(:view_project, @project) &&
                        Member.where(:user_id => [anonymous_id, group_id]).none?

    settings = Setting.where(:name => %w[login_required rest_api_enabled]).
               order(:name, :id).pluck(:name, :value)
    return false unless settings == [['login_required', '0'], ['rest_api_enabled', '1']]
    return false unless @project.active? && @project.is_public? && @project.visible?(anonymous) &&
                        @project.parent_id.nil? && @project.default_version_id.nil? &&
                        @project.default_assigned_to_id.nil? &&
                        @project.parent.nil? && @project.default_version.nil? &&
                        @project.default_assigned_to.nil? &&
                        !ProjectCustomField.exists? &&
                        !CustomValue.where(:customized_type => 'Project',
                                           :customized_id => @project.id).exists? &&
                        @project.custom_field_values.empty? &&
                        @project.visible_custom_field_values.empty?

    raw_permission_bytes = ActiveRecord::Base.connection.select_value(
      ActiveRecord::Base.send(:sanitize_sql_array,
                              ['SELECT length(CAST(permissions AS BLOB)) FROM roles WHERE id = ?', role_id])
    )
    return false unless raw_permission_bytes.nil? ||
                        raw_permission_bytes.is_a?(Integer) && raw_permission_bytes <= 16_384

    raw_permissions = ActiveRecord::Base.connection.select_value(
      ActiveRecord::Base.send(:sanitize_sql_array, ['SELECT permissions FROM roles WHERE id = ?', role_id])
    )
    return false unless raw_permissions.nil? || raw_permissions.is_a?(String) &&
                        raw_permissions.valid_encoding? && raw_permissions.bytesize <= 16_384
    return false unless role.permissions_before_type_cast == raw_permissions

    fields = [@project.name, @project.identifier, @project.description, @project.homepage]
    return false unless fields.first(2).all?(String) && fields.all? do |value|
      value.nil? || value.is_a?(String) && value.valid_encoding? && value.bytesize <= 4096 &&
        value.each_codepoint.all? do |point|
          [9, 10, 13].include?(point) ||
            (point.between?(32, 0xd7ff) && !point.between?(0x80, 0x9f)) ||
            point.between?(0xe000, 0xfffd) || point.between?(0x10000, 0x10ffff)
        end
    end

    dates = [@project.created_on, @project.updated_on]
    return false unless dates.all? {|value| value.nil? || value.usec.zero?}
    return false unless @project.status == Project::STATUS_ACTIVE &&
                        [true, false].include?(@project.inherit_members?)

    values = ['redmine.project.detail.xml.approval.v1', @project.id, expected_host,
              anonymous_id, role_id, group_id, raw_permissions,
              'login_required=0', 'rest_api_enabled=1',
              *fields, @project.status, @project.is_public?, @project.inherit_members?,
              *dates.map {|value| value&.utc&.iso8601}, nil, nil, nil,
              'anonymous_memberships=0', 'group_anonymous_memberships=0',
              'project_custom_fields=0', 'project_custom_values=0']
    return false unless @python_project_detail_xml_sql_wrote == false && !Redmine::SudoMode.was_used?

    framed = "redmine.project.detail.xml.approval.v1\0".b + [values.length].pack('n')
    values.each do |value|
      kind, raw = case value
                  when nil then ['N', ''.b]
                  when true then ['B', "\x01".b]
                  when false then ['B', "\x00".b]
                  when Integer then ['I', value.to_s.b]
                  when String then ['S', value.encode(Encoding::UTF_8).b]
                  end
      return false unless kind && raw && raw.bytesize <= 2**32 - 1

      framed << kind.b << [raw.bytesize].pack('N') << raw
    end
    head :no_content,
         'Cache-Control' => 'private, no-store',
         'X-Redmine-Python-Project-Detail-Xml-Preflight' => 'approved',
         'X-Redmine-Python-Project-Detail-Xml-Id' => @project.id.to_s,
         'X-Redmine-Python-Project-Detail-Xml-Digest' => Digest::SHA256.hexdigest(framed)
    true
  rescue ArgumentError, EncodingError, IOError, SystemCallError, TypeError,
         ActiveRecord::ActiveRecordError
    false
  end

  def projects_xml_marked?
    request.get? && request.path == '/projects.xml' &&
      request.headers['X-Redmine-Python-Projects-Xml-Preflight'].present?
  end

  def track_python_projects_xml_sql
    return yield unless projects_xml_marked?

    @python_projects_xml_sql_wrote = false
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      sql = payload[:sql].to_s.lstrip
      readonly_schema = %w[users roles settings queries projects members member_roles
                           custom_fields custom_values].any? do |table|
        sql == %(PRAGMA table_xinfo("#{table}"))
      end
      readonly_select = /\ASELECT\b/i.match?(sql) && !/;|--|\/\*|\*\//.match?(sql)
      @python_projects_xml_sql_wrote = true unless readonly_select || readonly_schema
    end
    begin
      yield
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def guard_python_projects_xml_builtins
    return unless projects_xml_marked?

    anonymous = Principal.unscoped.where(:type => 'AnonymousUser', :lastname => 'Anonymous').
                limit(2).pluck(:id, :status)
    roles = Role.unscoped.where(:builtin => Role::BUILTIN_ANONYMOUS).limit(2).pluck(:id)
    groups = Principal.unscoped.where(:type => 'GroupAnonymous').limit(2).pluck(:id)
    if anonymous.length == 1 && anonymous.first.second == Principal::STATUS_ANONYMOUS &&
       [roles, groups].all? {|ids| ids.length == 1 && ids.first.is_a?(Integer)}
      @python_projects_xml_builtins = [anonymous.first.first, roles.first, groups.first]
    end
  end

  def python_projects_xml_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_PROJECTS_XML_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Projects-Xml-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_PROJECTS_XML_OWNER'] == '1' &&
                        token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String) &&
                        ActiveSupport::SecurityUtils.secure_compare(token, marker)

    return false unless request.get? && request.format.xml? && request.path == '/projects.xml' &&
                        request.query_string.empty? && request.content_length.to_i.zero? &&
                        request.headers['Accept-Encoding'] == 'identity'

    identity_headers = %w[Authorization Proxy-Authorization Cookie X-Redmine-API-Key
                          X-Redmine-Switch-User X-Auth-Request-User X-Remote-User Remote-User
                          Forwarded X-Real-IP X-Redmine-Nometa]
    return false unless identity_headers.all? {|name| request.headers[name].blank?}
    return false if %w[If-Match If-None-Match If-Modified-Since If-Unmodified-Since If-Range Range].any? do |name|
      request.headers[name].present?
    end

    forwarded = request.env.keys.grep(/\AHTTP_X_FORWARDED_/).sort
    return false unless forwarded == %w[
      HTTP_X_FORWARDED_FOR HTTP_X_FORWARDED_HOST HTTP_X_FORWARDED_PORT HTTP_X_FORWARDED_PROTO
    ]

    expected_host = ENV['REDMINE_PYTHON_FRONT_PROJECTS_XML_PUBLIC_HOST'].to_s
    host = request.get_header('HTTP_HOST').to_s
    return false unless expected_host.match?(/\A[a-z0-9.-]+(?::[0-9]{1,5})?\z/i) &&
                        host == expected_host && request.get_header('HTTP_X_FORWARDED_HOST') == expected_host &&
                        request.get_header('HTTP_X_FORWARDED_PROTO') == 'https' &&
                        request.get_header('HTTP_X_FORWARDED_PORT') ==
                          (expected_host.split(':', 2)[1] || '443')

    peer = request.get_header('HTTP_X_FORWARDED_FOR').to_s
    return false unless peer.bytesize.between?(3, 45) && !peer.match?(/[\s,]/) && IPAddr.new(peer).to_s

    if (body = request.body)
      return false unless body.respond_to?(:pos) && body.respond_to?(:seek) && body.respond_to?(:rewind)

      position = body.pos
      begin
        body.rewind
        return false unless body.read(1).to_s.empty?
      ensure
        body.seek(position)
      end
    end
    return false unless @python_projects_xml_builtins.is_a?(Array) &&
                        @python_projects_xml_builtins.length == 3 &&
                        @python_projects_xml_sql_wrote == false &&
                        ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i) &&
                        ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero? &&
                        Setting.rest_api_enabled? && !Setting.login_required? &&
                        Redmine::PluginLoader.directories == [] &&
                        Redmine::Plugin.registered_plugins.empty? &&
                        Redmine::ProjectsXmlOwnerGuard.current?(self)

    anonymous = User.current
    anonymous_id, role_id, group_id = @python_projects_xml_builtins
    return false unless anonymous.instance_of?(AnonymousUser) && anonymous.persisted? &&
                        !anonymous.logged? && anonymous.id == anonymous_id &&
                        anonymous.status == Principal::STATUS_ANONYMOUS && anonymous.lastname == 'Anonymous' &&
                        Principal.unscoped.where(:type => 'AnonymousUser', :lastname => 'Anonymous').
                          limit(2).pluck(:id, :status) == [[anonymous_id, Principal::STATUS_ANONYMOUS]] &&
                        Role.unscoped.where(:builtin => Role::BUILTIN_ANONYMOUS).limit(2).pluck(:id) == [role_id] &&
                        Principal.unscoped.where(:type => 'GroupAnonymous').limit(2).pluck(:id) == [group_id]

    role = Role.find_by(:id => role_id, :builtin => Role::BUILTIN_ANONYMOUS)
    return false unless role && anonymous.builtin_role.id == role_id && role.allowed_to?(:view_project) &&
                        Member.where(:user_id => [anonymous_id, group_id]).none?

    settings = Setting.where(:name => %w[login_required rest_api_enabled]).
               order(:name, :id).pluck(:name, :value)
    return false unless settings == [['login_required', '0'], ['rest_api_enabled', '1']]

    defaults = Setting.project_list_defaults
    expected_columns = [:name, :identifier, :short_description]
    return false unless defaults.symbolize_keys[:column_names]&.map(&:to_sym) == expected_columns &&
                        @query.instance_of?(ProjectQuery) && @query.new_record? &&
                        @query.filters == {'status' => {:operator => '=', :values => ['1']}} &&
                        @query.sort_criteria.blank? && @query.group_by.blank? &&
                        @query.default_columns_names == expected_columns &&
                        @query.columns.map(&:name) == expected_columns &&
                        !@query.has_custom_field_column? && !@query.has_column?(:parent_id) &&
                        !@query.has_column?(:last_activity_date)
    return false unless @offset == 0 && @limit == 25 && @project_count.is_a?(Integer) &&
                        @project_count.between?(0, 25)

    @projects = @projects.to_a
    return false unless @projects.length == @project_count && !ProjectCustomField.exists?

    ids = @projects.map(&:id)
    return false unless ids.uniq.length == ids.length &&
                        ids.all? {|id| id.is_a?(Integer) && id.between?(1, 2**63 - 1)} &&
                        Project.unscoped.where(:status => Project::STATUS_ACTIVE, :is_public => true).
                          limit(26).pluck(:id).sort == ids.sort
    return false if CustomValue.where(:customized_type => 'Project', :customized_id => ids).exists?
    return false unless @projects.all? do |project|
      Redmine::ProjectsXmlOwnerGuard.selected_project_custom_fields_current?(project) &&
        (custom_fields = project.visible_custom_field_values).instance_of?(Array) &&
        custom_fields.empty?
    end

    raw_defaults = Setting.where(:name => 'project_list_defaults').limit(2).pluck(:value)
    return false unless raw_defaults.length <= 1 &&
                        (raw_defaults.empty? || raw_defaults.first.is_a?(String) &&
                          raw_defaults.first.valid_encoding? && raw_defaults.first.bytesize <= 4096)

    raw_permission_bytes = ActiveRecord::Base.connection.select_value(
      ActiveRecord::Base.send(:sanitize_sql_array,
                              ['SELECT length(CAST(permissions AS BLOB)) FROM roles WHERE id = ?', role_id])
    )
    return false unless raw_permission_bytes.nil? ||
                        raw_permission_bytes.is_a?(Integer) && raw_permission_bytes <= PYTHON_PROJECTS_INDEX_ROLE_BYTES

    raw_permissions = ActiveRecord::Base.connection.select_value(
      ActiveRecord::Base.send(:sanitize_sql_array, ['SELECT permissions FROM roles WHERE id = ?', role_id])
    )
    return false unless raw_permissions.nil? || raw_permissions.is_a?(String) &&
                        raw_permissions.valid_encoding? && raw_permissions.bytesize <= PYTHON_PROJECTS_INDEX_ROLE_BYTES
    return false unless role.permissions_before_type_cast == raw_permissions && role.allowed_to?(:view_project)

    values = ['redmine.projects.xml.approval.v1', anonymous_id, role_id, group_id,
              raw_permissions, 'login_required=0', 'rest_api_enabled=1',
              raw_defaults.first, @project_count, 0, 25, *ids]
    @projects.each do |project|
      return false unless project.instance_of?(Project) && project.active? && project.is_public? &&
                          project.parent_id.nil? && project.lft.is_a?(Integer) && project.lft.positive?

      fields = [project.name, project.identifier, project.description, project.homepage]
      return false unless fields.first(2).all?(String) && fields.all? do |value|
        value.nil? || value.is_a?(String) && value.valid_encoding? && value.bytesize <= 4096 &&
          value.each_codepoint.all? do |point|
            [9, 10, 13].include?(point) ||
              (point.between?(32, 0xd7ff) && !point.between?(0x80, 0x9f)) ||
              point.between?(0xe000, 0xfffd) || point.between?(0x10000, 0x10ffff)
          end
      end

      dates = [project.created_on, project.updated_on]
      return false unless dates.all? {|value| value.nil? || value.usec.zero?}

      values.push(project.id, project.lft, *fields, project.status, project.is_public?,
                  project.inherit_members?, *dates.map {|value| value&.utc&.iso8601}, nil)
    end
    values.push('anonymous_memberships=0', 'group_anonymous_memberships=0',
                'project_custom_fields=0', 'project_custom_values=0')
    return false unless @python_projects_xml_sql_wrote == false && !Redmine::SudoMode.was_used?

    framed = "redmine.projects.xml.approval.v1\0".b + [values.length].pack('n')
    values.each do |value|
      kind, raw = case value
                  when nil then ['N', ''.b]
                  when true then ['B', "\x01".b]
                  when false then ['B', "\x00".b]
                  when Integer then ['I', value.to_s.b]
                  when String then ['S', value.encode(Encoding::UTF_8).b]
                  end
      return false unless kind && raw && raw.bytesize <= 2**32 - 1

      framed << kind.b << [raw.bytesize].pack('N') << raw
    end
    ids_header = ids.empty? ? '0' : ids.join(',')
    return false if ids_header.bytesize > 499

    head :no_content,
         'Cache-Control' => 'private, no-store',
         'X-Redmine-Python-Projects-Xml-Preflight' => 'approved',
         'X-Redmine-Python-Projects-Xml-IDs' => ids_header,
         'X-Redmine-Python-Projects-Xml-Count' => @project_count.to_s,
         'X-Redmine-Python-Projects-Xml-Digest' => Digest::SHA256.hexdigest(framed)
    true
  rescue ArgumentError, EncodingError, IOError, SystemCallError, TypeError,
         ActiveRecord::ActiveRecordError
    false
  end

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
    return false unless @project.parent.nil? && @project.default_assigned_to.nil?
    return false if ProjectCustomField.exists?
    return false unless token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker

    plugin_directories = Redmine::PluginLoader.directories
    return false unless plugin_directories.is_a?(Array) && plugin_directories.empty?
    return false unless Redmine::Plugin.registered_plugins.empty?
    return false unless ActiveSupport::SecurityUtils.secure_compare(token, marker)

    version = @project.default_version
    return false unless version.nil? == @project.default_version_id.nil?

    headers = {'X-Redmine-Python-Project-Preflight' => 'approved'}
    if version
      return false unless version.instance_of?(Version) && version.id.is_a?(Integer) &&
                          version.id.positive? && version.id <= 2**63 - 1 &&
                          version.id == @project.default_version_id && version.project_id == @project.id &&
                          version.name.is_a?(String) && version.name.encoding == Encoding::UTF_8 &&
                          version.name.valid_encoding? && !version.name.empty? &&
                          version.name.bytesize <= 4096 && python_project_version_json_encoder? &&
                          python_project_version_rendering_builtins? &&
                          Digest::SHA256.file(Rails.root.join('app/views/projects/show.api.rsb')).hexdigest ==
                            PYTHON_PROJECT_VERSION_VIEW_SHA256

      values = ['project-version-v1', @project.id.to_s, version.id.to_s, version.name]
      headers['X-Redmine-Python-Project-Version-Digest'] = Digest::SHA256.hexdigest(
        values.map {|value| "#{value.bytesize}:#{value}"}.join
      )
    end

    head :no_content, headers
    true
  end

  def python_project_version_json_encoder?
    spec = Gem.loaded_specs['activesupport']
    json_spec = Gem.loaded_specs['json']
    return false unless spec&.version.to_s == '8.1.4.1' && json_spec &&
                        ActiveSupport.escape_html_entities_in_json == true &&
                        ActiveSupport.escape_js_separators_in_json == true

    encoding_file = File.join(spec.full_gem_path, 'lib/active_support/json/encoding.rb')
    object_file = File.join(spec.full_gem_path, 'lib/active_support/core_ext/object/json.rb')
    return false unless Digest::SHA256.file(encoding_file).hexdigest == PYTHON_PROJECT_VERSION_AS_ENCODING_SHA256 &&
                        Digest::SHA256.file(object_file).hexdigest == PYTHON_PROJECT_VERSION_AS_OBJECT_JSON_SHA256

    encoding = ActiveSupport::JSON::Encoding
    return false unless encoding.const_defined?(:JSONGemCoderEncoder, false)

    expected = encoding.const_get(:JSONGemCoderEncoder, false)
    return false unless ActiveSupport.json_encoder == expected

    methods = [[Hash, :to_json, ActiveSupport::ToJsonWithActiveSupportEncoder, object_file],
               [Hash, :as_json, Hash, object_file],
               [Date, :as_json, Date, object_file],
               [expected, :encode, expected, encoding_file]]
    return false unless methods.all? do |owner, name, expected_owner, source_file|
      method = owner.instance_method(name)
      method.owner == expected_owner && method.source_location&.first == source_file
    end

    encode = ActiveSupport::JSON.method(:encode)
    return false unless encode.owner == ActiveSupport::JSON.singleton_class &&
                        encode.source_location&.first == encoding_file

    cached = encoding.instance_variable_get(:@encoder_without_options)
    return false unless cached.instance_of?(expected) && cached.instance_variable_get(:@options).instance_of?(Hash) &&
                        cached.instance_variable_get(:@options).empty? &&
                        cached.instance_variable_get(:@options).frozen? &&
                        cached.instance_variable_get(:@escape) == true

    cached_encode = cached.method(:encode)
    return false unless cached_encode.owner == expected && cached_encode.source_location&.first == encoding_file

    defaults = {indent: '', space: '', space_before: '', object_nl: '', array_nl: '',
                allow_nan: false, ascii_only: false, max_nesting: 100, script_safe: false,
                strict: true, depth: 0, buffer_initial_length: 1024, sort_keys: false}
    case json_spec.version.to_s
    when '2.21.2'
      common_sha256 = PYTHON_PROJECT_VERSION_JSON_221_COMMON_SHA256
      state_sha256 = PYTHON_PROJECT_VERSION_JSON_221_STATE_SHA256
    when '3.3.0'
      common_sha256 = PYTHON_PROJECT_VERSION_JSON_330_COMMON_SHA256
      state_sha256 = PYTHON_PROJECT_VERSION_JSON_330_STATE_SHA256
      defaults[:rfc8785] = false
      defaults[:allow_duplicate_key] = false
    else
      return false
    end

    json_file = File.join(json_spec.full_gem_path, 'lib/json/common.rb')
    state_file = File.join(json_spec.full_gem_path, 'lib/json/ext/generator/state.rb')
    return false unless Digest::SHA256.file(json_file).hexdigest == common_sha256 &&
                        Digest::SHA256.file(state_file).hexdigest == state_sha256

    coder = expected.const_get(:CODER, false)
    return false unless coder.instance_of?(::JSON::Coder)

    dump = coder.method(:dump)
    return false unless dump.owner == ::JSON::Coder && dump.source_location&.first == json_file

    state = coder.instance_variable_get(:@state)
    return false unless state.instance_of?(::JSON::Ext::Generator::State) && state.frozen?

    generate = state.method(:generate)
    return false unless generate.owner == ::JSON::Ext::Generator::State && generate.source_location.nil?

    state_to_h = state.method(:to_h)
    return false unless state_to_h.owner == ::JSON::Ext::Generator::State &&
                        state_to_h.source_location&.first == state_file

    options = state.to_h
    callback = options[:as_json]
    return false unless options.except(:as_json) == defaults && callback.instance_of?(Proc) &&
                        callback.source_location == [encoding_file, 152] && callback.arity == 2 && !callback.lambda?

    {project: {default_version: {name: "<&>\u2028\u2029"}}}.to_json ==
      '{"project":{"default_version":{"name":"\\u003c\\u0026\\u003e\\u2028\\u2029"}}}'
  rescue NameError, SystemCallError, IOError, TypeError
    false
  end

  def python_project_version_rendering_builtins?
    methods = [
      [Redmine::Views::Builders::Structure, :initialize],
      [Redmine::Views::Builders::Structure, :array],
      [Redmine::Views::Builders::Structure, :method_missing],
      [Redmine::Views::Builders::Structure, :encode_value],
      [Redmine::Views::Builders::Json, :initialize],
      [Redmine::Views::Builders::Json, :jsonp],
      [Redmine::Views::Builders::Json, :output]
    ]
    return false unless methods.all? do |owner, name|
      method = owner.instance_method(name)
      source = if owner == Redmine::Views::Builders::Structure
                 'lib/redmine/views/builders/structure.rb'
               else
                 'lib/redmine/views/builders/json.rb'
               end
      method.owner == owner && method.source_location&.first == Rails.root.join(source).to_s
    end

    helpers = [
      [ApplicationHelper, :api_meta, 'app/helpers/application_helper.rb'],
      [CustomFieldsHelper, :render_api_custom_values, 'app/helpers/custom_fields_helper.rb'],
      [ProjectsHelper, :render_api_includes, 'app/helpers/projects_helper.rb']
    ]
    return false unless helpers.all? do |owner, name, source|
      method = owner.instance_method(name)
      method.owner == owner && method.source_location&.first == Rails.root.join(source).to_s
    end

    sources = {
      'lib/redmine/views/builders/structure.rb' => PYTHON_PROJECT_VERSION_STRUCTURE_SHA256,
      'lib/redmine/views/builders/json.rb' => PYTHON_PROJECT_VERSION_BUILDER_JSON_SHA256,
      'app/helpers/application_helper.rb' => PYTHON_PROJECT_VERSION_APPLICATION_HELPER_SHA256,
      'app/helpers/custom_fields_helper.rb' => PYTHON_PROJECT_VERSION_CUSTOM_FIELDS_HELPER_SHA256,
      'app/helpers/projects_helper.rb' => PYTHON_PROJECT_VERSION_PROJECTS_HELPER_SHA256
    }
    sources.all? do |source, digest|
      Digest::SHA256.file(Rails.root.join(source)).hexdigest == digest
    end
  rescue NameError, SystemCallError, IOError, TypeError
    false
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
