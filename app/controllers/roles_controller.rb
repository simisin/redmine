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

class RolesController < ApplicationController
  layout 'admin'
  self.main_menu = false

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
        return if python_roles_preflight?

        @roles = Role.givable.to_a
      end
    end
  end

  def show
    respond_to do |format|
      format.api {return if python_role_detail_preflight?}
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
