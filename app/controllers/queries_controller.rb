# frozen_string_literal: true

require 'digest'
require 'ipaddr'
require 'redmine/queries_index_xml_owner_guard'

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

class QueriesController < ApplicationController
  menu_item :issues
  layout :query_layout

  prepend_before_action :guard_python_queries_xml_builtins, :only => :index
  prepend_around_action :track_python_queries_xml_sql, :only => :index

  before_action :find_query, :only => [:edit, :update, :destroy]
  before_action :find_optional_project, :only => [:new, :create]

  accept_api_auth :index

  include QueriesHelper

  def index
    case params[:format]
    when 'xml', 'json'
      @offset, @limit = api_offset_and_limit
    else
      @limit = per_page_option
    end
    scope = query_class.visible
    @query_count = scope.count
    @query_pages = Paginator.new @query_count, @limit, params['page']
    @queries = scope.
                    order("#{Query.table_name}.name").
                    limit(@limit).
                    offset(@offset).
                    to_a
    respond_to do |format|
      format.html {render_error :status => 406}
      format.api do
        return if request.format.xml? && python_queries_xml_preflight?
        return if python_queries_index_preflight?
      end
    end
  end

  def new
    @query = query_class.new
    @query.user = User.current
    @query.project = @project
    @query.build_from_params(params)
  end

  def create
    @query = query_class.new
    @query.user = User.current
    @query.project = @project
    update_query_from_params

    if @query.save
      flash[:notice] = l(:notice_successful_create)
      redirect_to_items(:query_id => @query)
    else
      render :action => 'new', :layout => !request.xhr?
    end
  end

  def edit
  end

  def update
    update_query_from_params

    if @query.save
      flash[:notice] = l(:notice_successful_update)
      redirect_to_items(:query_id => @query)
    else
      render :action => 'edit'
    end
  end

  def destroy
    @query.destroy
    redirect_to_items(:set_filter => 1)
  end

  # Returns the values for a query filter
  def filter
    q = query_class.new
    if params[:project_id].present?
      q.project = Project.find(params[:project_id])
    end

    unless User.current.allowed_to?(q.class.view_permission, q.project, :global => true)
      raise Unauthorized
    end

    filter = q.available_filters[params[:name].to_s]
    values = filter ? filter.values : []

    render :json => values
  rescue ActiveRecord::RecordNotFound
    render_404
  end

  def current_menu_item
    return unless @query
    return if query_layout == 'admin'

    @query.queried_class.to_s.underscore.pluralize.to_sym
  end

  def current_menu(project)
    super unless query_layout == 'admin'
  end

  private

  def queries_xml_marked?
    request.get? && request.path == '/queries.xml' &&
      request.headers['X-Redmine-Python-Queries-Xml-Preflight'].present?
  end

  def track_python_queries_xml_sql
    return yield unless queries_xml_marked?

    @python_queries_xml_sql_wrote = false
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      sql = payload[:sql].to_s.lstrip
      readonly_schema = /\APRAGMA\s+table_xinfo\(["'`]?(?:users|roles|settings|queries|projects|members|member_roles)["'`]?\)\z/i
      @python_queries_xml_sql_wrote = true unless /\ASELECT\b/i.match?(sql) || readonly_schema.match?(sql)
    end
    begin
      yield
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def guard_python_queries_xml_builtins
    return unless queries_xml_marked?

    anonymous = Principal.unscoped.where(:type => 'AnonymousUser', :lastname => 'Anonymous').
                limit(2).pluck(:id, :status)
    roles = Role.unscoped.where(:builtin => Role::BUILTIN_ANONYMOUS).limit(2).pluck(:id)
    groups = Principal.unscoped.where(:type => 'GroupAnonymous').limit(2).pluck(:id)
    if anonymous.length == 1 && anonymous.first.second == Principal::STATUS_ANONYMOUS &&
       [roles, groups].all? {|ids| ids.length == 1 && ids.first.is_a?(Integer)}
      @python_queries_xml_builtins = [anonymous.first.first, roles.first, groups.first]
    end
  end

  def python_queries_xml_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_QUERIES_XML_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Queries-Xml-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_QUERIES_XML_OWNER'] == '1' &&
                        token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) &&
                        marker.is_a?(String) &&
                        ActiveSupport::SecurityUtils.secure_compare(token, marker)
    return false unless request.get? && request.format.xml? &&
                        request.path == '/queries.xml' && request.query_string.empty? &&
                        request.content_length.to_i.zero? &&
                        request.headers['Accept-Encoding'] == 'identity'
    return false unless request.authorization.blank? &&
                        request.headers['X-Redmine-API-Key'].blank? &&
                        request.headers['Cookie'].blank? &&
                        request.headers['Proxy-Authorization'].blank? &&
                        request.headers['X-Redmine-Switch-User'].blank? &&
                        request.headers['X-Auth-Request-User'].blank? &&
                        request.headers['X-Remote-User'].blank? &&
                        request.headers['Remote-User'].blank? &&
                        request.headers['Forwarded'].blank? &&
                        request.headers['X-Real-IP'].blank? &&
                        request.headers['X-Redmine-Nometa'].blank?
    return false if %w[If-Match If-None-Match If-Modified-Since If-Unmodified-Since If-Range Range].any? do |name|
      request.headers[name].present?
    end

    forwarded = request.env.keys.grep(/\AHTTP_X_FORWARDED_/).sort
    return false unless forwarded == %w[
      HTTP_X_FORWARDED_FOR HTTP_X_FORWARDED_HOST HTTP_X_FORWARDED_PORT HTTP_X_FORWARDED_PROTO
    ]

    expected_host = ENV['REDMINE_PYTHON_FRONT_QUERIES_XML_PUBLIC_HOST'].to_s
    host = request.get_header('HTTP_HOST').to_s
    return false unless expected_host.match?(/\A[a-z0-9.-]+(?::[0-9]{1,5})?\z/i) &&
                        host == expected_host &&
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
    return false unless @python_queries_xml_builtins.is_a?(Array) &&
                        @python_queries_xml_builtins.length == 3 &&
                        @python_queries_xml_sql_wrote == false &&
                        ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i) &&
                        ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero? &&
                        Setting.rest_api_enabled? && !Setting.login_required? &&
                        @project.nil? &&
                        Redmine::PluginLoader.directories == [] &&
                        Redmine::Plugin.registered_plugins.empty? &&
                        Redmine::QueriesIndexXmlOwnerGuard.current?(self)

    anonymous = User.current
    return false unless anonymous.instance_of?(AnonymousUser) && anonymous.persisted? &&
                        !anonymous.logged? && anonymous.id == @python_queries_xml_builtins.first &&
                        anonymous.status == Principal::STATUS_ANONYMOUS &&
                        anonymous.lastname == 'Anonymous' &&
                        Principal.unscoped.where(:type => 'AnonymousUser', :lastname => 'Anonymous').
                          limit(2).pluck(:id, :status) ==
                          [[anonymous.id, Principal::STATUS_ANONYMOUS]] &&
                        Role.unscoped.where(:builtin => Role::BUILTIN_ANONYMOUS).limit(2).pluck(:id) ==
                          [@python_queries_xml_builtins.second] &&
                        Principal.unscoped.where(:type => 'GroupAnonymous').limit(2).pluck(:id) ==
                          [@python_queries_xml_builtins.third]

    settings = Setting.where(:name => %w[login_required rest_api_enabled]).
               order(:name, :id).pluck(:name, :value)
    return false unless settings == [['login_required', '0'], ['rest_api_enabled', '1']]
    return false unless @offset == 0 && @limit == 25 && @query_count.is_a?(Integer) &&
                        @query_count.between?(0, 25) && @queries.is_a?(Array) &&
                        @queries.length == @query_count

    rows = Query.unscoped.where(:type => 'IssueQuery').order(:name).limit(26).to_a
    return false unless rows.length == @query_count && rows.map(&:id) == @queries.map(&:id)

    values = ['redmine.queries.xml.approval.v1', anonymous.id,
              @python_queries_xml_builtins.second, @python_queries_xml_builtins.third,
              'login_required=0', 'rest_api_enabled=1', @query_count, 0, 25]
    previous_name = nil
    rows.each_with_index do |query, index|
      return false unless query.instance_of?(IssueQuery) && query.project_id.nil? &&
                          query.visibility == Query::VISIBILITY_PUBLIC &&
                          query.id.is_a?(Integer) && query.id.between?(1, 2**63 - 1)

      name = query.name
      return false unless name.is_a?(String) && name.present? && name.valid_encoding? &&
                          name.bytesize <= 4096 && (previous_name.nil? || previous_name < name) &&
                          name.each_codepoint.all? do |point|
                            [9, 10, 13].include?(point) ||
                              (point.between?(32, 0xd7ff) && !point.between?(0x80, 0x9f)) ||
                              point.between?(0xe000, 0xfffd) || point.between?(0x10000, 0x10ffff)
                          end
      return false unless @queries[index].name == name && @queries[index].project_id.nil? &&
                          @queries[index].visibility == query.visibility && query.is_public?

      previous_name = name
      values.push(query.id, name, Query::VISIBILITY_PUBLIC, nil, true)
    end
    return false unless @python_queries_xml_sql_wrote == false && !Redmine::SudoMode.was_used?

    framed = "redmine.queries.xml.approval.v1\0".b + [values.length].pack('n')
    values.each do |value|
      kind, raw = case value
                  when nil then ['N', ''.b]
                  when true then ['B', "\x01".b]
                  when Integer then ['I', value.to_s.b]
                  when String then ['S', value.encode(Encoding::UTF_8).b]
                  end
      return false unless kind && raw && raw.bytesize <= 2**32 - 1

      framed << kind.b << [raw.bytesize].pack('N') << raw
    end
    head :no_content,
         'Cache-Control' => 'private, no-store',
         'X-Redmine-Python-Queries-Xml-Preflight' => 'approved',
         'X-Redmine-Python-Queries-Xml-Anonymous-Id' => anonymous.id.to_s,
         'X-Redmine-Python-Queries-Xml-Count' => @query_count.to_s,
         'X-Redmine-Python-Queries-Xml-Digest' => Digest::SHA256.hexdigest(framed)
    true
  rescue ArgumentError, EncodingError, IOError, SystemCallError, TypeError,
         ActiveRecord::ActiveRecordError
    false
  end

  def python_queries_index_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_QUERIES_INDEX_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Queries-Index-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_QUERIES_INDEX_OWNER'] == '1'
    return false unless token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String)
    return false unless request.get? && request.format.json? && request.path == '/queries.json' &&
                        request.query_string.empty? && request.content_length.to_i.zero?

    return false if request.authorization.present? ||
                    request.headers['X-Redmine-API-Key'].present? ||
                    request.headers['X-Redmine-Switch-User'].present?

    unsupported_headers = %w[If-Match If-None-Match If-Modified-Since If-Unmodified-Since If-Range Range X-Redmine-Nometa]
    return false if unsupported_headers.any? {|name| !request.headers[name].nil?}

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
    return false unless @python_queries_index_builtins.is_a?(Array) &&
                        @python_queries_index_builtins.length == 3 &&
                        @python_queries_index_sql_wrote == false
    return false unless ActiveSupport::SecurityUtils.secure_compare(token, marker)
    return false unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    return false unless ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero?
    return false unless Setting.rest_api_enabled? && !Setting.login_required?
    return false unless Redmine::PluginLoader.directories.empty? && Redmine::Plugin.registered_plugins.empty?

    anonymous = User.current
    return false unless anonymous.instance_of?(AnonymousUser) &&
                        anonymous.id == @python_queries_index_builtins.first &&
                        anonymous.status == Principal::STATUS_ANONYMOUS
    return false unless User.unscoped.where(:type => 'AnonymousUser', :lastname => 'Anonymous').
                        limit(2).pluck(:id, :status) == [[anonymous.id, Principal::STATUS_ANONYMOUS]]
    return false unless Role.unscoped.where(:builtin => Role::BUILTIN_ANONYMOUS).limit(2).pluck(:id) ==
                        [@python_queries_index_builtins.second] &&
                        Group.unscoped.where(:type => 'GroupAnonymous').limit(2).pluck(:id) ==
                        [@python_queries_index_builtins.third]
    return false unless @offset == 0 && @limit == 25 && @query_count.is_a?(Integer) &&
                        @query_count.between?(0, 25) && @queries.is_a?(Array) &&
                        @queries.length == @query_count

    rows = Query.unscoped.where(:type => 'IssueQuery').order(:name).limit(26).to_a
    return false unless rows.length == @query_count && rows.map(&:id) == @queries.map(&:id)

    values = ['queries-index-v1', anonymous.id, 'Anonymous', Principal::STATUS_ANONYMOUS,
              @python_queries_index_builtins.second,
              @python_queries_index_builtins.third, @query_count, 0, 25,
              'login_required=0', 'rest_api_enabled=1']
    previous_name = nil
    rows.each_with_index do |query, index|
      return false unless query.instance_of?(IssueQuery) && query.project_id.nil? &&
                          query.visibility == Query::VISIBILITY_PUBLIC &&
                          query.id.is_a?(Integer) && query.id.positive? && query.id <= 2**63 - 1

      name = query.name
      return false unless name.is_a?(String) && name.present? && name.valid_encoding? &&
                          name.bytesize <= 4096 && (previous_name.nil? || previous_name < name)
      return false unless @queries[index].name == name && @queries[index].project_id.nil? &&
                          @queries[index].visibility == query.visibility

      previous_name = name
      values.push(query.id, name, Query::VISIBILITY_PUBLIC, 'project:nil')
    end
    return false if @python_queries_index_sql_wrote

    digest_input = values.map do |value|
      case value
      when Integer then "I#{value}:".b
      when String
        encoded = value.encode(Encoding::UTF_8).b
        "S#{encoded.bytesize}:".b + encoded
      end
    end.join
    head :no_content,
         'X-Redmine-Python-Queries-Index-Preflight' => 'approved',
         'X-Redmine-Python-Queries-Index-Anonymous-ID' => anonymous.id.to_s,
         'X-Redmine-Python-Queries-Index-Count' => @query_count.to_s,
         'X-Redmine-Python-Queries-Index-Digest' => Digest::SHA256.hexdigest(digest_input)
    true
  rescue ArgumentError, EncodingError, TypeError, ActiveRecord::ActiveRecordError
    false
  end

  def find_query
    @query = Query.find(params[:id])
    @project = @query.project
    render_403 unless @query.editable_by?(User.current)
  rescue ActiveRecord::RecordNotFound
    render_404
  end

  def update_query_from_params
    @query.project = params[:query_is_for_all] ? nil : @project
    @query.build_from_params(params)
    @query.column_names = nil if params[:default_columns]
    @query.sort_criteria = (params[:query] && params[:query][:sort_criteria]) || @query.sort_criteria
    @query.name = params[:query] && params[:query][:name]
    @query.description = params[:query] && params[:query][:description]
    if User.current.allowed_to?(:manage_public_queries, @query.project) || User.current.admin?
      @query.visibility = (params[:query] && params[:query][:visibility]) || Query::VISIBILITY_PRIVATE
      @query.role_ids = params[:query] && params[:query][:role_ids]
    else
      @query.visibility = Query::VISIBILITY_PRIVATE
    end
    @query
  end

  def redirect_to_items(options)
    method = "redirect_to_#{@query.class.name.underscore}"
    send method, options
  end

  def redirect_to_issue_query(options)
    if params[:gantt]
      if @project
        redirect_to project_gantt_path(@project, options)
      else
        redirect_to issues_gantt_path(options)
      end
    elsif params[:calendar]
      if @project
        redirect_to project_calendar_path(@project, options)
      else
        redirect_to issues_calendar_path(options)
      end
    else
      redirect_to _project_issues_path(@project, options)
    end
  end

  def redirect_to_time_entry_query(options)
    redirect_to _time_entries_path(@project, nil, options)
  end

  def redirect_to_project_query(options)
    redirect_to projects_path(options)
  end

  def redirect_to_project_admin_query(options)
    redirect_to admin_projects_path(options)
  end

  def redirect_to_user_query(options)
    redirect_to users_path(options)
  end

  def query_layout
    @query&.layout || 'base'
  end

  def menu_items
    {self.controller_name.to_sym => {:actions => {}, :default => current_menu_item}}
  end

  # Returns the Query subclass, IssueQuery by default
  # for compatibility with previous behaviour
  def query_class
    Query.get_subclass(params[:type] || 'IssueQuery')
  end
end
