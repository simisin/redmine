# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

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
require 'redmine/document_detail_xml_owner_guard'
require 'redmine/project_documents_index_xml_owner_guard'

class DocumentsController < ApplicationController
  self.model_object = Document

  prepend_before_action :guard_python_project_documents_index_xml_builtins, :only => :index
  prepend_around_action :track_python_project_documents_index_xml_sql, :only => :index
  prepend_around_action :track_python_document_detail_xml_sql, :only => :show

  default_search_scope :documents
  before_action :find_project_by_project_id, :only => [:index, :new, :create]
  before_action :find_model_object, :except => [:index, :new, :create]
  before_action :find_project_from_association, :except => [:index, :new, :create]
  before_action :authorize
  before_action :validate_api_document_payload, :only => [:create, :update]
  accept_api_auth :index, :show, :create, :update, :destroy

  helper :attachments
  helper :custom_fields

  def index
    respond_to do |format|
      format.html do
        @sort_by = %w(category date title author).include?(params[:sort_by]) ? params[:sort_by] : 'category'
        documents = @project.documents.includes(:attachments, :category).to_a
        case @sort_by
        when 'date'
          documents.sort!{|a, b| b.updated_on <=> a.updated_on}
          @grouped = documents.group_by {|d| d.updated_on.to_date}
        when 'title'
          @grouped = documents.group_by {|d| d.title.first.upcase}
        when 'author'
          @grouped = documents.select{|d| d.attachments.any?}.group_by {|d| d.attachments.last.author}
        else
          @grouped = documents.group_by(&:category)
        end
        @document = @project.documents.build
        render :layout => false if request.xhr?
      end
      format.api do
        if request.format.xml?
          @offset, @limit = api_offset_and_limit
          scope = @project.documents
          @document_count = scope.count
          @documents = scope.includes(:project, :category, :attachments).
                          preload(:custom_values => :custom_field).
                          order("#{Document.table_name}.created_on DESC, #{Document.table_name}.id DESC").
                          limit(@limit).
                          offset(@offset).
                          to_a
          return if python_project_documents_index_xml_preflight?

          next
        end

        return if python_documents_preflight?

        @offset, @limit = api_offset_and_limit
        scope = @project.documents
        @document_count = scope.count
        @documents = scope.includes(:project, :category, :attachments).
                        preload(:custom_values => :custom_field).
                        order("#{Document.table_name}.created_on DESC, #{Document.table_name}.id DESC").
                        limit(@limit).
                        offset(@offset).
                        to_a
      end
    end
  end

  def show
    @attachments = @document.attachments.to_a
    respond_to do |format|
      format.html
      format.api do
        if request.format.xml?
          return if python_document_detail_xml_preflight?
        elsif python_document_detail_preflight?
          return
        end
      end
    end
  end

  def new
    @document = @project.documents.build
    @document.safe_attributes = params[:document]
  end

  def create
    @document = @project.documents.build
    @document.safe_attributes = params[:document]
    attachments = params[:attachments]
    attachments ||= params[:document] && params[:document][:uploads] if api_request?
    @document.save_attachments(attachments)
    if @document.save
      respond_to do |format|
        format.html do
          render_attachment_warning_if_needed(@document)
          flash[:notice] = l(:notice_successful_create)
          redirect_to project_documents_path(@project)
        end
        format.api do
          @attachments = @document.attachments.to_a
          render :action => 'show', :status => :created, :location => document_url(@document)
        end
      end
    else
      respond_to do |format|
        format.html {render :action => 'new'}
        format.api  {render_validation_errors(@document)}
      end
    end
  end

  def edit
  end

  def update
    @document.safe_attributes = params[:document]
    if api_request?
      @document.save_attachments(params[:attachments] || (params[:document] && params[:document][:uploads]))
    end
    if @document.save
      respond_to do |format|
        format.html do
          flash[:notice] = l(:notice_successful_update)
          redirect_to document_path(@document)
        end
        format.api  {render_api_ok}
      end
    else
      respond_to do |format|
        format.html {render :action => 'edit'}
        format.api  {render_validation_errors(@document)}
      end
    end
  end

  def destroy
    @document.destroy if request.delete?
    respond_to do |format|
      format.html do
        flash[:notice] = l(:notice_successful_delete)
        redirect_to project_documents_path(@project)
      end
      format.api  {render_api_ok}
    end
  end

  def add_attachment
    attachments = Attachment.attach_files(@document, params[:attachments])
    render_attachment_warning_if_needed(@document)

    if attachments.present? && attachments[:files].present? && Setting.notified_events.include?('document_added')
      Mailer.deliver_attachments_added(attachments[:files])
    end
    redirect_to document_path(@document)
  end

  private

  def python_project_documents_index_xml_candidate_request?
    action_name == 'index' && request.get? && request.format.xml? &&
      request.path.match?(%r{\A/projects/[1-9][0-9]{0,18}/documents\.xml\z}) &&
      !request.headers['X-Redmine-Python-Project-Documents-Index-Xml-Preflight'].nil?
  end

  def guard_python_project_documents_index_xml_builtins
    return unless python_project_documents_index_xml_candidate_request?

    token = ENV['REDMINE_PYTHON_FRONT_PROJECT_DOCUMENTS_INDEX_XML_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Project-Documents-Index-Xml-Preflight']
    return unless ENV['REDMINE_PYTHON_FRONT_PROJECT_DOCUMENTS_INDEX_XML_OWNER'] == '1' &&
                  token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String) &&
                  ActiveSupport::SecurityUtils.secure_compare(token, marker)

    principals = Principal.unscoped.where(:type => 'AnonymousUser', :lastname => 'Anonymous').
      limit(2).pluck(:id, :status)
    roles = Role.unscoped.where(:builtin => Role::BUILTIN_ANONYMOUS).limit(2).pluck(:id)
    groups = Principal.unscoped.where(:type => 'GroupAnonymous').limit(2).pluck(:id)
    if principals.length == 1 && principals.first.second == Principal::STATUS_ANONYMOUS &&
       roles.length == 1 && groups.length == 1 &&
       [principals.first.first, roles.first, groups.first].all? do |id|
         id.instance_of?(Integer) && id.between?(1, 2**63 - 1)
       end
      @python_project_documents_index_xml_builtins = [principals.first.first, roles.first, groups.first]
    else
      head :no_content, 'Cache-Control' => 'private, no-store'
    end
  end

  def track_python_project_documents_index_xml_sql
    return yield unless python_project_documents_index_xml_candidate_request?

    @python_project_documents_index_xml_sql_wrote = false
    @python_project_documents_index_xml_session_before = request.session.to_hash.deep_dup
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      sql = payload[:sql].to_s.lstrip
      readonly_schema = %w[users roles settings projects enabled_modules members documents
                           enumerations attachments custom_fields custom_values].any? do |table|
        sql == %(PRAGMA table_xinfo("#{table}"))
      end
      readonly_select = /\ASELECT\b/i.match?(sql) && !/;|--|\/\*|\*\//.match?(sql)
      @python_project_documents_index_xml_sql_wrote = true unless readonly_select || readonly_schema
    end
    begin
      yield
      if @python_project_documents_index_xml_approved &&
         (@python_project_documents_index_xml_sql_wrote ||
          request.session.to_hash != @python_project_documents_index_xml_session_before)
        response.headers.keys.grep(/\AX-Redmine-Python-Project-Documents-Index-Xml-/i).each do |name|
          response.headers.delete(name)
        end
      end
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def python_project_documents_index_xml_text?(value, limit, required: false)
    return !required if value.nil?
    return false unless value.instance_of?(String) && value.valid_encoding? &&
                        value.bytesize <= limit && (!required || !value.empty?)

    value.each_codepoint.all? do |point|
      [9, 10, 13].include?(point) ||
        (point.between?(32, 0xd7ff) && !point.between?(0x80, 0x9f)) ||
        point.between?(0xe000, 0xfffd) || point.between?(0x10000, 0x10ffff)
    end
  end

  def python_project_documents_index_xml_digest(values)
    encoded = "redmine.documents.index.xml.approval.v1\0".b + [values.length].pack('n')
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

  def python_project_documents_index_xml_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_PROJECT_DOCUMENTS_INDEX_XML_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Project-Documents-Index-Xml-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_PROJECT_DOCUMENTS_INDEX_XML_OWNER'] == '1' &&
                        token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String) &&
                        ActiveSupport::SecurityUtils.secure_compare(token, marker) &&
                        @python_project_documents_index_xml_builtins.is_a?(Array) &&
                        @python_project_documents_index_xml_builtins.length == 3

    project_id = params[:project_id]
    return false unless project_id.is_a?(String) && project_id.match?(/\A[1-9][0-9]{0,18}\z/) &&
                        @project.instance_of?(Project) && @project.id.to_s == project_id &&
                        request.path == "/projects/#{project_id}/documents.xml" &&
                        request.get? && request.format.xml? && request.query_string.empty? &&
                        request.content_length.to_i.zero? && request.headers['Accept-Encoding'] == 'identity' &&
                        request.env.keys.grep(/\AHTTP_X_REDMINE_PYTHON_/).sort == %w[
                          HTTP_X_REDMINE_PYTHON_PROJECT_DOCUMENTS_INDEX_XML_PREFLIGHT
                        ]

    forbidden = %w[Authorization Proxy-Authorization Cookie X-Redmine-API-Key
                   X-Redmine-Switch-User X-Auth-Request-User X-Remote-User Remote-User
                   Forwarded X-Real-IP X-Original-URL X-Rewrite-URL X-Redmine-Nometa
                   If-Match If-None-Match If-Modified-Since If-Unmodified-Since If-Range Range]
    return false if forbidden.any? {|name| request.env.key?("HTTP_#{name.upcase.tr('-', '_')}")}
    return false unless request.env.keys.grep(/\AHTTP_X_FORWARDED_/).sort == %w[
      HTTP_X_FORWARDED_FOR HTTP_X_FORWARDED_HOST HTTP_X_FORWARDED_PORT HTTP_X_FORWARDED_PROTO
    ]

    host = ENV['REDMINE_PYTHON_FRONT_PROJECT_DOCUMENTS_INDEX_XML_PUBLIC_HOST'].to_s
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

    return false unless @python_project_documents_index_xml_sql_wrote == false &&
                        request.session.to_hash == @python_project_documents_index_xml_session_before &&
                        ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i) &&
                        ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero? &&
                        Setting.rest_api_enabled? && !Setting.login_required? &&
                        Rails.application.config.session_store == ActionDispatch::Session::CookieStore &&
                        Redmine::ProjectDocumentsIndexXmlOwnerGuard.current?(self)

    anonymous = User.current
    return false unless anonymous.instance_of?(AnonymousUser) && anonymous.persisted? &&
                        !anonymous.logged? && !anonymous.admin? && anonymous.oauth_scope.nil? &&
                        anonymous.id == @python_project_documents_index_xml_builtins[0] &&
                        anonymous.status == Principal::STATUS_ANONYMOUS &&
                        anonymous.lastname == 'Anonymous' &&
                        Principal.unscoped.where(:type => 'AnonymousUser').limit(2).pluck(:id) == [anonymous.id]

    role = anonymous.builtin_role
    return false unless role.instance_of?(Role) && role.id == @python_project_documents_index_xml_builtins[1] &&
                        role.builtin == Role::BUILTIN_ANONYMOUS &&
                        role.allowed_to?(:view_documents) &&
                        anonymous.allowed_to?(:view_documents, @project) &&
                        Role.unscoped.where(:builtin => Role::BUILTIN_ANONYMOUS).limit(2).pluck(:id) == [role.id]

    group_id = @python_project_documents_index_xml_builtins[2]
    return false unless Principal.unscoped.where(:type => 'GroupAnonymous').limit(2).pluck(:id) == [group_id] &&
                        !Member.unscoped.where(:user_id => [anonymous.id, group_id]).exists?

    project = @project
    return false unless project.active? && project.is_public? && project.parent_id.nil? &&
                        project.visible?(anonymous) && project.module_enabled?(:documents) &&
                        python_project_documents_index_xml_text?(project.name, 4096, required: true)

    module_ids = EnabledModule.unscoped.where(:project_id => project.id, :name => 'documents').
      limit(2).pluck(:id)
    return false unless module_ids.length == 1 && module_ids.first.instance_of?(Integer) &&
                        module_ids.first.between?(1, 2**63 - 1) &&
                        !DocumentCustomField.exists?

    raw_permissions = role.read_attribute_before_type_cast(:permissions)
    raw_settings = role.read_attribute_before_type_cast(:settings)
    return false unless python_project_documents_index_xml_text?(raw_permissions, 16_384, required: true) &&
                        python_project_documents_index_xml_text?(raw_settings, 16_384)
    return false unless @offset == 0 && @limit == 25 &&
                        @document_count.instance_of?(Integer) && @document_count.between?(0, 25) &&
                        @documents.instance_of?(Array) && @documents.length == @document_count &&
                        project.documents.count == @document_count

    selected = Document.unscoped.where(:project_id => project.id).
      order(Arel.sql('documents.created_on DESC, documents.id DESC')).limit(26).pluck(:id)
    ids = @documents.map(&:id)
    return false unless ids == selected && ids.uniq == ids

    settings = %w[login_required rest_api_enabled].map do |name|
      rows = Setting.unscoped.where(:name => name).limit(2).pluck(:value)
      return false if rows.length > 1

      rows.first
    end
    return false unless settings[0].in?([nil, '0']) && settings[1] == '1'

    values = ['redmine.documents.index.xml.approval.v1', project.id, project.name,
              anonymous.id, role.id, group_id, raw_permissions, raw_settings,
              module_ids.first, *settings, @document_count, 0, 25]
    @documents.each do |document|
      return false unless document.instance_of?(Document) && document.project_id == project.id &&
                          document.project == project && document.id.instance_of?(Integer) &&
                          document.id.between?(1, 2**63 - 1) &&
                          document.visible_custom_field_values.empty? && document.custom_values.empty?

      category = document.category
      return false unless category.instance_of?(DocumentCategory) &&
                          category.id == document.category_id && category.id.instance_of?(Integer) &&
                          category.id.between?(1, 2**63 - 1) &&
                          python_project_documents_index_xml_text?(category.name, 4096, required: true)
      return false unless python_project_documents_index_xml_text?(document.title, 4096, required: true) &&
                          python_project_documents_index_xml_text?(document.description, 16_384)

      created = document.created_on
      updated = document.updated_on
      return false unless created.is_a?(Time) && updated.is_a?(Time) &&
                          created.utc_offset.zero? && updated.utc_offset.zero? &&
                          created.nsec.zero? && updated.nsec.zero?

      attachments = document.attachments.to_a
      return false unless attachments.length <= 8 && attachments.all? do |item|
        item.instance_of?(Attachment) && item.id.instance_of?(Integer) &&
          item.id.between?(1, 2**63 - 1) && item.container_type == 'Document' &&
          item.container_id == document.id && item.created_on.is_a?(Time) &&
          item.created_on.utc_offset.zero? && item.created_on.nsec.zero?
      end

      attachment_rows = Attachment.unscoped.where(:container_type => 'Document', :container_id => document.id).
        order(Arel.sql('attachments.created_on ASC, attachments.id ASC')).limit(9).pluck(:id, :created_on)
      return false unless attachment_rows == attachments.map {|item| [item.id, item.created_on]} &&
                          updated == (attachments.last&.created_on || created)

      values.push(document.id, category.id, category.name, document.title,
                  document.description, created.utc.iso8601, updated.utc.iso8601,
                  attachments.length)
      attachments.each {|item| values.push(item.id, item.created_on.utc.iso8601)}
    end
    return false if @python_project_documents_index_xml_sql_wrote ||
                    request.session.to_hash != @python_project_documents_index_xml_session_before

    digest = python_project_documents_index_xml_digest(values)
    return false unless digest

    head :no_content,
         'Cache-Control' => 'private, no-store',
         'X-Redmine-Python-Project-Documents-Index-Xml-Preflight' => 'approved',
         'X-Redmine-Python-Project-Documents-Index-Xml-Project-ID' => project.id.to_s,
         'X-Redmine-Python-Project-Documents-Index-Xml-Anonymous-ID' => anonymous.id.to_s,
         'X-Redmine-Python-Project-Documents-Index-Xml-Role-ID' => role.id.to_s,
         'X-Redmine-Python-Project-Documents-Index-Xml-Group-ID' => group_id.to_s,
         'X-Redmine-Python-Project-Documents-Index-Xml-Count' => @document_count.to_s,
         'X-Redmine-Python-Project-Documents-Index-Xml-IDs' => ids.join(','),
         'X-Redmine-Python-Project-Documents-Index-Xml-Digest' => digest
    @python_project_documents_index_xml_approved = true
    true
  rescue ArgumentError, EncodingError, TypeError, IOError, SystemCallError,
         ActiveRecord::ActiveRecordError
    false
  end

  def python_document_detail_xml_candidate_request?
    action_name == 'show' && request.get? && request.format.xml? &&
      request.path.match?(%r{\A/documents/[1-9][0-9]{0,18}\.xml\z}) &&
      !request.headers['X-Redmine-Python-Document-Detail-Xml-Preflight'].nil?
  end

  def track_python_document_detail_xml_sql
    return yield unless python_document_detail_xml_candidate_request?

    @python_document_detail_xml_sql_wrote = false
    @python_document_detail_xml_session_before = request.session.to_hash.deep_dup
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      sql = payload[:sql].to_s.lstrip
      readonly_select = /\ASELECT\b/i.match?(sql) && !/;|--|\/\*|\*\//.match?(sql)
      @python_document_detail_xml_sql_wrote = true unless readonly_select
    end
    begin
      yield
      if @python_document_detail_xml_approved &&
         (@python_document_detail_xml_sql_wrote ||
          request.session.to_hash != @python_document_detail_xml_session_before)
        response.headers.keys.grep(/\AX-Redmine-Python-Document-Detail-Xml-/i).each do |name|
          response.headers.delete(name)
        end
      end
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def python_document_detail_xml_digest(values)
    encoded = "redmine.document.detail.xml.approval.v1\0".b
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

  def python_document_detail_xml_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_DOCUMENT_DETAIL_XML_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Document-Detail-Xml-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_DOCUMENT_DETAIL_XML_OWNER'] == '1' &&
                        token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String) &&
                        ActiveSupport::SecurityUtils.secure_compare(token, marker)
    return false unless request.get? && request.format.xml? && request.query_string.empty? &&
                        request.content_length.to_i.zero? && request.headers['Accept-Encoding'] == 'identity' &&
                        request.env.keys.grep(/\AHTTP_X_REDMINE_PYTHON_/).sort == %w[
                          HTTP_X_REDMINE_PYTHON_DOCUMENT_DETAIL_XML_PREFLIGHT
                        ]

    document_id = params[:id]
    return false unless document_id.is_a?(String) && document_id.match?(/\A[1-9][0-9]{0,18}\z/) &&
                        @document.instance_of?(Document) && @document.id.to_s == document_id &&
                        request.path == "/documents/#{document_id}.xml" &&
                        @project.instance_of?(Project) && @document.project_id == @project.id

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
    return false unless @project.active? && @project.is_public? && @project.parent_id.nil? &&
                        @project.module_enabled?(:documents) &&
                        user.allowed_to?(:view_documents, @project) &&
                        Setting.rest_api_enabled? && !DocumentCustomField.exists?
    return false unless @document.category.instance_of?(DocumentCategory) &&
                        @document.category.id == @document.category_id &&
                        @document.visible_custom_field_values.empty? && @document.custom_values.empty?
    return false unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i) &&
                        ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero? &&
                        Rails.application.config.session_store == ActionDispatch::Session::CookieStore &&
                        Redmine::DocumentDetailXmlOwnerGuard.current?(self)
    return false unless @python_document_detail_xml_sql_wrote == false &&
                        request.session.to_hash == @python_document_detail_xml_session_before

    host = ENV['REDMINE_PYTHON_FRONT_DOCUMENT_DETAIL_XML_PUBLIC_HOST'].to_s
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

    ids = [@document.id, @project.id, @document.category_id, user.id]
    return false unless ids.all? {|id| id.instance_of?(Integer) && id.between?(1, 2**63 - 1)}
    return false unless python_project_documents_index_xml_text?(@project.name, 4096, required: true) &&
                        python_project_documents_index_xml_text?(@document.category.name, 4096, required: true) &&
                        python_project_documents_index_xml_text?(@document.title, 4096, required: true) &&
                        python_project_documents_index_xml_text?(@document.description, 16_384)

    module_ids = EnabledModule.unscoped.where(:project_id => @project.id, :name => 'documents').
      limit(2).pluck(:id)
    return false unless module_ids.length == 1 && module_ids.first.instance_of?(Integer) &&
                        module_ids.first.between?(1, 2**63 - 1)

    rest = Setting.unscoped.where(:name => 'rest_api_enabled').limit(2).pluck(:value)
    return false unless rest == ['1']

    created = @document.created_on
    updated = @document.updated_on
    return false unless created.is_a?(Time) && updated.is_a?(Time) &&
                        created.utc_offset.zero? && updated.utc_offset.zero? &&
                        created.nsec.zero? && updated.nsec.zero?

    attachments = @attachments
    return false unless attachments.instance_of?(Array) && attachments.length <= 8 &&
                        attachments.all? do |item|
                          item.instance_of?(Attachment) && item.id.instance_of?(Integer) &&
                            item.id.between?(1, 2**63 - 1) && item.container_type == 'Document' &&
                            item.container_id == @document.id && item.created_on.is_a?(Time) &&
                            item.created_on.utc_offset.zero? && item.created_on.nsec.zero?
                        end

    attachment_rows = Attachment.unscoped.where(:container_type => 'Document', :container_id => @document.id).
      order(Arel.sql('attachments.created_on ASC, attachments.id ASC')).limit(9).pluck(:id, :created_on)
    return false unless attachment_rows == attachments.map {|item| [item.id, item.created_on]} &&
                        updated == (attachments.last&.created_on || created)

    values = ['redmine.document.detail.xml.approval.v1', @document.id,
              @project.id, @project.name, module_ids.first, @document.category_id,
              @document.category.name, user.id, rest.first, @document.title,
              @document.description, created.utc.iso8601, updated.utc.iso8601,
              attachments.length]
    attachments.each {|item| values.push(item.id, item.created_on.utc.iso8601)}
    return false if @python_document_detail_xml_sql_wrote ||
                    request.session.to_hash != @python_document_detail_xml_session_before

    digest = python_document_detail_xml_digest(values)
    return false unless digest

    head :no_content,
         'Cache-Control' => 'private, no-store',
         'X-Redmine-Python-Document-Detail-Xml-Preflight' => 'approved',
         'X-Redmine-Python-Document-Detail-Xml-Document-ID' => @document.id.to_s,
         'X-Redmine-Python-Document-Detail-Xml-Project-ID' => @project.id.to_s,
         'X-Redmine-Python-Document-Detail-Xml-Category-ID' => @document.category_id.to_s,
         'X-Redmine-Python-Document-Detail-Xml-Admin-ID' => user.id.to_s,
         'X-Redmine-Python-Document-Detail-Xml-Digest' => digest
    @python_document_detail_xml_approved = true
    true
  rescue ArgumentError, EncodingError, TypeError, IOError, SystemCallError,
         ActiveRecord::ActiveRecordError
    false
  end

  def python_document_detail_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_DOCUMENT_DETAIL_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Document-Detail-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_DOCUMENT_DETAIL_OWNER'] == '1'
    return false unless token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String)
    return false unless @document && @project && @document.project_id == @project.id
    return false unless @document.category.is_a?(DocumentCategory)

    user = User.current
    ids = [@document.id, @project.id, @document.category_id, user&.id]
    return false unless ids.all? {|id| id.is_a?(Integer) && id.positive?}
    return false unless request.get? && request.format.json? && request.query_string.empty?
    return false unless request.path == "/documents/#{@document.id}.json" && params[:id].to_s == @document.id.to_s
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
    return false unless ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero?
    return false unless Setting.rest_api_enabled?
    return false unless @project.active? && @project.is_public? && @project.enabled_module('documents')
    return false if DocumentCustomField.exists?

    plugin_directories = Redmine::PluginLoader.directories
    return false unless plugin_directories.is_a?(Array) && plugin_directories.empty?
    return false unless Redmine::Plugin.registered_plugins.empty?
    return false unless ActiveSupport::SecurityUtils.secure_compare(token, marker)

    fields = [@project.name, @document.category.name, @document.title, @document.description,
              @document.created_on&.utc&.iso8601, @document.updated_on&.utc&.iso8601]
    return false unless fields.all? {|field| field.nil? || (field.is_a?(String) && field.valid_encoding?)}
    return false unless fields[0..2].all?(&:present?)

    digest_input = fields.map do |field|
      next '-1:'.b if field.nil?

      encoded = field.encode(Encoding::UTF_8).b
      "#{encoded.bytesize}:".b + encoded
    end.join
    digest = Digest::SHA256.hexdigest(digest_input)

    head :no_content,
         'X-Redmine-Python-Document-Detail-Preflight' => 'approved',
         'X-Redmine-Python-Document-Detail-Document-ID' => @document.id.to_s,
         'X-Redmine-Python-Document-Detail-Project-ID' => @project.id.to_s,
         'X-Redmine-Python-Document-Detail-Category-ID' => @document.category_id.to_s,
         'X-Redmine-Python-Document-Detail-Admin-ID' => user.id.to_s,
         'X-Redmine-Python-Document-Detail-Digest' => digest
    true
  rescue ArgumentError, EncodingError, TypeError
    false
  end

  def python_documents_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_DOCUMENTS_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Documents-Preflight']
    return false unless @project && @project.id.to_s == params[:project_id]
    return false unless request.get? && request.path == "/projects/#{@project.id}/documents.json"
    return false unless request.query_string.empty? && request.headers['X-Redmine-Nometa'].nil?
    return false unless token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker

    plugin_directories = Redmine::PluginLoader.directories
    return false unless plugin_directories.is_a?(Array) && plugin_directories.empty?
    return false unless Redmine::Plugin.registered_plugins.empty?
    return false if DocumentCustomField.exists?
    return false unless ActiveSupport::SecurityUtils.secure_compare(token, marker)

    head :no_content, 'X-Redmine-Python-Documents-Preflight' => 'approved'
    true
  end

  def validate_api_document_payload
    return unless api_request?

    document_params = params[:document]
    return head :bad_request unless document_params.is_a?(ActionController::Parameters)

    uploads = params[:attachments] || document_params[:uploads]
    return if uploads.nil?

    entries = case uploads
              when Array then uploads
              when ActionController::Parameters then uploads.values
              end
    head :bad_request unless entries && entries.all? {|entry| valid_api_upload_entry?(entry)}
  end

  def valid_api_upload_entry?(entry)
    entry = entry.to_unsafe_h if entry.is_a?(ActionController::Parameters)
    return false unless entry.is_a?(Hash)

    token = entry['token'] || entry[:token]
    file = entry['file'] || entry[:file]
    return false if token.nil? && file.nil?
    return false if token && (!token.is_a?(String) || token.empty? || token.bytesize > 128)
    return false if file && !file.is_a?(ActionDispatch::Http::UploadedFile)

    %w[filename content_type description].all? do |name|
      value = entry[name] || entry[name.to_sym]
      value.nil? || value.is_a?(String)
    end
  end
end
