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
require 'redmine/project_issue_index_owner_guard'

class IssuesController < ApplicationController
  PYTHON_ISSUE_INDEX_VIEW_SHA256 = 'd41b890aacbf7cee50359c520004a267783048a96798a80e91f49981e3678718'
  PYTHON_ISSUE_INDEX_QUERY_SHA256 = 'dfe95265424d7a30fdae6ed36444358029107f5d75dba9868b0ae0ccaeca9112'
  PYTHON_ISSUE_INDEX_BASE_QUERY_SHA256 = 'bba4df3816545de860d925aaf7b171797f6db64656807a8ec07d98888ad0b41a'
  PYTHON_ISSUE_INDEX_QUERY_HELPER_SHA256 = '7b9f975b8f4ce8fdc0cf3a143f34cae09ffb25d7d469a1c3026df452118151a7'
  PYTHON_ISSUE_INDEX_ISSUE_SHA256 = '50f3ba9711f1fe084bacefe8731837d07ce51adcd4cc31fd3ba474a98136eee8'
  PYTHON_ISSUE_INDEX_VIEW_HOOK_SHA256 = 'ab6edc6ebe80e3b377bb5c7688fa494d7bdc70bbd931a7bd01d9404c16409a1a'
  PYTHON_ISSUE_INDEX_MEGA_CALENDAR_SHA256 = 'a0a6d4e8cd26fe4df2844045dc7c70227967153f0e7a0cdae74b30803815f0e5'
  PYTHON_ISSUE_DETAIL_VIEW_SHA256 = 'ed1c4c02a229916758a99cda1983fc7c92a466cf1ceea5519a645d9b686d52d2'
  PYTHON_ISSUE_DETAIL_STRUCTURE_SHA256 = '33fd36e7993d53b0adff93b1c65790befeb625bfbe372a79adb75499bb88981b'
  PYTHON_ISSUE_DETAIL_JSON_SHA256 = '119d4369ff99807077bc78684be8270d61d88e10ae302405a5697f8a7dee5fd9'
  PYTHON_ISSUE_DETAIL_AS_ENCODING_SHA256 = '429aa42e84467324d7bdef291fc6e1e695dceb2882a3826e43170a6a4fef765f'
  PYTHON_ISSUE_DETAIL_AS_OBJECT_JSON_SHA256 = 'fb318589f6f1c6fe97bbafaf0b2e93528f53aa518f359fc83ffeda01521cae1c'
  PYTHON_ISSUE_DETAIL_JSON_221_COMMON_SHA256 = '4517bbea2ec577573dae3b065171e9c2fb73c2b47952a0359c7ae13e8c9dafb1'
  PYTHON_ISSUE_DETAIL_JSON_221_STATE_SHA256 = '4eb20f9738d4be3df512b1e7adfef44e6dc72c47167c340b2eb27d1a79ff679f'
  PYTHON_ISSUE_DETAIL_JSON_330_COMMON_SHA256 = 'f8567b712f3bfada3c3a49c5795c98f515a0b0e39f10d46f2982b469526df0de'
  PYTHON_ISSUE_DETAIL_JSON_330_STATE_SHA256 = '103dae0b2e13aa9dd5e9985f83480c3db34522f4a6601b4ccc3b4108de0b4ec3'
  PYTHON_ISSUE_DETAIL_MAX_TEXT_BYTES = 4096
  PYTHON_ISSUE_DETAIL_MAX_DESCRIPTION_BYTES = 32768
  PYTHON_ISSUE_DETAIL_MAX_ROLE_BYTES = 16384

  default_search_scope :issues

  prepend_around_action :track_python_issue_detail_sql, :only => :show
  prepend_around_action :track_python_issue_index_sql, :only => :index
  before_action :find_issue, :only => [:show, :edit, :update, :issue_tab]
  before_action :find_issues, :only => [:bulk_edit, :bulk_update, :destroy]
  before_action :authorize, :except => [:index, :new, :create]
  before_action :find_optional_project, :only => [:index, :new, :create]
  before_action :build_new_issue_from_params, :only => [:new, :create]
  accept_atom_auth :index, :show
  accept_api_auth :index, :show, :create, :update, :destroy

  rescue_from Query::StatementInvalid, :with => :query_statement_invalid
  rescue_from Query::QueryError, :with => :query_error

  helper :journals
  helper :projects
  helper :custom_fields
  helper :issue_relations
  helper :watchers
  helper :attachments
  helper :queries
  include QueriesHelper
  helper :repositories
  helper :timelog

  def index
    python_candidate = python_issue_index_candidate_request?
    python_project_candidate = python_project_issue_index_candidate_request?
    use_session = !request.format.csv?
    retrieve_default_query(use_session)
    retrieve_query(IssueQuery, use_session)

    if @query.valid?
      respond_to do |format|
        format.html do
          @issue_count = @query.issue_count
          @issue_pages = Paginator.new @issue_count, per_page_option, params['page']
          @issues = @query.issues(:offset => @issue_pages.offset, :limit => @issue_pages.per_page)
          render :layout => !request.xhr?
        end
        format.api do
          python_issue_index_select_api
          return if python_candidate && python_issue_index_preflight?
          return if python_project_candidate && python_project_issue_index_preflight?
        end
        format.atom do
          issues = @query.issues(:limit => Setting.feeds_limit.to_i)
          render_feed(issues,
                      :title => "#{@project || Setting.app_title}: #{l(:label_issue_plural)}")
        end
        format.csv do
          issues = @query.issues(:limit => Setting.issues_export_limit.to_i)
          send_data(query_to_csv(issues, @query, params[:csv]),
                    :type => 'text/csv; header=present', :filename => "#{filename_for_export(@query, 'issues')}.csv")
        end
        format.pdf do
          @issues = @query.issues(:limit => Setting.issues_export_limit.to_i)
          send_file_headers! :type => 'application/pdf', :filename => "#{filename_for_export(@query, 'issues')}.pdf"
        end
      end
    else
      respond_to do |format|
        format.html {render :layout => !request.xhr?}
        format.any(:atom, :csv, :pdf) {head :unprocessable_content}
        format.api {render_validation_errors(@query)}
      end
    end
  rescue ActiveRecord::RecordNotFound
    render_404
  end

  def show
    if !api_request? || include_in_api_response?('journals')
      @journals = @issue.visible_journals_with_index
      @journals.reverse! if User.current.wants_comments_in_reverse_order?
    end
    if !api_request? || include_in_api_response?('relations')
      @relations = @issue.relations.select {|r| r.other_issue(@issue)&.visible?}
    end
    if !api_request? || include_in_api_response?('allowed_statuses')
      @allowed_statuses = @issue.new_statuses_allowed_to(User.current)
    end

    if User.current.allowed_to?(:view_time_entries, @project)
      Issue.load_visible_spent_hours([@issue])
      Issue.load_visible_total_spent_hours([@issue])
    end

    respond_to do |format|
      format.html do
        @priorities = IssuePriority.active
        if @project.module_enabled?(:time_tracking)
          @time_entry = TimeEntry.new(:issue => @issue, :project => @issue.project)
          @time_entries = @issue.time_entries.visible.preload(:activity, :user)
        else
          @time_entry = nil
          @time_entries = []
        end
        @relation = IssueRelation.new
        @has_changesets = @issue.changesets.visible.preload(:repository, :user).exists?
        retrieve_previous_and_next_issue_ids
        render :template => 'issues/show'
      end
      format.api do
        if include_in_api_response?('changesets')
          @changesets = @issue.changesets.visible.preload(:repository, :user).to_a
          @changesets.reverse! if User.current.wants_comments_in_reverse_order?
        end
        return if python_issue_detail_preflight?
      end
      format.atom do
        render :template => 'journals/index', :layout => false,
        :content_type => 'application/atom+xml'
      end
      format.pdf do
        send_file_headers!(:type => 'application/pdf',
                           :filename => "#{@project.identifier}-#{@issue.id}.pdf")
      end
    end
  end

  def new
    respond_to do |format|
      format.html {render :action => 'new', :layout => !request.xhr?}
      format.js
    end
  end

  def create
    unless User.current.allowed_to?(:add_issues, @issue.project, :global => true)
      raise ::Unauthorized
    end

    call_hook(:controller_issues_new_before_save, {:params => params, :issue => @issue})
    @issue.save_attachments(params[:attachments] || (params[:issue] && params[:issue][:uploads]))
    if @issue.save
      call_hook(:controller_issues_new_after_save, {:params => params, :issue => @issue})
      respond_to do |format|
        format.html do
          render_attachment_warning_if_needed(@issue)
          flash[:notice] =
            l(:notice_issue_successful_create,
              :id => view_context.link_to("##{@issue.id}", issue_path(@issue),
                                          :title => @issue.subject))
          redirect_after_create
        end
        format.api do
          render :action => 'show', :status => :created,
          :location => issue_url(@issue)
        end
      end
      return
    else
      respond_to do |format|
        format.html do
          if @issue.project.nil?
            render_error :status => 422
          else
            render :action => 'new'
          end
        end
        format.api  {render_validation_errors(@issue)}
      end
    end
  end

  def edit
    return unless update_issue_from_params

    respond_to do |format|
      format.html {}
      format.js
    end
  end

  def update
    return unless update_issue_from_params

    attachments = params[:attachments] || params.dig(:issue, :uploads)
    if @issue.attachments_addable?
      @issue.save_attachments(attachments)
    else
      attachments = attachments.to_unsafe_hash if attachments.respond_to?(:to_unsafe_hash)
      if [Hash, Array].any? { |klass| attachments.is_a?(klass) } && attachments.any?
        flash[:warning] = l(:warning_attachments_not_saved, attachments.size)
      end
    end

    saved = false
    begin
      saved = save_issue_with_child_records
    rescue ActiveRecord::StaleObjectError
      @issue.detach_saved_attachments
      @conflict = true
      if params[:last_journal_id]
        @conflict_journals = @issue.journals_after(params[:last_journal_id]).to_a
        unless User.current.allowed_to?(:view_private_notes, @issue.project)
          @conflict_journals.reject!(&:private_notes?)
        end
      end
    end

    if saved
      render_attachment_warning_if_needed(@issue)
      unless @issue.current_journal.new_record? || params[:no_flash]
        flash[:notice] = l(:notice_successful_update)
      end
      respond_to do |format|
        format.html do
          redirect_back_or_default issue_path(@issue),
            flash: { previous_and_next_issue_ids: previous_and_next_issue_ids_params }
        end
        format.api  {render_api_ok}
      end
    else
      respond_to do |format|
        format.html {render :action => 'edit'}
        format.api  {render_validation_errors(@issue)}
      end
    end
  end

  def issue_tab
    return render_error :status => 422 unless request.xhr?

    tab = params[:name]

    case tab
    when 'time_entries'
      @time_entries = @issue.time_entries.visible.preload(:activity, :user).to_a
      render :partial => 'issues/tabs/time_entries', :locals => {:time_entries => @time_entries}
    when 'changesets'
      @changesets = @issue.changesets.visible.preload(:repository, :user).to_a
      @changesets.reverse! if User.current.wants_comments_in_reverse_order?
      render :partial => 'issues/tabs/changesets', :locals => {:changesets => @changesets, :project => @project}
    end
  end

  # Bulk edit/copy a set of issues
  def bulk_edit
    @issues.sort!
    @copy = params[:copy].present?
    @notes = params[:notes]

    if @copy
      unless User.current.allowed_to?(:copy_issues, @projects)
        raise ::Unauthorized
      end
    else
      unless @issues.all?(&:attributes_editable?)
        raise ::Unauthorized
      end
    end

    edited_issues = Issue.where(:id => @issues.map(&:id)).to_a

    @values_by_custom_field = {}
    edited_issues.each do |issue|
      issue.custom_field_values.each do |c|
        if c.value_present?
          @values_by_custom_field[c.custom_field] ||= []
          @values_by_custom_field[c.custom_field] << issue.id
        end
      end
    end

    @allowed_projects = Issue.allowed_target_projects
    if params[:issue]
      @target_project = @allowed_projects.detect {|p| p.id.to_s == params[:issue][:project_id].to_s}
      if @target_project
        target_projects = [@target_project]
        edited_issues.each {|issue| issue.project = @target_project}
      end
    end
    target_projects ||= @projects

    @trackers = target_projects.map {|p| Issue.allowed_target_trackers(p)}.reduce(:&)
    if params[:issue]
      @target_tracker = @trackers.detect {|t| t.id.to_s == params[:issue][:tracker_id].to_s}
      if @target_tracker
        edited_issues.each {|issue| issue.tracker = @target_tracker}
      end
    end

    if @copy
      # Copied issues will get their default statuses
      @available_statuses = []
    else
      @available_statuses = edited_issues.map(&:new_statuses_allowed_to).reduce(:&)
    end
    if params[:issue]
      @target_status = @available_statuses.detect {|t| t.id.to_s == params[:issue][:status_id].to_s}
      if @target_status
        edited_issues.each {|issue| issue.status = @target_status}
      end
    end

    edited_issues.each do |issue|
      issue.custom_field_values.each do |c|
        if c.value_present? && @values_by_custom_field[c.custom_field]
          @values_by_custom_field[c.custom_field].delete(issue.id)
        end
      end
    end
    @values_by_custom_field.delete_if {|k, v| v.blank?}
    @custom_fields =
      edited_issues.map{|i| i.editable_custom_fields}.
        reduce(:&).select {|field| field.format.bulk_edit_supported}
    @assignables = target_projects.map(&:assignable_users).reduce(:&)
    @versions = target_projects.map {|p| p.shared_versions.open}.reduce(:&)
    @categories = target_projects.map {|p| p.issue_categories}.reduce(:&)
    if @copy
      @attachments_present = @issues.detect {|i| i.attachments.any?}.present? &&
                               (Setting.copy_attachments_on_issue_copy == 'ask')
      @subtasks_present = @issues.detect {|i| !i.leaf?}.present?
      @watchers_present = User.current.allowed_to?(:add_issue_watchers, @projects) &&
                            Watcher.where(:watchable_type => 'Issue',
                                          :watchable_id => @issues.map(&:id)).exists?
    end

    @safe_attributes = edited_issues.map(&:safe_attribute_names).reduce(:&)

    @issue_params = params[:issue] || {}
    @issue_params[:custom_field_values] ||= {}
  end

  def bulk_update
    @issues.sort!
    @copy = params[:copy].present?

    attributes = parse_params_for_bulk_update(params[:issue])
    copy_subtasks = (params[:copy_subtasks] == '1')
    copy_watchers = (params[:copy_watchers] == '1')

    if @copy
      unless User.current.allowed_to?(:copy_issues, @projects)
        raise ::Unauthorized
      end

      target_projects = @projects
      if attributes['project_id'].present?
        target_projects = Project.where(:id => attributes['project_id']).to_a
      end
      unless User.current.allowed_to?(:add_issues, target_projects)
        raise ::Unauthorized
      end

      unless User.current.allowed_to?(:add_issue_watchers, @projects)
        copy_watchers = false
      end
    else
      unless @issues.all?(&:attributes_editable?)
        raise ::Unauthorized
      end
    end

    unsaved_issues = []
    saved_issues = []

    if @copy && copy_subtasks
      # Descendant issues will be copied with the parent task
      # Don't copy them twice
      @issues.reject! {|issue| @issues.detect {|other| issue.is_descendant_of?(other)}}
    end

    @issues.each do |orig_issue|
      orig_issue.reload
      if @copy
        issue = orig_issue.copy(
          {},
          :attachments => copy_attachments?(params[:copy_attachments]),
          :subtasks => copy_subtasks,
          :watchers => copy_watchers,
          :link => link_copy?(params[:link_copy])
        )
      else
        issue = orig_issue
      end
      journal = issue.init_journal(User.current, params[:notes])
      issue.safe_attributes = attributes
      call_hook(:controller_issues_bulk_edit_before_save, {:params => params, :issue => issue})
      if issue.save
        saved_issues << issue
        call_hook(:controller_issues_bulk_edit_after_save, {:params => params, :issue => issue, :journal => journal})
      else
        unsaved_issues << orig_issue
      end
    end

    if unsaved_issues.empty?
      flash[:notice] = l(:notice_successful_update) unless saved_issues.empty?
      if params[:follow]
        if @issues.size == 1 && saved_issues.size == 1
          redirect_to issue_path(saved_issues.first)
        elsif saved_issues.map(&:project).uniq.size == 1
          redirect_to project_issues_path(saved_issues.map(&:project).first)
        end
      else
        redirect_back_or_default _project_issues_path(@project)
      end
    else
      @saved_issues = @issues
      @unsaved_issues = unsaved_issues
      @issues = Issue.visible.where(:id => @unsaved_issues.map(&:id)).to_a
      bulk_edit
      render :action => 'bulk_edit'
    end
  end

  def destroy
    raise Unauthorized unless @issues.all?(&:deletable?)

    # all issues and their descendants are about to be deleted
    issues_and_descendants_ids = Issue.self_and_descendants(@issues).pluck(:id)
    time_entries = TimeEntry.where(:issue_id => issues_and_descendants_ids)
    @hours = time_entries.sum(:hours).to_f

    if @hours > 0
      case params[:todo]
      when 'destroy'
        # nothing to do
      when 'nullify'
        if Setting.timelog_required_fields.include?('issue_id')
          flash.now[:error] = l(:field_issue) + " " + ::I18n.t('activerecord.errors.messages.blank')
          return
        else
          time_entries.update_all(:issue_id => nil)
        end
      when 'reassign'
        reassign_to = @project && @project.issues.find_by_id(params[:reassign_to_id])
        if reassign_to.nil?
          flash.now[:error] = l(:error_issue_not_found_in_project)
          return
        elsif issues_and_descendants_ids.include?(reassign_to.id)
          flash.now[:error] = l(:error_cannot_reassign_time_entries_to_an_issue_about_to_be_deleted)
          return
        else
          time_entries.update_all(:issue_id => reassign_to.id, :project_id => reassign_to.project_id)
        end
      else
        # display the destroy form if it's a user request
        return unless api_request?
      end
    end
    @issues.each do |issue|
      begin
        issue.reload.destroy
      rescue ::ActiveRecord::RecordNotFound # raised by #reload if issue no longer exists
        # nothing to do, issue was already deleted (eg. by a parent)
      end
    end
    respond_to do |format|
      format.html do
        flash[:notice] = l(:notice_successful_delete)
        redirect_back_or_default _project_issues_path(@project)
      end
      format.api  {render_api_ok}
    end
  end

  # Overrides Redmine::MenuManager::MenuController::ClassMethods for
  # when the "New issue" tab is enabled
  def current_menu_item
    if Setting.new_item_menu_tab == '1' && [:new, :create].include?(action_name.to_sym)
      :new_issue
    else
      super
    end
  end

  private

  def python_issue_index_select_api
    @offset, @limit = api_offset_and_limit
    @query.column_names = %w(author)
    @issue_count = @query.issue_count
    @issues = @query.issues(:offset => @offset, :limit => @limit)
    Issue.load_visible_relations(@issues) if include_in_api_response?('relations')
    if User.current.allowed_to?(:view_time_entries, nil, :global => true)
      Issue.load_visible_spent_hours(@issues)
      Issue.load_visible_total_spent_hours(@issues)
    end
  end

  def track_python_issue_index_sql
    return yield unless python_issue_index_candidate_request? ||
                        python_project_issue_index_candidate_request?

    @python_issue_index_sql_wrote = false
    @python_issue_index_session_before = request.session.to_hash.deep_dup
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      @python_issue_index_sql_wrote = true unless /\ASELECT\b/i.match?(payload[:sql].to_s.lstrip)
    end
    begin
      yield
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def python_issue_index_builtins?
    files = {
      'app/views/issues/index.api.rsb' => PYTHON_ISSUE_INDEX_VIEW_SHA256,
      'app/models/issue_query.rb' => PYTHON_ISSUE_INDEX_QUERY_SHA256,
      'app/models/query.rb' => PYTHON_ISSUE_INDEX_BASE_QUERY_SHA256,
      'app/helpers/queries_helper.rb' => PYTHON_ISSUE_INDEX_QUERY_HELPER_SHA256,
      'app/models/issue.rb' => PYTHON_ISSUE_INDEX_ISSUE_SHA256,
      'lib/redmine/hook/view_listener.rb' => PYTHON_ISSUE_INDEX_VIEW_HOOK_SHA256,
      'lib/redmine/plugin_compatibility/mega_calendar_issue_guard.rb' => PYTHON_ISSUE_INDEX_MEGA_CALENDAR_SHA256
    }
    return false unless files.all? do |file, expected|
      Digest::SHA256.file(Rails.root.join(file)).hexdigest == expected
    end

    methods = [
      [IssuesController, :index, IssuesController, 'app/controllers/issues_controller.rb'],
      [IssuesController, :python_issue_index_select_api, IssuesController, 'app/controllers/issues_controller.rb'],
      [IssuesController, :find_optional_project, ApplicationController, 'app/controllers/application_controller.rb'],
      [IssuesController, :authorize_global, ApplicationController, 'app/controllers/application_controller.rb'],
      [IssuesController, :api_offset_and_limit, ApplicationController, 'app/controllers/application_controller.rb'],
      [IssuesController, :api_meta, ApplicationHelper, 'app/helpers/application_helper.rb'],
      [IssuesController, :retrieve_query, QueriesHelper, 'app/helpers/queries_helper.rb'],
      [IssueQuery, :issue_count, IssueQuery, 'app/models/issue_query.rb'],
      [IssueQuery, :issues, IssueQuery, 'app/models/issue_query.rb'],
      [IssueQuery, :issue_ids, IssueQuery, 'app/models/issue_query.rb'],
      [IssueQuery, :base_scope, IssueQuery, 'app/models/issue_query.rb']
    ]
    methods.all? do |owner, name, expected_owner, file|
      python_issue_detail_builtin_method?(owner, name, expected_owner, file)
    end && python_issue_detail_builtins?
  end

  def python_issue_index_candidate_request?
    token = ENV['REDMINE_PYTHON_FRONT_ISSUE_INDEX_CERTIFY_TOKEN']
    marker = request.headers['X-Redmine-Python-Issue-Index-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_ISSUE_INDEX_CERTIFY'] == '1' &&
                        token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String) &&
                        ActiveSupport::SecurityUtils.secure_compare(token, marker) &&
                        request.get? && request.path == '/issues.json' && request.format.json? &&
                        request.query_string.empty? && request.content_length.to_i.zero?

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

  def python_project_issue_index_candidate_request?
    token = ENV['REDMINE_PYTHON_FRONT_PROJECT_ISSUE_INDEX_CERTIFY_TOKEN']
    marker = request.headers['X-Redmine-Python-Project-Issue-Index-Preflight']
    identifier = params[:project_id]
    return false unless ENV['REDMINE_PYTHON_FRONT_PROJECT_ISSUE_INDEX_CERTIFY'] == '1' &&
                        token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String) &&
                        ActiveSupport::SecurityUtils.secure_compare(token, marker) &&
                        identifier.is_a?(String) &&
                        identifier.match?(/\A[a-z][a-z0-9_-]{0,49}\z/) &&
                        request.get? && request.format.json? &&
                        request.path == "/projects/#{identifier}/issues.json" &&
                        request.query_string.empty? && request.content_length.to_i.zero?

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

  def python_issue_index_builtin_hooks?
    expected = [Redmine::Hook::ViewListener,
                Redmine::PluginCompatibility::MegaCalendarIssueGuard::HeadHook]
    listeners = Redmine::Hook.listeners
    listeners.instance_of?(Array) && [[], expected].include?(listeners.map(&:class)) &&
      python_issue_detail_builtin_method?(
        expected.last, :view_layouts_base_html_head, expected.last,
        'lib/redmine/plugin_compatibility/mega_calendar_issue_guard.rb'
      )
  end

  def python_issue_index_session_restorable?
    baseline = @python_issue_index_session_before
    current = request.session.to_hash
    baseline.instance_of?(Hash) && current.except('issue_query', :issue_query) ==
      baseline.except('issue_query', :issue_query)
  end

  def python_issue_index_restore_session
    return false unless python_issue_index_session_restorable?

    baseline = @python_issue_index_session_before
    if baseline.key?('issue_query') || baseline.key?(:issue_query)
      request.session[:issue_query] = baseline.fetch('issue_query') {baseline[:issue_query]}
    else
      request.session.delete(:issue_query)
    end
    request.session.to_hash == baseline
  end

  def python_issue_index_preflight?
    return false unless python_issue_index_candidate_request?

    return false unless @python_issue_index_sql_wrote == false &&
                        python_issue_index_session_restorable? &&
                        Rails.application.config.session_store == ActionDispatch::Session::CookieStore &&
                        ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i) &&
                        ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero? &&
                        ActiveSupport.escape_html_entities_in_json == true &&
                        ActiveSupport.escape_js_separators_in_json == true &&
                        ActiveSupport.use_standard_json_time_format == true &&
                        python_issue_detail_json_encoder? && python_issue_index_builtins? &&
                        Setting.rest_api_enabled? && !Setting.login_required? &&
                        Setting.user_format == :firstname_lastname &&
                        Redmine::PluginLoader.directories.empty? &&
                        Redmine::Plugin.registered_plugins.empty? &&
                        python_issue_index_builtin_hooks?

    anonymous = User.current
    return false unless anonymous.instance_of?(AnonymousUser) && anonymous.persisted? &&
                        anonymous.logged? == false && python_issue_detail_id?(anonymous.id) &&
                        anonymous.status == Principal::STATUS_ANONYMOUS &&
                        anonymous.lastname == 'Anonymous' &&
                        AnonymousUser.unscoped.limit(2).pluck(:id, :lastname) == [[anonymous.id, 'Anonymous']]

    role = anonymous.builtin_role
    return false unless role.instance_of?(Role) && python_issue_detail_id?(role.id) &&
                        role.builtin == Role::BUILTIN_ANONYMOUS &&
                        role.has_permission?(:view_issues) && role.permissions_all_trackers?(:view_issues) &&
                        !role.has_permission?(:view_time_entries) &&
                        Role.where(builtin: Role::BUILTIN_ANONYMOUS).limit(2).pluck(:id) == [role.id] &&
                        !Member.joins(:principal).where(users: {type: 'GroupAnonymous'}).exists?

    role_row = Role.connection.select_one("SELECT permissions, settings FROM roles WHERE id = #{role.id} LIMIT 1")
    return false unless role_row &&
                        role_row['permissions'] == role.read_attribute_before_type_cast(:permissions) &&
                        role_row['settings'] == role.read_attribute_before_type_cast(:settings) &&
                        python_issue_detail_text?(role_row['permissions'], PYTHON_ISSUE_DETAIL_MAX_ROLE_BYTES) &&
                        (role_row['settings'].nil? ||
                         python_issue_detail_text?(role_row['settings'], PYTHON_ISSUE_DETAIL_MAX_ROLE_BYTES))

    query = @query
    return false unless query.instance_of?(IssueQuery) && query.new_record? && query.project.nil? &&
                        query.filters == {'status_id' => {:operator => 'o', :values => ['']}} &&
                        query.sort_criteria.to_a == [['id', 'desc']] &&
                        query.group_by.blank? && query.column_names == [:author] &&
                        query.totalable_names.empty? && @offset == 0 && @limit == 25 &&
                        @issue_count.instance_of?(Integer) && @issue_count.between?(0, 25) &&
                        @issues.instance_of?(Array) && @issues.length == @issue_count &&
                        !IssueCustomField.exists?

    ids = @issues.map(&:id)
    return false unless ids.all? {|id| python_issue_detail_id?(id)} &&
                        ids == ids.uniq.sort.reverse &&
                        @query.issue_ids(:offset => 0, :limit => 26) == ids

    values = ['issue-index-v1', anonymous.id, role.id, role_row['permissions'],
              role_row['settings'], @issue_count, @offset, @limit]
    @issues.each do |issue|
      return false unless issue.instance_of?(Issue) && issue.is_private? == false &&
                          issue.parent_id.nil? && issue.leaf? &&
                          !Issue.where(parent_id: issue.id).exists? &&
                          [issue.assigned_to_id, issue.category_id, issue.fixed_version_id].all?(&:nil?) &&
                          issue.estimated_hours.nil? && issue.total_estimated_hours.nil? &&
                          !CustomValue.where(customized_type: 'Issue', customized_id: issue.id).exists? &&
                          !Attachment.where(container_type: 'Issue', container_id: issue.id).exists? &&
                          !IssueRelation.where(issue_from_id: issue.id).or(IssueRelation.where(issue_to_id: issue.id)).exists? &&
                          !TimeEntry.where(issue_id: issue.id).exists?

      project, tracker, status, priority, author =
        issue.project, issue.tracker, issue.status, issue.priority, issue.author
      return false unless project.instance_of?(Project) && project.status == Project::STATUS_ACTIVE &&
                          project.is_public? && project.parent_id.nil? &&
                          project.module_enabled?(:issue_tracking) && issue.visible?(anonymous) &&
                          tracker.instance_of?(Tracker) && status.instance_of?(IssueStatus) &&
                          status.is_closed == false && priority.instance_of?(IssuePriority) &&
                          author.instance_of?(User) && author.status == Principal::STATUS_ACTIVE &&
                          author.name == "#{author.firstname} #{author.lastname}"
      return false unless [issue.id, project.id, tracker.id, status.id, priority.id, author.id].all? do |id|
        python_issue_detail_id?(id)
      end

      texts = [project.name, tracker.name, status.name, priority.name,
               author.firstname, author.lastname, author.name, issue.subject]
      return false unless texts.all? {|value| python_issue_detail_text?(value, 4096, required: true)} &&
                          (issue.description.nil? || python_issue_detail_text?(issue.description, 8192)) &&
                          issue.done_ratio.instance_of?(Integer) && issue.done_ratio.between?(0, 100)

      dates = [python_issue_detail_date(issue.start_date), python_issue_detail_date(issue.due_date)]
      times = [python_issue_detail_time(issue.created_on, required: true),
               python_issue_detail_time(issue.updated_on, required: true),
               python_issue_detail_time(issue.closed_on)]
      return false if (dates + times).any?(false)

      values.push(issue.id, project.id, project.name, tracker.id, tracker.name,
                  status.id, status.name, false, priority.id, priority.name,
                  author.id, author.name, issue.subject, issue.description,
                  *dates, issue.done_ratio, false, nil, nil, *times)
    end
    return false if @python_issue_index_sql_wrote ||
                    !python_issue_index_session_restorable?

    digest = python_issue_detail_digest(values)
    return false unless digest
    return false unless python_issue_index_restore_session
    return false if @python_issue_index_sql_wrote

    head :no_content,
         'Cache-Control' => 'no-cache',
         'X-Redmine-Python-Issue-Index-Preflight' => 'approved',
         'X-Redmine-Python-Issue-Index-IDs' => ids.join(','),
         'X-Redmine-Python-Issue-Index-Count' => @issue_count.to_s,
         'X-Redmine-Python-Issue-Index-Anonymous-ID' => anonymous.id.to_s,
         'X-Redmine-Python-Issue-Index-Role-ID' => role.id.to_s,
         'X-Redmine-Python-Issue-Index-Digest' => digest
    true
  rescue ArgumentError, EncodingError, TypeError, IOError, SystemCallError, ActiveRecord::ActiveRecordError
    false
  end

  def python_project_issue_index_builtins?
    python_issue_index_builtins? &&
      Digest::SHA256.file(Rails.root.join('app/controllers/issues_controller.rb')).hexdigest ==
        Redmine::ProjectIssueIndexOwnerGuard::CONTROLLER_SHA256 &&
      Digest::SHA256.file(Rails.root.join('config/routes.rb')).hexdigest ==
        Redmine::ProjectIssueIndexOwnerGuard::ROUTES_SHA256
  end

  def python_project_issue_index_preflight?
    return false unless python_project_issue_index_candidate_request?

    return false unless @python_issue_index_sql_wrote == false &&
                        python_issue_index_session_restorable? &&
                        Rails.application.config.session_store == ActionDispatch::Session::CookieStore &&
                        ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i) &&
                        ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero? &&
                        ActiveSupport.escape_html_entities_in_json == true &&
                        ActiveSupport.escape_js_separators_in_json == true &&
                        ActiveSupport.use_standard_json_time_format == true &&
                        python_issue_detail_json_encoder? && python_project_issue_index_builtins? &&
                        Setting.rest_api_enabled? && !Setting.login_required? &&
                        Setting.user_format == :firstname_lastname &&
                        Redmine::PluginLoader.directories.empty? &&
                        Redmine::Plugin.registered_plugins.empty? &&
                        python_issue_index_builtin_hooks?

    project = @project
    return false unless project.instance_of?(Project) &&
                        python_issue_detail_id?(project.id) &&
                        project.identifier == params[:project_id] &&
                        python_issue_detail_text?(project.name, 4096, required: true) &&
                        project.status == Project::STATUS_ACTIVE && project.is_public? &&
                        project.parent_id.nil? && project.module_enabled?(:issue_tracking) &&
                        !Project.where(parent_id: project.id).exists?

    anonymous = User.current
    return false unless anonymous.instance_of?(AnonymousUser) && anonymous.persisted? &&
                        anonymous.logged? == false && python_issue_detail_id?(anonymous.id) &&
                        anonymous.status == Principal::STATUS_ANONYMOUS &&
                        anonymous.lastname == 'Anonymous' &&
                        anonymous.allowed_to?(:view_issues, project) &&
                        AnonymousUser.unscoped.limit(2).pluck(:id, :lastname) == [[anonymous.id, 'Anonymous']]

    role = anonymous.builtin_role
    return false unless role.instance_of?(Role) && python_issue_detail_id?(role.id) &&
                        role.builtin == Role::BUILTIN_ANONYMOUS &&
                        role.has_permission?(:view_issues) &&
                        role.permissions_all_trackers?(:view_issues) &&
                        !role.has_permission?(:view_time_entries) &&
                        Role.where(builtin: Role::BUILTIN_ANONYMOUS).limit(2).pluck(:id) == [role.id] &&
                        !Member.joins(:principal).where(users: {type: 'GroupAnonymous'}).exists?

    role_row = Role.connection.select_one("SELECT permissions, settings FROM roles WHERE id = #{role.id} LIMIT 1")
    return false unless role_row &&
                        role_row['permissions'] == role.read_attribute_before_type_cast(:permissions) &&
                        role_row['settings'] == role.read_attribute_before_type_cast(:settings) &&
                        python_issue_detail_text?(role_row['permissions'], PYTHON_ISSUE_DETAIL_MAX_ROLE_BYTES) &&
                        (role_row['settings'].nil? ||
                         python_issue_detail_text?(role_row['settings'], PYTHON_ISSUE_DETAIL_MAX_ROLE_BYTES))

    query = @query
    return false unless query.instance_of?(IssueQuery) && query.new_record? &&
                        query.project == project &&
                        query.filters == {'status_id' => {:operator => 'o', :values => ['']}} &&
                        query.sort_criteria.to_a == [['id', 'desc']] &&
                        query.group_by.blank? && query.column_names == [:author] &&
                        query.totalable_names.empty? && @offset == 0 && @limit == 25 &&
                        @issue_count.instance_of?(Integer) && @issue_count.between?(0, 25) &&
                        @issues.instance_of?(Array) && @issues.length == @issue_count &&
                        !IssueCustomField.exists?

    ids = @issues.map(&:id)
    return false unless ids.all? {|id| python_issue_detail_id?(id)} &&
                        ids == ids.uniq.sort.reverse &&
                        query.issue_ids(:offset => 0, :limit => 26) == ids

    values = ['project-issue-index-v1', project.id, project.identifier, project.name,
              anonymous.id, role.id, role_row['permissions'], role_row['settings'],
              @issue_count, @offset, @limit]
    @issues.each do |issue|
      return false unless issue.instance_of?(Issue) && issue.project_id == project.id &&
                          issue.is_private? == false && issue.parent_id.nil? && issue.leaf? &&
                          !Issue.where(parent_id: issue.id).exists? &&
                          [issue.assigned_to_id, issue.category_id, issue.fixed_version_id].all?(&:nil?) &&
                          issue.estimated_hours.nil? && issue.total_estimated_hours.nil? &&
                          !CustomValue.where(customized_type: 'Issue', customized_id: issue.id).exists? &&
                          !Attachment.where(container_type: 'Issue', container_id: issue.id).exists? &&
                          !IssueRelation.where(issue_from_id: issue.id).or(IssueRelation.where(issue_to_id: issue.id)).exists? &&
                          !TimeEntry.where(issue_id: issue.id).exists?

      issue_project, tracker, status, priority, author =
        issue.project, issue.tracker, issue.status, issue.priority, issue.author
      return false unless issue_project.instance_of?(Project) && issue_project.id == project.id &&
                          issue.visible?(anonymous) && tracker.instance_of?(Tracker) &&
                          status.instance_of?(IssueStatus) && status.is_closed == false &&
                          priority.instance_of?(IssuePriority) && author.instance_of?(User) &&
                          author.status == Principal::STATUS_ACTIVE &&
                          author.name == "#{author.firstname} #{author.lastname}"
      return false unless [issue.id, tracker.id, status.id, priority.id, author.id].all? do |id|
        python_issue_detail_id?(id)
      end

      texts = [tracker.name, status.name, priority.name,
               author.firstname, author.lastname, author.name, issue.subject]
      return false unless texts.all? {|value| python_issue_detail_text?(value, 4096, required: true)} &&
                          (issue.description.nil? || python_issue_detail_text?(issue.description, 8192)) &&
                          issue.done_ratio.instance_of?(Integer) && issue.done_ratio.between?(0, 100)

      dates = [python_issue_detail_date(issue.start_date), python_issue_detail_date(issue.due_date)]
      times = [python_issue_detail_time(issue.created_on, required: true),
               python_issue_detail_time(issue.updated_on, required: true),
               python_issue_detail_time(issue.closed_on)]
      return false if (dates + times).any?(false)

      values.push(issue.id, project.id, project.name, tracker.id, tracker.name,
                  status.id, status.name, false, priority.id, priority.name,
                  author.id, author.name, issue.subject, issue.description,
                  *dates, issue.done_ratio, false, nil, nil, *times)
    end
    return false if @python_issue_index_sql_wrote || !python_issue_index_session_restorable?

    digest = python_issue_detail_digest(values)
    return false unless digest && python_issue_index_restore_session
    return false if @python_issue_index_sql_wrote

    head :no_content,
         'Cache-Control' => 'no-cache',
         'X-Redmine-Python-Project-Issue-Index-Preflight' => 'approved',
         'X-Redmine-Python-Project-Issue-Index-Project-ID' => project.id.to_s,
         'X-Redmine-Python-Project-Issue-Index-Project-Identifier' => project.identifier,
         'X-Redmine-Python-Project-Issue-Index-IDs' => ids.join(','),
         'X-Redmine-Python-Project-Issue-Index-Count' => @issue_count.to_s,
         'X-Redmine-Python-Project-Issue-Index-Anonymous-ID' => anonymous.id.to_s,
         'X-Redmine-Python-Project-Issue-Index-Role-ID' => role.id.to_s,
         'X-Redmine-Python-Project-Issue-Index-Digest' => digest
    true
  rescue ArgumentError, EncodingError, TypeError, IOError, SystemCallError,
         ActiveRecord::ActiveRecordError
    false
  end

  def python_issue_detail_marked?
    action_name == 'show' && request.get? &&
      request.headers['X-Redmine-Python-Issue-Detail-Preflight'].present? &&
      %r{\A/issues/[1-9][0-9]{0,18}\.json\z}.match?(request.path)
  end

  def track_python_issue_detail_sql
    return yield unless python_issue_detail_marked?

    @python_issue_detail_sql_wrote = false
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      @python_issue_detail_sql_wrote = true unless /\ASELECT\b/i.match?(payload[:sql].to_s.lstrip)
    end
    begin
      yield
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def python_issue_detail_builtin_method?(owner, method_name, expected_owner, relative_file)
    method = owner.instance_method(method_name)
    method.owner == expected_owner && method.source_location&.first == Rails.root.join(relative_file).to_s
  end

  def python_issue_detail_json_encoder?
    spec = Gem.loaded_specs['activesupport']
    return false unless spec&.version.to_s == '8.1.4.1'

    encoding_file = File.join(spec.full_gem_path, 'lib/active_support/json/encoding.rb')
    object_file = File.join(spec.full_gem_path, 'lib/active_support/core_ext/object/json.rb')
    return false unless Digest::SHA256.file(encoding_file).hexdigest == PYTHON_ISSUE_DETAIL_AS_ENCODING_SHA256 &&
                        Digest::SHA256.file(object_file).hexdigest == PYTHON_ISSUE_DETAIL_AS_OBJECT_JSON_SHA256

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

    json_encode = ActiveSupport::JSON.method(:encode)
    return false unless json_encode.owner == ActiveSupport::JSON.singleton_class &&
                        json_encode.source_location&.first == encoding_file

    cached = encoding.instance_variable_get(:@encoder_without_options)
    return false unless cached.instance_of?(expected) && cached.instance_variable_get(:@options).instance_of?(Hash) &&
                        cached.instance_variable_get(:@options).empty? &&
                        cached.instance_variable_get(:@options).frozen? &&
                        cached.instance_variable_get(:@escape) == true

    cached_encode = cached.method(:encode)
    return false unless cached_encode.owner == expected && cached_encode.source_location&.first == encoding_file

    json_spec = Gem.loaded_specs['json']
    return false unless json_spec

    defaults = {indent: '', space: '', space_before: '', object_nl: '', array_nl: '',
                allow_nan: false, ascii_only: false, max_nesting: 100, script_safe: false,
                strict: true, depth: 0, buffer_initial_length: 1024, sort_keys: false}
    case json_spec.version.to_s
    when '2.21.2'
      common_sha256 = PYTHON_ISSUE_DETAIL_JSON_221_COMMON_SHA256
      state_sha256 = PYTHON_ISSUE_DETAIL_JSON_221_STATE_SHA256
    when '3.3.0'
      common_sha256 = PYTHON_ISSUE_DETAIL_JSON_330_COMMON_SHA256
      state_sha256 = PYTHON_ISSUE_DETAIL_JSON_330_STATE_SHA256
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

    {issue: {subject: "<&>\u2028\u2029", start_date: Date.new(2026, 1, 2)}}.to_json ==
      '{"issue":{"subject":"\\u003c\\u0026\\u003e\\u2028\\u2029","start_date":"2026-01-02"}}'
  rescue NameError, SystemCallError, IOError, TypeError
    false
  end

  def python_issue_detail_builtins?
    methods = [
      [IssuesController, :show, IssuesController, 'app/controllers/issues_controller.rb'],
      [IssuesController, :find_issue, ApplicationController, 'app/controllers/application_controller.rb'],
      [IssuesController, :authorize, ApplicationController, 'app/controllers/application_controller.rb'],
      [IssuesController, :record_project_usage, ApplicationController, 'app/controllers/application_controller.rb'],
      [Issue, :visible?, Issue, 'app/models/issue.rb'],
      [Issue, :visible_custom_field_values, Issue, 'app/models/issue.rb'],
      [Issue, :total_estimated_hours, Issue, 'app/models/issue.rb'],
      [AnonymousUser, :logged?, AnonymousUser, 'app/models/anonymous_user.rb'],
      [User, :name, User, 'app/models/user.rb'],
      [User, :allowed_to?, User, 'app/models/user.rb'],
      [Project, :module_enabled?, Project, 'app/models/project.rb'],
      [Role, :permissions_all_trackers?, Role, 'app/models/role.rb'],
      [CustomFieldsHelper, :render_api_custom_values, CustomFieldsHelper, 'app/helpers/custom_fields_helper.rb'],
      [IssuesController, :include_in_api_response?, ApplicationHelper, 'app/helpers/application_helper.rb'],
      [Redmine::Views::Builders::Structure, :initialize,
       Redmine::Views::Builders::Structure, 'lib/redmine/views/builders/structure.rb'],
      [Redmine::Views::Builders::Structure, :array,
       Redmine::Views::Builders::Structure, 'lib/redmine/views/builders/structure.rb'],
      [Redmine::Views::Builders::Structure, :method_missing,
       Redmine::Views::Builders::Structure, 'lib/redmine/views/builders/structure.rb'],
      [Redmine::Views::Builders::Structure, :encode_value,
       Redmine::Views::Builders::Structure, 'lib/redmine/views/builders/structure.rb'],
      [Redmine::Views::Builders::Json, :initialize,
       Redmine::Views::Builders::Json, 'lib/redmine/views/builders/json.rb'],
      [Redmine::Views::Builders::Json, :jsonp,
       Redmine::Views::Builders::Json, 'lib/redmine/views/builders/json.rb'],
      [Redmine::Views::Builders::Json, :output,
       Redmine::Views::Builders::Json, 'lib/redmine/views/builders/json.rb']
    ]
    return false unless methods.all? do |owner, method_name, expected_owner, file|
      python_issue_detail_builtin_method?(owner, method_name, expected_owner, file)
    end
    return false unless User.method(:name_formatter).source_location&.first ==
                        Rails.root.join('app/models/user.rb').to_s

    Digest::SHA256.file(Rails.root.join('app/views/issues/show.api.rsb')).hexdigest ==
      PYTHON_ISSUE_DETAIL_VIEW_SHA256 &&
      Digest::SHA256.file(Rails.root.join('lib/redmine/views/builders/structure.rb')).hexdigest ==
        PYTHON_ISSUE_DETAIL_STRUCTURE_SHA256 &&
      Digest::SHA256.file(Rails.root.join('lib/redmine/views/builders/json.rb')).hexdigest ==
        PYTHON_ISSUE_DETAIL_JSON_SHA256
  end

  def python_issue_detail_text?(value, max_bytes = PYTHON_ISSUE_DETAIL_MAX_TEXT_BYTES, required: false)
    value.is_a?(String) && value.valid_encoding? && value.bytesize <= max_bytes &&
      (!required || !value.empty?)
  end

  def python_issue_detail_id?(value)
    value.instance_of?(Integer) && value.between?(1, 2**63 - 1)
  end

  def python_issue_detail_time(value, required: false)
    return nil if value.nil? && !required
    return false unless value.is_a?(Time) && value.utc_offset.zero?

    formatted = value.xmlschema(0)
    python_issue_detail_text?(formatted, 64, required: true) ? formatted : false
  end

  def python_issue_detail_date(value)
    return nil if value.nil?
    return false unless value.is_a?(Date)

    formatted = value.iso8601
    python_issue_detail_text?(formatted, 32, required: true) ? formatted : false
  end

  def python_issue_detail_digest(values)
    encoded = values.map do |value|
      case value
      when Integer then "I#{value}:".b
      when String
        text = value.encode(Encoding::UTF_8).b
        "S#{text.bytesize}:".b + text
      when NilClass then 'N:'.b
      when TrueClass then 'T:'.b
      when FalseClass then 'F:'.b
      end
    end
    return nil if encoded.any?(&:nil?)

    Digest::SHA256.hexdigest(encoded.join)
  end

  def python_issue_detail_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_ISSUE_DETAIL_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Issue-Detail-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_ISSUE_DETAIL_OWNER'] == '1' &&
                        token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String)

    match = %r{\A/issues/([1-9][0-9]{0,18})\.json\z}.match(request.path)
    return false unless match && match[1].to_i <= 2**63 - 1 &&
                        request.get? && request.format.json? && request.query_string.empty? &&
                        request.content_length.to_i.zero?
    return false unless request.headers['X-Redmine-API-Key'].nil? &&
                        request.authorization.blank? && request.headers['Proxy-Authorization'].nil? &&
                        request.headers['Cookie'].blank? && request.headers['X-Redmine-Switch-User'].nil? &&
                        request.headers['X-Auth-Request-User'].nil? && request.headers['X-Remote-User'].nil? &&
                        request.headers['Remote-User'].nil? && request.headers['X-Real-IP'].nil? &&
                        request.headers['X-Original-URL'].nil? && request.headers['X-Rewrite-URL'].nil? &&
                        request.headers['Forwarded'].nil?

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
    return false unless @python_issue_detail_sql_wrote == false &&
                        ActiveSupport::SecurityUtils.secure_compare(token, marker) &&
                        ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i) &&
                        ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero? &&
                        ActiveSupport.escape_html_entities_in_json == true &&
                        ActiveSupport.escape_js_separators_in_json == true &&
                        ActiveSupport.use_standard_json_time_format == true &&
                        python_issue_detail_json_encoder? &&
                        Setting.rest_api_enabled? && !Setting.login_required? &&
                        Setting.user_format == :firstname_lastname &&
                        Redmine::PluginLoader.directories.empty? &&
                        Redmine::Plugin.registered_plugins.empty? &&
                        python_issue_detail_builtins?

    anonymous = User.current
    return false unless anonymous.instance_of?(AnonymousUser) && anonymous.persisted? &&
                        anonymous.logged? == false && python_issue_detail_id?(anonymous.id) &&
                        anonymous.status == Principal::STATUS_ANONYMOUS &&
                        anonymous.lastname == 'Anonymous' &&
                        AnonymousUser.unscoped.limit(2).pluck(:id, :lastname) == [[anonymous.id, 'Anonymous']]

    role = anonymous.builtin_role
    return false unless role.instance_of?(Role) && python_issue_detail_id?(role.id) &&
                        role.builtin == Role::BUILTIN_ANONYMOUS &&
                        role.has_permission?(:view_issues) && role.permissions_all_trackers?(:view_issues) &&
                        !role.has_permission?(:view_time_entries) &&
                        Role.where(builtin: Role::BUILTIN_ANONYMOUS).limit(2).pluck(:id) == [role.id]

    role_row = Role.connection.select_one(
      "SELECT permissions, settings FROM roles WHERE id = #{role.id} LIMIT 1"
    )
    return false unless role_row &&
                        role_row['permissions'] == role.read_attribute_before_type_cast(:permissions) &&
                        role_row['settings'] == role.read_attribute_before_type_cast(:settings) &&
                        python_issue_detail_text?(role_row['permissions'], PYTHON_ISSUE_DETAIL_MAX_ROLE_BYTES) &&
                        (role_row['settings'].nil? ||
                         python_issue_detail_text?(role_row['settings'], PYTHON_ISSUE_DETAIL_MAX_ROLE_BYTES))

    project = @project
    issue = @issue
    return false unless project.instance_of?(Project) && python_issue_detail_id?(project.id) &&
                        project.status == Project::STATUS_ACTIVE && project.is_public? &&
                        project.module_enabled?(:issue_tracking) &&
                        python_issue_detail_text?(project.name, required: true) &&
                        issue.instance_of?(Issue) && issue.id == match[1].to_i &&
                        issue.project_id == project.id && issue.project.id == project.id &&
                        issue.is_private? == false && issue.parent_id.nil? && issue.leaf? &&
                        !Issue.where(parent_id: issue.id).exists? &&
                        [issue.assigned_to_id, issue.fixed_version_id].all?(&:nil?) &&
                        issue.estimated_hours.nil? && issue.total_estimated_hours.nil? &&
                        !IssueCustomField.exists? &&
                        !CustomValue.where(customized_type: 'Issue', customized_id: issue.id).exists? &&
                        !Member.joins(:principal).where(project_id: project.id, users: {type: 'GroupAnonymous'}).exists? &&
                        !anonymous.allowed_to?(:view_time_entries, project) && issue.visible?(anonymous)

    custom_values = issue.visible_custom_field_values
    return false unless custom_values.instance_of?(Array) && custom_values.empty?

    tracker = issue.tracker
    status = issue.status
    priority = issue.priority
    author = issue.author
    return false unless tracker.instance_of?(Tracker) && status.instance_of?(IssueStatus) &&
                        priority.instance_of?(IssuePriority) && author.instance_of?(User) &&
                        [tracker.id, status.id, priority.id, author.id].all? do |id|
                          python_issue_detail_id?(id)
                        end &&
                        [tracker.name, status.name, priority.name, author.firstname, author.lastname].all? do |value|
                          python_issue_detail_text?(value)
                        end &&
                        tracker.id == issue.tracker_id && status.id == issue.status_id &&
                        priority.id == issue.priority_id && author.id == issue.author_id &&
                        [status.is_closed, issue.is_private].all? {|value| value == true || value == false}

    author_name = author.name
    return false unless python_issue_detail_text?(author_name) &&
                        author_name == "#{author.firstname} #{author.lastname}"

    category = issue.category
    return false unless category.nil? == issue.category_id.nil?

    if category
      return false unless category.instance_of?(IssueCategory) &&
                          python_issue_detail_id?(category.id) &&
                          category.id == issue.category_id && category.project_id == project.id &&
                          python_issue_detail_text?(category.name, required: true)
    end
    return false unless python_issue_detail_text?(issue.subject, required: true) &&
                        (issue.description.nil? ||
                         python_issue_detail_text?(issue.description, PYTHON_ISSUE_DETAIL_MAX_DESCRIPTION_BYTES)) &&
                        issue.done_ratio.instance_of?(Integer) && issue.done_ratio.between?(0, 100)

    start_date = python_issue_detail_date(issue.start_date)
    due_date = python_issue_detail_date(issue.due_date)
    created_on = python_issue_detail_time(issue.created_on, required: true)
    updated_on = python_issue_detail_time(issue.updated_on, required: true)
    closed_on = python_issue_detail_time(issue.closed_on)
    return false if [start_date, due_date, created_on, updated_on, closed_on].any?(false)

    values = ['issue-detail-v2', anonymous.id, role.id, project.id, issue.id,
              'rest_api_enabled=1', 'login_required=0', 'user_format=firstname_lastname',
              project.name, project.status, project.is_public?, role.builtin,
              role_row['permissions'], role_row['settings'], true,
              issue.id, project.id, project.name,
              tracker.id, tracker.name, status.id, status.name, status.is_closed,
              priority.id, priority.name, author.id, author_name,
              author.firstname, author.lastname, category&.id, category&.name,
              issue.subject, issue.description,
              start_date, due_date, issue.done_ratio, issue.is_private?,
              nil, nil, created_on, updated_on, closed_on]
    return false if @python_issue_detail_sql_wrote

    digest = python_issue_detail_digest(values)
    return false unless digest

    head :no_content,
         'Cache-Control' => 'no-cache',
         'X-Redmine-Python-Issue-Detail-Preflight' => 'approved',
         'X-Redmine-Python-Issue-Detail-Issue-ID' => issue.id.to_s,
         'X-Redmine-Python-Issue-Detail-Project-ID' => project.id.to_s,
         'X-Redmine-Python-Issue-Detail-Anonymous-ID' => anonymous.id.to_s,
         'X-Redmine-Python-Issue-Detail-Role-ID' => role.id.to_s,
         'X-Redmine-Python-Issue-Detail-Digest' => digest
    true
  rescue ArgumentError, EncodingError, TypeError, IOError, SystemCallError, ActiveRecord::ActiveRecordError
    false
  end

  def query_error(exception)
    session.delete(:issue_query)
    super
  end

  def retrieve_default_query(use_session)
    return if params[:query_id].present?
    return if api_request?
    return if params[:set_filter]

    if params[:without_default].present?
      params[:set_filter] = 1
      return
    end
    if !params[:set_filter] && use_session && session[:issue_query]
      # Don't apply the default query if a valid query id is set in the session
      query_id, project_id = session[:issue_query].values_at(:id, :project_id)
      return if query_id && project_id == @project&.id && IssueQuery.exists?(id: query_id)
    end
    if default_query = IssueQuery.default(project: @project)
      params[:query_id] = default_query.id
    end
  end

  def retrieve_previous_and_next_issue_ids
    if flash.key?(:previous_and_next_issue_ids)
      flash[:previous_and_next_issue_ids].then do |info|
        @prev_issue_id = info[:prev_issue_id].presence.try(:to_i)
        @next_issue_id = info[:next_issue_id].presence.try(:to_i)
        @issue_position = info[:issue_position].presence.try(:to_i)
        @issue_count = info[:issue_count].presence.try(:to_i)
      end
      flash.delete(:previous_and_next_issue_ids)
    else
      retrieve_query_from_session
      if @query
        @per_page = per_page_option
        limit = 500
        issue_ids = @query.issue_ids(:limit => (limit + 1))
        if (idx = issue_ids.index(@issue.id)) && idx < limit
          if issue_ids.size < limit
            @issue_position = idx + 1
            @issue_count = issue_ids.size
          end
          @prev_issue_id = issue_ids[idx - 1] if idx > 0
          @next_issue_id = issue_ids[idx + 1] if idx < (issue_ids.size - 1)
        end
        query_params = @query.as_params
        if @issue_position
          query_params = query_params.merge(:page => (@issue_position / per_page_option) + 1, :per_page => per_page_option)
        end
        @query_path = _project_issues_path(@query.project, query_params)
      end
    end
  end

  def previous_and_next_issue_ids_params
    {
      :prev_issue_id => params[:prev_issue_id],
      :next_issue_id => params[:next_issue_id],
      :issue_position => params[:issue_position],
      :issue_count => params[:issue_count]
    }.reject {|k, v| k.blank?}
  end

  # Used by #edit and #update to set some common instance variables
  # from the params
  def update_issue_from_params
    @time_entry = TimeEntry.new(:issue => @issue, :project => @issue.project)
    if params[:time_entry]
      @time_entry.safe_attributes = params[:time_entry]
    end
    @issue.init_journal(User.current)
    issue_attributes = params[:issue]
    if issue_attributes && issue_attributes[:assigned_to_id] == 'me'
      issue_attributes[:assigned_to_id] = User.current.id
    end
    if issue_attributes && params[:conflict_resolution]
      case params[:conflict_resolution]
      when 'overwrite'
        issue_attributes = issue_attributes.dup
        issue_attributes.delete(:lock_version)
      when 'add_notes'
        issue_attributes = issue_attributes.slice(:notes, :private_notes)
      when 'cancel'
        redirect_to issue_path(@issue)
        return false
      end
    end
    issue_attributes = replace_none_values_with_blank(issue_attributes)
    @issue.safe_attributes = issue_attributes
    @priorities = IssuePriority.active
    @allowed_statuses = @issue.new_statuses_allowed_to(User.current)
    true
  end

  # Used by #new and #create to build a new issue from the params
  # The new issue will be copied from an existing one if copy_from parameter is given
  def build_new_issue_from_params
    @issue = Issue.new
    if params[:copy_from]
      begin
        @issue.init_journal(User.current)
        @copy_from = Issue.visible.find(params[:copy_from])
        unless User.current.allowed_to?(:copy_issues, @copy_from.project)
          raise ::Unauthorized
        end

        @link_copy = link_copy?(params[:link_copy]) || request.get?
        @copy_attachments = copy_attachments?(params[:copy_attachments]) || request.get?
        @copy_subtasks = params[:copy_subtasks].present? || request.get?
        @copy_watchers = User.current.allowed_to?(:add_issue_watchers, @project)
        @issue.copy_from(@copy_from, :attachments => @copy_attachments,
                         :subtasks => @copy_subtasks, :watchers => @copy_watchers,
                         :link => @link_copy)
        @issue.parent_issue_id = @copy_from.parent_id
      rescue ActiveRecord::RecordNotFound
        render_404
        return
      end
    end
    @issue.project = @project
    if request.get?
      @issue.project ||= @issue.allowed_target_projects.first
    end
    @issue.author ||= User.current
    @issue.start_date ||= User.current.today if Setting.default_issue_start_date_to_creation_date?
    offset = Setting.default_issue_due_date_offset_in_days
    @issue.due_date ||= User.current.today + offset if offset

    attrs = (params[:issue] || {}).deep_dup
    if action_name == 'new' && params[:was_default_status] == attrs[:status_id]
      attrs.delete(:status_id)
    end
    if action_name == 'new' && params[:form_update_triggered_by] == 'issue_project_id'
      # Discard submitted version when changing the project on the issue form
      # so we can use the default version for the new project
      attrs.delete(:fixed_version_id)
    end
    if action_name == 'new' &&
         %w[issue_project_id issue_tracker_id].include?(params[:form_update_triggered_by]) &&
         attrs[:is_private] != '1'
      # Drop the unchecked value so the selected tracker's private default can be applied.
      attrs.delete(:is_private)
    end
    attrs[:assigned_to_id] = User.current.id if attrs[:assigned_to_id] == 'me'
    @issue.safe_attributes = attrs

    if @issue.project
      @issue.tracker ||= @issue.allowed_target_trackers.first
      if @issue.tracker.nil?
        if @issue.project.trackers.any?
          # None of the project trackers is allowed to the user
          render_error :message => l(:error_no_tracker_allowed_for_new_issue_in_project), :status => 403
        else
          # Project has no trackers
          render_error l(:error_no_tracker_in_project)
        end
        return false
      end
      if @issue.status.nil?
        render_error l(:error_no_default_issue_status)
        return false
      end
    elsif request.get?
      render_error :message => l(:error_no_projects_with_tracker_allowed_for_new_issue), :status => 403
      return false
    end

    @priorities = IssuePriority.active
    @allowed_statuses = @issue.new_statuses_allowed_to(User.current)
  end

  # Saves @issue and a time_entry from the parameters
  def save_issue_with_child_records
    Issue.transaction do
      if params[:time_entry] &&
           (params[:time_entry][:hours].present? || params[:time_entry][:comments].present?) &&
           User.current.allowed_to?(:log_time, @issue.project)
        time_entry = @time_entry || TimeEntry.new
        time_entry.project = @issue.project
        time_entry.issue = @issue
        time_entry.author = User.current
        time_entry.user = User.current
        time_entry.spent_on = User.current.today
        time_entry.safe_attributes = params[:time_entry]
        @issue.time_entries << time_entry
      end
      call_hook(
        :controller_issues_edit_before_save,
        {:params => params, :issue => @issue,
         :time_entry => time_entry,
         :journal => @issue.current_journal}
      )
      if @issue.save
        call_hook(
          :controller_issues_edit_after_save,
          {:params => params, :issue => @issue,
           :time_entry => time_entry,
           :journal => @issue.current_journal}
        )
      else
        raise ActiveRecord::Rollback
      end
    end
  end

  # Returns true if the issue copy should be linked
  # to the original issue
  def link_copy?(param)
    case Setting.link_copied_issue
    when 'yes'
      true
    when 'no'
      false
    when 'ask'
      param == '1'
    end
  end

  # Returns true if the attachments should be copied
  # from the original issue
  def copy_attachments?(param)
    case Setting.copy_attachments_on_issue_copy
    when 'yes'
      true
    when 'no'
      false
    when 'ask'
      param == '1'
    end
  end

  # Redirects user after a successful issue creation
  def redirect_after_create
    if params[:continue]
      url_params = {}
      url_params[:issue] = {
        :tracker_id => @issue.tracker,
        :parent_issue_id => @issue.parent_issue_id
      }.compact
      url_params[:back_url] = params[:back_url].presence

      if params[:project_id]
        redirect_to new_project_issue_path(@issue.project, url_params)
      else
        url_params[:issue][:project_id] = @issue.project_id
        redirect_to new_issue_path(url_params)
      end
    elsif params[:follow]
      redirect_to issue_path(@issue)
    else
      redirect_back_or_default issue_path(@issue)
    end
  end
end
