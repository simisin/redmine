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

require 'zip'

# The WikiController follows the Rails REST controller pattern but with
# a few differences
#
# * index - shows a list of WikiPages grouped by page or date
# * new - not used
# * create - not used
# * show - will also show the form for creating a new wiki page
# * edit - used to edit an existing or new page
# * update - used to save a wiki page update to the database, including new pages
# * destroy - normal
#
# Other member and collection methods are also used
#
# TODO: still being worked on
require 'digest'
require 'ipaddr'
require 'redmine/project_wiki_index_xml_owner_guard'

class WikiController < ApplicationController
  PYTHON_WIKI_INDEX_ROLE_BYTES = 16_384
  PYTHON_WIKI_DETAIL_ROLE_BYTES = 16_384
  PYTHON_WIKI_DETAIL_TEXT_BYTES = 16_384
  PYTHON_WIKI_REVISION_ROLE_BYTES = 16_384
  PYTHON_WIKI_REVISION_DATA_BYTES = 16_384

  prepend_before_action :guard_python_wiki_index_builtins
  prepend_around_action :track_python_wiki_index_sql
  prepend_before_action :guard_python_wiki_index_xml_builtins
  prepend_around_action :track_python_wiki_index_xml_sql
  prepend_around_action :track_python_wiki_private_index_sql
  prepend_before_action :guard_python_wiki_detail_builtins
  prepend_around_action :track_python_wiki_detail_sql
  prepend_before_action :guard_python_wiki_revision_builtins
  prepend_around_action :track_python_wiki_revision_sql
  default_search_scope :wiki_pages
  before_action :find_wiki, :authorize
  before_action :find_existing_or_new_page, :only => [:show, :edit]
  before_action :find_existing_page, :only => [:rename, :protect, :history, :diff, :annotate, :add_attachment, :destroy, :destroy_version]
  before_action :find_attachments, :only => [:preview]
  accept_api_auth :index, :show, :update, :destroy

  helper :attachments
  include AttachmentsHelper
  helper :watchers
  include Redmine::Export::PDF

  # List of pages, sorted alphabetically and by parent (hierarchy)
  def index
    load_pages_for_index

    respond_to do |format|
      format.html do
        @pages_by_parent_id = @pages.group_by(&:parent_id)
      end
      format.api do
        return if python_wiki_private_index_preflight?

        return if python_wiki_index_xml_preflight?

        return if python_wiki_index_preflight?
      end
    end
  end

  # List of page, by last update
  def date_index
    load_pages_for_index
    @pages_by_date = @pages.group_by {|p| p.updated_on.to_date}
  end

  def new
    @page = WikiPage.new(:wiki => @wiki, :title => params[:title])
    unless User.current.allowed_to?(:edit_wiki_pages, @project)
      render_403
      return
    end
    if request.post?
      @page.title = '' unless editable?
      @page.validate
      if @page.errors[:title].blank?
        path = project_wiki_page_path(@project, @page.title, :parent => params[:parent])
        respond_to do |format|
          format.html {redirect_to path}
          format.js   {render :js => "window.location = #{path.to_json}"}
        end
      end
    end
  end

  # display a page (in editing mode if it doesn't exist)
  def show
    if params[:version] && !User.current.allowed_to?(:view_wiki_edits, @project)
      deny_access
      return
    end
    @content = @page.content_for_version(params[:version])
    if @content.nil?
      if params[:version].blank? && User.current.allowed_to?(:edit_wiki_pages, @project) && editable? && !api_request?
        edit
        render :action => 'edit'
      else
        render_404
      end
      return
    end

    call_hook :controller_wiki_show_before_render, content: @content, format: params[:format]

    if User.current.allowed_to?(:export_wiki_pages, @project)
      if params[:format] == 'pdf'
        send_file_headers! :type => 'application/pdf', :filename => filename_for_content_disposition("#{@page.title}.pdf")
        return
      elsif params[:format] == 'html'
        export = render_to_string :action => 'export', :layout => false
        send_data(export, :type => 'text/html', :filename => filename_for_content_disposition("#{@page.title}.html"))
        return
      elsif params[:format] == 'txt'
        send_data(@content.text, :type => 'text/plain', :filename => filename_for_content_disposition("#{@page.title}.txt"))
        return
      end
    end
    @editable = editable?
    @sections_editable = @editable && User.current.allowed_to?(:edit_wiki_pages, @page.project) &&
      @content.current_version? &&
      Redmine::WikiFormatting.supports_section_edit?

    respond_to do |format|
      format.html
      format.api do
        return if python_wiki_detail_preflight?
        return if python_wiki_revision_preflight?
      end
    end
  end

  # edit an existing page or a new one
  def edit
    return render_403 unless editable?

    if @page.new_record?
      if params[:parent].present?
        @page.parent = @page.wiki.find_page(params[:parent].to_s)
      end
    end

    @content = @page.content_for_version(params[:version])
    @content ||= WikiContent.new(:page => @page)
    @content.text = initial_page_content(@page) if @content.text.blank?
    # don't keep previous comment
    @content.comments = nil

    # To prevent StaleObjectError exception when reverting to a previous version
    @content.version = @page.content.version if @page.content

    @text = @content.text
    if params[:section].present? && Redmine::WikiFormatting.supports_section_edit?
      @section = params[:section].to_i
      @text, @section_hash = Redmine::WikiFormatting.formatter.new(@text).get_section(@section)
      render_404 if @text.blank?
    end
  end

  # Creates a new page or updates an existing one
  def update
    @page = @wiki.find_or_new_page(params[:id])
    return render_403 unless editable?

    was_new_page = @page.new_record?
    @page.safe_attributes = params[:wiki_page]

    @content = @page.content || WikiContent.new(:page => @page)
    content_params = params[:content]
    if content_params.nil? && params[:wiki_page].present?
      content_params = params[:wiki_page].slice(:text, :comments, :version)
    end
    content_params ||= {}

    @content.comments = content_params[:comments]
    @text = content_params[:text]
    if params[:section].present? && Redmine::WikiFormatting.supports_section_edit?
      @section = params[:section].to_i
      @section_hash = params[:section_hash]
      @content.text = Redmine::WikiFormatting.formatter.new(@content.text).update_section(@section, @text, @section_hash)
    else
      @content.version = content_params[:version] if content_params[:version]
      @content.text = @text
    end
    @content.author = User.current

    if @page.save_with_content(@content)
      attachments = Attachment.attach_files(@page, params[:attachments] || (params[:wiki_page] && params[:wiki_page][:uploads]))
      render_attachment_warning_if_needed(@page)
      call_hook(:controller_wiki_edit_after_save, {:params => params, :page => @page})

      respond_to do |format|
        format.html do
          anchor = @section ? "section-#{@section}" : nil
          redirect_to project_wiki_page_path(@project, @page.title, :anchor => anchor)
        end
        format.api do
          if was_new_page
            render :action => 'show', :status => :created, :location => project_wiki_page_path(@project, @page.title)
          else
            render_api_ok
          end
        end
      end
    else
      respond_to do |format|
        format.html {render :action => 'edit'}
        format.api {render_validation_errors(@content)}
      end
    end

  rescue ActiveRecord::StaleObjectError, Redmine::WikiFormatting::StaleSectionError
    # Optimistic locking exception
    respond_to do |format|
      format.html do
        flash.now[:error] = l(:notice_locking_conflict)
        render :action => 'edit'
      end
      format.api {render_api_head :conflict}
    end
  end

  # rename a page
  def rename
    return render_403 unless editable?

    @page.redirect_existing_links = true
    # used to display the *original* title if some AR validation errors occur
    @original_title = @page.pretty_title
    @page.safe_attributes = params[:wiki_page]
    if request.post? && @page.save
      flash[:notice] = l(:notice_successful_update)
      redirect_to project_wiki_page_path(@page.project, @page.title)
    end
  end

  def protect
    @page.update_attribute :protected, params[:protected]
    redirect_to project_wiki_page_path(@project, @page.title)
  end

  # show page history
  def history
    @version_count = @page.content.versions.count
    @version_pages = Paginator.new @version_count, per_page_option, params['page']
    # don't load text
    @versions = @page.content.versions.
      select("id, author_id, comments, updated_on, version").
      preload(:author).
      reorder('version DESC').
      limit(@version_pages.per_page + 1).
      offset(@version_pages.offset).
      to_a

    render :layout => false if request.xhr?
  end

  def diff
    @diff = @page.diff(params[:version], params[:version_from])
    render_404 unless @diff
  end

  def annotate
    @annotate = @page.annotate(params[:version])
    render_404 unless @annotate
  end

  # Removes a wiki page and its history
  # Children can be either set as root pages, removed or reassigned to another parent page
  def destroy
    return render_403 unless editable?

    @descendants_count = @page.descendants.size
    if @descendants_count > 0
      case params[:todo]
      when 'nullify'
        # Nothing to do
      when 'destroy'
        # Removes all its descendants
        @page.descendants.each(&:destroy)
      when 'reassign'
        # Reassign children to another parent page
        reassign_to = @wiki.pages.find_by_id(params[:reassign_to_id].to_i)
        return unless reassign_to

        @page.children.each do |child|
          child.update_attribute(:parent, reassign_to)
        end
      else
        @reassignable_to = @wiki.pages - @page.self_and_descendants
        # display the destroy form if it's a user request
        return unless api_request?
      end
    end
    @page.destroy
    respond_to do |format|
      format.html do
        flash[:notice] = l(:notice_successful_delete)
        redirect_to project_wiki_index_path(@project)
      end
      format.api {render_api_ok}
    end
  end

  def destroy_version
    return render_403 unless editable?

    if content = @page.content.versions.find_by_version(params[:version])
      content.destroy
      redirect_to_referer_or history_project_wiki_page_path(@project, @page.title)
    else
      render_404
    end
  end

  # Export wiki to a single pdf or html file
  def export
    @pages = @wiki.pages.
                      includes([:content, {:attachments => :author}]).
                      to_a
    respond_to do |format|
      format.html do
        export = render_to_string :action => 'export_multiple', :layout => false
        send_data(export, :type => 'text/html', :filename => "wiki.html")
      end
      format.pdf do
        send_file_headers! :type => 'application/pdf', :filename => "#{@project.identifier}.pdf"
      end
      format.zip do
        file_name = "#{@project.identifier}-wiki.zip"
        send_data(
          wiki_pages_to_zip(@pages),
          :type => Redmine::MimeType.of(file_name),
          :filename => filename_for_content_disposition(file_name)
        )
      end
    end
  end

  def preview
    page = @wiki.find_page(params[:id])
    # page is nil when previewing a new page
    return render_403 unless page.nil? || editable?(page)

    if page
      @attachments += page.attachments
      @previewed = page.content
    end
    @text = params[:content].present? ? params[:content][:text] : params[:text]
    render :partial => 'common/preview'
  end

  def add_attachment
    return render_403 unless editable?

    attachments = Attachment.attach_files(@page, params[:attachments])
    render_attachment_warning_if_needed(@page)
    redirect_to :action => 'show', :id => @page.title, :project_id => @project
  end

  private

  def python_wiki_index_xml_marked?
    action_name == 'index' && request.get? &&
      request.path.match?(%r{\A/projects/(?![0-9]+/)[a-z0-9_-]{1,100}/wiki/index\.xml\z}) &&
      !request.headers['X-Redmine-Python-Wiki-Index-Xml-Preflight'].nil?
  end

  def track_python_wiki_index_xml_sql
    return yield unless python_wiki_index_xml_marked?

    @python_wiki_index_xml_sql_wrote = false
    @python_wiki_index_xml_session_before = request.session.to_hash.deep_dup
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      sql = payload[:sql].to_s.lstrip
      readonly = /\ASELECT\b/i.match?(sql) && !/;|--|\/\*|\*\//.match?(sql)
      @python_wiki_index_xml_sql_wrote = true unless readonly
    end
    begin
      yield
      if @python_wiki_index_xml_approved &&
         (@python_wiki_index_xml_sql_wrote ||
          request.session.to_hash != @python_wiki_index_xml_session_before)
        response.headers.keys.grep(/\AX-Redmine-Python-Wiki-Index-Xml-/i).each do |name|
          response.headers.delete(name)
        end
      end
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def guard_python_wiki_index_xml_builtins
    return unless python_wiki_index_xml_marked?

    anonymous = Principal.unscoped.where(type: 'AnonymousUser', lastname: 'Anonymous').
      limit(2).pluck(:id, :status)
    roles = Role.unscoped.where(builtin: Role::BUILTIN_ANONYMOUS).limit(2).pluck(:id)
    groups = Principal.unscoped.where(type: 'GroupAnonymous').limit(2).pluck(:id)
    return unless anonymous.length == 1 && anonymous.first.second == Principal::STATUS_ANONYMOUS &&
                  roles.length == 1 && groups.length == 1

    ids = [anonymous.first.first, roles.first, groups.first]
    return unless ids.all? {|id| id.instance_of?(Integer) && id.between?(1, 2**63 - 1)}
    return if Member.where(user_id: [ids.first, ids.third]).exists?

    @python_wiki_index_xml_builtins = ids
  end

  def python_wiki_index_marked?
    action_name == 'index' && request.get? &&
      request.path.match?(%r{\A/projects/(?![0-9]+/)[a-z0-9_-]{1,100}/wiki/index\.json\z}) &&
      request.headers['X-Redmine-Python-Wiki-Index-Preflight'].present?
  end

  def track_python_wiki_index_sql
    return yield unless python_wiki_index_marked?

    @python_wiki_index_sql_wrote = false
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      @python_wiki_index_sql_wrote = true unless /\ASELECT\b/i.match?(payload[:sql].to_s.lstrip)
    end
    begin
      yield
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def guard_python_wiki_index_builtins
    return unless python_wiki_index_marked?

    anonymous = Principal.unscoped.where(type: 'AnonymousUser', lastname: 'Anonymous').
      limit(2).pluck(:id, :status)
    roles = Role.unscoped.where(builtin: Role::BUILTIN_ANONYMOUS).limit(2).pluck(:id)
    groups = Principal.unscoped.where(type: 'GroupAnonymous').limit(2).pluck(:id)
    return unless anonymous.length == 1 && anonymous.first.second == Principal::STATUS_ANONYMOUS &&
                  roles.length == 1 && groups.length == 1

    ids = [anonymous.first.first, roles.first, groups.first]
    return unless ids.all? {|id| id.is_a?(Integer) && id.positive? && id <= 2**63 - 1}
    return if Member.where(user_id: [ids.first, ids.third]).exists?

    @python_wiki_index_builtins = ids
  end

  def python_wiki_index_xml_preflight?
    return false unless python_wiki_index_xml_marked?

    host = ENV['REDMINE_PYTHON_FRONT_WIKI_INDEX_XML_PUBLIC_HOST'].to_s
    return false unless host.match?(/\A[a-z0-9.-]+(?::[0-9]{1,5})?\z/i) &&
                        request.get_header('HTTP_HOST') == host &&
                        request.get_header('HTTP_X_FORWARDED_HOST') == host &&
                        request.get_header('HTTP_X_FORWARDED_PROTO') == 'https' &&
                        request.get_header('HTTP_X_FORWARDED_PORT') ==
                          (host.split(':', 2)[1] || '443') &&
                        request.base_url == "https://#{host}" &&
                        request.headers['Accept-Encoding'] == 'identity'

    peer = request.get_header('HTTP_X_FORWARDED_FOR').to_s
    return false unless peer.bytesize.between?(3, 45) && !peer.match?(/[\s,]/) &&
                        IPAddr.new(peer).to_s == peer
    return false unless request.env.keys.grep(/\AHTTP_X_REDMINE_PYTHON_/).sort == %w[
      HTTP_X_REDMINE_PYTHON_WIKI_INDEX_XML_PREFLIGHT
    ]
    return false unless @python_wiki_index_xml_session_before.is_a?(Hash) &&
                        request.session.to_hash == @python_wiki_index_xml_session_before

    guard = Redmine::ProjectWikiIndexXmlOwnerGuard
    method = guard.method(:current?)
    return false unless method.owner == guard.singleton_class &&
                        method.source_location&.first ==
                          Rails.root.join('lib/redmine/project_wiki_index_xml_owner_guard.rb').to_s &&
                        guard.current?(self)

    python_wiki_index_preflight?(xml: true)
  rescue ArgumentError
    false
  end

  def python_wiki_index_xml_text?(value)
    return false unless value.is_a?(String) && value.valid_encoding? && value.bytesize <= 4096

    value.each_codepoint.all? do |point|
      [9, 10, 13].include?(point) ||
        point.between?(32, 0xD7FF) && !point.between?(0x80, 0x9F) ||
        point.between?(0xE000, 0xFFFD) || point.between?(0x10000, 0x10FFFF)
    end
  end

  def python_wiki_index_preflight?(xml: false)
    flag_key, token_key, marker_header = if xml
                                           ['REDMINE_PYTHON_FRONT_WIKI_INDEX_XML_OWNER',
                                            'REDMINE_PYTHON_FRONT_WIKI_INDEX_XML_OWNER_TOKEN',
                                            'X-Redmine-Python-Wiki-Index-Xml-Preflight']
                                         else
                                           ['REDMINE_PYTHON_FRONT_WIKI_INDEX_OWNER',
                                            'REDMINE_PYTHON_FRONT_WIKI_INDEX_OWNER_TOKEN',
                                            'X-Redmine-Python-Wiki-Index-Preflight']
                                         end
    return false unless ENV[flag_key] == '1'

    token = ENV[token_key]
    marker = request.headers[marker_header]
    return false unless token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String)
    return false unless request.get? && (xml ? request.format.xml? : request.format.json?) &&
                        request.query_string.empty? &&
                        request.content_length.to_i.zero? &&
                        request.path == "/projects/#{@project.identifier}/wiki/index.#{xml ? 'xml' : 'json'}" &&
                        @project.identifier.match?(/\A(?![0-9]+\z)[a-z0-9_-]{1,100}\z/)
    return false if request.authorization.present? || request.headers['Proxy-Authorization'].present? ||
                    request.headers['Cookie'].present? || request.headers['X-Redmine-API-Key'].present? ||
                    request.headers['X-Redmine-Switch-User'].present? ||
                    request.headers['X-Auth-Request-User'].present? || request.headers['X-Remote-User'].present? ||
                    request.headers['Forwarded'].present?

    forwarded_headers = request.headers.env.keys.grep(/\AHTTP_X_FORWARDED_/)
    return false if (forwarded_headers - %w[HTTP_X_FORWARDED_FOR HTTP_X_FORWARDED_HOST
                                            HTTP_X_FORWARDED_PORT HTTP_X_FORWARDED_PROTO]).any?

    unsupported = %w[If-Match If-None-Match If-Modified-Since If-Unmodified-Since If-Range Range X-Redmine-Nometa]
    return false if unsupported.any? {|name| !request.headers[name].nil?}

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
    builtins = xml ? @python_wiki_index_xml_builtins : @python_wiki_index_builtins
    sql_wrote = xml ? @python_wiki_index_xml_sql_wrote : @python_wiki_index_sql_wrote
    return false unless builtins.is_a?(Array) && builtins.length == 3 && sql_wrote == false
    return false unless ActiveSupport::SecurityUtils.secure_compare(token, marker)
    return false unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    return false unless ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero?
    return false unless Setting.rest_api_enabled? && !Setting.login_required?
    return false unless Redmine::PluginLoader.directories.empty? && Redmine::Plugin.registered_plugins.empty?

    anonymous_id, role_id, group_id = builtins
    anonymous = User.current
    return false unless anonymous.instance_of?(AnonymousUser) && anonymous.id == anonymous_id &&
                        anonymous.status == Principal::STATUS_ANONYMOUS &&
                        anonymous.builtin_role.id == role_id

    role = Role.find_by(id: role_id, builtin: Role::BUILTIN_ANONYMOUS)
    return false unless role&.allowed_to?(:view_wiki_pages)
    return false unless anonymous.allowed_to?(:view_wiki_pages, @project)
    return false if Member.where(user_id: [anonymous_id, group_id]).exists?
    return false unless @project.instance_of?(Project) && @project.id.is_a?(Integer) &&
                        @project.id.positive? && @project.id <= 2**63 - 1 &&
                        @project.active? && @project.is_public? && @project.parent_id.nil? &&
                        @project.module_enabled?(:wiki)
    return false unless @wiki.instance_of?(Wiki) && @wiki.id.is_a?(Integer) &&
                        @wiki.id.positive? && @wiki.id <= 2**63 - 1 &&
                        @wiki.project_id == @project.id
    return false unless Wiki.where(project_id: @project.id).limit(2).pluck(:id) == [@wiki.id]
    return false unless EnabledModule.where(project_id: @project.id, name: 'wiki').limit(2).count == 1
    return false unless @pages.instance_of?(Array) && @pages.length <= 25

    ids = @pages.map(&:id)
    return false unless ids.uniq.length == ids.length &&
                        ids.all? {|id| id.is_a?(Integer) && id.positive? && id <= 2**63 - 1}
    return false unless WikiPage.where(wiki_id: @wiki.id).limit(26).pluck(:id).sort == ids.sort

    content_rows = WikiContent.where(page_id: ids).limit(26).pluck(:id, :page_id)
    return false unless content_rows.length == ids.length &&
                        content_rows.map(&:second).sort == ids.sort &&
                        content_rows.map(&:first).uniq.length == content_rows.length

    settings_rows = Setting.where(name: %w[rest_api_enabled login_required]).pluck(:name, :value)
    return false unless settings_rows.group_by(&:first).values.all? {|rows| rows.length == 1}

    settings = settings_rows.to_h
    return false unless settings['rest_api_enabled'] == '1' && settings.fetch('login_required', '0') == '0'

    size_sql = 'SELECT length(CAST(permissions AS BLOB)) FROM roles WHERE id = ?'
    raw_permission_bytes = ActiveRecord::Base.connection.select_value(
      ActiveRecord::Base.send(:sanitize_sql_array, [size_sql, role_id])
    )
    return false unless raw_permission_bytes.nil? ||
                        raw_permission_bytes.is_a?(Integer) && raw_permission_bytes <= PYTHON_WIKI_INDEX_ROLE_BYTES

    raw_permissions = ActiveRecord::Base.connection.select_value(
      ActiveRecord::Base.send(:sanitize_sql_array, ['SELECT permissions FROM roles WHERE id = ?', role_id])
    )
    return false unless raw_permissions.nil? || raw_permissions.is_a?(String) &&
                        raw_permissions.valid_encoding? && raw_permissions.bytesize <= PYTHON_WIKI_INDEX_ROLE_BYTES
    return false unless role.permissions_before_type_cast == raw_permissions && role.allowed_to?(:view_wiki_pages)

    fields = [@project.identifier, @project.name]
    return false unless fields.all? {|value| value.is_a?(String) && value.valid_encoding? && value.bytesize <= 4096}
    return false if xml && !fields.all? {|value| python_wiki_index_xml_text?(value)}

    values = ['wiki-index-v1', anonymous_id, role_id, group_id, raw_permissions,
              'rest_api_enabled=1', 'login_required=0', @project.id, @project.identifier,
              @project.name, @project.status, 1, @project.inherit_members? ? 1 : 0,
              @wiki.id, 'wiki_module=1', ids.length, *ids]
    page_by_id = @pages.index_by(&:id)
    @pages.each do |page|
      return false unless page.instance_of?(WikiPage) && page.wiki_id == @wiki.id

      rendered_project = page.project
      return false unless rendered_project.instance_of?(Project) &&
                          rendered_project.id == @project.id &&
                          rendered_project.name == @project.name &&
                          page.project_id == @project.id

      content = page.content_without_text
      return false unless content.instance_of?(WikiContent) && content.page_id == page.id &&
                          content.id == content_rows.find {|row| row.second == page.id}&.first &&
                          content.version.is_a?(Integer) && content.version.positive? &&
                          content.version <= 2**63 - 1 && page.version == content.version &&
                          page.updated_on == content.updated_on
      return false unless page.title.is_a?(String) && page.title.valid_encoding? &&
                          page.title.bytesize <= 4096
      return false if xml && !python_wiki_index_xml_text?(page.title)

      parent = page.parent_id.nil? ? nil : page_by_id[page.parent_id]
      rendered_parent = page.parent
      return false if page.parent_id && (!parent || parent == page || rendered_parent != parent)
      return false if page.parent_id.nil? && !rendered_parent.nil?
      return false if parent && rendered_parent.title != parent.title

      parent_title = rendered_parent&.title
      return false if xml && !parent_title.nil? && !python_wiki_index_xml_text?(parent_title)

      dates = [page.created_on, content.updated_on]
      return false unless dates.all? {|value| value.nil? || value.is_a?(Time) && value.usec.zero?}

      values.push(page.id, page.wiki_id, page.title, page.parent_id, parent_title,
                  content.id, content.version, *dates.map {|value| value&.utc&.iso8601})
    end
    values.push('anonymous_memberships=0', 'group_anonymous_memberships=0')
    return false if xml ? @python_wiki_index_xml_sql_wrote : @python_wiki_index_sql_wrote

    digest_input = values.map do |value|
      case value
      when Integer then "I#{value}:".b
      when String
        encoded = value.encode(Encoding::UTF_8).b
        "S#{encoded.bytesize}:".b + encoded
      when NilClass then 'N:'.b
      end
    end.join
    ids_header = ids.empty? ? '0' : ids.join(',')
    return false if ids_header.bytesize > 499

    header = xml ? 'X-Redmine-Python-Wiki-Index-Xml-' : 'X-Redmine-Python-Wiki-Index-'
    approval_headers = {
      "#{header}Preflight" => 'approved',
      "#{header}Project-ID" => @project.id.to_s,
      "#{header}Wiki-ID" => @wiki.id.to_s,
      "#{header}IDs" => ids_header,
      "#{header}Count" => ids.length.to_s,
      "#{header}Digest" => Digest::SHA256.hexdigest(digest_input)
    }
    approval_headers['Cache-Control'] = 'private, no-store' if xml
    @python_wiki_index_xml_approved = true if xml
    head :no_content, approval_headers
    true
  rescue ArgumentError, EncodingError, TypeError, ActiveRecord::ActiveRecordError
    false
  end

  def python_wiki_private_index_marked?
    action_name == 'index' && request.get? &&
      request.path.match?(%r{\A/projects/(?![0-9]+/)[a-z0-9_-]{1,100}/wiki/index\.json\z}) &&
      request.headers['X-Redmine-Python-Wiki-Private-Index-Preflight'].present?
  end

  def track_python_wiki_private_index_sql
    return yield unless python_wiki_private_index_marked?

    @python_wiki_private_index_sql_wrote = false
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      sql = payload[:sql].to_s.lstrip
      next if /\ASELECT\b/i.match?(sql) || /\APRAGMA\s+table_xinfo\([^;]*\)\s*\z/i.match?(sql)

      @python_wiki_private_index_sql_wrote = true
    end
    begin
      yield
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def python_wiki_private_index_project_ids(value, limit)
    return nil unless value.is_a?(String) && value.bytesize <= limit * 20 - 1
    return [] if value.empty?
    return nil unless value.match?(/\A[1-9][0-9]{0,18}(?:,[1-9][0-9]{0,18})*\z/)

    ids = value.split(',').map(&:to_i)
    return nil if ids.length > limit || ids.uniq.length != ids.length || ids.any? {|id| id > 2**63 - 1}

    ids
  end

  def python_wiki_private_index_project_usage_stable?(user, project)
    pref = user.pref
    return false unless pref.instance_of?(UserPreference) && pref.persisted? &&
                        pref.user_id == user.id && !pref.changed?

    raw_count = pref[:recently_used_projects]
    count = raw_count.nil? ? 3 : raw_count
    return false unless count.instance_of?(Integer) && count.between?(1, 25) &&
                        pref.recently_used_projects == count

    recent = python_wiki_private_index_project_ids(pref[:recently_used_project_ids], 25)
    return false unless recent && recent.any? && recent.length <= count && recent.first == project.id

    raw_bookmarks = pref[:bookmarked_project_ids]
    bookmarks = raw_bookmarks.nil? ? [] : python_wiki_private_index_project_ids(raw_bookmarks, 100)
    bookmarks && !bookmarks.include?(project.id)
  end

  def python_wiki_private_index_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_WIKI_PRIVATE_INDEX_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Wiki-Private-Index-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_WIKI_PRIVATE_INDEX_OWNER'] == '1'
    return false unless token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String)
    return false unless request.get? && request.format.json? && request.query_string.empty? &&
                        request.content_length.to_i.zero? &&
                        request.path == "/projects/#{@project.identifier}/wiki/index.json" &&
                        @project.identifier.match?(/\A(?![0-9]+\z)[a-z0-9_-]{1,100}\z/) &&
                        params[:project_id] == @project.identifier
    return false if request.headers['X-Redmine-API-Key'].blank?
    return false if request.authorization.present? || request.headers['Proxy-Authorization'].present? ||
                    request.headers['Cookie'].present? || request.headers['X-Redmine-Switch-User'].present? ||
                    request.headers['X-Auth-Request-User'].present? || request.headers['X-Remote-User'].present? ||
                    request.headers['Forwarded'].present?

    forwarded_headers = request.headers.env.keys.grep(/\AHTTP_X_FORWARDED_/)
    return false if (forwarded_headers - %w[HTTP_X_FORWARDED_FOR HTTP_X_FORWARDED_HOST
                                            HTTP_X_FORWARDED_PORT HTTP_X_FORWARDED_PROTO]).any?

    unsupported = %w[If-Match If-None-Match If-Modified-Since If-Unmodified-Since If-Range Range X-Redmine-Nometa]
    return false if unsupported.any? {|name| !request.headers[name].nil?}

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
    return false if @python_wiki_private_index_sql_wrote != false
    return false unless ActiveSupport::SecurityUtils.secure_compare(token, marker)
    return false unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    return false unless ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero?
    return false unless Setting.rest_api_enabled?
    return false unless Redmine::PluginLoader.directories.empty? && Redmine::Plugin.registered_plugins.empty?

    user = User.current
    return false unless user.instance_of?(User) && user.persisted? && user.active? && user.admin? &&
                        user.id.is_a?(Integer) && user.id.positive? && user.id <= 2**63 - 1 &&
                        User.where(id: user.id, type: 'User', status: Principal::STATUS_ACTIVE, admin: true).
                          limit(2).pluck(:id) == [user.id]
    return false unless user.allowed_to?(:view_wiki_pages, @project)
    return false unless @project.instance_of?(Project) && @project.id.is_a?(Integer) &&
                        @project.id.positive? && @project.id <= 2**63 - 1 &&
                        @project.active? && !@project.is_public? && @project.parent_id.nil? &&
                        @project.module_enabled?(:wiki)
    return false unless python_wiki_private_index_project_usage_stable?(user, @project)

    return false unless @wiki.instance_of?(Wiki) && @wiki.id.is_a?(Integer) &&
                        @wiki.id.positive? && @wiki.id <= 2**63 - 1 && @wiki.project_id == @project.id
    return false unless Wiki.where(project_id: @project.id).limit(2).pluck(:id) == [@wiki.id]
    return false unless EnabledModule.where(project_id: @project.id, name: 'wiki').limit(2).count == 1
    return false unless @pages.instance_of?(Array) && @pages.length <= 25

    ids = @pages.map(&:id)
    return false unless ids.uniq.length == ids.length &&
                        ids.all? {|id| id.is_a?(Integer) && id.positive? && id <= 2**63 - 1}
    return false unless WikiPage.where(wiki_id: @wiki.id).limit(26).pluck(:id).sort == ids.sort

    content_rows = WikiContent.where(page_id: ids).limit(26).pluck(:id, :page_id)
    return false unless content_rows.length == ids.length &&
                        content_rows.map(&:second).sort == ids.sort &&
                        content_rows.map(&:first).uniq.length == content_rows.length

    settings_rows = Setting.where(name: %w[rest_api_enabled login_required]).pluck(:name, :value)
    return false unless settings_rows.group_by(&:first).values.all? {|rows| rows.length == 1}

    settings = settings_rows.to_h
    login_required = settings.fetch('login_required', '0')
    return false unless settings['rest_api_enabled'] == '1' && %w[0 1].include?(login_required) &&
                        Setting.login_required? == (login_required == '1')

    fields = [@project.identifier, @project.name]
    return false unless fields.all? {|value| value.is_a?(String) && value.valid_encoding? && value.bytesize <= 4096}

    values = ['wiki-private-index-v1', user.id, user.type, user.status, 1,
              'rest_api_enabled=1', "login_required=#{login_required}", @project.id,
              @project.identifier, @project.name, @project.status, 0,
              @project.inherit_members? ? 1 : 0, @wiki.id, 'wiki_module=1', ids.length, *ids]
    page_by_id = @pages.index_by(&:id)
    @pages.each do |page|
      return false unless page.instance_of?(WikiPage) && page.wiki_id == @wiki.id

      rendered_project = page.project
      return false unless rendered_project.instance_of?(Project) &&
                          rendered_project.id == @project.id &&
                          rendered_project.name == @project.name &&
                          page.project_id == @project.id

      content = page.content_without_text
      return false unless content.instance_of?(WikiContent) && content.page_id == page.id &&
                          content.id == content_rows.find {|row| row.second == page.id}&.first &&
                          content.version.is_a?(Integer) && content.version.positive? &&
                          content.version <= 2**63 - 1 && page.version == content.version &&
                          page.updated_on == content.updated_on
      return false unless page.title.is_a?(String) && page.title.valid_encoding? &&
                          page.title.bytesize <= 4096

      parent = page.parent_id.nil? ? nil : page_by_id[page.parent_id]
      rendered_parent = page.parent
      return false if page.parent_id && (!parent || parent == page || rendered_parent != parent)
      return false if page.parent_id.nil? && !rendered_parent.nil?
      return false if parent && rendered_parent.title != parent.title

      parent_title = rendered_parent&.title
      dates = [page.created_on, content.updated_on]
      return false unless dates.all? {|value| value.nil? || value.is_a?(Time) && value.usec.zero?}

      values.push(page.id, page.wiki_id, page.title, page.parent_id, parent_title,
                  content.id, content.version, *dates.map {|value| value&.utc&.iso8601})
    end
    values.push('plugins=0')
    return false if @python_wiki_private_index_sql_wrote

    digest_input = values.map do |value|
      case value
      when Integer then "I#{value}:".b
      when String
        encoded = value.encode(Encoding::UTF_8).b
        "S#{encoded.bytesize}:".b + encoded
      when NilClass then 'N:'.b
      end
    end.join
    ids_header = ids.empty? ? '0' : ids.join(',')
    return false if ids_header.bytesize > 499

    head :no_content,
         'X-Redmine-Python-Wiki-Private-Index-Preflight' => 'approved',
         'X-Redmine-Python-Wiki-Private-Index-Admin-ID' => user.id.to_s,
         'X-Redmine-Python-Wiki-Private-Index-Project-ID' => @project.id.to_s,
         'X-Redmine-Python-Wiki-Private-Index-Wiki-ID' => @wiki.id.to_s,
         'X-Redmine-Python-Wiki-Private-Index-IDs' => ids_header,
         'X-Redmine-Python-Wiki-Private-Index-Count' => ids.length.to_s,
         'X-Redmine-Python-Wiki-Private-Index-Digest' => Digest::SHA256.hexdigest(digest_input)
    true
  rescue ArgumentError, EncodingError, TypeError, ActiveRecord::ActiveRecordError
    false
  end

  def python_wiki_detail_marked?
    action_name == 'show' && request.get? &&
      request.path.match?(%r{\A/projects/(?![0-9]+/)[a-z0-9_-]{1,100}/wiki/[A-Z][A-Za-z0-9_-]{0,99}\.json\z}) &&
      request.headers['X-Redmine-Python-Wiki-Detail-Preflight'].present?
  end

  def track_python_wiki_detail_sql
    return yield unless python_wiki_detail_marked?

    @python_wiki_detail_sql_wrote = false
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      @python_wiki_detail_sql_wrote = true unless /\ASELECT\b/i.match?(payload[:sql].to_s.lstrip)
    end
    begin
      yield
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def guard_python_wiki_detail_builtins
    return unless python_wiki_detail_marked?

    anonymous = Principal.unscoped.where(type: 'AnonymousUser', lastname: 'Anonymous').
      limit(2).pluck(:id, :status)
    roles = Role.unscoped.where(builtin: Role::BUILTIN_ANONYMOUS).limit(2).pluck(:id)
    groups = Principal.unscoped.where(type: 'GroupAnonymous').limit(2).pluck(:id)
    return unless anonymous.length == 1 && anonymous.first.second == Principal::STATUS_ANONYMOUS &&
                  roles.length == 1 && groups.length == 1

    ids = [anonymous.first.first, roles.first, groups.first]
    return unless ids.all? {|id| id.is_a?(Integer) && id.positive? && id <= 2**63 - 1}
    return if Member.where(user_id: [ids.first, ids.third]).exists?

    @python_wiki_detail_builtins = ids
  end

  def python_wiki_detail_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_WIKI_DETAIL_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Wiki-Detail-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_WIKI_DETAIL_OWNER'] == '1'
    return false unless token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String)
    return false unless request.get? && request.format.json? && request.query_string.empty? &&
                        request.content_length.to_i.zero? && params[:version].nil? &&
                        request.path == "/projects/#{@project.identifier}/wiki/#{@page.title}.json" &&
                        @project.identifier.match?(/\A(?![0-9]+\z)[a-z0-9_-]{1,100}\z/) &&
                        @page.title.match?(/\A[A-Z][A-Za-z0-9_-]{0,99}\z/)
    return false if request.authorization.present? || request.headers['Proxy-Authorization'].present? ||
                    request.headers['Cookie'].present? || request.headers['X-Redmine-API-Key'].present? ||
                    request.headers['X-Redmine-Switch-User'].present? ||
                    request.headers['X-Auth-Request-User'].present? || request.headers['X-Remote-User'].present? ||
                    request.headers['Forwarded'].present?

    forwarded_headers = request.headers.env.keys.grep(/\AHTTP_X_FORWARDED_/)
    return false if (forwarded_headers - %w[HTTP_X_FORWARDED_FOR HTTP_X_FORWARDED_HOST
                                            HTTP_X_FORWARDED_PORT HTTP_X_FORWARDED_PROTO]).any?

    unsupported = %w[If-Match If-None-Match If-Modified-Since If-Unmodified-Since If-Range Range X-Redmine-Nometa]
    return false if unsupported.any? {|name| !request.headers[name].nil?}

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
    return false unless @python_wiki_detail_builtins.is_a?(Array) &&
                        @python_wiki_detail_builtins.length == 3 && @python_wiki_detail_sql_wrote == false
    return false unless ActiveSupport::SecurityUtils.secure_compare(token, marker)
    return false unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    return false unless ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero?
    return false unless Setting.rest_api_enabled? && !Setting.login_required? &&
                        Setting.user_format == :firstname_lastname
    return false unless Redmine::PluginLoader.directories.empty? && Redmine::Plugin.registered_plugins.empty?
    return false unless Redmine::Hook.hook_listeners(:controller_wiki_show_before_render).empty?

    anonymous_id, role_id, group_id = @python_wiki_detail_builtins
    anonymous = User.current
    return false unless anonymous.instance_of?(AnonymousUser) && anonymous.id == anonymous_id &&
                        anonymous.status == Principal::STATUS_ANONYMOUS &&
                        anonymous.builtin_role.id == role_id

    role = Role.find_by(id: role_id, builtin: Role::BUILTIN_ANONYMOUS)
    return false unless role&.allowed_to?(:view_wiki_pages)
    return false unless anonymous.allowed_to?(:view_wiki_pages, @project)
    return false if Member.where(user_id: [anonymous_id, group_id]).exists?
    return false unless @project.instance_of?(Project) && @project.id.is_a?(Integer) &&
                        @project.id.positive? && @project.id <= 2**63 - 1 &&
                        @project.active? && @project.is_public? && @project.parent_id.nil? &&
                        @project.module_enabled?(:wiki)
    return false unless @wiki.instance_of?(Wiki) && @wiki.id.is_a?(Integer) &&
                        @wiki.id.positive? && @wiki.id <= 2**63 - 1 &&
                        @wiki.project_id == @project.id
    return false unless Wiki.where(project_id: @project.id).limit(2).pluck(:id) == [@wiki.id]
    return false unless EnabledModule.where(project_id: @project.id, name: 'wiki').limit(2).count == 1
    return false unless @page.instance_of?(WikiPage) && @page.persisted? &&
                        @page.id.is_a?(Integer) && @page.id.positive? && @page.id <= 2**63 - 1 &&
                        @page.wiki_id == @wiki.id && !@wiki.page_found_with_redirect? &&
                        params[:id] == @page.title
    return false unless WikiPage.where(wiki_id: @wiki.id).
                        where('LOWER(title) = LOWER(?)', @page.title).limit(2).pluck(:id) == [@page.id]
    return false unless @content.instance_of?(WikiContent) && @content.persisted? &&
                        @content.id.is_a?(Integer) && @content.id.positive? &&
                        @content.id <= 2**63 - 1 && @content.page_id == @page.id &&
                        @page.content == @content &&
                        WikiContent.where(page_id: @page.id).limit(2).pluck(:id) == [@content.id]

    rendered_project = @page.project
    return false unless rendered_project.instance_of?(Project) &&
                        rendered_project.id == @project.id &&
                        rendered_project.name == @project.name &&
                        @page.project_id == @project.id

    parent = @page.parent
    if @page.parent_id
      return false unless parent.instance_of?(WikiPage) && parent.id == @page.parent_id &&
                          parent.wiki_id == @wiki.id && parent.id != @page.id &&
                          WikiPage.where(id: parent.id, wiki_id: @wiki.id).limit(2).pluck(:title) == [parent.title]
    else
      return false unless parent.nil?
    end

    settings_rows = Setting.where(name: %w[rest_api_enabled login_required user_format]).pluck(:name, :value)
    return false unless settings_rows.group_by(&:first).values.all? {|rows| rows.length == 1}

    settings = settings_rows.to_h
    return false unless settings['rest_api_enabled'] == '1' &&
                        settings.fetch('login_required', '0') == '0' && !settings.key?('user_format')

    size_sql = 'SELECT length(CAST(permissions AS BLOB)) FROM roles WHERE id = ?'
    raw_permission_bytes = ActiveRecord::Base.connection.select_value(
      ActiveRecord::Base.send(:sanitize_sql_array, [size_sql, role_id])
    )
    return false unless raw_permission_bytes.nil? ||
                        raw_permission_bytes.is_a?(Integer) && raw_permission_bytes <= PYTHON_WIKI_DETAIL_ROLE_BYTES

    raw_permissions = ActiveRecord::Base.connection.select_value(
      ActiveRecord::Base.send(:sanitize_sql_array, ['SELECT permissions FROM roles WHERE id = ?', role_id])
    )
    return false unless raw_permissions.nil? || raw_permissions.is_a?(String) &&
                        raw_permissions.valid_encoding? && raw_permissions.bytesize <= PYTHON_WIKI_DETAIL_ROLE_BYTES
    return false unless role.permissions_before_type_cast == raw_permissions && role.allowed_to?(:view_wiki_pages)

    strings = [@project.identifier, @project.name, @page.title, parent&.title, @content.comments]
    return false unless strings.all? {|value| value.nil? || value.is_a?(String) && value.valid_encoding? && value.bytesize <= 4096}
    return false unless @content.text.is_a?(String) && @content.text.valid_encoding? &&
                        @content.text.bytesize <= PYTHON_WIKI_DETAIL_TEXT_BYTES &&
                        @content.version.is_a?(Integer) && @content.version.positive? &&
                        @content.version <= 2**63 - 1

    author = @content.author_id.nil? ? nil : @content.author
    author_id = author&.id
    author_name = nil
    if @content.author_id
      return false unless author.instance_of?(User) && author_id == @content.author_id &&
                          author_id.is_a?(Integer) && author_id.positive? && author_id <= 2**63 - 1

      names = [author.firstname, author.lastname, author.name]
      return false unless names.all? {|value| value.is_a?(String) && value.valid_encoding? && value.bytesize <= 4096}
      return false unless author.name == "#{author.firstname} #{author.lastname}"
      return false unless User.where(id: author_id, type: 'User').limit(2).pluck(:firstname, :lastname) ==
                          [[author.firstname, author.lastname]]

      author_name = author.name
    end

    dates = [@page.created_on, @content.updated_on]
    return false unless dates.all? {|value| value.nil? || value.is_a?(Time) && value.usec.zero?}
    return false if @python_wiki_detail_sql_wrote

    values = ['wiki-detail-v1', anonymous_id, role_id, group_id, raw_permissions,
              'rest_api_enabled=1', 'login_required=0', 'user_format=default',
              @project.id, @project.identifier, @project.name, @project.status, 1,
              @project.inherit_members? ? 1 : 0, @wiki.id, 'wiki_module=1',
              @page.id, @page.wiki_id, @page.title, @page.parent_id, parent&.title,
              dates.first&.utc&.iso8601, @content.id, @content.page_id, @content.text,
              @content.version, @content.author_id, @content.comments,
              dates.second&.utc&.iso8601, author_id, author&.firstname,
              author&.lastname, author_name, 'anonymous_memberships=0',
              'group_anonymous_memberships=0', 'wiki_show_hooks=0']
    digest_input = values.map do |value|
      case value
      when Integer then "I#{value}:".b
      when String
        encoded = value.encode(Encoding::UTF_8).b
        "S#{encoded.bytesize}:".b + encoded
      when NilClass then 'N:'.b
      end
    end.join

    head :no_content,
         'X-Redmine-Python-Wiki-Detail-Preflight' => 'approved',
         'X-Redmine-Python-Wiki-Detail-Project-ID' => @project.id.to_s,
         'X-Redmine-Python-Wiki-Detail-Wiki-ID' => @wiki.id.to_s,
         'X-Redmine-Python-Wiki-Detail-Page-ID' => @page.id.to_s,
         'X-Redmine-Python-Wiki-Detail-Content-ID' => @content.id.to_s,
         'X-Redmine-Python-Wiki-Detail-Author-ID' => (author_id || 0).to_s,
         'X-Redmine-Python-Wiki-Detail-Digest' => Digest::SHA256.hexdigest(digest_input)
    true
  rescue ArgumentError, EncodingError, TypeError, ActiveRecord::ActiveRecordError
    false
  end

  def python_wiki_revision_marked?
    action_name == 'show' && request.get? &&
      request.path.match?(%r{\A/projects/(?![0-9]+/)[a-z0-9_-]{1,100}/wiki/[A-Z][A-Za-z0-9_-]{0,99}/[1-9][0-9]{0,18}\.json\z}) &&
      request.headers['X-Redmine-Python-Wiki-Revision-Preflight'].present?
  end

  def track_python_wiki_revision_sql
    return yield unless python_wiki_revision_marked?

    @python_wiki_revision_sql_wrote = false
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      sql = payload[:sql].to_s.lstrip
      next if /\ASELECT\b/i.match?(sql) || /\APRAGMA\s+table_xinfo\([^;]*\)\s*\z/i.match?(sql)

      @python_wiki_revision_sql_wrote = true
    end
    begin
      yield
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def guard_python_wiki_revision_builtins
    return unless python_wiki_revision_marked?

    anonymous = Principal.unscoped.where(type: 'AnonymousUser', lastname: 'Anonymous').
      limit(2).pluck(:id, :status)
    roles = Role.unscoped.where(builtin: Role::BUILTIN_ANONYMOUS).limit(2).pluck(:id)
    groups = Principal.unscoped.where(type: 'GroupAnonymous').limit(2).pluck(:id)
    return unless anonymous.length == 1 && anonymous.first.second == Principal::STATUS_ANONYMOUS &&
                  roles.length == 1 && groups.length == 1

    ids = [anonymous.first.first, roles.first, groups.first]
    return unless ids.all? {|id| id.is_a?(Integer) && id.positive? && id <= 2**63 - 1}
    return if Member.where(user_id: [ids.first, ids.third]).exists?

    @python_wiki_revision_builtins = ids
  end

  def python_wiki_revision_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_WIKI_REVISION_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Wiki-Revision-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_WIKI_REVISION_OWNER'] == '1'
    return false unless token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String)
    return false unless request.get? && request.format.json? && request.query_string.empty? &&
                        request.content_length.to_i.zero? &&
                        params[:version].is_a?(String) && params[:version].match?(/\A[1-9][0-9]{0,18}\z/) &&
                        params[:version].to_i <= 2**63 - 1 &&
                        request.path == "/projects/#{@project.identifier}/wiki/#{@page.title}/#{params[:version]}.json" &&
                        @project.identifier.match?(/\A(?![0-9]+\z)[a-z0-9_-]{1,100}\z/) &&
                        @page.title.match?(/\A[A-Z][A-Za-z0-9_-]{0,99}\z/) && params[:id] == @page.title
    return false if request.authorization.present? || request.headers['Proxy-Authorization'].present? ||
                    request.headers['Cookie'].present? || request.headers['X-Redmine-API-Key'].present? ||
                    request.headers['X-Redmine-Switch-User'].present? ||
                    request.headers['X-Auth-Request-User'].present? || request.headers['X-Remote-User'].present? ||
                    request.headers['Forwarded'].present?

    forwarded_headers = request.headers.env.keys.grep(/\AHTTP_X_FORWARDED_/)
    return false if (forwarded_headers - %w[HTTP_X_FORWARDED_FOR HTTP_X_FORWARDED_HOST
                                            HTTP_X_FORWARDED_PORT HTTP_X_FORWARDED_PROTO]).any?

    unsupported = %w[If-Match If-None-Match If-Modified-Since If-Unmodified-Since If-Range Range X-Redmine-Nometa]
    return false if unsupported.any? {|name| !request.headers[name].nil?}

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
    return false unless @python_wiki_revision_builtins.is_a?(Array) &&
                        @python_wiki_revision_builtins.length == 3 && @python_wiki_revision_sql_wrote == false
    return false unless ActiveSupport::SecurityUtils.secure_compare(token, marker)
    return false unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    return false unless ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero?
    return false unless Setting.rest_api_enabled? && !Setting.login_required? &&
                        Setting.user_format == :firstname_lastname
    return false unless Redmine::PluginLoader.directories.empty? && Redmine::Plugin.registered_plugins.empty?
    return false unless Redmine::Hook.hook_listeners(:controller_wiki_show_before_render).empty?

    anonymous_id, role_id, group_id = @python_wiki_revision_builtins
    anonymous = User.current
    return false unless anonymous.instance_of?(AnonymousUser) && anonymous.id == anonymous_id &&
                        anonymous.status == Principal::STATUS_ANONYMOUS &&
                        anonymous.builtin_role.id == role_id

    role = Role.find_by(id: role_id, builtin: Role::BUILTIN_ANONYMOUS)
    return false unless role&.allowed_to?(:view_wiki_pages) && role.allowed_to?(:view_wiki_edits)
    return false unless anonymous.allowed_to?(:view_wiki_pages, @project) &&
                        anonymous.allowed_to?(:view_wiki_edits, @project)
    return false if Member.where(user_id: [anonymous_id, group_id]).exists?
    return false unless @project.instance_of?(Project) && @project.id.is_a?(Integer) &&
                        @project.id.positive? && @project.id <= 2**63 - 1 &&
                        @project.active? && @project.is_public? && @project.parent_id.nil? &&
                        @project.module_enabled?(:wiki)
    return false unless @wiki.instance_of?(Wiki) && @wiki.id.is_a?(Integer) &&
                        @wiki.id.positive? && @wiki.id <= 2**63 - 1 && @wiki.project_id == @project.id
    return false unless Wiki.where(project_id: @project.id).limit(2).pluck(:id) == [@wiki.id]
    return false unless EnabledModule.where(project_id: @project.id, name: 'wiki').limit(2).count == 1
    return false unless @page.instance_of?(WikiPage) && @page.persisted? &&
                        @page.id.is_a?(Integer) && @page.id.positive? && @page.id <= 2**63 - 1 &&
                        @page.wiki_id == @wiki.id && !@wiki.page_found_with_redirect?
    return false unless WikiPage.where(wiki_id: @wiki.id).
                        where('LOWER(title) = LOWER(?)', @page.title).limit(2).pluck(:id) == [@page.id]
    return false unless @content.instance_of?(WikiContentVersion) && @content.persisted? &&
                        @content.id.is_a?(Integer) && @content.id.positive? && @content.id <= 2**63 - 1 &&
                        @content.page_id == @page.id && @content.version == params[:version].to_i

    current = @page.content
    return false unless current.instance_of?(WikiContent) && current.persisted? &&
                        current.id.is_a?(Integer) && current.id.positive? && current.id <= 2**63 - 1 &&
                        current.page_id == @page.id && current.version.is_a?(Integer) &&
                        current.version.positive? && current.version <= 2**63 - 1 &&
                        @content.version < current.version && @content.wiki_content_id == current.id &&
                        WikiContent.where(page_id: @page.id).limit(2).pluck(:id) == [current.id]

    revision_rows = WikiContentVersion.where(wiki_content_id: current.id, version: @content.version).
      limit(2).pluck(:id, :page_id)
    return false unless revision_rows == [[@content.id, @page.id]]

    rendered_project = @page.project
    return false unless rendered_project.instance_of?(Project) &&
                        rendered_project.id == @project.id && rendered_project.name == @project.name &&
                        @page.project_id == @project.id

    parent = @page.parent
    if @page.parent_id
      return false unless parent.instance_of?(WikiPage) && parent.id == @page.parent_id &&
                          parent.wiki_id == @wiki.id && parent.id != @page.id &&
                          WikiPage.where(id: parent.id, wiki_id: @wiki.id).limit(2).pluck(:title) == [parent.title]
    else
      return false unless parent.nil?
    end

    settings_rows = Setting.where(name: %w[rest_api_enabled login_required user_format]).pluck(:name, :value)
    return false unless settings_rows.group_by(&:first).values.all? {|rows| rows.length == 1}

    settings = settings_rows.to_h
    return false unless settings['rest_api_enabled'] == '1' &&
                        settings.fetch('login_required', '0') == '0' && !settings.key?('user_format')

    size_sql = 'SELECT length(CAST(permissions AS BLOB)) FROM roles WHERE id = ?'
    raw_permission_bytes = ActiveRecord::Base.connection.select_value(
      ActiveRecord::Base.send(:sanitize_sql_array, [size_sql, role_id])
    )
    return false unless raw_permission_bytes.nil? ||
                        raw_permission_bytes.is_a?(Integer) && raw_permission_bytes <= PYTHON_WIKI_REVISION_ROLE_BYTES

    raw_permissions = ActiveRecord::Base.connection.select_value(
      ActiveRecord::Base.send(:sanitize_sql_array, ['SELECT permissions FROM roles WHERE id = ?', role_id])
    )
    return false unless raw_permissions.nil? || raw_permissions.is_a?(String) &&
                        raw_permissions.valid_encoding? && raw_permissions.bytesize <= PYTHON_WIKI_REVISION_ROLE_BYTES
    return false unless role.permissions_before_type_cast == raw_permissions &&
                        role.allowed_to?(:view_wiki_pages) && role.allowed_to?(:view_wiki_edits)

    strings = [@project.identifier, @project.name, @page.title, parent&.title, @content.comments]
    return false unless strings.all? {|value| value.nil? || value.is_a?(String) && value.valid_encoding? && value.bytesize <= 4096}
    return false unless @content.compression == '' && @content.data.is_a?(String) &&
                        @content.data.bytesize <= PYTHON_WIKI_REVISION_DATA_BYTES &&
                        @content.text.is_a?(String) && @content.text.valid_encoding? &&
                        @content.text.bytesize <= PYTHON_WIKI_REVISION_DATA_BYTES &&
                        @content.text.b == @content.data.b &&
                        @content.version.is_a?(Integer) && @content.version.positive? &&
                        @content.version <= 2**63 - 1

    author = @content.author_id.nil? ? nil : @content.author
    author_id = author&.id
    author_name = nil
    if @content.author_id
      return false unless author.instance_of?(User) && author_id == @content.author_id &&
                          author_id.is_a?(Integer) && author_id.positive? && author_id <= 2**63 - 1

      names = [author.firstname, author.lastname, author.name]
      return false unless names.all? {|value| value.is_a?(String) && value.valid_encoding? && value.bytesize <= 4096}
      return false unless author.name == "#{author.firstname} #{author.lastname}"
      return false unless User.where(id: author_id, type: 'User').limit(2).pluck(:firstname, :lastname) ==
                          [[author.firstname, author.lastname]]

      author_name = author.name
    end

    dates = [@page.created_on, @content.updated_on]
    return false unless dates.all? {|value| value.nil? || value.is_a?(Time) && value.usec.zero?}
    return false if @python_wiki_revision_sql_wrote

    values = ['wiki-revision-v1', anonymous_id, role_id, group_id, raw_permissions,
              'rest_api_enabled=1', 'login_required=0', 'user_format=default',
              @project.id, @project.identifier, @project.name, @project.status, 1,
              @project.inherit_members? ? 1 : 0, @wiki.id, 'wiki_module=1',
              @page.id, @page.wiki_id, @page.title, @page.parent_id, parent&.title,
              dates.first&.utc&.iso8601, current.id, current.page_id, current.version,
              @content.id, @content.wiki_content_id, @content.page_id, @content.version,
              @content.data.dup.force_encoding(Encoding::UTF_8), @content.compression,
              @content.author_id, @content.comments, dates.second&.utc&.iso8601,
              author_id, author&.firstname, author&.lastname, author_name,
              'anonymous_memberships=0', 'group_anonymous_memberships=0', 'wiki_show_hooks=0']
    digest_input = values.map do |value|
      case value
      when Integer then "I#{value}:".b
      when String
        encoded = value.encode(Encoding::UTF_8).b
        "S#{encoded.bytesize}:".b + encoded
      when NilClass then 'N:'.b
      end
    end.join

    head :no_content,
         'X-Redmine-Python-Wiki-Revision-Preflight' => 'approved',
         'X-Redmine-Python-Wiki-Revision-Project-ID' => @project.id.to_s,
         'X-Redmine-Python-Wiki-Revision-Wiki-ID' => @wiki.id.to_s,
         'X-Redmine-Python-Wiki-Revision-Page-ID' => @page.id.to_s,
         'X-Redmine-Python-Wiki-Revision-Content-ID' => current.id.to_s,
         'X-Redmine-Python-Wiki-Revision-Row-ID' => @content.id.to_s,
         'X-Redmine-Python-Wiki-Revision-Version' => @content.version.to_s,
         'X-Redmine-Python-Wiki-Revision-Author-ID' => (author_id || 0).to_s,
         'X-Redmine-Python-Wiki-Revision-Digest' => Digest::SHA256.hexdigest(digest_input)
    true
  rescue ArgumentError, EncodingError, TypeError, ActiveRecord::ActiveRecordError
    false
  end

  def find_wiki
    @project = Project.find(params[:project_id])
    @wiki = @project.wiki
    render_404 unless @wiki
  rescue ActiveRecord::RecordNotFound
    render_404
  end

  # Finds the requested page or a new page if it doesn't exist
  def find_existing_or_new_page
    @page = @wiki.find_or_new_page(params[:id])
    if @wiki.page_found_with_redirect?
      redirect_to_page @page
    end
  end

  # Finds the requested page and returns a 404 error if it doesn't exist
  def find_existing_page
    @page = @wiki.find_page(params[:id])
    if @page.nil?
      render_404
      return
    end
    if @wiki.page_found_with_redirect?
      redirect_to_page @page
    end
  end

  def redirect_to_page(page)
    if page.project && page.project.visible?
      redirect_to :action => action_name, :project_id => page.project, :id => page.title
    else
      render_404
    end
  end

  # Returns true if the current user is allowed to edit the page, otherwise false
  def editable?(page = @page)
    page.editable_by?(User.current)
  end

  # Returns the default content of a new wiki page
  def initial_page_content(page)
    helper = Redmine::WikiFormatting.helper_for(Setting.text_formatting)
    extend helper unless self.instance_of?(helper)
    helper.instance_method(:initial_page_content).bind_call(self, page)
  end

  def load_pages_for_index
    @pages = @wiki.pages.with_updated_on.
                includes(:wiki => :project).
                includes(:parent).
                to_a
  end

  def wiki_pages_to_zip(pages)
    Zip.unicode_names = true
    archived_file_names = []
    buffer = Zip::OutputStream.write_buffer do |zos|
      pages.each do |page|
        filename = archived_wiki_page_filename(page, archived_file_names)
        entry = Zip::Entry.new('', filename)
        if page.updated_on.present?
          local_time = User.current.convert_time_to_user_timezone(page.updated_on)
          # DOS timestamp stores user's displayed local time
          entry.time = Zip::DOSTime.new(
            local_time.year, local_time.month, local_time.day,
            local_time.hour, local_time.min, local_time.sec
          )
          # UT extra field stores time in UTC
          entry.extra[:universaltime].mtime = local_time.utc
        end
        zos.put_next_entry(entry)
        zos << page.content.text.to_s
      end
    end
    buffer.string
  ensure
    buffer&.close
  end

  def archived_wiki_page_filename(page, archived_file_names)
    extension = '.txt'
    # Keep this character set aligned with Attachment#sanitize_filename.
    # Unlike attachments, do not drop path-like components from wiki titles.
    sanitized_title = page.title.tr('\\', '_').gsub(/[\/?%*:|"'<>\n\r\x00]+/, '_')
    filename = "#{sanitized_title}#{extension}"
    dup_count = 0

    while archived_file_names.include?(filename)
      dup_count += 1
      filename = "#{sanitized_title}(#{dup_count})#{extension}"
    end

    archived_file_names << filename
    filename
  end
end
