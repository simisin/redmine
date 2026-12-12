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

class MembersController < ApplicationController
  self.model_object = Member

  before_action :find_model_object, :except => [:index, :new, :create, :autocomplete]
  before_action :find_project_from_association, :except => [:index, :new, :create, :autocomplete]
  before_action :find_project_by_project_id, :only => [:index, :new, :create, :autocomplete]
  before_action :authorize
  accept_api_auth :index, :show, :create, :update, :destroy

  require_sudo_mode :create, :update, :destroy

  include MembersHelper

  def index
    scope = @project.memberships
    @members = scope.includes(:principal, :roles).order(:id)

    respond_to do |format|
      format.html {head :not_acceptable}
      format.api do
        @offset, @limit = api_offset_and_limit
        @member_count = scope.count
        @member_pages = Paginator.new @member_count, @limit, params['page']
        @offset ||= @member_pages.offset
        @members = @members.limit(@limit).offset(@offset).to_a
        return if python_memberships_index_preflight?
      end
      format.csv do
        send_data(members_to_csv(@members), type: 'text/csv; header=present', filename: "#{@project.identifier}-members.csv")
      end
    end
  end

  def show
    respond_to do |format|
      format.html {head :not_acceptable}
      format.api {return if python_membership_detail_preflight?}
    end
  end

  def new
    @member = Member.new
  end

  def create
    members = []
    if params[:membership]
      user_ids = Array.wrap(params[:membership][:user_id] || params[:membership][:user_ids])
      user_ids << nil if user_ids.empty?
      user_ids.each do |user_id|
        member = Member.new(:project => @project, :user_id => user_id)
        member.set_editable_role_ids(params[:membership][:role_ids])
        members << member
      end
      @project.members << members
    end

    respond_to do |format|
      format.html {redirect_to_settings_in_projects}
      format.js do
        @members = members
        @member = Member.new
      end
      format.api do
        @member = members.first
        if @member.valid?
          render :action => 'show', :status => :created, :location => membership_url(@member)
        else
          render_validation_errors(@member)
        end
      end
    end
  end

  def edit
    @roles = Role.givable.to_a
  end

  def update
    if params[:membership]
      @member.set_editable_role_ids(params[:membership][:role_ids])
    end
    saved = @member.save
    respond_to do |format|
      format.html {redirect_to_settings_in_projects}
      format.js
      format.api do
        if saved
          render_api_ok
        else
          render_validation_errors(@member)
        end
      end
    end
  end

  def destroy
    if @member.deletable?
      @member.destroy
    end
    respond_to do |format|
      format.html {redirect_to_settings_in_projects}
      format.js
      format.api do
        if @member.destroyed?
          render_api_ok
        else
          head :unprocessable_content
        end
      end
    end
  end

  def autocomplete
    respond_to do |format|
      format.js
    end
  end

  private

  def python_memberships_index_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_MEMBERSHIPS_INDEX_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Memberships-Index-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_MEMBERSHIPS_INDEX_OWNER'] == '1'
    return false unless token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String)
    return false unless @project.instance_of?(Project)
    return false unless request.get? && request.format.json? && request.query_string.empty?
    return false unless @project.id.is_a?(Integer) && @project.id.positive? && @project.id <= 2**63 - 1
    return false unless params[:project_id].to_s == @project.id.to_s &&
                        request.path == "/projects/#{@project.id}/memberships.json"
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

    admin = User.current
    return false unless admin.instance_of?(User) && admin.id.is_a?(Integer) && admin.id.positive? &&
                        admin.id <= 2**63 - 1 && admin.active? && admin.admin?
    return false unless request.headers['X-Redmine-API-Key'].present? ||
                        /\A(?:Basic|Bearer) /i.match?(request.authorization.to_s)

    unsupported_headers = %w[If-Match If-None-Match If-Modified-Since If-Unmodified-Since If-Range Range X-Redmine-Nometa]
    return false if unsupported_headers.any? {|name| !request.headers[name].nil?}
    return false unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    return false unless ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero?
    return false unless Setting.rest_api_enabled? && Setting.user_format == :firstname_lastname

    project = @project
    return false unless project.active? && project.is_public? && admin.allowed_to?(:view_members, project)
    return false unless @offset == 0 && @limit == 25 && @member_count.is_a?(Integer) &&
                        @member_count >= 0 && @member_count <= 1000 && @members.is_a?(Array) &&
                        @members.length == [@member_count, 25].min

    plugin_directories = Redmine::PluginLoader.directories
    return false unless plugin_directories.is_a?(Array) && plugin_directories.empty?
    return false unless Redmine::Plugin.registered_plugins.empty?
    return false unless ActiveSupport::SecurityUtils.secure_compare(token, marker)

    name = project.name
    return false unless name.is_a?(String) && name.present? && name.valid_encoding? && name.bytesize <= 4096

    values = ['memberships-index-v1', project.id, name, 1, 1, admin.id,
              1, 1, 'firstname_lastname', @member_count, 0, 25, @members.length]
    previous_id = 0
    @members.each do |member|
      return false unless member.instance_of?(Member) && member.project_id == project.id &&
                          member.id.is_a?(Integer) && member.id > previous_id && member.id <= 2**63 - 1

      previous_id = member.id

      principal = member.principal
      return false unless principal.instance_of?(User) && principal.active? &&
                          principal.id == member.user_id && principal.id.is_a?(Integer) &&
                          principal.id.positive? && principal.id <= 2**63 - 1
      return false unless member.member_roles.size == 1

      member_role = member.member_roles.first
      role = member_role.role
      return false unless member_role.instance_of?(MemberRole) && member_role.inherited_from.nil? &&
                          role.instance_of?(Role) && role.builtin == 0

      ids = [member_role.id, role.id]
      return false unless ids.all? {|id| id.is_a?(Integer) && id.positive? && id <= 2**63 - 1}

      strings = [principal.firstname, principal.lastname, role.name]
      return false unless strings.all? do |value|
        value.is_a?(String) && value.present? && value.valid_encoding? && value.bytesize <= 4096
      end

      values.push(member.id, principal.id, principal.firstname, principal.lastname, 1,
                  member_role.id, role.id, role.name, 0)
    end

    digest_input = values.map do |value|
      case value
      when Integer then "I#{value}:".b
      when String
        encoded = value.encode(Encoding::UTF_8).b
        "S#{encoded.bytesize}:".b + encoded
      end
    end.join
    digest = Digest::SHA256.hexdigest(digest_input)

    head :no_content,
         'X-Redmine-Python-Memberships-Index-Preflight' => 'approved',
         'X-Redmine-Python-Memberships-Index-Project-ID' => project.id.to_s,
         'X-Redmine-Python-Memberships-Index-Admin-ID' => admin.id.to_s,
         'X-Redmine-Python-Memberships-Index-Digest' => digest
    true
  rescue ArgumentError, EncodingError, TypeError, ActiveRecord::ActiveRecordError
    false
  end

  def python_membership_detail_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_MEMBERSHIP_DETAIL_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Membership-Detail-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_MEMBERSHIP_DETAIL_OWNER'] == '1'
    return false unless token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String)
    return false unless @member.instance_of?(Member) && @project.instance_of?(Project)
    return false unless request.get? && request.format.json? && request.query_string.empty?
    return false unless @member.id.is_a?(Integer) && @member.id.positive? && @member.id <= 2**63 - 1
    return false unless params[:id].to_s == @member.id.to_s &&
                        request.path == "/memberships/#{@member.id}.json"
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

    admin = User.current
    return false unless admin.instance_of?(User) && admin.id.is_a?(Integer) && admin.id.positive? &&
                        admin.active? && admin.admin?
    return false unless request.headers['X-Redmine-API-Key'].present? ||
                        /\A(?:Basic|Bearer) /i.match?(request.authorization.to_s)

    unsupported_headers = %w[If-Match If-None-Match If-Modified-Since If-Unmodified-Since If-Range Range X-Redmine-Nometa]
    return false if unsupported_headers.any? {|name| !request.headers[name].nil?}
    return false unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    return false unless ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero?
    return false unless Setting.rest_api_enabled? && Setting.user_format == :firstname_lastname

    project = @project
    return false unless project.active? && project.is_public? && @member.project_id == project.id
    return false unless admin.allowed_to?(:view_members, project)

    principal = @member.principal
    return false unless principal.instance_of?(User) && principal.active? && @member.user_id == principal.id
    return false unless @member.member_roles.size == 1

    member_role = @member.member_roles.first
    role = member_role.role
    return false unless member_role.instance_of?(MemberRole) && member_role.inherited_from.nil? &&
                        role.instance_of?(Role) && role.builtin == 0

    plugin_directories = Redmine::PluginLoader.directories
    return false unless plugin_directories.is_a?(Array) && plugin_directories.empty?
    return false unless Redmine::Plugin.registered_plugins.empty?
    return false unless ActiveSupport::SecurityUtils.secure_compare(token, marker)

    ids = [project.id, principal.id, member_role.id, role.id, admin.id]
    return false unless ids.all? {|id| id.is_a?(Integer) && id.positive? && id <= 2**63 - 1}

    strings = [project.name, principal.firstname, principal.lastname, role.name]
    return false unless strings.all? do |value|
      value.is_a?(String) && value.present? && value.valid_encoding? && value.bytesize <= 4096
    end

    values = [@member.id, project.id, project.name, 1, 1, principal.id,
              principal.firstname, principal.lastname, 1, member_role.id,
              role.id, role.name, 0, admin.id, 1, 1, 'firstname_lastname']
    digest_input = values.map do |value|
      case value
      when Integer then "I#{value}:".b
      when String
        encoded = value.encode(Encoding::UTF_8).b
        "S#{encoded.bytesize}:".b + encoded
      end
    end.join
    digest = Digest::SHA256.hexdigest(digest_input)

    head :no_content,
         'X-Redmine-Python-Membership-Detail-Preflight' => 'approved',
         'X-Redmine-Python-Membership-Detail-Member-ID' => @member.id.to_s,
         'X-Redmine-Python-Membership-Detail-Project-ID' => project.id.to_s,
         'X-Redmine-Python-Membership-Detail-Admin-ID' => admin.id.to_s,
         'X-Redmine-Python-Membership-Detail-Digest' => digest
    true
  rescue ArgumentError, EncodingError, TypeError, ActiveRecord::ActiveRecordError
    false
  end

  def redirect_to_settings_in_projects
    redirect_to settings_project_path(@project, :tab => 'members')
  end
end
