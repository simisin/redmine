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
require 'redmine/roles_xml_owner_guard'
require 'redmine/issue_status_json_owner_guard'
require 'redmine/role_detail_xml_owner_guard'

class RolesController < ApplicationController
  layout 'admin'
  self.main_menu = false

  prepend_around_action :track_python_roles_xml_sql, only: :index
  prepend_around_action :track_python_role_detail_xml_sql, only: :show

  before_action :require_admin, :except => [:index, :show]
  before_action :require_admin_or_api_request, :only => [:index, :show]
  before_action :find_role, :only => [:show, :edit, :update, :destroy]
  accept_api_auth :index, :show

  include RolesHelper

  require_sudo_mode :create, :update, :destroy

  def index
    respond_to do |format|
      format.html do
        @roles = Role.sorted.to_a
        render :layout => false if request.xhr?
      end
      format.api do
        if request.format.xml? || request.headers['X-Redmine-Python-Roles-Json-Preflight']
          @roles = Role.givable.to_a
          return if python_roles_xml_preflight?
        else
          return if python_roles_preflight?

          @roles = Role.givable.to_a
        end
      end
    end
  end

  def show
    respond_to do |format|
      format.api do
        if request.format.xml? || request.headers['X-Redmine-Python-Role-Detail-Json-Preflight']
          return if python_role_detail_xml_preflight?
        elsif python_role_detail_preflight?
          return
        end
      end
    end
  end

  def new
    # Prefills the form with 'Non member' role permissions by default
    @role = Role.new
    @role.safe_attributes = params[:role] || {:permissions => Role.non_member.permissions}
    if params[:copy].present? && @copy_from = Role.find_by_id(params[:copy])
      @role.copy_from(@copy_from)
    end
    @roles = Role.sorted.to_a
  end

  def create
    @role = Role.new
    @role.safe_attributes = params[:role]
    if request.post? && @role.save
      # workflow copy
      if params[:copy_workflow_from].present? && (copy_from = Role.find_by_id(params[:copy_workflow_from]))
        @role.copy_workflow_rules(copy_from)
      end
      flash[:notice] = l(:notice_successful_create)
      redirect_to roles_path
    else
      @roles = Role.sorted.to_a
      render :action => 'new'
    end
  end

  def edit
  end

  def update
    @role.safe_attributes = params[:role]
    if @role.save
      respond_to do |format|
        format.html do
          flash[:notice] = l(:notice_successful_update)
          redirect_to roles_path(:page => params[:page])
        end
        format.js {head :ok}
      end
    else
      respond_to do |format|
        format.html {render :action => 'edit'}
        format.js   {head :unprocessable_content}
      end
    end
  end

  def destroy
    @role.destroy
    redirect_to roles_path
  rescue
    flash.now[:error] = l(:error_can_not_remove_role)

    if @role.members.present?
      projects = Project.joins(members: :member_roles).where(member_roles: { role_id: @role.id }).distinct.sorted
      links = projects.map do |p|
        view_context.link_to(p, settings_project_path(p, tab: 'members'))
      end.join(', ')
      flash.now[:error] += l(:error_can_not_remove_role_reason_members_html, projects: links)
    end
    @roles = Role.sorted.to_a
    render :index
  end

  def permissions
    scope = Role.sorted
    if params[:ids].present?
      scope = scope.where(:id => params[:ids])
    end
    @roles = scope.to_a
    @permissions = Redmine::AccessControl.permissions.reject(&:public?)
    respond_to do |format|
      format.html
      format.csv do
        send_data(permissions_to_csv(@roles, @permissions), :type => 'text/csv; header=present', :filename => 'permissions.csv')
      end
    end
  end

  def update_permissions
    @roles = Role.where(:id => params[:permissions].keys)
    @roles.each do |role|
      role.permissions = params[:permissions][role.id.to_s]
      role.save
    end
    flash[:notice] = l(:notice_successful_update)
    redirect_to roles_path
  end

  private

  def track_python_role_detail_xml_sql
    return yield unless request.get? &&
                        (request.headers['X-Redmine-Python-Role-Detail-Xml-Preflight'] ||
                         request.headers['X-Redmine-Python-Role-Detail-Json-Preflight'])

    @python_role_detail_xml_sql_wrote = false
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      sql = payload[:sql].to_s.lstrip
      @python_role_detail_xml_sql_wrote = true unless /\ASELECT\b/i.match?(sql) ||
                                                        /\APRAGMA table_xinfo\("(?:users|roles|settings)"\)\z/.match?(sql)
    end
    begin
      yield
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def python_role_detail_xml_preflight?
    return false unless request.format.xml? || request.format.json?

    extension = request.format.xml? ? 'xml' : 'json'
    prefix = "REDMINE_PYTHON_FRONT_ROLE_DETAIL_#{extension.upcase}"
    header = "X-Redmine-Python-Role-Detail-#{extension.capitalize}"
    token = ENV["#{prefix}_OWNER_TOKEN"]
    marker = request.headers["#{header}-Preflight"]
    return false unless ENV["#{prefix}_OWNER"] == '1' &&
                        token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) &&
                        marker.is_a?(String) &&
                        ActiveSupport::SecurityUtils.secure_compare(token, marker)
    return false unless @role.instance_of?(Role) && @role.id.is_a?(Integer) &&
                        @role.id.between?(1, 2**63 - 1) && @role.builtin == 0
    return false unless request.get? &&
                        request.path == "/roles/#{@role.id}.#{extension}" &&
                        params[:id].to_s == @role.id.to_s && request.query_string.empty? &&
                        request.content_length.to_i.zero? &&
                        request.headers['Accept-Encoding'] == 'identity'
    return false if request.env.keys.grep(/\AHTTP_X_REDMINE_PYTHON_/).sort !=
                    ["HTTP_X_REDMINE_PYTHON_ROLE_DETAIL_#{extension.upcase}_PREFLIGHT"]
    return false unless request.headers['Authorization'].nil? &&
                        request.headers['X-Redmine-API-Key'].nil? &&
                        request.headers['Cookie'].blank? &&
                        request.headers['Proxy-Authorization'].nil? &&
                        request.headers['X-Redmine-Switch-User'].nil? &&
                        request.headers['X-Auth-Request-User'].nil? &&
                        request.headers['X-Remote-User'].nil? &&
                        request.headers['Remote-User'].nil? &&
                        request.headers['Forwarded'].nil? &&
                        request.headers['X-Real-IP'].nil? &&
                        request.headers['X-Redmine-Nometa'].nil?
    return false if %w[If-Match If-None-Match If-Modified-Since If-Unmodified-Since If-Range Range].any? do |name|
      !request.headers[name].nil?
    end

    forwarded = request.env.keys.grep(/\AHTTP_X_FORWARDED_/).sort
    return false unless forwarded == %w[
      HTTP_X_FORWARDED_FOR HTTP_X_FORWARDED_HOST HTTP_X_FORWARDED_PORT HTTP_X_FORWARDED_PROTO
    ]

    host = request.get_header('HTTP_HOST').to_s
    expected_host = ENV["#{prefix}_PUBLIC_HOST"].to_s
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
    return false unless @python_role_detail_xml_sql_wrote == false &&
                        ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i) &&
                        ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero? &&
                        Setting.rest_api_enabled? && !Setting.login_required? && @project.nil?

    user = User.current
    return false unless user.instance_of?(AnonymousUser) && user.persisted? && !user.logged? &&
                        user.id.is_a?(Integer) && user.id.between?(1, 2**63 - 1) &&
                        user.status == Principal::STATUS_ANONYMOUS && user.lastname == 'Anonymous'
    return false unless Redmine::PluginLoader.directories == [] &&
                        Redmine::Plugin.registered_plugins.empty? &&
                        Redmine::RoleDetailXmlOwnerGuard.current?(self)

    return false if request.format.json? && !Redmine::IssueStatusJsonOwnerGuard.serializer_matches?(self)

    settings = Setting.where(name: %w[login_required rest_api_enabled]).order(:name, :id).pluck(:name, :value)
    return false unless settings == [['login_required', '0'], ['rest_api_enabled', '1']]

    raw_name = @role.read_attribute(:name)
    name = @role.name
    return false unless raw_name.is_a?(String) && name == raw_name && name.present? &&
                        name.valid_encoding? && name.bytesize <= 4096 &&
                        name.each_codepoint.all? do |point|
                          point.between?(32, 0xd7ff) && !point.between?(0x80, 0x9f) ||
                            point.between?(0xe000, 0xfffd) ||
                            point.between?(0x10000, 0x10ffff)
                        end

    assignable = @role.assignable
    visibility = [@role.issues_visibility, @role.time_entries_visibility, @role.users_visibility]
    options = [Role::ISSUES_VISIBILITY_OPTIONS, Role::TIME_ENTRIES_VISIBILITY_OPTIONS,
               Role::USERS_VISIBILITY_OPTIONS]
    return false unless [true, false].include?(assignable) &&
                        visibility.zip(options).all? do |value, choices|
                          value.is_a?(String) && value.bytesize <= 128 &&
                            choices.map(&:first).include?(value)
                        end

    raw_permissions = @role.read_attribute_before_type_cast(:permissions)
    return false unless raw_permissions.nil? ||
                        (raw_permissions.instance_of?(String) && raw_permissions.valid_encoding? &&
                         raw_permissions.bytesize <= 16_384)

    permissions = @role.permissions
    return false unless permissions.is_a?(Array) && permissions.length <= 256 &&
                        permissions.all? do |value|
                          value.instance_of?(Symbol) && value.to_s.match?(/\A[a-z0-9_]{1,128}\z/)
                        end

    values = ["role-detail-#{extension}-v1", user.id, @role.id,
              'login_required=0', 'rest_api_enabled=1', 0,
              raw_name, name, assignable, *visibility, raw_permissions,
              permissions.length, *permissions.map(&:to_s)]
    digest_input = values.map do |value|
      case value
      when nil then 'N'.b
      when true then 'T'.b
      when false then 'F'.b
      when Integer then "I#{value}:".b
      when String
        encoded = value.encode(Encoding::UTF_8).b
        "S#{encoded.bytesize}:".b + encoded
      end
    end.join
    return false unless @python_role_detail_xml_sql_wrote == false && !Redmine::SudoMode.was_used?

    head :no_content,
         'Cache-Control' => 'private, no-store',
         "#{header}-Preflight" => 'approved',
         "#{header}-Anonymous-ID" => user.id.to_s,
         "#{header}-Role-ID" => @role.id.to_s,
         "#{header}-Digest" => Digest::SHA256.hexdigest(digest_input)
    true
  rescue ArgumentError, EncodingError, IOError, SystemCallError, TypeError,
         ActiveRecord::ActiveRecordError
    false
  end

  def track_python_roles_xml_sql
    return yield unless request.get? &&
                        (request.headers['X-Redmine-Python-Roles-Xml-Preflight'] ||
                         request.headers['X-Redmine-Python-Roles-Json-Preflight'])

    @python_roles_xml_sql_wrote = false
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      sql = payload[:sql].to_s.lstrip
      @python_roles_xml_sql_wrote = true unless /\ASELECT\b/i.match?(sql) ||
                                                 /\APRAGMA table_xinfo\("(?:users|roles|settings)"\)\z/.match?(sql)
    end
    begin
      yield
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def python_roles_xml_preflight?
    return false unless request.format.xml? || request.format.json?

    extension = request.format.xml? ? 'xml' : 'json'
    prefix = "REDMINE_PYTHON_FRONT_ROLES_#{extension.upcase}"
    header = "X-Redmine-Python-Roles-#{extension.capitalize}"
    token = ENV["#{prefix}_OWNER_TOKEN"]
    marker = request.headers["#{header}-Preflight"]
    return false unless ENV["#{prefix}_OWNER"] == '1' &&
                        token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) &&
                        marker.is_a?(String) &&
                        ActiveSupport::SecurityUtils.secure_compare(token, marker)
    return false unless request.get? &&
                        request.path == "/roles.#{extension}" && request.query_string.empty? &&
                        request.content_length.to_i.zero? &&
                        request.headers['Accept-Encoding'] == 'identity'
    return false if request.env.keys.grep(/\AHTTP_X_REDMINE_PYTHON_/).sort !=
                    ["HTTP_X_REDMINE_PYTHON_ROLES_#{extension.upcase}_PREFLIGHT"]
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
    expected_host = ENV["#{prefix}_PUBLIC_HOST"].to_s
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

    return false unless @python_roles_xml_sql_wrote == false &&
                        ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i) &&
                        ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero? &&
                        Setting.rest_api_enabled? && !Setting.login_required? && @project.nil?

    user = User.current
    return false unless user.instance_of?(AnonymousUser) && user.persisted? && !user.logged? &&
                        user.id.is_a?(Integer) && user.id.between?(1, 2**63 - 1) &&
                        user.status == Principal::STATUS_ANONYMOUS && user.lastname == 'Anonymous'
    return false unless Redmine::PluginLoader.directories == [] &&
                        Redmine::Plugin.registered_plugins.empty? &&
                        Redmine::RolesXmlOwnerGuard.current?(self)

    return false if request.format.json? && !Redmine::IssueStatusJsonOwnerGuard.serializer_matches?(self)

    settings = Setting.where(name: %w[login_required rest_api_enabled]).order(:name, :id).pluck(:name, :value)
    return false unless settings == [['login_required', '0'], ['rest_api_enabled', '1']]
    return false unless @roles.is_a?(Array) && @roles.length <= 256

    values = ["roles-#{extension}-v1", user.id, 'login_required=0', 'rest_api_enabled=1', @roles.length]
    # Stay on Rails if escaping would exceed the snapshot reader's 64 KiB limit.
    json = request.format.json?
    body_bytes = if json
                   '{"roles":[]}'.bytesize + [@roles.length - 1, 0].max
                 else
                   '<?xml version="1.0" encoding="UTF-8"?><roles type="array"></roles>'.bytesize
                 end
    previous_position = -1
    @roles.each do |role|
      return false unless role.instance_of?(Role) && role.id.is_a?(Integer) &&
                          role.id.between?(1, 2**63 - 1) && role.builtin == 0 &&
                          role.position.is_a?(Integer) && role.position.between?(0, 2**63 - 1) &&
                          role.position > previous_position

      previous_position = role.position
      raw_name = role.read_attribute(:name)
      name = role.name
      return false unless raw_name.is_a?(String) && name == raw_name &&
                          name.present? && name.valid_encoding? && name.bytesize <= 4096 &&
                          name.each_codepoint.all? do |codepoint|
                            codepoint.between?(32, 0xd7ff) && !codepoint.between?(0x80, 0x9f) ||
                              codepoint.between?(0xe000, 0xfffd) ||
                              codepoint.between?(0x10000, 0x10ffff)
                          end

      body_bytes += role.id.to_s.bytesize + name.bytesize
      if json
        body_bytes += '{"id":,"name":""}'.bytesize + name.count('&<>') * 5 +
                      name.count('"') + name.count('\\\\') + name.count("\u2028\u2029") * 3
      else
        body_bytes += '<role><id></id><name></name></role>'.bytesize +
                      name.count('&') * 4 + name.count('<>') * 3
      end
      return false if body_bytes > 65_536

      values.push(role.id, role.position, role.builtin, raw_name, name)
    end
    digest_input = values.map do |value|
      case value
      when Integer then "I#{value}:".b
      when String
        encoded = value.encode(Encoding::UTF_8).b
        "S#{encoded.bytesize}:".b + encoded
      end
    end.join
    return false unless @python_roles_xml_sql_wrote == false && !Redmine::SudoMode.was_used?

    head :no_content,
         'Cache-Control' => 'private, no-store',
         "#{header}-Preflight" => 'approved',
         "#{header}-Anonymous-ID" => user.id.to_s,
         "#{header}-Count" => @roles.length.to_s,
         "#{header}-Digest" => Digest::SHA256.hexdigest(digest_input)
    true
  rescue ArgumentError, EncodingError, IOError, SystemCallError, TypeError,
         ActiveRecord::ActiveRecordError
    false
  end

  def python_role_detail_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_ROLE_DETAIL_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Role-Detail-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_ROLE_DETAIL_OWNER'] == '1'
    return false unless token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String)
    return false unless @role && @role.id.is_a?(Integer) && @role.id.positive? && @role.builtin == 0
    return false unless request.get? && request.format.json? && request.query_string.empty?
    return false unless request.path == "/roles/#{@role.id}.json" && params[:id].to_s == @role.id.to_s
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
    return false unless Setting.rest_api_enabled?

    plugin_directories = Redmine::PluginLoader.directories
    return false unless plugin_directories.is_a?(Array) && plugin_directories.empty?
    return false unless Redmine::Plugin.registered_plugins.empty?
    return false unless ActiveSupport::SecurityUtils.secure_compare(token, marker)

    raw_permissions = @role.read_attribute_before_type_cast(:permissions)
    return false unless raw_permissions.nil? || (raw_permissions.is_a?(String) && raw_permissions.valid_encoding? && raw_permissions.bytesize <= 16_384)

    permissions = @role.permissions.map(&:to_s)
    return false unless permissions.length <= 256 && permissions.all? {|value| value.match?(/\A[a-z0-9_]{1,128}\z/)}

    fields = [@role.name, @role.assignable, @role.issues_visibility,
              @role.time_entries_visibility, @role.users_visibility]
    return false unless fields[0].is_a?(String) && fields[0].present? && fields[0].valid_encoding? && fields[0].bytesize <= 4096
    return false unless [true, false, nil].include?(fields[1])
    return false unless fields[2..].all? {|value| value.nil? || (value.is_a?(String) && value.valid_encoding? && value.bytesize <= 128)}

    values = fields + [permissions.length] + permissions
    digest_input = values.map do |value|
      case value
      when nil then 'N'.b
      when true then 'T'.b
      when false then 'F'.b
      when Integer then "I#{value}:".b
      when String
        encoded = value.encode(Encoding::UTF_8).b
        "S#{encoded.bytesize}:".b + encoded
      end
    end.join
    digest = Digest::SHA256.hexdigest(digest_input)

    head :no_content,
         'X-Redmine-Python-Role-Detail-Preflight' => 'approved',
         'X-Redmine-Python-Role-Detail-Role-ID' => @role.id.to_s,
         'X-Redmine-Python-Role-Detail-Admin-ID' => user.id.to_s,
         'X-Redmine-Python-Role-Detail-Digest' => digest
    true
  rescue ArgumentError, EncodingError, TypeError
    false
  end

  def python_roles_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_ROLES_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Roles-Preflight']
    return false unless request.get? && request.path == '/roles.json' && request.query_string.empty?
    return false unless token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker

    plugin_directories = Redmine::PluginLoader.directories
    return false unless plugin_directories.is_a?(Array) && plugin_directories.empty?
    return false unless Redmine::Plugin.registered_plugins.empty?
    return false unless ActiveSupport::SecurityUtils.secure_compare(token, marker)

    head :no_content, 'X-Redmine-Python-Roles-Preflight' => 'approved'
    true
  end

  def find_role
    @role = Role.find(params[:id])
  rescue ActiveRecord::RecordNotFound
    render_404
  end
end
