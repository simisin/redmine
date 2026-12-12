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

class VersionsController < ApplicationController
  self.model_object = Version

  menu_item :roadmap
  before_action :find_model_object, :except => [:index, :new, :create, :close_completed]
  before_action :find_project_from_association, :except => [:index, :new, :create, :close_completed]
  before_action :find_project_by_project_id, :only => [:index, :new, :create, :close_completed]
  before_action :authorize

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
        @versions = @project.shared_versions.to_a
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
      format.api {return if python_version_detail_preflight?}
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
