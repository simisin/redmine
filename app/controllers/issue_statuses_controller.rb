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
require 'redmine/issue_status_json_owner_guard'
require 'redmine/issue_status_xml_owner_guard'

class IssueStatusesController < ApplicationController
  layout 'admin'
  self.main_menu = false

  prepend_around_action :track_python_issue_status_xml_sql, only: :index
  prepend_around_action :track_python_issue_status_json_sql, only: :index

  before_action :require_admin, :except => :index
  before_action :require_admin_or_api_request, :only => :index
  accept_api_auth :index

  def index
    @issue_statuses = IssueStatus.sorted.to_a
    return if request.format.xml? && python_issue_status_xml_preflight?
    return if request.format.json? && python_issue_status_json_preflight?

    respond_to do |format|
      format.html {render :layout => false if request.xhr?}
      format.api
    end
  end

  def new
    @issue_status = IssueStatus.new
  end

  def create
    @issue_status = IssueStatus.new
    @issue_status.safe_attributes = params[:issue_status]
    if @issue_status.save
      flash[:notice] = l(:notice_successful_create)
      redirect_to issue_statuses_path
    else
      render :action => 'new'
    end
  end

  def edit
    @issue_status = IssueStatus.find(params[:id])
  end

  def update
    @issue_status = IssueStatus.find(params[:id])
    @issue_status.safe_attributes = params[:issue_status]
    if @issue_status.save
      respond_to do |format|
        format.html do
          flash[:notice] = l(:notice_successful_update)
          redirect_to issue_statuses_path(:page => params[:page])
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
    IssueStatus.find(params[:id]).destroy
    redirect_to issue_statuses_path
  rescue => e
    flash[:error] = l(:error_unable_delete_issue_status, ERB::Util.h(e.message))
    redirect_to issue_statuses_path
  end

  def update_issue_done_ratio
    if request.post? && IssueStatus.update_issue_done_ratios
      flash[:notice] = l(:notice_issue_done_ratios_updated)
    else
      flash[:error] =  l(:error_issue_done_ratios_not_updated)
    end
    redirect_to issue_statuses_path
  end

  private

  def track_python_issue_status_json_sql
    return yield unless request.get? && request.path == '/issue_statuses.json' &&
                        request.headers['X-Redmine-Python-Issue-Status-Json-Preflight']

    @python_issue_status_json_sql_wrote = false
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      @python_issue_status_json_sql_wrote = true unless /\ASELECT\b/i.match?(payload[:sql].to_s.lstrip)
    end
    begin
      yield
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def track_python_issue_status_xml_sql
    return yield unless request.get? && request.path == '/issue_statuses.xml' &&
                        request.headers['X-Redmine-Python-Issue-Status-Xml-Preflight']

    @python_issue_status_xml_sql_wrote = false
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      @python_issue_status_xml_sql_wrote = true unless /\ASELECT\b/i.match?(payload[:sql].to_s.lstrip)
    end
    begin
      yield
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def python_issue_status_xml_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_ISSUE_STATUS_XML_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Issue-Status-Xml-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_ISSUE_STATUS_XML_OWNER'] == '1' &&
                        token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) &&
                        marker.is_a?(String) &&
                        ActiveSupport::SecurityUtils.secure_compare(token, marker)
    return false unless request.get? && request.format.xml? &&
                        request.path == '/issue_statuses.xml' && request.query_string.empty? &&
                        request.content_length.to_i.zero?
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
    expected_host = ENV['REDMINE_PYTHON_FRONT_ISSUE_STATUS_XML_PUBLIC_HOST'].to_s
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
    return false unless @python_issue_status_xml_sql_wrote == false &&
                        ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i) &&
                        ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero? &&
                        Setting.rest_api_enabled? && !Setting.login_required?

    user = User.current
    return false unless user.instance_of?(AnonymousUser) && user.persisted? &&
                        user.id.is_a?(Integer) && user.id.between?(1, 2**63 - 1) &&
                        user.status == Principal::STATUS_ANONYMOUS && user.lastname == 'Anonymous'
    return false unless Redmine::PluginLoader.directories == [] &&
                        Redmine::Plugin.registered_plugins.empty? &&
                        Redmine::IssueStatusXmlOwnerGuard.current?(self)

    settings = Setting.where(name: %w[login_required rest_api_enabled]).order(:name, :id).pluck(:name, :value)
    return false unless settings == [['login_required', '0'], ['rest_api_enabled', '1']]
    return false unless @issue_statuses.is_a?(Array) && @issue_statuses.length <= 256

    values = ['issue-status-xml-v1', user.id, 'login_required=0', 'rest_api_enabled=1', @issue_statuses.length]
    previous_position = -1
    @issue_statuses.each do |status|
      return false unless status.instance_of?(IssueStatus) && status.id.is_a?(Integer) &&
                          status.id.between?(1, 2**63 - 1) &&
                          status.position.is_a?(Integer) && status.position.between?(0, 2**63 - 1) &&
                          status.position > previous_position && [true, false].include?(status.is_closed)

      previous_position = status.position
      [status.name, status.description].each do |value|
        next if value.nil?

        return false unless value.is_a?(String) && value.valid_encoding? && value.bytesize <= 4096 &&
                            value.each_codepoint.all? do |codepoint|
                              [9, 10, 13].include?(codepoint) ||
                                (codepoint.between?(32, 0xd7ff) && !codepoint.between?(0x80, 0x9f)) ||
                                codepoint.between?(0xe000, 0xfffd) ||
                                codepoint.between?(0x10000, 0x10ffff)
                            end
      end
      return false if status.name.blank?

      values.push(status.id, status.position, status.name, status.is_closed ? 1 : 0,
                  status.description)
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
    return false unless @python_issue_status_xml_sql_wrote == false && !Redmine::SudoMode.was_used?

    head :no_content,
         'Cache-Control' => 'private, no-store',
         'X-Redmine-Python-Issue-Status-Xml-Preflight' => 'approved',
         'X-Redmine-Python-Issue-Status-Xml-Anonymous-ID' => user.id.to_s,
         'X-Redmine-Python-Issue-Status-Xml-Digest' => Digest::SHA256.hexdigest(digest_input)
    true
  rescue ArgumentError, EncodingError, IOError, SystemCallError, TypeError,
         ActiveRecord::ActiveRecordError
    false
  end

  def python_issue_status_json_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_ISSUE_STATUS_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Issue-Status-Json-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_ISSUE_STATUS_OWNER'] == '1' &&
                        token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) &&
                        marker.is_a?(String) &&
                        ActiveSupport::SecurityUtils.secure_compare(token, marker)
    return false unless request.get? && request.format.json? &&
                        request.path == '/issue_statuses.json' && request.query_string.empty? &&
                        request.content_length.to_i.zero?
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
    expected_host = ENV['REDMINE_PYTHON_FRONT_ISSUE_STATUS_PUBLIC_HOST'].to_s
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
    return false unless @python_issue_status_json_sql_wrote == false &&
                        ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i) &&
                        ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero? &&
                        Setting.rest_api_enabled? && !Setting.login_required? && @project.nil?

    user = User.current
    return false unless user.instance_of?(AnonymousUser) && user.persisted? &&
                        user.id.is_a?(Integer) && user.id.between?(1, 2**63 - 1) &&
                        user.status == Principal::STATUS_ANONYMOUS && user.lastname == 'Anonymous'
    return false unless Redmine::PluginLoader.directories == [] &&
                        Redmine::Plugin.registered_plugins.empty? &&
                        Redmine::IssueStatusJsonOwnerGuard.current?(self)

    settings = Setting.where(name: %w[login_required rest_api_enabled]).order(:name, :id).pluck(:name, :value)
    return false unless settings == [['login_required', '0'], ['rest_api_enabled', '1']]
    return false unless @issue_statuses.is_a?(Array) && @issue_statuses.length <= 256

    values = ['issue-status-json-v1', user.id, 'login_required=0', 'rest_api_enabled=1', @issue_statuses.length]
    previous_position = -1
    @issue_statuses.each do |status|
      return false unless status.instance_of?(IssueStatus) && status.id.is_a?(Integer) &&
                          status.id.between?(1, 2**63 - 1) &&
                          status.position.is_a?(Integer) && status.position.between?(0, 2**63 - 1) &&
                          status.position > previous_position && [true, false].include?(status.is_closed)

      previous_position = status.position
      [status.name, status.description].each do |value|
        next if value.nil?

        return false unless value.is_a?(String) && value.valid_encoding? &&
                            value.bytesize <= 4096 && !value.include?("\u0000")
      end
      return false if status.name.blank?

      values.push(status.id, status.position, status.name, status.is_closed ? 1 : 0,
                  status.description)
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
    return false unless @python_issue_status_json_sql_wrote == false && !Redmine::SudoMode.was_used?

    head :no_content,
         'Cache-Control' => 'private, no-store',
         'X-Redmine-Python-Issue-Status-Json-Preflight' => 'approved',
         'X-Redmine-Python-Issue-Status-Json-Anonymous-ID' => user.id.to_s,
         'X-Redmine-Python-Issue-Status-Json-Count' => @issue_statuses.length.to_s,
         'X-Redmine-Python-Issue-Status-Json-Digest' => Digest::SHA256.hexdigest(digest_input)
    true
  rescue ArgumentError, EncodingError, IOError, SystemCallError, TypeError,
         ActiveRecord::ActiveRecordError
    false
  end
end
