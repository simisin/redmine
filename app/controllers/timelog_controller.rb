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
require 'redmine/views/builders/json'

class TimelogController < ApplicationController
  PYTHON_TIME_ENTRY_INDEX_FILES = {
    'app/controllers/application_controller.rb' => 'fac0335e0a8c9f9d282d11d23f89c7335ba4e9a87348c012ed33a3276996bbd7',
    'app/views/timelog/index.api.rsb' => '60baff70918451e92fe2d015c07a31cad460206e9e5b6640d83275fdeb4c54ca',
    'app/models/time_entry_query.rb' => 'c3e98a30aa4b5422052b432fdc976ada5d3ad70381688544ab8e12ad772eb282',
    'app/models/query.rb' => 'bba4df3816545de860d925aaf7b171797f6db64656807a8ec07d98888ad0b41a',
    'app/models/time_entry.rb' => '97b69fda9450db9b7d9a6ac98911f1fe6909678bdbbf7a4db4cc6cf2bb155571',
    'app/models/project.rb' => '0a75d07b23a91abe8b32ef12c0cd2e02be62b5b1defb150e383161913120441d',
    'app/models/user.rb' => '5d5d7c2a8d25421392107007c4daca50f88ff43c6b2d824aef60096f7c70cef1',
    'app/models/role.rb' => '2318e1f369678c93da97794fd71cfc4caf6ff17931806603d87b0da51b4510cb',
    'app/helpers/queries_helper.rb' => '7b9f975b8f4ce8fdc0cf3a143f34cae09ffb25d7d469a1c3026df452118151a7',
    'app/helpers/application_helper.rb' => '46d0656476f8373d51f0fb5162a18790e7ae21fd8d9ce5b16fa14574e6a24947',
    'app/helpers/custom_fields_helper.rb' => '30d135fe40ed69d9a04373c2f40942b2db9537cdbd96fef65adc4d82ebe88a02',
    'lib/redmine/views/builders/structure.rb' => '33fd36e7993d53b0adff93b1c65790befeb625bfbe372a79adb75499bb88981b',
    'lib/redmine/views/builders/json.rb' => '119d4369ff99807077bc78684be8270d61d88e10ae302405a5697f8a7dee5fd9',
    'lib/redmine/hook/view_listener.rb' => 'ab6edc6ebe80e3b377bb5c7688fa494d7bdc70bbd931a7bd01d9404c16409a1a',
    'lib/redmine/plugin_compatibility/mega_calendar_issue_guard.rb' => 'a0a6d4e8cd26fe4df2844045dc7c70227967153f0e7a0cdae74b30803815f0e5'
  }.freeze
  menu_item :time_entries

  prepend_around_action :track_python_time_entry_index_sql, :only => :index

  before_action :find_time_entry, :only => [:show, :edit, :update]
  before_action :check_editability, :only => [:edit, :update]
  before_action :find_time_entries, :only => [:bulk_edit, :bulk_update, :destroy]
  before_action :authorize, :only => [:show, :edit, :update, :bulk_edit, :bulk_update, :destroy]

  before_action :find_optional_issue, :only => [:new, :create]
  before_action :find_optional_project, :only => [:index, :report]

  accept_atom_auth :index
  accept_api_auth :index, :show, :create, :update, :destroy

  rescue_from Query::StatementInvalid, :with => :query_statement_invalid
  rescue_from Query::QueryError, :with => :query_error

  helper :issues
  include TimelogHelper
  helper :custom_fields
  include CustomFieldsHelper
  helper :queries
  include QueriesHelper

  def index
    retrieve_time_entry_query
    scope = time_entry_scope.
      preload(:issue => [:project, :tracker, :status, :assigned_to, :priority]).
      preload(:project, :user)

    respond_to do |format|
      format.html do
        @entry_count = scope.count
        @entry_pages = Paginator.new @entry_count, per_page_option, params['page']
        @entries = scope.offset(@entry_pages.offset).limit(@entry_pages.per_page).to_a

        render :layout => !request.xhr?
      end
      format.api do
        @entry_count = scope.count
        @offset, @limit = api_offset_and_limit
        @entries = scope.offset(@offset).limit(@limit).preload(:custom_values => :custom_field).to_a
        return if python_time_entry_index_preflight?
      end
      format.atom do
        entries = scope.limit(Setting.feeds_limit.to_i).reorder("#{TimeEntry.table_name}.created_on DESC").to_a
        render_feed(entries, :title => l(:label_spent_time))
      end
      format.csv do
        # Export all entries
        entries = scope.to_a
        send_data(query_to_csv(entries, @query, params), :type => 'text/csv; header=present', :filename => "#{filename_for_export(@query, 'timelog')}.csv")
      end
    end
  end

  def report
    retrieve_time_entry_query
    scope = time_entry_scope

    @report = Redmine::Helpers::TimeReport.new(@project, params[:criteria], params[:columns], scope)

    respond_to do |format|
      format.html {render :layout => !request.xhr?}
      format.csv do
        send_data(report_to_csv(@report), :type => 'text/csv; header=present',
                  :filename => 'timelog.csv')
      end
    end
  end

  def show
    respond_to do |format|
      # TODO: Implement html response
      format.html {head :not_acceptable}
      format.api {return if python_time_entry_detail_preflight?}
    end
  end

  def new
    @time_entry ||=
      TimeEntry.new(:project => @project, :issue => @issue,
                    :author => User.current, :spent_on => User.current.today)
    @time_entry.safe_attributes = params[:time_entry]
  end

  def create
    @time_entry ||=
      TimeEntry.new(:project => @project, :issue => @issue,
                    :author => User.current, :user => User.current,
                    :spent_on => User.current.today)
    @time_entry.safe_attributes = params[:time_entry]
    if @time_entry.project && !User.current.allowed_to?(:log_time, @time_entry.project)
      render_403
      return
    end

    call_hook(:controller_timelog_edit_before_save,
              {:params => params, :time_entry => @time_entry})

    if @time_entry.save
      respond_to do |format|
        format.html do
          flash[:notice] = l(:notice_successful_create)
          if params[:continue]
            options = {
              :time_entry => {
                :project_id => params[:time_entry][:project_id],
                :issue_id => @time_entry.issue_id,
                :spent_on => @time_entry.spent_on,
                :activity_id => @time_entry.activity_id
              },
              :back_url => params[:back_url]
            }
            if params[:project_id] && @time_entry.project
              options[:time_entry][:project_id] ||= @time_entry.project.id
              redirect_to new_project_time_entry_path(@time_entry.project, options)
            elsif params[:issue_id] && @time_entry.issue
              redirect_to new_issue_time_entry_path(@time_entry.issue, options)
            else
              redirect_to new_time_entry_path(options)
            end
          else
            redirect_back_or_default project_time_entries_path(@time_entry.project)
          end
        end
        format.api do
          render :action => 'show', :status => :created, :location => time_entry_url(@time_entry)
        end
      end
    else
      respond_to do |format|
        format.html {render :action => 'new'}
        format.api  {render_validation_errors(@time_entry)}
      end
    end
  end

  def edit
    @time_entry.safe_attributes = params[:time_entry]
  end

  def update
    @time_entry.safe_attributes = params[:time_entry]
    call_hook(:controller_timelog_edit_before_save,
              {:params => params, :time_entry => @time_entry})

    if @time_entry.save
      respond_to do |format|
        format.html do
          flash[:notice] = l(:notice_successful_update)
          redirect_back_or_default project_time_entries_path(@time_entry.project)
        end
        format.api  {render_api_ok}
      end
    else
      respond_to do |format|
        format.html {render :action => 'edit'}
        format.api  {render_validation_errors(@time_entry)}
      end
    end
  end

  def bulk_edit
    @target_projects = Project.allowed_to(:log_time).to_a
    @custom_fields = TimeEntry.first.available_custom_fields.select {|field| field.format.bulk_edit_supported}
    if params[:time_entry]
      @target_project = @target_projects.detect {|p| p.id.to_s == params[:time_entry][:project_id].to_s}
    end
    if @target_project
      @available_activities = @target_project.activities
    else
      @available_activities = @projects.map(&:activities).reduce(:&)
    end
    @time_entry_params = params[:time_entry] || {}
    @time_entry_params[:custom_field_values] ||= {}
  end

  def bulk_update
    attributes = parse_params_for_bulk_update(params[:time_entry])

    unsaved_time_entries = []
    saved_time_entries = []

    @time_entries.each do |time_entry|
      time_entry.reload
      time_entry.safe_attributes = attributes
      call_hook(
        :controller_time_entries_bulk_edit_before_save,
        {:params => params, :time_entry => time_entry}
      )
      if time_entry.save
        saved_time_entries << time_entry
      else
        unsaved_time_entries << time_entry
      end
    end

    if unsaved_time_entries.empty?
      flash[:notice] = l(:notice_successful_update) unless saved_time_entries.empty?
      redirect_back_or_default project_time_entries_path(@projects.first)
    else
      @saved_time_entries = @time_entries
      @unsaved_time_entries = unsaved_time_entries
      @time_entries = TimeEntry.where(:id => unsaved_time_entries.map(&:id)).
        preload(:project => :time_entry_activities).
        preload(:user).to_a

      bulk_edit
      render :action => 'bulk_edit'
    end
  end

  def destroy
    destroyed = TimeEntry.transaction do
      @time_entries.each do |t|
        unless t.destroy && t.destroyed?
          raise ActiveRecord::Rollback
        end
      end
    end

    respond_to do |format|
      format.html do
        if destroyed
          flash[:notice] = l(:notice_successful_delete)
        else
          flash[:error] = l(:notice_unable_delete_time_entry)
        end
        redirect_back_or_default project_time_entries_path(@projects.first), :referer => true
      end
      format.api do
        if destroyed
          render_api_ok
        else
          render_validation_errors(@time_entries)
        end
      end
    end
  end

  private

  def python_time_entry_index_candidate_request?
    token = ENV['REDMINE_PYTHON_FRONT_TIME_ENTRY_INDEX_CERTIFY_TOKEN']
    marker = request.headers['X-Redmine-Python-Time-Entry-Index-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_TIME_ENTRY_INDEX_CERTIFY'] == '1' &&
                        token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String) &&
                        ActiveSupport::SecurityUtils.secure_compare(token, marker) &&
                        request.get? && request.path == '/time_entries.json' &&
                        request.format.json? && request.query_string.empty? &&
                        request.content_length.to_i.zero?

    forbidden = %w[X-Redmine-API-Key Proxy-Authorization X-Redmine-Switch-User
                   X-Auth-Request-User X-Remote-User Remote-User X-Real-IP X-Original-URL
                   X-Rewrite-URL Forwarded If-Match If-None-Match If-Modified-Since
                   If-Unmodified-Since If-Range Range X-Redmine-Nometa]
    return false unless request.headers['Authorization'].nil? &&
                        forbidden.all? {|name| request.headers[name].nil?} &&
                        request.headers['Cookie'].blank?

    forwarded_headers = request.headers.env.keys.grep(/\AHTTP_X_FORWARDED_/)
    return false if (forwarded_headers - %w[HTTP_X_FORWARDED_FOR HTTP_X_FORWARDED_HOST
                                            HTTP_X_FORWARDED_PORT HTTP_X_FORWARDED_PROTO]).any?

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
    true
  rescue IOError, SystemCallError
    false
  end

  def track_python_time_entry_index_sql
    return yield unless python_time_entry_index_candidate_request?

    @python_time_entry_index_sql_wrote = false
    @python_time_entry_index_session_before = request.session.to_hash.deep_dup
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      @python_time_entry_index_sql_wrote = true unless /\ASELECT\b/i.match?(payload[:sql].to_s.lstrip)
    end
    begin
      yield
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def python_time_entry_index_builtin_method?(owner, name, expected_owner, file)
    method = owner.instance_method(name)
    method.owner == expected_owner && method.source_location&.first == Rails.root.join(file).to_s
  end

  def python_time_entry_index_builtins?
    return false unless PYTHON_TIME_ENTRY_INDEX_FILES.all? do |file, expected|
      Digest::SHA256.file(Rails.root.join(file)).hexdigest == expected
    end

    methods = [
      [TimelogController, :index, TimelogController, 'app/controllers/timelog_controller.rb'],
      [TimelogController, :retrieve_time_entry_query, TimelogController, 'app/controllers/timelog_controller.rb'],
      [TimelogController, :time_entry_scope, TimelogController, 'app/controllers/timelog_controller.rb'],
      [TimelogController, :find_optional_project, ApplicationController, 'app/controllers/application_controller.rb'],
      [TimelogController, :authorize_global, ApplicationController, 'app/controllers/application_controller.rb'],
      [TimelogController, :api_offset_and_limit, ApplicationController, 'app/controllers/application_controller.rb'],
      [TimelogController, :record_project_usage, ApplicationController, 'app/controllers/application_controller.rb'],
      [TimelogController, :api_meta, ApplicationHelper, 'app/helpers/application_helper.rb'],
      [TimelogController, :retrieve_query, QueriesHelper, 'app/helpers/queries_helper.rb'],
      [TimeEntryQuery, :base_scope, TimeEntryQuery, 'app/models/time_entry_query.rb'],
      [TimeEntryQuery, :results_scope, TimeEntryQuery, 'app/models/time_entry_query.rb'],
      [TimeEntryQuery, :default_sort_criteria, TimeEntryQuery, 'app/models/time_entry_query.rb'],
      [TimeEntry, :visible?, TimeEntry, 'app/models/time_entry.rb'],
      [User, :name, User, 'app/models/user.rb'],
      [User, :allowed_to?, User, 'app/models/user.rb'],
      [CustomFieldsHelper, :render_api_custom_values, CustomFieldsHelper, 'app/helpers/custom_fields_helper.rb'],
      [Redmine::Views::Builders::Structure, :encode_value,
       Redmine::Views::Builders::Structure, 'lib/redmine/views/builders/structure.rb'],
      [Redmine::Views::Builders::Json, :output,
       Redmine::Views::Builders::Json, 'lib/redmine/views/builders/json.rb'],
      [IssuesController, :python_issue_detail_json_encoder?, IssuesController, 'app/controllers/issues_controller.rb']
    ]
    methods.all? do |owner, name, expected_owner, file|
      python_time_entry_index_builtin_method?(owner, name, expected_owner, file)
    end && IssuesController.allocate.send(:python_issue_detail_json_encoder?)
  rescue NameError
    false
  end

  def python_time_entry_index_builtin_hooks?
    expected = [Redmine::Hook::ViewListener,
                Redmine::PluginCompatibility::MegaCalendarIssueGuard::HeadHook]
    listeners = Redmine::Hook.listeners
    listeners.instance_of?(Array) && [[], expected].include?(listeners.map(&:class))
  end

  def python_time_entry_index_digest(values)
    encoded = values.map do |value|
      case value
      when NilClass then 'N:'.b
      when Integer then "I#{value}:".b
      when String
        part = value.encode(Encoding::UTF_8).b
        "S#{part.bytesize}:".b + part
      end
    end
    return nil if encoded.any?(&:nil?)

    Digest::SHA256.hexdigest(encoded.join)
  end

  def python_time_entry_index_preflight?
    return false unless python_time_entry_index_candidate_request?
    return false unless @python_time_entry_index_sql_wrote == false &&
                        request.session.to_hash == @python_time_entry_index_session_before &&
                        Rails.application.config.session_store == ActionDispatch::Session::CookieStore &&
                        ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i) &&
                        ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero? &&
                        ActiveSupport.escape_html_entities_in_json == true &&
                        ActiveSupport.escape_js_separators_in_json == true &&
                        ActiveSupport.use_standard_json_time_format == true &&
                        python_time_entry_index_builtins? &&
                        Setting.rest_api_enabled? && !Setting.login_required? &&
                        Setting.user_format == :firstname_lastname &&
                        Redmine::PluginLoader.directories.empty? &&
                        Redmine::Plugin.registered_plugins.empty? &&
                        python_time_entry_index_builtin_hooks?

    anonymous = User.current
    return false unless anonymous.instance_of?(AnonymousUser) && anonymous.persisted? &&
                        !anonymous.logged? && anonymous.oauth_scope.nil? &&
                        anonymous.id.instance_of?(Integer) && anonymous.id.between?(1, 2**63 - 1) &&
                        anonymous.status == Principal::STATUS_ANONYMOUS &&
                        anonymous.lastname == 'Anonymous' &&
                        AnonymousUser.unscoped.limit(2).pluck(:id, :lastname) == [[anonymous.id, 'Anonymous']]

    role = anonymous.builtin_role
    return false unless role.instance_of?(Role) && role.id.instance_of?(Integer) &&
                        role.id.between?(1, 2**63 - 1) && role.builtin == Role::BUILTIN_ANONYMOUS &&
                        role.has_permission?(:view_time_entries) &&
                        role.time_entries_visibility == 'all' &&
                        Role.where(builtin: Role::BUILTIN_ANONYMOUS).limit(2).pluck(:id) == [role.id] &&
                        !Member.joins(:principal).where(users: {type: ['AnonymousUser', 'GroupAnonymous']}).exists?

    role_row = Role.connection.select_one(
      "SELECT permissions, settings, time_entries_visibility FROM roles WHERE id = #{role.id} LIMIT 1"
    )
    return false unless role_row &&
                        role_row['permissions'] == role.read_attribute_before_type_cast(:permissions) &&
                        role_row['settings'] == role.read_attribute_before_type_cast(:settings) &&
                        role_row['time_entries_visibility'] == 'all' &&
                        role_row['permissions'].is_a?(String) && role_row['permissions'].bytesize <= 16384 &&
                        (role_row['settings'].nil? ||
                         (role_row['settings'].is_a?(String) && role_row['settings'].bytesize <= 16384))

    query = @query
    return false unless query.instance_of?(TimeEntryQuery) && query.new_record? && query.project.nil? &&
                        query.filters == {'spent_on' => {:operator => '*', :values => []}} &&
                        query.sort_criteria.to_a == [['spent_on', 'desc']] &&
                        query.group_by.blank? && @offset == 0 && @limit == 25 &&
                        @entry_count.instance_of?(Integer) && @entry_count.between?(0, 25) &&
                        @entries.instance_of?(Array) && @entries.length == @entry_count &&
                        !TimeEntryCustomField.exists?

    values = ['time-entry-index-v1', anonymous.id, role.id,
              role_row['permissions'], role_row['settings'], role_row['time_entries_visibility'],
              @entry_count, @offset, @limit]
    sort_keys = []
    @entries.each do |entry|
      return false unless entry.instance_of?(TimeEntry) && entry.issue_id.nil? &&
                          entry.visible?(anonymous) &&
                          !CustomValue.where(customized_type: 'TimeEntry', customized_id: entry.id).exists?

      project, user, activity = entry.project, entry.user, entry.activity
      return false unless project.instance_of?(Project) && project.status == Project::STATUS_ACTIVE &&
                          project.is_public? && project.parent_id.nil? &&
                          project.module_enabled?(:time_tracking) &&
                          user.instance_of?(User) && user.active? &&
                          user.name == "#{user.firstname} #{user.lastname}" &&
                          activity.instance_of?(TimeEntryActivity) && activity.active? &&
                          activity.project_id.nil?

      time_module = project.enabled_module('time_tracking')
      ids = [entry.id, project.id, user.id, activity.id, time_module&.id]
      return false unless ids.all? {|id| id.instance_of?(Integer) && id.between?(1, 2**63 - 1)}
      return false unless EnabledModule.where(project_id: project.id, name: 'time_tracking').
                          limit(2).pluck(:id) == [time_module.id]

      texts = [project.name, user.firstname, user.lastname, user.name, activity.name]
      return false unless texts.all? do |value|
        value.is_a?(String) && value.present? && value.valid_encoding? && value.bytesize <= 4096
      end

      comments = entry.comments
      return false unless comments.nil? || (comments.is_a?(String) && comments.valid_encoding? &&
                                            comments.bytesize <= 4096)
      return false unless entry.spent_on.instance_of?(Date) &&
                          [entry.created_on, entry.updated_on].all? do |value|
                            value.is_a?(Time) && value.utc_offset.zero? && value.nsec.zero?
                          end

      raw_hours = entry.read_attribute(:hours)
      return false unless raw_hours.instance_of?(Float) && raw_hours.finite? && raw_hours.between?(0, 1000)

      minutes = (raw_hours * 60).round
      return false unless (raw_hours * 60 - minutes).abs <= 1e-8

      cents = ((minutes * 100).to_r / 60).round
      return false unless entry.hours.round(2) == Rational(cents, 100)

      spent_on = entry.spent_on.iso8601
      created_on = entry.created_on.utc.iso8601
      updated_on = entry.updated_on.utc.iso8601
      sort_keys << [spent_on, created_on]
      values.push(entry.id, project.id, project.name, time_module.id,
                  user.id, user.name, activity.id, activity.name,
                  cents, comments, spent_on, created_on, updated_on)
    end
    return false unless sort_keys == sort_keys.uniq.sort.reverse &&
                        @python_time_entry_index_sql_wrote == false &&
                        request.session.to_hash == @python_time_entry_index_session_before

    digest = python_time_entry_index_digest(values)
    return false unless digest

    head :no_content,
         'Cache-Control' => 'no-cache',
         'X-Redmine-Python-Time-Entry-Index-Preflight' => 'approved',
         'X-Redmine-Python-Time-Entry-Index-IDs' => @entries.map(&:id).join(','),
         'X-Redmine-Python-Time-Entry-Index-Count' => @entry_count.to_s,
         'X-Redmine-Python-Time-Entry-Index-Anonymous-ID' => anonymous.id.to_s,
         'X-Redmine-Python-Time-Entry-Index-Role-ID' => role.id.to_s,
         'X-Redmine-Python-Time-Entry-Index-Digest' => digest
    true
  rescue ArgumentError, EncodingError, TypeError, IOError, SystemCallError, ActiveRecord::ActiveRecordError
    false
  end

  def python_time_entry_detail_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_TIME_ENTRY_DETAIL_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Time-Entry-Detail-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_TIME_ENTRY_DETAIL_OWNER'] == '1'
    return false unless token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String)
    return false unless @time_entry.instance_of?(TimeEntry) && @project.instance_of?(Project)
    return false unless request.get? && request.format.json? && request.query_string.empty?
    return false unless @time_entry.id.is_a?(Integer) && @time_entry.id.positive? && @time_entry.id <= 2**63 - 1
    return false unless params[:id].to_s == @time_entry.id.to_s &&
                        request.path == "/time_entries/#{@time_entry.id}.json"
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

    admin = User.current
    return false unless admin.instance_of?(User) && admin.id.is_a?(Integer) && admin.id.positive? &&
                        admin.active? && admin.admin?
    return false unless request.headers['X-Redmine-API-Key'].present? ||
                        /\A(?:Basic|Bearer) /i.match?(request.authorization.to_s)

    unsupported_headers = %w[If-Match If-None-Match If-Modified-Since If-Unmodified-Since If-Range Range X-Redmine-Nometa]
    return false if unsupported_headers.any? {|name| !request.headers[name].nil?}
    return false unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    return false unless ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero?
    return false unless Setting.rest_api_enabled? && Setting.user_format == :firstname_lastname

    project = @project
    return false unless project.active? && project.is_public? && @time_entry.project_id == project.id

    time_module = project.enabled_module('time_tracking')
    issue_module = project.enabled_module('issue_tracking')
    return false unless time_module && admin.allowed_to?(:view_time_entries, project)

    issue = @time_entry.issue
    issue_id = @time_entry.issue_id
    if issue_id
      return false unless issue.instance_of?(Issue) && issue.id == issue_id &&
                          issue.project_id == project.id && issue_module
    end
    entry_user = @time_entry.user
    return false unless entry_user.instance_of?(User) && entry_user.active?

    activity = @time_entry.activity
    return false unless activity.instance_of?(TimeEntryActivity) && activity.active? &&
                        activity.project_id.nil?
    return false if TimeEntryCustomField.exists?
    return false if CustomValue.where(:customized_type => 'TimeEntry', :customized_id => @time_entry.id).exists?

    plugin_directories = Redmine::PluginLoader.directories
    return false unless plugin_directories.is_a?(Array) && plugin_directories.empty?
    return false unless Redmine::Plugin.registered_plugins.empty?
    return false unless ActiveSupport::SecurityUtils.secure_compare(token, marker)

    ids = [project.id, time_module.id, issue_module&.id, issue_id,
           entry_user.id, activity.id, admin.id].compact
    return false unless ids.all? {|id| id.is_a?(Integer) && id.positive? && id <= 2**63 - 1}

    strings = [project.name, entry_user.firstname, entry_user.lastname, activity.name]
    return false unless strings.all? do |value|
      value.is_a?(String) && value.present? && value.valid_encoding? && value.bytesize <= 4096
    end

    comments = @time_entry.comments
    return false unless comments.nil? || (comments.is_a?(String) && comments.valid_encoding? &&
                                          comments.bytesize <= 4096)
    return false unless @time_entry.spent_on.instance_of?(Date)

    times = [@time_entry.created_on, @time_entry.updated_on]
    return false unless times.all? {|value| value.respond_to?(:nsec) && value.nsec.zero?}

    raw_hours = @time_entry.read_attribute(:hours)
    return false unless raw_hours.instance_of?(Float) && raw_hours.finite? && raw_hours.between?(0, 1000)

    minutes = (raw_hours * 60).round
    return false unless (raw_hours * 60 - minutes).abs <= 1e-8

    cents = ((minutes * 100).to_r / 60).round
    return false unless @time_entry.hours.round(2) == Rational(cents, 100)

    values = [@time_entry.id, project.id, project.name, 1, 1,
              time_module.id, issue_module&.id, issue_id, entry_user.id,
              entry_user.firstname, entry_user.lastname, activity.id,
              activity.name, admin.id, minutes, cents, comments,
              @time_entry.spent_on.iso8601, @time_entry.created_on.utc.iso8601,
              @time_entry.updated_on.utc.iso8601, 'firstname_lastname']
    digest_input = values.map do |value|
      case value
      when nil then 'N'.b
      when Integer then "I#{value}:".b
      when String
        encoded = value.encode(Encoding::UTF_8).b
        "S#{encoded.bytesize}:".b + encoded
      end
    end.join
    digest = Digest::SHA256.hexdigest(digest_input)

    head :no_content,
         'X-Redmine-Python-Time-Entry-Detail-Preflight' => 'approved',
         'X-Redmine-Python-Time-Entry-Detail-Entry-ID' => @time_entry.id.to_s,
         'X-Redmine-Python-Time-Entry-Detail-Project-ID' => project.id.to_s,
         'X-Redmine-Python-Time-Entry-Detail-Admin-ID' => admin.id.to_s,
         'X-Redmine-Python-Time-Entry-Detail-Digest' => digest
    true
  rescue ArgumentError, EncodingError, TypeError, IOError, ActiveRecord::ActiveRecordError
    false
  end

  def find_time_entry
    @time_entry = TimeEntry.find(params[:id])
    raise Unauthorized unless @time_entry.visible?

    @project = @time_entry.project
  rescue ActiveRecord::RecordNotFound
    render_404
  end

  def check_editability
    unless @time_entry.editable_by?(User.current)
      render_403
      return false
    end
  end

  def find_time_entries
    @time_entries = TimeEntry.find_with_preloads(params[:id] || params[:ids])

    raise ActiveRecord::RecordNotFound if @time_entries.empty?
    raise Unauthorized unless @time_entries.all? {|t| t.editable_by?(User.current)}

    find_project_from_items(@time_entries)
  rescue ActiveRecord::RecordNotFound
    render_404
  end

  def find_optional_issue
    if params[:issue_id].present?
      @issue = Issue.find(params[:issue_id])
      @project = @issue.project
      authorize
    else
      find_optional_project
    end
  end

  # Returns the TimeEntry scope for index and report actions
  def time_entry_scope(options={})
    @query.results_scope(options)
  end

  def retrieve_time_entry_query
    retrieve_query(TimeEntryQuery, false, :defaults => @default_columns_names)
  end

  def query_error(exception)
    session.delete(:time_entry_query)
    super
  end
end
