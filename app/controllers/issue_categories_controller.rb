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
require 'redmine/issue_category_detail_xml_owner_guard'
require 'redmine/issue_categories_index_xml_owner_guard'

class IssueCategoriesController < ApplicationController
  self.model_object = IssueCategory

  menu_item :settings
  prepend_around_action :track_python_issue_categories_index_xml_sql, :only => :index
  prepend_around_action :track_python_issue_category_detail_xml_sql, :only => :show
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
        return if request.format.xml? && python_issue_categories_index_xml_preflight?
      end
    end
  end

  def show
    return if request.format.xml? && python_issue_category_detail_xml_preflight?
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

  def python_issue_categories_index_xml_candidate_request?
    action_name == 'index' && request.get? && request.format.xml? &&
      request.path.match?(%r{\A/projects/[1-9][0-9]{0,18}/issue_categories\.xml\z}) &&
      !request.headers['X-Redmine-Python-Issue-Categories-Index-Xml-Preflight'].nil?
  end

  def track_python_issue_categories_index_xml_sql
    return yield unless python_issue_categories_index_xml_candidate_request?

    @python_issue_categories_index_xml_sql_wrote = false
    @python_issue_categories_index_xml_session_before = request.session.to_hash.deep_dup
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      sql = payload[:sql].to_s.lstrip
      readonly_select = /\ASELECT\b/i.match?(sql) && !/;|--|\/\*|\*\//.match?(sql)
      @python_issue_categories_index_xml_sql_wrote = true unless readonly_select
    end
    begin
      yield
      if @python_issue_categories_index_xml_approved &&
         (@python_issue_categories_index_xml_sql_wrote ||
          request.session.to_hash != @python_issue_categories_index_xml_session_before)
        response.headers.keys.grep(/\AX-Redmine-Python-Issue-Categories-Index-Xml-/i).each do |name|
          response.headers.delete(name)
        end
      end
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def python_issue_categories_index_xml_digest(values)
    encoded = "redmine.issue.categories.index.xml.approval.v1\0".b
    encoded << [values.length].pack('n')
    values.each do |value|
      kind, raw = case value
                  when nil then ['N', ''.b]
                  when Integer
                    return nil unless value.between?(-(2**63 - 1), 2**63 - 1)

                    ['I', value.to_s.b]
                  when String then ['S', value.encode(Encoding::UTF_8).b]
                  else return nil
                  end
      encoded << kind << [raw.bytesize].pack('N') << raw
    end
    Digest::SHA256.hexdigest(encoded)
  end

  def python_issue_categories_index_xml_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_ISSUE_CATEGORIES_INDEX_XML_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Issue-Categories-Index-Xml-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_ISSUE_CATEGORIES_INDEX_XML_OWNER'] == '1' &&
                        token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String) &&
                        ActiveSupport::SecurityUtils.secure_compare(token, marker)
    return false unless request.get? && request.format.xml? && request.query_string.empty? &&
                        request.content_length.to_i.zero? &&
                        request.headers['Accept-Encoding'] == 'identity' &&
                        request.env.keys.grep(/\AHTTP_X_REDMINE_PYTHON_/).sort == %w[
                          HTTP_X_REDMINE_PYTHON_ISSUE_CATEGORIES_INDEX_XML_PREFLIGHT
                        ]

    project_id = params[:project_id]
    return false unless project_id.is_a?(String) &&
                        project_id.match?(/\A[1-9][0-9]{0,18}\z/) &&
                        request.path == "/projects/#{project_id}/issue_categories.xml" &&
                        @project.instance_of?(Project) && @project.id.to_s == project_id

    forbidden = %w[Authorization Proxy-Authorization Cookie X-Redmine-API-Key
                   X-Redmine-Switch-User X-Auth-Request-User X-Remote-User
                   Remote-User API-Key X-API-Key X-Auth-Token X-Access-Token
                   Forwarded X-Real-IP X-Original-URL X-Rewrite-URL
                   X-Redmine-Nometa If-Match If-None-Match If-Modified-Since
                   If-Unmodified-Since If-Range Range]
    return false if forbidden.any? {|name| request.env.key?("HTTP_#{name.upcase.tr('-', '_')}")}
    return false unless request.env.keys.grep(/\AHTTP_X_FORWARDED_/).sort == %w[
      HTTP_X_FORWARDED_FOR HTTP_X_FORWARDED_HOST HTTP_X_FORWARDED_PORT HTTP_X_FORWARDED_PROTO
    ]

    host = ENV['REDMINE_PYTHON_FRONT_ISSUE_CATEGORIES_INDEX_XML_PUBLIC_HOST'].to_s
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

    user = User.current
    return false unless user.instance_of?(AnonymousUser) && user.persisted? &&
                        user.status == Principal::STATUS_ANONYMOUS && !user.logged?

    user_rows = User.unscoped.where(:type => 'AnonymousUser').limit(2).pluck(:id, :type, :status)
    return false unless user_rows == [[user.id, 'AnonymousUser', Principal::STATUS_ANONYMOUS]]

    role_rows = Role.unscoped.where(:builtin => Role::BUILTIN_ANONYMOUS).limit(2).to_a
    return false unless role_rows.length == 1 && role_rows.first.id == user.builtin_role.id &&
                        role_rows.first.has_permission?(:view_issues)

    role = role_rows.first
    permissions = role.read_attribute_before_type_cast(:permissions)
    return false unless permissions.instance_of?(String) &&
                        permissions.valid_encoding? && permissions.bytesize.between?(1, 8192)

    project = @project
    return false unless project.active? && project.is_public? && project.parent_id.nil? &&
                        project.module_enabled?(:issue_tracking) &&
                        user.allowed_to?(:view_issues, project) &&
                        Setting.rest_api_enabled? && !Setting.login_required? &&
                        python_issue_category_detail_xml_text?(project.name) &&
                        @categories.instance_of?(Array) && @categories.length <= 256

    names = []
    @categories.each do |category|
      return false unless category.instance_of?(IssueCategory) &&
                          category.project_id == project.id &&
                          category.id.instance_of?(Integer) &&
                          category.id.between?(1, 2**63 - 1) &&
                          category.assigned_to_id.nil? && category.assigned_to.nil? &&
                          python_issue_category_detail_xml_text?(category.name)

      associated = category.project
      return false unless associated.instance_of?(Project) &&
                          associated.id == project.id && associated.name == project.name &&
                          associated.status == project.status &&
                          associated.is_public? == project.is_public? &&
                          associated.parent_id == project.parent_id

      names << category.name
    end
    return false unless names.uniq.length == names.length &&
                        ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i) &&
                        ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero? &&
                        Rails.application.config.session_store == ActionDispatch::Session::CookieStore &&
                        Redmine::IssueCategoriesIndexXmlOwnerGuard.current?(self) &&
                        @python_issue_categories_index_xml_sql_wrote == false &&
                        request.session.to_hash == @python_issue_categories_index_xml_session_before

    ids = [project.id, user.id, role.id]
    return false unless ids.all? {|id| id.instance_of?(Integer) && id.between?(1, 2**63 - 1)}

    module_rows = EnabledModule.unscoped.where(:project_id => project.id,
                                               :name => 'issue_tracking').limit(2).pluck(:id, :name)
    return false unless module_rows.length == 1 &&
                        module_rows.first[0].instance_of?(Integer) &&
                        module_rows.first[0].between?(1, 2**63 - 1) &&
                        module_rows.first[1] == 'issue_tracking'

    rest = Setting.unscoped.where(:name => 'rest_api_enabled').limit(2).pluck(:value)
    login = Setting.unscoped.where(:name => 'login_required').limit(2).pluck(:value)
    return false unless rest == ['1'] && login == ['0'] &&
                        @python_issue_categories_index_xml_sql_wrote == false &&
                        request.session.to_hash == @python_issue_categories_index_xml_session_before

    values = ['redmine.issue.categories.index.xml.approval.v1',
              project.id, project.name, project.status, project.is_public? ? 1 : 0,
              project.parent_id, module_rows.first[0], module_rows.first[1],
              user.id, user.type, user.status, role.id, role.builtin, permissions,
              rest.first, login.first, @categories.length]
    @categories.each do |category|
      values.push(category.id, category.project_id, category.name, category.assigned_to_id)
    end
    digest = python_issue_categories_index_xml_digest(values)
    return false unless digest

    head :no_content,
         'Cache-Control' => 'private, no-store',
         'X-Redmine-Python-Issue-Categories-Index-Xml-Preflight' => 'approved',
         'X-Redmine-Python-Issue-Categories-Index-Xml-Project-ID' => project.id.to_s,
         'X-Redmine-Python-Issue-Categories-Index-Xml-Anonymous-ID' => user.id.to_s,
         'X-Redmine-Python-Issue-Categories-Index-Xml-Digest' => digest
    @python_issue_categories_index_xml_approved = true
    true
  rescue ArgumentError, EncodingError, TypeError, IOError, SystemCallError,
         ActiveRecord::ActiveRecordError
    false
  end

  def python_issue_category_detail_xml_candidate_request?
    action_name == 'show' && request.get? && request.format.xml? &&
      request.path.match?(/\A\/issue_categories\/[1-9][0-9]{0,18}\.xml\z/) &&
      !request.headers['X-Redmine-Python-Issue-Category-Detail-Xml-Preflight'].nil?
  end

  def track_python_issue_category_detail_xml_sql
    return yield unless python_issue_category_detail_xml_candidate_request?

    @python_issue_category_detail_xml_sql_wrote = false
    @python_issue_category_detail_xml_session_before = request.session.to_hash.deep_dup
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      sql = payload[:sql].to_s.lstrip
      readonly_select = /\ASELECT\b/i.match?(sql) && !/;|--|\/\*|\*\//.match?(sql)
      @python_issue_category_detail_xml_sql_wrote = true unless readonly_select
    end
    begin
      yield
      if @python_issue_category_detail_xml_approved &&
         (@python_issue_category_detail_xml_sql_wrote ||
          request.session.to_hash != @python_issue_category_detail_xml_session_before)
        response.headers.keys.grep(/\AX-Redmine-Python-Issue-Category-Detail-Xml-/i).each do |name|
          response.headers.delete(name)
        end
      end
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def python_issue_category_detail_xml_text?(value)
    value.instance_of?(String) && value.valid_encoding? &&
      value.encoding == Encoding::UTF_8 && value.bytesize.between?(1, 4096) &&
      value.length <= 4096 && value.each_codepoint.all? do |point|
        [9, 10, 13].include?(point) || (point.between?(32, 0xd7ff) &&
          !point.between?(0x80, 0x9f)) || point.between?(0xe000, 0xfffd) ||
          point.between?(0x10000, 0x10ffff)
      end
  end

  def python_issue_category_detail_xml_digest(values)
    encoded = "redmine.issue.category.detail.xml.approval.v1\0".b
    encoded << [values.length].pack('n')
    values.each do |value|
      kind, raw = case value
                  when nil then ['N', ''.b]
                  when Integer
                    return nil unless value.between?(-(2**63 - 1), 2**63 - 1)

                    ['I', value.to_s.b]
                  when String then ['S', value.encode(Encoding::UTF_8).b]
                  else return nil
                  end
      encoded << kind << [raw.bytesize].pack('N') << raw
    end
    Digest::SHA256.hexdigest(encoded)
  end

  def python_issue_category_detail_xml_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_ISSUE_CATEGORY_DETAIL_XML_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Issue-Category-Detail-Xml-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_ISSUE_CATEGORY_DETAIL_XML_OWNER'] == '1' &&
                        token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String) &&
                        ActiveSupport::SecurityUtils.secure_compare(token, marker)
    return false unless request.get? && request.format.xml? && request.query_string.empty? &&
                        request.content_length.to_i.zero? &&
                        request.headers['Accept-Encoding'] == 'identity' &&
                        request.env.keys.grep(/\AHTTP_X_REDMINE_PYTHON_/).sort == %w[
                          HTTP_X_REDMINE_PYTHON_ISSUE_CATEGORY_DETAIL_XML_PREFLIGHT
                        ]

    category_id = params[:id]
    return false unless category_id.is_a?(String) &&
                        category_id.match?(/\A[1-9][0-9]{0,18}\z/) &&
                        request.path == "/issue_categories/#{category_id}.xml" &&
                        @category.instance_of?(IssueCategory) &&
                        @category.id.to_s == category_id && @project.instance_of?(Project)

    forbidden = %w[Authorization Proxy-Authorization Cookie X-Redmine-API-Key
                   X-Redmine-Switch-User X-Auth-Request-User X-Remote-User
                   Remote-User API-Key X-API-Key X-Auth-Token X-Access-Token
                   Forwarded X-Real-IP X-Original-URL X-Rewrite-URL
                   X-Redmine-Nometa If-Match If-None-Match If-Modified-Since
                   If-Unmodified-Since If-Range Range]
    return false if forbidden.any? {|name| request.env.key?("HTTP_#{name.upcase.tr('-', '_')}")}
    return false unless request.env.keys.grep(/\AHTTP_X_FORWARDED_/).sort == %w[
      HTTP_X_FORWARDED_FOR HTTP_X_FORWARDED_HOST HTTP_X_FORWARDED_PORT HTTP_X_FORWARDED_PROTO
    ]

    host = ENV['REDMINE_PYTHON_FRONT_ISSUE_CATEGORY_DETAIL_XML_PUBLIC_HOST'].to_s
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

    user = User.current
    return false unless user.instance_of?(AnonymousUser) && user.persisted? &&
                        user.status == Principal::STATUS_ANONYMOUS && !user.logged?

    user_rows = User.unscoped.where(:type => 'AnonymousUser').limit(2).pluck(:id, :type, :status)
    return false unless user_rows == [[user.id, 'AnonymousUser', Principal::STATUS_ANONYMOUS]]

    role_rows = Role.unscoped.where(:builtin => Role::BUILTIN_ANONYMOUS).limit(2).to_a
    return false unless role_rows.length == 1 && role_rows.first.id == user.builtin_role.id &&
                        role_rows.first.has_permission?(:view_issues)

    role = role_rows.first
    permissions = role.read_attribute_before_type_cast(:permissions)
    return false unless permissions.instance_of?(String) &&
                        permissions.valid_encoding? && permissions.bytesize.between?(1, 8192)

    project = @category.project
    return false unless project.instance_of?(Project) && project.id == @project.id &&
                        project.name == @project.name &&
                        @category.project_id == project.id &&
                        project.active? && project.is_public? && project.parent_id.nil? &&
                        project.module_enabled?(:issue_tracking) &&
                        user.allowed_to?(:view_issues, project) &&
                        Setting.rest_api_enabled? && !Setting.login_required? &&
                        @category.assigned_to_id.nil? && @category.assigned_to.nil? &&
                        python_issue_category_detail_xml_text?(@category.name) &&
                        python_issue_category_detail_xml_text?(project.name)
    return false unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i) &&
                        ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero? &&
                        Rails.application.config.session_store == ActionDispatch::Session::CookieStore &&
                        Redmine::IssueCategoryDetailXmlOwnerGuard.current?(self)
    return false unless @python_issue_category_detail_xml_sql_wrote == false &&
                        request.session.to_hash == @python_issue_category_detail_xml_session_before

    ids = [@category.id, project.id, user.id, role.id]
    return false unless ids.all? {|id| id.instance_of?(Integer) && id.between?(1, 2**63 - 1)}

    module_rows = EnabledModule.unscoped.where(:project_id => project.id,
                                               :name => 'issue_tracking').limit(2).pluck(:id, :name)
    return false unless module_rows.length == 1 &&
                        module_rows.first[0].instance_of?(Integer) &&
                        module_rows.first[0].between?(1, 2**63 - 1) &&
                        module_rows.first[1] == 'issue_tracking'

    rest = Setting.unscoped.where(:name => 'rest_api_enabled').limit(2).pluck(:value)
    login = Setting.unscoped.where(:name => 'login_required').limit(2).pluck(:value)
    return false unless rest == ['1'] && login == ['0'] &&
                        @python_issue_category_detail_xml_sql_wrote == false &&
                        request.session.to_hash == @python_issue_category_detail_xml_session_before

    values = ['redmine.issue.category.detail.xml.approval.v1', @category.id,
              project.id, user.id, user.type, user.status, role.id,
              role.builtin, permissions, rest.first, login.first,
              project.status, project.is_public? ? 1 : 0, project.parent_id,
              project.name, module_rows.first[0], module_rows.first[1],
              @category.project_id, @category.name, @category.assigned_to_id]
    digest = python_issue_category_detail_xml_digest(values)
    return false unless digest

    head :no_content,
         'Cache-Control' => 'private, no-store',
         'X-Redmine-Python-Issue-Category-Detail-Xml-Preflight' => 'approved',
         'X-Redmine-Python-Issue-Category-Detail-Xml-Category-ID' => @category.id.to_s,
         'X-Redmine-Python-Issue-Category-Detail-Xml-Project-ID' => project.id.to_s,
         'X-Redmine-Python-Issue-Category-Detail-Xml-Anonymous-ID' => user.id.to_s,
         'X-Redmine-Python-Issue-Category-Detail-Xml-Digest' => digest
    @python_issue_category_detail_xml_approved = true
    true
  rescue ArgumentError, EncodingError, TypeError, IOError, SystemCallError,
         ActiveRecord::ActiveRecordError
    false
  end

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
