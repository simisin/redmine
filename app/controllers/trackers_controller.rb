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

require 'ipaddr'
require 'redmine/tracker_json_owner_guard'
require 'redmine/tracker_xml_owner_guard'

class TrackersController < ApplicationController
  layout 'admin'
  self.main_menu = false

  prepend_around_action :track_python_tracker_xml_sql, only: :index
  prepend_around_action :track_python_tracker_json_sql, only: :index

  before_action :require_admin, :except => :index
  before_action :require_admin_or_api_request, :only => :index
  accept_api_auth :index

  def index
    @trackers = Tracker.sorted.preload(:default_status).to_a
    return if request.format.xml? && python_tracker_xml_preflight?
    return if request.format.json? && python_tracker_json_preflight?

    respond_to do |format|
      format.html {render :layout => false if request.xhr?}
      format.api
    end
  end

  def new
    @tracker ||= Tracker.new(:default_status => IssueStatus.sorted.first)
    @tracker.safe_attributes = params[:tracker]
    if params[:copy].present? && @copy_from = Tracker.find_by_id(params[:copy])
      @tracker.copy_from(@copy_from)
    end
    @trackers = Tracker.sorted.to_a
    @projects = Project.all
  end

  def create
    @tracker = Tracker.new
    @tracker.safe_attributes = params[:tracker]
    if @tracker.save
      # workflow copy
      if params[:copy_workflow_from].present? && (copy_from = Tracker.find_by_id(params[:copy_workflow_from]))
        @tracker.copy_workflow_rules(copy_from)
      end
      flash[:notice] = l(:notice_successful_create)
      redirect_to trackers_path
      return
    end
    new
    render :action => 'new'
  end

  def edit
    @tracker ||= Tracker.find(params[:id])
    @projects = Project.all
  end

  def update
    @tracker = Tracker.find(params[:id])
    @tracker.safe_attributes = params[:tracker]
    if @tracker.save
      respond_to do |format|
        format.html do
          flash[:notice] = l(:notice_successful_update)
          redirect_to trackers_path(:page => params[:page])
        end
        format.js {head :ok}
      end
    else
      respond_to do |format|
        format.html do
          edit
          render :action => 'edit'
        end
        format.js {head :unprocessable_content}
      end
    end
  end

  def destroy
    @tracker = Tracker.find(params[:id])
    if @tracker.issues.empty?
      @tracker.destroy
      redirect_to trackers_path
    else
      projects = Project.joins(:issues).where(issues: {tracker_id: @tracker.id}).sorted.distinct
      links = projects.map do |p|
        view_context.link_to(p, project_issues_path(p, set_filter: 1, tracker_id: @tracker.id, status_id: '*'))
      end.join(', ')
      flash.now[:error] = l(:error_can_not_delete_tracker_html, projects: links.html_safe)
      @trackers = Tracker.sorted.preload(:default_status).to_a
      render :index
    end
  end

  def fields
    if request.post? && params[:trackers]
      params[:trackers].each do |tracker_id, tracker_params|
        tracker = Tracker.find_by_id(tracker_id)
        if tracker
          tracker.core_fields = tracker_params[:core_fields]
          tracker.custom_field_ids = tracker_params[:custom_field_ids]
          tracker.save
        end
      end
      flash[:notice] = l(:notice_successful_update)
      redirect_to fields_trackers_path
      return
    end
    @trackers = Tracker.sorted.to_a
    @custom_fields = IssueCustomField.sorted
  end

  private

  def track_python_tracker_json_sql
    return yield unless request.get? && request.path == '/trackers.json' &&
                        request.headers['X-Redmine-Python-Trackers-Json-Preflight']

    @python_tracker_json_sql_wrote = false
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      @python_tracker_json_sql_wrote = true unless /\ASELECT\b/i.match?(payload[:sql].to_s.lstrip)
    end
    begin
      yield
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def track_python_tracker_xml_sql
    return yield unless request.get? && request.path == '/trackers.xml' &&
                        request.headers['X-Redmine-Python-Trackers-Xml-Preflight']

    @python_tracker_xml_sql_wrote = false
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      @python_tracker_xml_sql_wrote = true unless /\ASELECT\b/i.match?(payload[:sql].to_s.lstrip)
    end
    begin
      yield
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def python_tracker_xml_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_TRACKERS_XML_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Trackers-Xml-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_TRACKERS_XML_OWNER'] == '1' &&
                        token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) &&
                        marker.is_a?(String) &&
                        ActiveSupport::SecurityUtils.secure_compare(token, marker)
    return false unless request.get? && request.format.xml? &&
                        request.path == '/trackers.xml' && request.query_string.empty? &&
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
                        request.headers['X-Real-IP'].blank?
    return false if %w[If-Match If-None-Match If-Modified-Since If-Unmodified-Since If-Range Range].any? do |name|
      request.headers[name].present?
    end

    forwarded = request.env.keys.grep(/\AHTTP_X_FORWARDED_/).sort
    return false unless forwarded == %w[
      HTTP_X_FORWARDED_FOR HTTP_X_FORWARDED_HOST HTTP_X_FORWARDED_PORT HTTP_X_FORWARDED_PROTO
    ]

    host = request.get_header('HTTP_HOST').to_s
    expected_host = ENV['REDMINE_PYTHON_FRONT_TRACKERS_XML_PUBLIC_HOST'].to_s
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

    return false unless @python_tracker_xml_sql_wrote == false &&
                        ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i) &&
                        ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero? &&
                        Setting.rest_api_enabled? && !Setting.login_required? && @project.nil?

    user = User.current
    return false unless user.instance_of?(AnonymousUser) && user.persisted? && !user.logged? &&
                        user.id.is_a?(Integer) && user.id.between?(1, 2**63 - 1) &&
                        user.status == Principal::STATUS_ANONYMOUS && user.lastname == 'Anonymous'
    return false unless Redmine::PluginLoader.directories == [] &&
                        Redmine::Plugin.registered_plugins.empty? &&
                        Redmine::TrackerXmlOwnerGuard.current?(self)

    settings = Setting.where(name: %w[login_required rest_api_enabled]).order(:name, :id).pluck(:name, :value)
    return false unless settings == [['login_required', '0'], ['rest_api_enabled', '1']]
    return false unless @trackers.is_a?(Array) && @trackers.length <= 256

    values = ['tracker-xml-v1', user.id, 'login_required=0', 'rest_api_enabled=1', @trackers.length]
    previous_position = -1
    @trackers.each do |tracker|
      return false unless tracker.instance_of?(Tracker) && tracker.id.is_a?(Integer) &&
                          tracker.id.between?(1, 2**63 - 1) &&
                          tracker.position.is_a?(Integer) && tracker.position.between?(0, 2**63 - 1) &&
                          tracker.position > previous_position

      previous_position = tracker.position
      raw_bits = tracker.fields_bits
      bits = raw_bits || 0
      return false unless bits.is_a?(Integer) && bits.between?(0, (1 << Tracker::CORE_FIELDS.length) - 1)

      status_fk = tracker.default_status_id
      status = tracker.default_status
      return false unless status_fk.nil? || (status_fk.is_a?(Integer) && status_fk.between?(1, 2**63 - 1))
      return false unless (status_fk.nil? && status.nil?) ||
                          (status.instance_of?(IssueStatus) && status.id == status_fk)

      [tracker.name, tracker.description, status&.name].each do |value|
        next if value.nil?

        return false unless value.is_a?(String) && value.valid_encoding? && value.bytesize <= 4096 &&
                            value.each_codepoint.all? do |codepoint|
                              [9, 10, 13].include?(codepoint) ||
                                (codepoint.between?(32, 0xd7ff) && !codepoint.between?(0x80, 0x9f)) ||
                                codepoint.between?(0xe000, 0xfffd) ||
                                codepoint.between?(0x10000, 0x10ffff)
                            end
      end
      return false if tracker.name.blank? || (status && status.name.blank?)

      fields = Tracker::CORE_FIELDS.each_with_index.filter_map do |field, index|
        field if (bits & (1 << index)).zero?
      end
      return false unless tracker.core_fields == fields

      values.push(tracker.id, tracker.position, tracker.name, tracker.description, raw_bits,
                  status_fk, status&.id, status&.name, fields.length, *fields)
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
    return false unless @python_tracker_xml_sql_wrote == false && !Redmine::SudoMode.was_used?

    head :no_content,
         'Cache-Control' => 'private, no-store',
         'X-Redmine-Python-Trackers-Xml-Preflight' => 'approved',
         'X-Redmine-Python-Trackers-Xml-Anonymous-ID' => user.id.to_s,
         'X-Redmine-Python-Trackers-Xml-Count' => @trackers.length.to_s,
         'X-Redmine-Python-Trackers-Xml-Digest' => Digest::SHA256.hexdigest(digest_input)
    true
  rescue ArgumentError, EncodingError, IOError, SystemCallError, TypeError,
         ActiveRecord::ActiveRecordError
    false
  end

  def python_tracker_json_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_TRACKERS_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Trackers-Json-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_TRACKERS_OWNER'] == '1' &&
                        token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) &&
                        marker.is_a?(String) &&
                        ActiveSupport::SecurityUtils.secure_compare(token, marker)
    return false unless request.get? && request.format.json? &&
                        request.path == '/trackers.json' && request.query_string.empty? &&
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

    host = request.get_header('HTTP_HOST').to_s
    expected_host = ENV['REDMINE_PYTHON_FRONT_TRACKERS_PUBLIC_HOST'].to_s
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

    return false unless @python_tracker_json_sql_wrote == false &&
                        ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i) &&
                        ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero? &&
                        Setting.rest_api_enabled? && !Setting.login_required? && @project.nil?

    user = User.current
    return false unless user.instance_of?(AnonymousUser) && user.persisted? && !user.logged? &&
                        user.id.is_a?(Integer) && user.id.between?(1, 2**63 - 1) &&
                        user.status == Principal::STATUS_ANONYMOUS && user.lastname == 'Anonymous'
    return false unless Redmine::PluginLoader.directories == [] &&
                        Redmine::Plugin.registered_plugins.empty? &&
                        Redmine::TrackerJsonOwnerGuard.current?(self)

    settings = Setting.where(name: %w[login_required rest_api_enabled]).order(:name, :id).pluck(:name, :value)
    return false unless settings == [['login_required', '0'], ['rest_api_enabled', '1']]
    return false unless @trackers.is_a?(Array) && @trackers.length <= 256

    values = ['tracker-json-v1', user.id, 'login_required=0', 'rest_api_enabled=1', @trackers.length]
    previous_position = -1
    @trackers.each do |tracker|
      return false unless tracker.instance_of?(Tracker) && tracker.id.is_a?(Integer) &&
                          tracker.id.between?(1, 2**63 - 1) &&
                          tracker.position.is_a?(Integer) && tracker.position.between?(0, 2**63 - 1) &&
                          tracker.position > previous_position

      previous_position = tracker.position
      raw_bits = tracker.fields_bits
      bits = raw_bits || 0
      return false unless bits.is_a?(Integer) && bits.between?(0, (1 << Tracker::CORE_FIELDS.length) - 1)

      status_fk = tracker.default_status_id
      status = tracker.default_status
      return false unless status_fk.nil? || (status_fk.is_a?(Integer) && status_fk.between?(1, 2**63 - 1))
      return false unless (status_fk.nil? && status.nil?) ||
                          (status.instance_of?(IssueStatus) && status.id == status_fk)

      [tracker.name, tracker.description, status&.name].each do |value|
        next if value.nil?

        return false unless value.is_a?(String) && value.valid_encoding? && value.bytesize <= 4096 &&
                            value.each_codepoint.all? do |codepoint|
                              [9, 10, 13].include?(codepoint) ||
                                (codepoint.between?(32, 0xd7ff) && !codepoint.between?(0x80, 0x9f)) ||
                                codepoint.between?(0xe000, 0xfffd) ||
                                codepoint.between?(0x10000, 0x10ffff)
                            end
      end
      return false if tracker.name.blank? || (status && status.name.blank?)

      fields = Tracker::CORE_FIELDS.each_with_index.filter_map do |field, index|
        field if (bits & (1 << index)).zero?
      end
      return false unless tracker.core_fields == fields

      values.push(tracker.id, tracker.position, tracker.name, tracker.description, raw_bits,
                  status_fk, status&.id, status&.name, fields.length, *fields)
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
    return false unless @python_tracker_json_sql_wrote == false && !Redmine::SudoMode.was_used?

    head :no_content,
         'Cache-Control' => 'private, no-store',
         'X-Redmine-Python-Trackers-Json-Preflight' => 'approved',
         'X-Redmine-Python-Trackers-Json-Anonymous-ID' => user.id.to_s,
         'X-Redmine-Python-Trackers-Json-Count' => @trackers.length.to_s,
         'X-Redmine-Python-Trackers-Json-Digest' => Digest::SHA256.hexdigest(digest_input)
    true
  rescue ArgumentError, EncodingError, IOError, SystemCallError, TypeError,
         ActiveRecord::ActiveRecordError
    false
  end
end
