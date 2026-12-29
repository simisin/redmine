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
require 'redmine/project_versions_index_xml_owner_guard'
require 'redmine/version_detail_xml_owner_guard'

class VersionsController < ApplicationController
  self.model_object = Version

  menu_item :roadmap
  before_action :find_model_object, :except => [:index, :new, :create, :close_completed]
  before_action :find_project_from_association, :except => [:index, :new, :create, :close_completed]
  before_action :find_project_by_project_id, :only => [:index, :new, :create, :close_completed]
  before_action :authorize
  prepend_before_action :guard_python_project_versions_index_xml_builtins, :only => :index
  prepend_around_action :track_python_project_versions_index_xml_sql, :only => :index
  prepend_around_action :track_python_version_detail_xml_sql, :only => :show

  accept_api_auth :index, :show, :create, :update, :destroy

  include VersionsHelper
  helper :custom_fields
  helper :projects

  def index
    respond_to do |format|
      format.html do
        @trackers = @project.trackers.sorted.to_a
        retrieve_selected_tracker_ids(@trackers, @trackers.select {|t| t.is_in_roadmap?})
        @with_subprojects = params[:with_subprojects].nil? ? Setting.display_subprojects_issues? : (params[:with_subprojects] == '1')
        project_ids = @with_subprojects ? @project.self_and_descendants.pluck(:id) : [@project.id]

        @versions = @project.shared_versions.preload(:custom_values)
        @versions += @project.rolled_up_versions.visible.preload(:custom_values) if @with_subprojects
        @versions = @versions.to_a.uniq.sort
        unless params[:completed]
          @completed_versions = @versions.select(&:completed?).reverse
          @versions -= @completed_versions
        end

        @issues_by_version = {}
        if @selected_tracker_ids.any? && @versions.any?
          issues = Issue.visible.
            includes(:project, :tracker).
            preload(:status, :priority, :fixed_version, {:assigned_to => :email_address}).
            where(:tracker_id => @selected_tracker_ids, :project_id => project_ids, :fixed_version_id => @versions.map(&:id)).
            order("#{Project.table_name}.lft, #{Tracker.table_name}.position, #{Issue.table_name}.id")
          @issues_by_version = issues.group_by(&:fixed_version)
        end
        @versions.reject! {|version| !project_ids.include?(version.project_id) && @issues_by_version[version].blank?}
      end
      format.api do
        versions = @project.shared_versions
        # Match the API's native ID order while preserving explicit plugin ordering.
        if versions.is_a?(ActiveRecord::Relation) && !versions.loaded? && versions.order_values.empty?
          versions = versions.order(:id)
        end
        @versions = versions.to_a
        return if python_project_versions_index_xml_preflight?
        return if python_versions_preflight?
      end
    end
  end

  def show
    respond_to do |format|
      format.html do
        @issues = @version.fixed_issues.visible.
          includes(:status, :tracker, :priority).
          preload(:project, {:assigned_to => :email_address}).
          reorder("#{Tracker.table_name}.position, #{Issue.table_name}.id").
          to_a
      end
      format.api do
        return if request.format.xml? && python_version_detail_xml_preflight?
        return if python_version_detail_preflight?
      end
      format.text do
        send_data(version_to_text(@version), type: 'text/plain', filename: "#{@version.name}.txt")
      end
    end
  end

  def new
    @version = @project.versions.build
    @version.safe_attributes = params[:version]

    respond_to do |format|
      format.html
      format.js
    end
  end

  def create
    @version = @project.versions.build
    if params[:version]
      attributes = params[:version].dup
      attributes.delete('sharing') unless attributes.nil? || @version.allowed_sharings.include?(attributes['sharing'])
      @version.safe_attributes = attributes
    end

    if request.post?
      if @version.save
        respond_to do |format|
          format.html do
            flash[:notice] = l(:notice_successful_create)
            redirect_back_or_default settings_project_path(@project, :tab => 'versions')
          end
          format.js
          format.api do
            render :action => 'show', :status => :created, :location => version_url(@version)
          end
        end
      else
        respond_to do |format|
          format.html {render :action => 'new'}
          format.js   {render :action => 'new'}
          format.api  {render_validation_errors(@version)}
        end
      end
    end
  end

  def edit
  end

  def update
    if params[:version]
      attributes = params[:version].dup
      attributes.delete('sharing') unless @version.allowed_sharings.include?(attributes['sharing'])
      @version.safe_attributes = attributes
      if @version.save
        respond_to do |format|
          format.html do
            flash[:notice] = l(:notice_successful_update)
            redirect_back_or_default settings_project_path(@project, :tab => 'versions')
          end
          format.api  {render_api_ok}
        end
      else
        respond_to do |format|
          format.html {render :action => 'edit'}
          format.api  {render_validation_errors(@version)}
        end
      end
    end
  end

  def close_completed
    if request.put?
      @project.close_completed_versions
    end
    redirect_to settings_project_path(@project, :tab => 'versions')
  end

  def destroy
    if @version.deletable?
      @version.destroy
      respond_to do |format|
        format.html {redirect_back_or_default settings_project_path(@project, :tab => 'versions')}
        format.api  {render_api_ok}
      end
    else
      respond_to do |format|
        format.html do
          flash[:error] = l(:notice_unable_delete_version)
          redirect_to settings_project_path(@project, :tab => 'versions')
        end
        format.api  {head :unprocessable_content}
      end
    end
  end

  def status_by
    respond_to do |format|
      format.html {render :action => 'show'}
      format.js
    end
  end

  private

  def python_project_versions_index_xml_candidate_request?
    action_name == 'index' && request.get? && request.format.xml? &&
      request.path.match?(/\A\/projects\/(?![0-9]+\/versions\.xml\z)[a-z0-9_-]{1,100}\/versions\.xml\z/) &&
      !request.headers['X-Redmine-Python-Project-Versions-Index-Xml-Preflight'].nil?
  end

  def guard_python_project_versions_index_xml_builtins
    return unless python_project_versions_index_xml_candidate_request?

    token = ENV['REDMINE_PYTHON_FRONT_PROJECT_VERSIONS_INDEX_XML_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Project-Versions-Index-Xml-Preflight']
    return unless ENV['REDMINE_PYTHON_FRONT_PROJECT_VERSIONS_INDEX_XML_OWNER'] == '1' &&
                  token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String) &&
                  ActiveSupport::SecurityUtils.secure_compare(token, marker)

    principals = Principal.unscoped.where(:type => 'AnonymousUser', :lastname => 'Anonymous').
      limit(2).pluck(:id, :status)
    roles = Role.unscoped.where(:builtin => Role::BUILTIN_ANONYMOUS).limit(2).pluck(:id)
    if principals.length == 1 && principals.first.second == Principal::STATUS_ANONYMOUS &&
       roles.length == 1 && [principals.first.first, roles.first].all? do |id|
         id.instance_of?(Integer) && id.between?(1, 2**63 - 1)
       end
      @python_project_versions_index_xml_builtins = [principals.first.first, roles.first]
    else
      head :no_content, 'Cache-Control' => 'private, no-store'
    end
  end

  def track_python_project_versions_index_xml_sql
    return yield unless python_project_versions_index_xml_candidate_request?

    @python_project_versions_index_xml_sql_wrote = false
    @python_project_versions_index_xml_session_before = request.session.to_hash.deep_dup
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      sql = payload[:sql].to_s.lstrip
      readonly_schema = %w[users roles settings versions projects enabled_modules members
                           custom_fields custom_values].any? do |table|
        sql == %(PRAGMA table_xinfo("#{table}"))
      end
      readonly_select = /\ASELECT\b/i.match?(sql) && !/;|--|\/\*|\*\//.match?(sql)
      @python_project_versions_index_xml_sql_wrote = true unless readonly_select || readonly_schema
    end
    begin
      yield
      if @python_project_versions_index_xml_approved &&
         (@python_project_versions_index_xml_sql_wrote ||
          request.session.to_hash != @python_project_versions_index_xml_session_before)
        response.headers.keys.grep(/\AX-Redmine-Python-Project-Versions-Index-Xml-/i).each do |name|
          response.headers.delete(name)
        end
      end
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def python_project_versions_index_xml_digest(values)
    encoded = "redmine.versions.index.xml.approval.v1\0".b + [values.length].pack('n')
    values.each do |value|
      kind, raw = case value
                  when nil then ['N', ''.b]
                  when true then ['B', "\1".b]
                  when false then ['B', "\0".b]
                  when Integer
                    return nil if value.negative?

                    ['I', value.to_s.b]
                  when String then ['S', value.encode(Encoding::UTF_8).b]
                  else return nil
                  end
      encoded << kind << [raw.bytesize].pack('N') << raw
    end
    Digest::SHA256.hexdigest(encoded)
  end

  def python_project_versions_index_xml_text?(value, max_bytes, required: false)
    return !required if value.nil?
    return false unless value.is_a?(String) && (!required || !value.empty?) &&
                        value.valid_encoding? && value.bytesize <= max_bytes

    value.each_codepoint.all? do |point|
      [9, 10, 13].include?(point) ||
        (point.between?(32, 0xd7ff) && !point.between?(0x80, 0x9f)) ||
        point.between?(0xe000, 0xfffd) || point.between?(0x10000, 0x10ffff)
    end
  end

  def python_project_versions_index_xml_preflight?
    return false unless python_project_versions_index_xml_candidate_request?
    return false unless @python_project_versions_index_xml_builtins.is_a?(Array) &&
                        @python_project_versions_index_xml_builtins.length == 2

    token = ENV['REDMINE_PYTHON_FRONT_PROJECT_VERSIONS_INDEX_XML_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Project-Versions-Index-Xml-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_PROJECT_VERSIONS_INDEX_XML_OWNER'] == '1' &&
                        token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String) &&
                        ActiveSupport::SecurityUtils.secure_compare(token, marker)
    return false unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i) &&
                        ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero? &&
                        Setting.rest_api_enabled? && !Setting.login_required?
    return false unless @project.instance_of?(Project) && @project.active? &&
                        @project.is_public? && @project.parent_id.nil? &&
                        @versions.instance_of?(Array)

    identifier = @project.identifier
    return false unless python_project_versions_index_xml_text?(identifier, 100, required: true) &&
                        identifier.match?(/\A(?![0-9]+\z)[a-z0-9_-]{1,100}\z/) &&
                        params[:project_id].to_s == identifier &&
                        request.path == "/projects/#{identifier}/versions.xml" &&
                        request.query_string.empty? && request.content_length.to_i.zero? &&
                        request.headers['Accept-Encoding'] == 'identity'
    return false unless request.env.keys.grep(/\AHTTP_X_REDMINE_PYTHON_/).sort == %w[
      HTTP_X_REDMINE_PYTHON_PROJECT_VERSIONS_INDEX_XML_PREFLIGHT
    ]

    forbidden = %w[Authorization Proxy-Authorization Cookie X-Redmine-API-Key
                   X-Redmine-Switch-User X-Auth-Request-User X-Remote-User Remote-User
                   Forwarded X-Real-IP X-Original-URL X-Rewrite-URL X-Redmine-Nometa
                   If-Match If-None-Match If-Modified-Since If-Unmodified-Since
                   If-Range Range]
    return false if forbidden.any? do |name|
      request.env.key?("HTTP_#{name.upcase.tr('-', '_')}")
    end
    return false unless request.env.keys.grep(/\AHTTP_X_FORWARDED_/).sort == %w[
      HTTP_X_FORWARDED_FOR HTTP_X_FORWARDED_HOST HTTP_X_FORWARDED_PORT HTTP_X_FORWARDED_PROTO
    ]

    expected_host = ENV['REDMINE_PYTHON_FRONT_PROJECT_VERSIONS_INDEX_XML_PUBLIC_HOST'].to_s
    return false unless expected_host.match?(/\A[a-z0-9.-]+(?::[0-9]{1,5})?\z/i) &&
                        request.get_header('HTTP_HOST') == expected_host &&
                        request.get_header('HTTP_X_FORWARDED_HOST') == expected_host &&
                        request.get_header('HTTP_X_FORWARDED_PROTO') == 'https' &&
                        request.get_header('HTTP_X_FORWARDED_PORT') ==
                          (expected_host.split(':', 2)[1] || '443')

    peer = request.get_header('HTTP_X_FORWARDED_FOR').to_s
    return false unless peer.bytesize.between?(3, 45) && !peer.match?(/[\s,]/) && IPAddr.new(peer).to_s

    if (body = request.body)
      return false unless body.respond_to?(:pos) && body.respond_to?(:seek)

      position = body.pos
      begin
        body.rewind
        has_body = !body.read(1).to_s.empty?
      ensure
        body.seek(position)
      end
      return false if has_body
    end

    user = User.current
    return false unless user.instance_of?(AnonymousUser) &&
                        user.id == @python_project_versions_index_xml_builtins[0] &&
                        user.status == Principal::STATUS_ANONYMOUS && !user.logged? &&
                        !user.admin? && user.oauth_scope.nil?

    role = user.builtin_role
    return false unless role.instance_of?(Role) &&
                        role.id == @python_project_versions_index_xml_builtins[1] &&
                        role.builtin == Role::BUILTIN_ANONYMOUS &&
                        role.allowed_to?(:view_issues) && user.allowed_to?(:view_issues, @project)
    return false unless Role.unscoped.where(:builtin => Role::BUILTIN_ANONYMOUS).
                          limit(2).pluck(:id) == [role.id]

    groups = Principal.unscoped.where(:type => 'GroupAnonymous').limit(2).pluck(:id)
    return false if groups.length > 1

    group_id = groups.first || 0
    return false if Member.where(:user_id => [user.id, group_id]).exists?

    return false unless @project.enabled_modules.map(&:name) == ['issue_tracking']

    module_record = @project.enabled_module('issue_tracking')
    return false unless module_record && module_record.id.instance_of?(Integer) &&
                        module_record.id.between?(1, 2**63 - 1)

    project_name = @project.name
    return false unless python_project_versions_index_xml_text?(project_name, 4096, required: true)
    return false if VersionCustomField.exists? || @versions.length > 25 ||
                    Version.limit(513).pluck(:id).length > 512 ||
                    Version.where.not(:sharing => 'none').exists?
    return false if CustomValue.where(:customized_type => 'Version',
                                      :customized_id => @versions.map(&:id)).exists?
    return false unless @versions.each_cons(2).all? {|left, right| left.id < right.id}

    settings = Setting.where(:name => %w[login_required rest_api_enabled]).
      order(:name, :id).pluck(:name, :value)
    return false unless settings == [['login_required', '0'], ['rest_api_enabled', '1']]

    raw_permissions = role.read_attribute_before_type_cast(:permissions)
    raw_role_settings = role.read_attribute_before_type_cast(:settings)
    return false unless python_project_versions_index_xml_text?(raw_permissions, 16384, required: true) &&
                        python_project_versions_index_xml_text?(raw_role_settings, 16384)

    guard = Redmine::ProjectVersionsIndexXmlOwnerGuard
    guard_method = guard.method(:current?)
    return false unless guard_method.owner == guard.singleton_class &&
                        guard_method.source_location&.first ==
                          Rails.root.join('lib/redmine/project_versions_index_xml_owner_guard.rb').to_s &&
                        Redmine::PluginLoader.directories == [] &&
                        Redmine::Plugin.registered_plugins.empty? && guard.current?(self)

    values = ['redmine.versions.index.xml.approval.v1', expected_host,
              @project.id, identifier, project_name, @project.status,
              module_record.id, user.id, group_id, role.id, raw_permissions,
              raw_role_settings, settings[1][1], settings[0][1], @versions.length]
    estimated_body_bytes = 88
    @versions.each do |version|
      return false unless version.instance_of?(Version) && version.project_id == @project.id &&
                          version.project == @project && version.id.instance_of?(Integer) &&
                          version.id.between?(1, 2**63 - 1) && version.sharing == 'none' &&
                          %w[open locked closed].include?(version.status)

      fields = [version.name, version.description, version.status,
                version.wiki_page_title]
      return false unless fields.each_with_index.all? do |value, index|
        python_project_versions_index_xml_text?(value, 4096, required: index.zero?)
      end
      return false unless version.effective_date.nil? ||
                          (version.effective_date.instance_of?(Date) &&
                           version.effective_date.iso8601.bytesize == 10)

      times = [version.created_on, version.updated_on]
      return false unless times.all? do |time|
        time.is_a?(Time) && time.utc_offset.zero? && time.nsec.zero?
      end
      return false unless version.visible_custom_field_values.empty?

      due_date = version.effective_date&.iso8601
      created_on = version.created_on.utc.iso8601
      updated_on = version.updated_on.utc.iso8601
      values.push(version.id, version.name, version.description, version.status,
                  due_date, version.sharing, version.wiki_page_title,
                  created_on, updated_on)
      estimated_body_bytes += 250 + project_name.bytesize +
                              fields.sum {|value| value&.bytesize.to_i}
      return false if estimated_body_bytes > 60 * 1024
    end
    return false unless @python_project_versions_index_xml_sql_wrote == false &&
                        request.session.to_hash == @python_project_versions_index_xml_session_before &&
                        !Redmine::SudoMode.was_used?

    digest = python_project_versions_index_xml_digest(values)
    return false unless digest

    @python_project_versions_index_xml_approved = true
    head :no_content,
         'Cache-Control' => 'private, no-store',
         'X-Redmine-Python-Project-Versions-Index-Xml-Preflight' => 'approved',
         'X-Redmine-Python-Project-Versions-Index-Xml-Project-ID' => @project.id.to_s,
         'X-Redmine-Python-Project-Versions-Index-Xml-Digest' => digest
    true
  rescue ArgumentError, EncodingError, TypeError, IOError, SystemCallError,
         ActiveRecord::ActiveRecordError
    false
  end

  def python_version_detail_xml_candidate_request?
    action_name == 'show' && request.get? && request.format.xml? &&
      request.path.match?(/\A\/versions\/[1-9][0-9]{0,18}\.xml\z/) &&
      !request.headers['X-Redmine-Python-Version-Detail-Xml-Preflight'].nil?
  end

  def track_python_version_detail_xml_sql
    return yield unless python_version_detail_xml_candidate_request?

    @python_version_detail_xml_sql_wrote = false
    @python_version_detail_xml_session_before = request.session.to_hash.deep_dup
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      sql = payload[:sql].to_s.lstrip
      readonly_select = /\ASELECT\b/i.match?(sql) && !/;|--|\/\*|\*\//.match?(sql)
      @python_version_detail_xml_sql_wrote = true unless readonly_select
    end
    begin
      yield
      if @python_version_detail_xml_approved &&
         (@python_version_detail_xml_sql_wrote ||
          request.session.to_hash != @python_version_detail_xml_session_before)
        response.headers.keys.grep(/\AX-Redmine-Python-Version-Detail-Xml-/i).each do |name|
          response.headers.delete(name)
        end
      end
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def python_version_detail_xml_digest(values)
    encoded = "redmine.version.detail.xml.approval.v1\0".b
    encoded << [values.length].pack('n')
    values.each do |value|
      kind, raw = case value
                  when nil then ['N', ''.b]
                  when Integer
                    return nil if value.negative?

                    ['I', value.to_s.b]
                  when String then ['S', value.encode(Encoding::UTF_8).b]
                  else return nil
                  end
      encoded << kind << [raw.bytesize].pack('N') << raw
    end
    Digest::SHA256.hexdigest(encoded)
  end

  def python_version_detail_xml_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_VERSION_DETAIL_XML_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Version-Detail-Xml-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_VERSION_DETAIL_XML_OWNER'] == '1' &&
                        token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String) &&
                        ActiveSupport::SecurityUtils.secure_compare(token, marker)
    return false unless request.get? && request.format.xml? && request.query_string.empty? &&
                        request.content_length.to_i.zero? &&
                        request.headers['Accept-Encoding'] == 'identity' &&
                        request.env.keys.grep(/\AHTTP_X_REDMINE_PYTHON_/).sort == %w[
                          HTTP_X_REDMINE_PYTHON_VERSION_DETAIL_XML_PREFLIGHT
                        ]

    version_id = params[:id]
    return false unless version_id.is_a?(String) && version_id.match?(/\A[1-9][0-9]{0,18}\z/) &&
                        @version.instance_of?(Version) && @version.id.to_s == version_id &&
                        request.path == "/versions/#{version_id}.xml" &&
                        @project.instance_of?(Project) && @version.project_id == @project.id

    forbidden = %w[Authorization Proxy-Authorization Cookie X-Redmine-Switch-User
                   X-Auth-Request-User X-Remote-User Remote-User API-Key X-API-Key
                   X-Auth-Token X-Access-Token Forwarded X-Real-IP X-Original-URL
                   X-Rewrite-URL X-Redmine-Nometa If-Match If-None-Match
                   If-Modified-Since If-Unmodified-Since If-Range Range]
    return false if forbidden.any? {|name| request.env.key?("HTTP_#{name.upcase.tr('-', '_')}")}
    return false unless request.env.keys.grep(/\AHTTP_X_FORWARDED_/).sort == %w[
      HTTP_X_FORWARDED_FOR HTTP_X_FORWARDED_HOST HTTP_X_FORWARDED_PORT HTTP_X_FORWARDED_PROTO
    ]

    api_key = request.headers['X-Redmine-API-Key']
    return false unless api_key.is_a?(String) && api_key.match?(/\A[0-9a-f]{40}\z/) &&
                        request.env['HTTP_X_REDMINE_API_KEY'] == api_key

    user = User.current
    return false unless user.instance_of?(User) && user.persisted? && user.active? &&
                        user.admin? && user.oauth_scope.nil? &&
                        Token.find_token('api', api_key)&.user == user

    project = @project
    return false unless project.active? && project.is_public? && project.parent_id.nil? &&
                        project.module_enabled?(:issue_tracking) &&
                        project.module_enabled?(:time_tracking) &&
                        user.allowed_to?(:view_time_entries, project) &&
                        Setting.rest_api_enabled? && !VersionCustomField.exists?
    return false unless @version.sharing == 'none' &&
                        %w[open locked closed].include?(@version.status) &&
                        @version.custom_values.empty? &&
                        @version.visible_custom_field_values.empty? &&
                        !Issue.where(:fixed_version_id => @version.id).exists? &&
                        @version.visible_fixed_issues.estimated_hours == 0.0 &&
                        @version.spent_hours == 0.0
    return false unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i) &&
                        ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero? &&
                        Rails.application.config.session_store == ActionDispatch::Session::CookieStore &&
                        Redmine::VersionDetailXmlOwnerGuard.current?(self)
    return false unless @python_version_detail_xml_sql_wrote == false &&
                        request.session.to_hash == @python_version_detail_xml_session_before

    host = ENV['REDMINE_PYTHON_FRONT_VERSION_DETAIL_XML_PUBLIC_HOST'].to_s
    return false unless host.match?(/\A[a-z0-9.-]+(?::[0-9]{1,5})?\z/i) &&
                        request.get_header('HTTP_HOST') == host &&
                        request.get_header('HTTP_X_FORWARDED_HOST') == host &&
                        request.get_header('HTTP_X_FORWARDED_PROTO') == 'https' &&
                        request.get_header('HTTP_X_FORWARDED_PORT') ==
                          (host.split(':', 2)[1] || '443') && request.base_url == "https://#{host}"

    peer = request.get_header('HTTP_X_FORWARDED_FOR').to_s
    return false unless peer.bytesize.between?(3, 45) && !peer.match?(/[\s,]/) &&
                        IPAddr.new(peer).to_s == peer

    if (body = request.body)
      return false unless body.respond_to?(:pos) && body.respond_to?(:seek)

      position = body.pos
      begin
        body.rewind
        return false unless body.read(1).to_s.empty?
      ensure
        body.seek(position)
      end
    end

    ids = [@version.id, project.id, user.id]
    return false unless ids.all? {|id| id.instance_of?(Integer) && id.between?(1, 2**63 - 1)}

    fields = [project.name, @version.name, @version.description,
              @version.status, @version.sharing, @version.wiki_page_title]
    return false unless fields.all? {|value| python_project_versions_index_xml_text?(value, 4096)}
    return false unless fields[0..1].all?(&:present?) &&
                        (@version.effective_date.nil? || @version.effective_date.instance_of?(Date))

    module_rows = EnabledModule.unscoped.where(:project_id => project.id,
                                               :name => %w[issue_tracking time_tracking]).
      limit(3).pluck(:id, :name)
    module_ids = module_rows.to_h {|id, name| [name, id]}
    return false unless module_rows.length == 2 &&
                        module_ids.keys.sort == %w[issue_tracking time_tracking] &&
                        module_ids.values.all? {|id| id.instance_of?(Integer) && id.between?(1, 2**63 - 1)}

    rest = Setting.unscoped.where(:name => 'rest_api_enabled').limit(2).pluck(:value)
    return false unless rest == ['1']

    times = [@version.created_on, @version.updated_on]
    return false unless times.all? do |value|
      value.is_a?(Time) && value.utc_offset.zero? && value.nsec.zero?
    end

    values = ['redmine.version.detail.xml.approval.v1', @version.id,
              project.id, project.name, module_ids['issue_tracking'],
              module_ids['time_tracking'], user.id, rest.first, @version.name,
              @version.description, @version.status, @version.effective_date&.iso8601,
              @version.sharing, @version.wiki_page_title, '0.0', '0.0',
              @version.created_on.utc.iso8601, @version.updated_on.utc.iso8601]
    return false if @python_version_detail_xml_sql_wrote ||
                    request.session.to_hash != @python_version_detail_xml_session_before

    digest = python_version_detail_xml_digest(values)
    return false unless digest

    head :no_content,
         'Cache-Control' => 'private, no-store',
         'X-Redmine-Python-Version-Detail-Xml-Preflight' => 'approved',
         'X-Redmine-Python-Version-Detail-Xml-Version-ID' => @version.id.to_s,
         'X-Redmine-Python-Version-Detail-Xml-Project-ID' => project.id.to_s,
         'X-Redmine-Python-Version-Detail-Xml-Admin-ID' => user.id.to_s,
         'X-Redmine-Python-Version-Detail-Xml-Digest' => digest
    @python_version_detail_xml_approved = true
    true
  rescue ArgumentError, EncodingError, TypeError, IOError, SystemCallError,
         ActiveRecord::ActiveRecordError
    false
  end

  def python_version_detail_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_VERSION_DETAIL_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Version-Detail-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_VERSION_DETAIL_OWNER'] == '1'
    return false unless token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String)
    return false unless @version.instance_of?(Version) && @project.is_a?(Project)
    return false unless request.get? && request.format.json? && request.query_string.empty?
    return false unless @version.id.is_a?(Integer) && @version.id.positive? && @version.id <= 2**63 - 1
    return false unless params[:id].to_s == @version.id.to_s && request.path == "/versions/#{@version.id}.json"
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

    user = User.current
    return false unless user.instance_of?(User) && user.id.is_a?(Integer) && user.id.positive? && user.active? && user.admin?
    return false unless request.headers['X-Redmine-API-Key'].present? ||
                        /\A(?:Basic|Bearer) /i.match?(request.authorization.to_s)

    unsupported_headers = %w[If-Match If-None-Match If-Modified-Since If-Unmodified-Since If-Range Range X-Redmine-Nometa]
    return false if unsupported_headers.any? {|name| !request.headers[name].nil?}
    return false unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    return false unless ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero?
    return false unless Setting.rest_api_enabled?

    project = @project
    return false unless project.active? && project.is_public? && @version.project_id == project.id

    issue_module = project.enabled_module('issue_tracking')
    time_module = project.enabled_module('time_tracking')
    return false unless issue_module && time_module && user.allowed_to?(:view_time_entries, project)
    return false unless @version.sharing == 'none' && %w(open locked closed).include?(@version.status)
    return false if VersionCustomField.exists?
    return false if CustomValue.where(:customized_type => 'Version', :customized_id => @version.id).exists?
    return false if Issue.where(:fixed_version_id => @version.id).exists?

    plugin_directories = Redmine::PluginLoader.directories
    return false unless plugin_directories.is_a?(Array) && plugin_directories.empty?
    return false unless Redmine::Plugin.registered_plugins.empty?
    return false unless ActiveSupport::SecurityUtils.secure_compare(token, marker)

    ids = [project.id, issue_module.id, time_module.id, user.id]
    return false unless ids.all? {|id| id.is_a?(Integer) && id.positive? && id <= 2**63 - 1}
    return false unless project.name.is_a?(String) && project.name.present? &&
                        project.name.valid_encoding? && project.name.bytesize <= 4096

    fields = [@version.name, @version.description, @version.status,
              @version.sharing, @version.wiki_page_title]
    return false unless fields.all? {|value| value.nil? || (value.is_a?(String) && value.valid_encoding? && value.bytesize <= 4096)}
    return false unless @version.name.present? &&
                        (@version.effective_date.nil? || @version.effective_date.instance_of?(Date))

    times = [@version.created_on, @version.updated_on]
    return false unless times.all? {|value| value.nil? || (value.respond_to?(:nsec) && value.nsec.zero?)}
    return false unless @version.visible_fixed_issues.estimated_hours == 0.0 && @version.spent_hours == 0.0

    values = [@version.id, project.id, project.name, project.status, 1,
              issue_module.id, time_module.id, user.id, @version.name,
              @version.description, @version.status, @version.effective_date&.iso8601,
              @version.sharing, @version.wiki_page_title, '0.0', '0.0',
              @version.created_on&.utc&.iso8601, @version.updated_on&.utc&.iso8601]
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
         'X-Redmine-Python-Version-Detail-Preflight' => 'approved',
         'X-Redmine-Python-Version-Detail-Version-ID' => @version.id.to_s,
         'X-Redmine-Python-Version-Detail-Project-ID' => project.id.to_s,
         'X-Redmine-Python-Version-Detail-Admin-ID' => user.id.to_s,
         'X-Redmine-Python-Version-Detail-Digest' => digest
    true
  rescue ArgumentError, EncodingError, TypeError, IOError, ActiveRecord::ActiveRecordError
    false
  end

  def python_versions_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_VERSIONS_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Versions-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_VERSIONS_OWNER'] == '1'
    return false unless token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String)
    return false unless @project && @versions.is_a?(Array)

    identifier = @project.identifier
    return false unless identifier.is_a?(String) && identifier.match?(/\A(?![0-9]+\z)[a-z0-9_-]{1,100}\z/)
    return false unless params[:project_id].to_s == identifier
    return false unless request.get? && request.format.json? && request.query_string.empty?
    return false unless request.path == "/projects/#{identifier}/versions.json"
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

    user = User.current
    return false unless user.instance_of?(User) && user.id.is_a?(Integer) && user.id.positive? && user.active? && user.admin?
    return false unless request.headers['X-Redmine-API-Key'].present? ||
                        /\A(?:Basic|Bearer) /i.match?(request.authorization.to_s)

    unsupported_headers = %w[If-Match If-None-Match If-Modified-Since If-Unmodified-Since If-Range Range X-Redmine-Nometa]
    return false if unsupported_headers.any? {|name| !request.headers[name].nil?}
    return false unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    return false unless ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero?
    return false unless Setting.rest_api_enabled?

    module_record = @project.enabled_module('issue_tracking')
    return false unless @project.active? && module_record
    return false if VersionCustomField.exists?

    plugin_directories = Redmine::PluginLoader.directories
    return false unless plugin_directories.is_a?(Array) && plugin_directories.empty?
    return false unless Redmine::Plugin.registered_plugins.empty?
    return false unless ActiveSupport::SecurityUtils.secure_compare(token, marker)

    project_id = @project.id
    module_id = module_record.id
    return false unless [project_id, module_id].all? {|id| id.is_a?(Integer) && id.positive? && id <= 2**63 - 1}
    return false unless @project.name.is_a?(String) && @project.name.valid_encoding? &&
                        @project.name.present? && @project.name.bytesize <= 4096

    global_versions = Version.limit(513).pluck(:id, :sharing)
    return false unless global_versions.length <= 512 && global_versions.all? {|_, sharing| sharing == 'none'}
    return false if @versions.length > 128

    eligible_versions = @versions.all? do |version|
      version.instance_of?(Version) && version.project_id == project_id &&
        version.id.is_a?(Integer) && version.id.positive? && version.id <= 2**63 - 1 &&
        version.sharing == 'none'
    end
    return false unless eligible_versions
    return false unless @versions.each_cons(2).all? {|left, right| left.id < right.id}

    values = [project_id, identifier, @project.name, @project.status, module_id, user.id, @versions.length]
    @versions.each do |version|
      times = [version.created_on, version.updated_on]
      return false unless times.all? {|value| value.nil? || (value.respond_to?(:nsec) && value.nsec.zero?)}

      fields = [version.name, version.description, version.status, version.sharing, version.wiki_page_title]
      return false unless fields.all? {|value| value.nil? || (value.is_a?(String) && value.valid_encoding? && value.bytesize <= 4096)}
      return false unless fields[0].present? && %w(open locked closed).include?(version.status)

      values.push(version.id, project_id, version.name, version.description, version.status,
                  version.effective_date&.iso8601, version.sharing, version.wiki_page_title,
                  version.created_on&.utc&.iso8601, version.updated_on&.utc&.iso8601)
    end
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
         'X-Redmine-Python-Versions-Preflight' => 'approved',
         'X-Redmine-Python-Versions-Project-ID' => project_id.to_s,
         'X-Redmine-Python-Versions-Admin-ID' => user.id.to_s,
         'X-Redmine-Python-Versions-Digest' => digest
    true
  rescue ArgumentError, EncodingError, TypeError
    false
  end

  def retrieve_selected_tracker_ids(selectable_trackers, default_trackers=nil)
    if ids = params[:tracker_ids]
      @selected_tracker_ids =
        if ids.is_a? Array
          ids.collect {|id| id.to_i.to_s}
        else
          ids.split('/').collect {|id| id.to_i.to_s}
        end
    else
      @selected_tracker_ids =
        (default_trackers || selectable_trackers).collect {|t| t.id.to_s}
    end
  end
end
