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
require 'redmine/issue_priorities_json_owner_guard'
require 'redmine/issue_priorities_xml_owner_guard'
require 'redmine/document_categories_xml_owner_guard'
require 'redmine/time_entry_activities_xml_owner_guard'
require 'redmine/document_categories_json_owner_guard'
require 'redmine/time_entry_activities_json_owner_guard'

class EnumerationsController < ApplicationController
  layout 'admin'
  self.main_menu = false

  prepend_around_action :track_python_issue_priorities_xml_sql, only: :index
  prepend_around_action :track_python_document_categories_xml_sql, only: :index
  prepend_around_action :track_python_time_entry_activities_xml_sql, only: :index
  prepend_around_action :track_python_issue_priorities_json_sql, only: :index
  prepend_around_action :track_python_document_categories_json_sql, only: :index
  prepend_around_action :track_python_time_entry_activities_json_sql, only: :index

  before_action :require_admin, :except => :index
  before_action :require_admin_or_api_request, :only => :index
  before_action :build_new_enumeration, :only => [:new, :create]
  before_action :find_enumeration, :only => [:edit, :update, :destroy]
  accept_api_auth :index

  helper :custom_fields

  def index
    respond_to do |format|
      format.html
      format.api do
        @klass = Enumeration.get_subclass(params[:type])
        if @klass
          @enumerations = @klass.shared.sorted.to_a if [IssuePriority, DocumentCategory, TimeEntryActivity].include?(@klass)
          return if python_issue_priorities_preflight?
          return if python_issue_priorities_xml_preflight?
          return if python_document_categories_xml_preflight?
          return if python_time_entry_activities_xml_preflight?
          return if python_time_entry_activities_preflight?
          return if python_document_categories_preflight?

          @enumerations ||= @klass.shared.sorted.to_a
        else
          render_404
        end
      end
    end
  end

  def new
  end

  def create
    if request.post? && @enumeration.save
      flash[:notice] = l(:notice_successful_create)
      redirect_to enumerations_path
    else
      render :action => 'new'
    end
  end

  def edit
  end

  def update
    if @enumeration.update(enumeration_params)
      respond_to do |format|
        format.html do
          flash[:notice] = l(:notice_successful_update)
          redirect_to enumerations_path
        end
        format.js {head :ok}
      end
    else
      respond_to do |format|
        format.html {render :action => 'edit'}
        format.js {head :unprocessable_content}
      end
    end
  end

  def destroy
    if !@enumeration.in_use?
      # No associated objects
      @enumeration.destroy
      redirect_to enumerations_path
      return
    elsif params[:reassign_to_id].present? && (reassign_to = @enumeration.class.find_by_id(params[:reassign_to_id].to_i))
      @enumeration.destroy(reassign_to)
      redirect_to enumerations_path
      return
    end
    @enumerations = @enumeration.class.system.to_a - [@enumeration]
  end

  private

  def track_python_issue_priorities_xml_sql
    return yield unless request.get? && request.path == '/enumerations/issue_priorities.xml' &&
                        request.headers['X-Redmine-Python-Issue-Priorities-Xml-Preflight']

    @python_issue_priorities_xml_sql_wrote = false
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      sql = payload[:sql].to_s.lstrip
      @python_issue_priorities_xml_sql_wrote = true unless /\ASELECT\b/i.match?(sql) ||
        /\APRAGMA table_xinfo\("(?:users|settings|enumerations|custom_fields)"\)\z/.match?(sql)
    end
    begin
      yield
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def track_python_document_categories_xml_sql
    return yield unless request.get? && request.path == '/enumerations/document_categories.xml' &&
                        request.headers['X-Redmine-Python-Document-Categories-Xml-Preflight']

    @python_document_categories_xml_sql_wrote = false
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      sql = payload[:sql].to_s.lstrip
      @python_document_categories_xml_sql_wrote = true unless /\ASELECT\b/i.match?(sql) ||
        /\APRAGMA table_xinfo\("(?:users|settings|enumerations|custom_fields)"\)\z/.match?(sql)
    end
    begin
      yield
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def track_python_time_entry_activities_xml_sql
    return yield unless request.get? && request.path == '/enumerations/time_entry_activities.xml' &&
                        request.headers['X-Redmine-Python-Time-Entry-Activities-Xml-Preflight']

    @python_time_entry_activities_xml_sql_wrote = false
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      sql = payload[:sql].to_s.lstrip
      @python_time_entry_activities_xml_sql_wrote = true unless /\ASELECT\b/i.match?(sql) ||
        /\APRAGMA table_xinfo\("(?:users|settings|enumerations|custom_fields)"\)\z/.match?(sql)
    end
    begin
      yield
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def track_python_issue_priorities_json_sql
    return yield unless request.get? && request.path == '/enumerations/issue_priorities.json' &&
                        request.headers['X-Redmine-Python-Issue-Priorities-Json-Preflight']

    @python_issue_priorities_json_sql_wrote = false
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      @python_issue_priorities_json_sql_wrote = true unless /\ASELECT\b/i.match?(payload[:sql].to_s.lstrip)
    end
    begin
      yield
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def track_python_document_categories_json_sql
    return yield unless request.get? && request.path == '/enumerations/document_categories.json' &&
                        request.headers['X-Redmine-Python-Document-Categories-Json-Preflight']

    @python_document_categories_json_sql_wrote = false
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      @python_document_categories_json_sql_wrote = true unless /\ASELECT\b/i.match?(payload[:sql].to_s.lstrip)
    end
    begin
      yield
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def track_python_time_entry_activities_json_sql
    return yield unless request.get? && request.path == '/enumerations/time_entry_activities.json' &&
                        request.headers['X-Redmine-Python-Time-Entry-Activities-Json-Preflight']

    @python_time_entry_activities_json_sql_wrote = false
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      @python_time_entry_activities_json_sql_wrote = true unless /\ASELECT\b/i.match?(payload[:sql].to_s.lstrip)
    end
    begin
      yield
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def python_issue_priorities_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_ISSUE_PRIORITIES_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Issue-Priorities-Json-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_ISSUE_PRIORITIES_OWNER'] == '1' &&
                        token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) &&
                        marker.is_a?(String) &&
                        ActiveSupport::SecurityUtils.secure_compare(token, marker)
    return false unless @klass == IssuePriority && request.get? && request.format.json? &&
                        request.path == '/enumerations/issue_priorities.json' &&
                        request.query_string.empty? && request.content_length.to_i.zero? &&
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

    private_headers = request.env.keys.grep(/\AHTTP_X_REDMINE_PYTHON_/)
    return false unless private_headers == ['HTTP_X_REDMINE_PYTHON_ISSUE_PRIORITIES_JSON_PREFLIGHT']

    forwarded = request.env.keys.grep(/\AHTTP_X_FORWARDED_/).sort
    return false unless forwarded == %w[
      HTTP_X_FORWARDED_FOR HTTP_X_FORWARDED_HOST HTTP_X_FORWARDED_PORT HTTP_X_FORWARDED_PROTO
    ]

    host = request.get_header('HTTP_HOST').to_s
    expected_host = ENV['REDMINE_PYTHON_FRONT_ISSUE_PRIORITIES_PUBLIC_HOST'].to_s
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

    return false unless @python_issue_priorities_json_sql_wrote == false &&
                        ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i) &&
                        ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero? &&
                        Setting.rest_api_enabled? && !Setting.login_required? && @project.nil?

    user = User.current
    return false unless user.instance_of?(AnonymousUser) && user.persisted? && !user.logged? &&
                        user.id.is_a?(Integer) && user.id.between?(1, 2**63 - 1) &&
                        user.status == Principal::STATUS_ANONYMOUS && user.lastname == 'Anonymous'
    return false unless Redmine::PluginLoader.directories == [] &&
                        Redmine::Plugin.registered_plugins.empty? &&
                        !IssuePriorityCustomField.exists? &&
                        Redmine::IssuePrioritiesJsonOwnerGuard.current?(self)

    settings = Setting.where(name: %w[login_required rest_api_enabled]).order(:name, :id).pluck(:name, :value)
    return false unless settings == [['login_required', '0'], ['rest_api_enabled', '1']]
    return false unless @enumerations.is_a?(Array) && @enumerations.length <= 256

    values = ['issue-priority-json-v1', user.id, 'login_required=0', 'rest_api_enabled=1', @enumerations.length]
    previous_position = -1
    @enumerations.each do |priority|
      return false unless priority.instance_of?(IssuePriority) &&
                          priority.id.is_a?(Integer) && priority.id.between?(1, 2**63 - 1) &&
                          priority.position.is_a?(Integer) && priority.position.between?(0, 2**63 - 1) &&
                          priority.position > previous_position &&
                          priority.type == 'IssuePriority' && priority.project_id.nil?

      previous_position = priority.position
      name = priority.name
      return false unless name.is_a?(String) && name.valid_encoding? &&
                          name.bytesize.between?(1, 4096) && !name.include?("\x00") && !name.blank?
      return false unless [true, false].include?(priority.is_default) &&
                          [true, false].include?(priority.active)

      values.push(priority.id, priority.position, priority.type, priority.project_id,
                  name, priority.is_default ? 1 : 0, priority.active ? 1 : 0)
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
    return false unless @python_issue_priorities_json_sql_wrote == false &&
                        !Redmine::SudoMode.was_used?

    head :no_content,
         'Cache-Control' => 'private, no-store',
         'X-Redmine-Python-Issue-Priorities-Json-Preflight' => 'approved',
         'X-Redmine-Python-Issue-Priorities-Json-Anonymous-ID' => user.id.to_s,
         'X-Redmine-Python-Issue-Priorities-Json-Count' => @enumerations.length.to_s,
         'X-Redmine-Python-Issue-Priorities-Json-Digest' => Digest::SHA256.hexdigest(digest_input)
    true
  rescue ArgumentError, EncodingError, IOError, SystemCallError, TypeError,
         ActiveRecord::ActiveRecordError
    false
  end

  def python_issue_priorities_xml_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_ISSUE_PRIORITIES_XML_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Issue-Priorities-Xml-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_ISSUE_PRIORITIES_XML_OWNER'] == '1' &&
                        token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) &&
                        marker.is_a?(String) &&
                        ActiveSupport::SecurityUtils.secure_compare(token, marker)
    return false unless @klass.equal?(IssuePriority) && request.get? && request.format.xml? &&
                        request.path == '/enumerations/issue_priorities.xml' &&
                        request.query_string.empty? && request.content_length.to_i.zero? &&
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

    private_headers = request.env.keys.grep(/\AHTTP_X_REDMINE_PYTHON_/)
    return false unless private_headers == ['HTTP_X_REDMINE_PYTHON_ISSUE_PRIORITIES_XML_PREFLIGHT']

    forwarded = request.env.keys.grep(/\AHTTP_X_FORWARDED_/).sort
    return false unless forwarded == %w[
      HTTP_X_FORWARDED_FOR HTTP_X_FORWARDED_HOST HTTP_X_FORWARDED_PORT HTTP_X_FORWARDED_PROTO
    ]

    host = request.get_header('HTTP_HOST').to_s
    expected_host = ENV['REDMINE_PYTHON_FRONT_ISSUE_PRIORITIES_XML_PUBLIC_HOST'].to_s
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

    return false unless IssuePriority.name == 'IssuePriority' &&
                        IssuePriority.name.underscore == 'issue_priority' &&
                        IssuePriority.name.underscore.pluralize == 'issue_priorities'
    return false unless request.session.enabled? == false &&
                        request.session_options[:skip] == true && request.session.to_hash.empty? &&
                        request.get_header('action_dispatch.request.flash_hash').nil? &&
                        response.headers['Set-Cookie'].nil?
    return false unless @python_issue_priorities_xml_sql_wrote == false &&
                        ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i) &&
                        ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero? &&
                        Setting.rest_api_enabled? && !Setting.login_required? && @project.nil?

    user = User.current
    return false unless user.instance_of?(AnonymousUser) && user.persisted? && !user.logged? &&
                        user.id.is_a?(Integer) && user.id.between?(1, 2**63 - 1) &&
                        user.status == Principal::STATUS_ANONYMOUS && user.lastname == 'Anonymous'
    return false unless Redmine::PluginLoader.directories == [] &&
                        Redmine::Plugin.registered_plugins.empty? &&
                        !IssuePriorityCustomField.exists? &&
                        Redmine::IssuePrioritiesXmlOwnerGuard.current?(self)

    settings = Setting.where(name: %w[login_required rest_api_enabled]).order(:name, :id).pluck(:name, :value)
    return false unless settings == [['login_required', '0'], ['rest_api_enabled', '1']]
    return false unless @enumerations.is_a?(Array) && @enumerations.length <= 256

    values = ['issue-priority-xml-v1', user.id, 'login_required=0', 'rest_api_enabled=1',
              'issue_priorities', 'issue_priority', @enumerations.length, 0]
    previous_position = -1
    @enumerations.each do |priority|
      return false unless priority.instance_of?(IssuePriority) &&
                          priority.id.is_a?(Integer) && priority.id.between?(1, 2**63 - 1) &&
                          priority.position.is_a?(Integer) && priority.position.between?(0, 2**63 - 1) &&
                          priority.position > previous_position &&
                          priority.type == 'IssuePriority' && priority.project_id.nil?

      previous_position = priority.position
      name = priority.name
      return false unless name.is_a?(String) && name.valid_encoding? &&
                          name.bytesize.between?(1, 4096) && !name.include?("\x00") && !name.blank?
      return false unless name.each_codepoint.all? do |point|
        point == 9 || point == 10 || point == 13 ||
          point.between?(32, 0xd7ff) && !point.between?(0x80, 0x9f) ||
          point.between?(0xe000, 0xfffd) ||
          point.between?(0x10000, 0x10ffff)
      end
      return false unless priority.visible_custom_field_values.empty? &&
                          [true, false].include?(priority.is_default) &&
                          [true, false].include?(priority.active)

      values.push(priority.id, priority.position, priority.type, priority.project_id,
                  name, priority.is_default ? 1 : 0, priority.active ? 1 : 0, 0)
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
    return false unless @python_issue_priorities_xml_sql_wrote == false &&
                        !Redmine::SudoMode.was_used?

    head :no_content,
         'Cache-Control' => 'private, no-store',
         'X-Redmine-Python-Issue-Priorities-Xml-Preflight' => 'approved',
         'X-Redmine-Python-Issue-Priorities-Xml-Anonymous-ID' => user.id.to_s,
         'X-Redmine-Python-Issue-Priorities-Xml-Count' => @enumerations.length.to_s,
         'X-Redmine-Python-Issue-Priorities-Xml-Digest' => Digest::SHA256.hexdigest(digest_input)
    true
  rescue ArgumentError, EncodingError, IOError, SystemCallError, TypeError,
         ActiveRecord::ActiveRecordError
    false
  end

  def python_document_categories_xml_preflight?
    python_enumeration_xml_preflight?(
      klass: DocumentCategory,
      custom_field_class: DocumentCategoryCustomField,
      guard: Redmine::DocumentCategoriesXmlOwnerGuard,
      path: '/enumerations/document_categories.xml',
      token_env: 'REDMINE_PYTHON_FRONT_DOCUMENT_CATEGORIES_XML_OWNER_TOKEN',
      owner_env: 'REDMINE_PYTHON_FRONT_DOCUMENT_CATEGORIES_XML_OWNER',
      host_env: 'REDMINE_PYTHON_FRONT_DOCUMENT_CATEGORIES_XML_PUBLIC_HOST',
      prefix: 'X-Redmine-Python-Document-Categories-Xml',
      private_header: 'HTTP_X_REDMINE_PYTHON_DOCUMENT_CATEGORIES_XML_PREFLIGHT',
      sql_field: :@python_document_categories_xml_sql_wrote,
      domain: 'document-category-xml-v1', root: 'document_categories', child: 'document_category'
    )
  end

  def python_time_entry_activities_xml_preflight?
    python_enumeration_xml_preflight?(
      klass: TimeEntryActivity,
      custom_field_class: TimeEntryActivityCustomField,
      guard: Redmine::TimeEntryActivitiesXmlOwnerGuard,
      path: '/enumerations/time_entry_activities.xml',
      token_env: 'REDMINE_PYTHON_FRONT_TIME_ENTRY_ACTIVITIES_XML_OWNER_TOKEN',
      owner_env: 'REDMINE_PYTHON_FRONT_TIME_ENTRY_ACTIVITIES_XML_OWNER',
      host_env: 'REDMINE_PYTHON_FRONT_TIME_ENTRY_ACTIVITIES_XML_PUBLIC_HOST',
      prefix: 'X-Redmine-Python-Time-Entry-Activities-Xml',
      private_header: 'HTTP_X_REDMINE_PYTHON_TIME_ENTRY_ACTIVITIES_XML_PREFLIGHT',
      sql_field: :@python_time_entry_activities_xml_sql_wrote,
      domain: 'time-entry-activity-xml-v1', root: 'time_entry_activities', child: 'time_entry_activity'
    )
  end

  def python_enumeration_xml_preflight?(klass:, custom_field_class:, guard:, path:, token_env:,
                                        owner_env:, host_env:, prefix:, private_header:,
                                        sql_field:, domain:, root:, child:)
    token = ENV[token_env]
    marker = request.headers["#{prefix}-Preflight"]
    return false unless ENV[owner_env] == '1' && token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) &&
                        marker.is_a?(String) && ActiveSupport::SecurityUtils.secure_compare(token, marker)
    return false unless @klass.equal?(klass) && request.get? && request.format.xml? &&
                        request.path == path && request.query_string.empty? &&
                        request.content_length.to_i.zero? && request.headers['Accept-Encoding'] == 'identity'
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
    return false unless request.env.keys.grep(/\AHTTP_X_REDMINE_PYTHON_/) == [private_header]

    forwarded = request.env.keys.grep(/\AHTTP_X_FORWARDED_/).sort
    return false unless forwarded == %w[
      HTTP_X_FORWARDED_FOR HTTP_X_FORWARDED_HOST HTTP_X_FORWARDED_PORT HTTP_X_FORWARDED_PROTO
    ]

    host = request.get_header('HTTP_HOST').to_s
    expected_host = ENV[host_env].to_s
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

    return false unless klass.name.underscore == child && klass.name.underscore.pluralize == root &&
                        request.session.enabled? == false && request.session_options[:skip] == true &&
                        request.session.to_hash.empty? &&
                        request.get_header('action_dispatch.request.flash_hash').nil? &&
                        response.headers['Set-Cookie'].nil?
    return false unless instance_variable_get(sql_field) == false &&
                        ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i) &&
                        ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero? &&
                        Setting.rest_api_enabled? && !Setting.login_required? && @project.nil?

    user = User.current
    return false unless user.instance_of?(AnonymousUser) && user.persisted? && !user.logged? &&
                        user.id.is_a?(Integer) && user.id.between?(1, 2**63 - 1) &&
                        user.status == Principal::STATUS_ANONYMOUS && user.lastname == 'Anonymous'
    return false unless Redmine::PluginLoader.directories == [] &&
                        Redmine::Plugin.registered_plugins.empty? &&
                        !custom_field_class.exists? && guard.current?(self)

    settings = Setting.where(name: %w[login_required rest_api_enabled]).order(:name, :id).pluck(:name, :value)
    return false unless settings == [['login_required', '0'], ['rest_api_enabled', '1']]
    return false unless @enumerations.is_a?(Array) && @enumerations.length <= 256

    values = [domain, user.id, 'login_required=0', 'rest_api_enabled=1', root, child,
              @enumerations.length, 0]
    previous_position = -1
    @enumerations.each do |enumeration|
      return false unless enumeration.instance_of?(klass) &&
                          enumeration.id.is_a?(Integer) && enumeration.id.between?(1, 2**63 - 1) &&
                          enumeration.position.is_a?(Integer) && enumeration.position.between?(0, 2**63 - 1) &&
                          enumeration.position > previous_position &&
                          enumeration.type == klass.name && enumeration.project_id.nil? &&
                          enumeration.parent_id.nil?

      previous_position = enumeration.position
      name = enumeration.name
      return false unless name.is_a?(String) && name.valid_encoding? &&
                          name.bytesize.between?(1, 4096) && !name.include?("\x00") && !name.blank?
      return false unless name.each_codepoint.all? do |point|
        point == 9 || point == 10 || point == 13 ||
          point.between?(32, 0xd7ff) && !point.between?(0x80, 0x9f) ||
          point.between?(0xe000, 0xfffd) || point.between?(0x10000, 0x10ffff)
      end
      return false unless enumeration.visible_custom_field_values.empty? &&
                          [true, false].include?(enumeration.is_default) &&
                          [true, false].include?(enumeration.active)

      values.push(enumeration.id, enumeration.position, enumeration.type,
                  enumeration.project_id, enumeration.parent_id, name,
                  enumeration.is_default, enumeration.active, 0)
    end
    return false unless instance_variable_get(sql_field) == false && !Redmine::SudoMode.was_used?

    digest = python_enumeration_xml_digest(values)
    return false unless digest

    head :no_content,
         'Cache-Control' => 'private, no-store',
         "#{prefix}-Preflight" => 'approved',
         "#{prefix}-Anonymous-ID" => user.id.to_s,
         "#{prefix}-Count" => @enumerations.length.to_s,
         "#{prefix}-Digest" => digest
    true
  rescue ArgumentError, EncodingError, IOError, NameError, SystemCallError, TypeError,
         ActiveRecord::ActiveRecordError
    false
  end

  def python_enumeration_xml_digest(values)
    return nil unless values.length.between?(8, 2312)

    framed = "redmine.enumeration.xml.approval.v1\x00".b + [values.length].pack('n')
    values.each do |value|
      type, payload = case value
                      when nil then ['N', ''.b]
                      when Integer then ['I', value.to_s.b]
                      when String then ['S', value.encode(Encoding::UTF_8).b]
                      when TrueClass then ['B', "\x01".b]
                      when FalseClass then ['B', "\x00".b]
                      end
      return nil unless type && payload.bytesize <= 0xffff_ffff &&
                        (type != 'I' || value >= 0)

      framed << type << [payload.bytesize].pack('N') << payload
    end
    Digest::SHA256.hexdigest(framed)
  end

  def python_time_entry_activities_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_TIME_ENTRY_ACTIVITIES_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Time-Entry-Activities-Json-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_TIME_ENTRY_ACTIVITIES_OWNER'] == '1' &&
                        token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) &&
                        marker.is_a?(String) &&
                        ActiveSupport::SecurityUtils.secure_compare(token, marker)
    return false unless @klass == TimeEntryActivity && request.get? && request.format.json? &&
                        request.path == '/enumerations/time_entry_activities.json' &&
                        request.query_string.empty? && request.content_length.to_i.zero? &&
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

    private_headers = request.env.keys.grep(/\AHTTP_X_REDMINE_PYTHON_/)
    return false unless private_headers == ['HTTP_X_REDMINE_PYTHON_TIME_ENTRY_ACTIVITIES_JSON_PREFLIGHT']

    forwarded = request.env.keys.grep(/\AHTTP_X_FORWARDED_/).sort
    return false unless forwarded == %w[
      HTTP_X_FORWARDED_FOR HTTP_X_FORWARDED_HOST HTTP_X_FORWARDED_PORT HTTP_X_FORWARDED_PROTO
    ]

    host = request.get_header('HTTP_HOST').to_s
    expected_host = ENV['REDMINE_PYTHON_FRONT_TIME_ENTRY_ACTIVITIES_PUBLIC_HOST'].to_s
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

    return false unless @python_time_entry_activities_json_sql_wrote == false &&
                        ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i) &&
                        ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero? &&
                        Setting.rest_api_enabled? && !Setting.login_required? && @project.nil?

    user = User.current
    return false unless user.instance_of?(AnonymousUser) && user.persisted? && !user.logged? &&
                        user.id.is_a?(Integer) && user.id.between?(1, 2**63 - 1) &&
                        user.status == Principal::STATUS_ANONYMOUS && user.lastname == 'Anonymous'
    return false unless Redmine::PluginLoader.directories == [] &&
                        Redmine::Plugin.registered_plugins.empty? &&
                        !TimeEntryActivityCustomField.exists? &&
                        Redmine::TimeEntryActivitiesJsonOwnerGuard.current?(self)

    settings = Setting.where(name: %w[login_required rest_api_enabled]).order(:name, :id).pluck(:name, :value)
    return false unless settings == [['login_required', '0'], ['rest_api_enabled', '1']]
    return false unless @enumerations.is_a?(Array) && @enumerations.length <= 256

    values = ['time-entry-activity-json-v1', user.id, 'login_required=0', 'rest_api_enabled=1', @enumerations.length]
    previous_position = -1
    @enumerations.each do |activity|
      return false unless activity.instance_of?(TimeEntryActivity) &&
                          activity.id.is_a?(Integer) && activity.id.between?(1, 2**63 - 1) &&
                          activity.position.is_a?(Integer) && activity.position.between?(0, 2**63 - 1) &&
                          activity.position > previous_position &&
                          activity.type == 'TimeEntryActivity' && activity.project_id.nil? && activity.parent_id.nil?

      previous_position = activity.position
      name = activity.name
      return false unless name.is_a?(String) && name.valid_encoding? &&
                          name.bytesize.between?(1, 4096) && !name.include?("\x00") && !name.blank?
      return false unless [true, false].include?(activity.is_default) &&
                          [true, false].include?(activity.active)

      values.push(activity.id, activity.position, activity.type, activity.project_id, activity.parent_id,
                  name, activity.is_default ? 1 : 0, activity.active ? 1 : 0)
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
    return false unless @python_time_entry_activities_json_sql_wrote == false &&
                        !Redmine::SudoMode.was_used?

    head :no_content,
         'Cache-Control' => 'private, no-store',
         'X-Redmine-Python-Time-Entry-Activities-Json-Preflight' => 'approved',
         'X-Redmine-Python-Time-Entry-Activities-Json-Anonymous-ID' => user.id.to_s,
         'X-Redmine-Python-Time-Entry-Activities-Json-Count' => @enumerations.length.to_s,
         'X-Redmine-Python-Time-Entry-Activities-Json-Digest' => Digest::SHA256.hexdigest(digest_input)
    true
  rescue ArgumentError, EncodingError, IOError, SystemCallError, TypeError,
         ActiveRecord::ActiveRecordError
    false
  end

  def python_document_categories_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_DOCUMENT_CATEGORIES_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Document-Categories-Json-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_DOCUMENT_CATEGORIES_OWNER'] == '1' &&
                        token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) &&
                        marker.is_a?(String) &&
                        ActiveSupport::SecurityUtils.secure_compare(token, marker)
    return false unless @klass == DocumentCategory && request.get? && request.format.json? &&
                        request.path == '/enumerations/document_categories.json' &&
                        request.query_string.empty? && request.content_length.to_i.zero? &&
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

    private_headers = request.env.keys.grep(/\AHTTP_X_REDMINE_PYTHON_/)
    return false unless private_headers == ['HTTP_X_REDMINE_PYTHON_DOCUMENT_CATEGORIES_JSON_PREFLIGHT']

    forwarded = request.env.keys.grep(/\AHTTP_X_FORWARDED_/).sort
    return false unless forwarded == %w[
      HTTP_X_FORWARDED_FOR HTTP_X_FORWARDED_HOST HTTP_X_FORWARDED_PORT HTTP_X_FORWARDED_PROTO
    ]

    host = request.get_header('HTTP_HOST').to_s
    expected_host = ENV['REDMINE_PYTHON_FRONT_DOCUMENT_CATEGORIES_PUBLIC_HOST'].to_s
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

    return false unless @python_document_categories_json_sql_wrote == false &&
                        ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i) &&
                        ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero? &&
                        Setting.rest_api_enabled? && !Setting.login_required? && @project.nil?

    user = User.current
    return false unless user.instance_of?(AnonymousUser) && user.persisted? && !user.logged? &&
                        user.id.is_a?(Integer) && user.id.between?(1, 2**63 - 1) &&
                        user.status == Principal::STATUS_ANONYMOUS && user.lastname == 'Anonymous'
    return false unless Redmine::PluginLoader.directories == [] &&
                        Redmine::Plugin.registered_plugins.empty? &&
                        !DocumentCategoryCustomField.exists? &&
                        Redmine::DocumentCategoriesJsonOwnerGuard.current?(self)

    settings = Setting.where(name: %w[login_required rest_api_enabled]).order(:name, :id).pluck(:name, :value)
    return false unless settings == [['login_required', '0'], ['rest_api_enabled', '1']]
    return false unless @enumerations.is_a?(Array) && @enumerations.length <= 256

    values = ['document-category-json-v1', user.id, 'login_required=0', 'rest_api_enabled=1', @enumerations.length]
    previous_position = -1
    @enumerations.each do |category|
      return false unless category.instance_of?(DocumentCategory) &&
                          category.id.is_a?(Integer) && category.id.between?(1, 2**63 - 1) &&
                          category.position.is_a?(Integer) && category.position.between?(0, 2**63 - 1) &&
                          category.position > previous_position &&
                          category.type == 'DocumentCategory' && category.project_id.nil?

      previous_position = category.position
      name = category.name
      return false unless name.is_a?(String) && name.valid_encoding? &&
                          name.bytesize.between?(1, 4096) && !name.include?("\x00") && !name.blank?
      return false unless [true, false].include?(category.is_default) &&
                          [true, false].include?(category.active)

      values.push(category.id, category.position, category.type, category.project_id,
                  name, category.is_default ? 1 : 0, category.active ? 1 : 0)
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
    return false unless @python_document_categories_json_sql_wrote == false &&
                        !Redmine::SudoMode.was_used?

    head :no_content,
         'Cache-Control' => 'private, no-store',
         'X-Redmine-Python-Document-Categories-Json-Preflight' => 'approved',
         'X-Redmine-Python-Document-Categories-Json-Anonymous-ID' => user.id.to_s,
         'X-Redmine-Python-Document-Categories-Json-Count' => @enumerations.length.to_s,
         'X-Redmine-Python-Document-Categories-Json-Digest' => Digest::SHA256.hexdigest(digest_input)
    true
  rescue ArgumentError, EncodingError, IOError, SystemCallError, TypeError,
         ActiveRecord::ActiveRecordError
    false
  end

  def build_new_enumeration
    class_name = params[:enumeration] && params[:enumeration][:type] || params[:type]
    @enumeration = Enumeration.new_subclass_instance(class_name)
    if @enumeration
      @enumeration.attributes = enumeration_params || {}
    else
      render_404
    end
  end

  def find_enumeration
    @enumeration = Enumeration.find(params[:id])
  rescue ActiveRecord::RecordNotFound
    render_404
  end

  def enumeration_params
    # can't require enumeration on #new action
    cf_ids = @enumeration.available_custom_fields.map {|c| c.multiple? ? {c.id.to_s => []} : c.id.to_s}
    params.permit(:enumeration => [:name, :active, :is_default, :position, {:custom_field_values => cf_ids}])[:enumeration]
  end
end
