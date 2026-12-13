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
require 'redmine/attachment_metadata_owner_guard'

class AttachmentsController < ApplicationController
  include ActionView::Helpers::NumberHelper

  PYTHON_ATTACHMENT_METADATA_FILES = {
    'app/controllers/application_controller.rb' => 'fac0335e0a8c9f9d282d11d23f89c7335ba4e9a87348c012ed33a3276996bbd7',
    'app/views/attachments/show.api.rsb' => '859cf5cec59da79ffe63b33b78c1486b636bc8570acec5b4d6b7fb0ca6326e82',
    'app/helpers/attachments_helper.rb' => 'efe0195094bf223c05c8c50f4e8723b6f60d1dccf6944f253b93ec44b58ebdbb',
    'app/models/attachment.rb' => '165c4b3e946fecc49948394c4265a0615494b7cc27dace34f10da2b05a9c39fe',
    'app/models/project.rb' => '0a75d07b23a91abe8b32ef12c0cd2e02be62b5b1defb150e383161913120441d',
    'app/models/user.rb' => '5d5d7c2a8d25421392107007c4daca50f88ff43c6b2d824aef60096f7c70cef1',
    'app/models/anonymous_user.rb' => '59ff50ff55861ffb4be7c55947050ae54aba30bdb8a23f7967f8d3e71af7c24d',
    'app/models/role.rb' => '2318e1f369678c93da97794fd71cfc4caf6ff17931806603d87b0da51b4510cb',
    'app/models/setting.rb' => 'e63d0bd1c8a9f7631018d52219583e340435c5689494a901d9f16c4ad13e04f2',
    'app/models/enabled_module.rb' => '44251488b8dff9c0ed134116a344c14dfdfd0f142c5c67d84646743549365092',
    'app/models/version.rb' => '6b636b84a82447434b3b5ec149eefa08a774c6a1973d1f2ffbeb6656131177bf',
    'config/routes.rb' => '345f9869e4307b5766cd63e8c71b2b2c7f2c317ba04e9c81e557432478a85709',
    'lib/redmine/views/builders/structure.rb' => '33fd36e7993d53b0adff93b1c65790befeb625bfbe372a79adb75499bb88981b',
    'lib/redmine/views/builders/json.rb' => '119d4369ff99807077bc78684be8270d61d88e10ae302405a5697f8a7dee5fd9',
    'lib/plugins/acts_as_attachable/lib/acts_as_attachable.rb' => 'f6374b5add51975cd72f15c62397baad3264f797cd225c7ec96890923ea5654f',
    'lib/redmine/hook/view_listener.rb' => 'ab6edc6ebe80e3b377bb5c7688fa494d7bdc70bbd931a7bd01d9404c16409a1a',
    'lib/redmine/sudo_mode.rb' => '67b387c23c01b5f9b38eb34a797c66334c4a068bd3c595a34bb4ad0da83a2b21',
    'lib/redmine/plugin_compatibility/mega_calendar_issue_guard.rb' => 'a0a6d4e8cd26fe4df2844045dc7c70227967153f0e7a0cdae74b30803815f0e5'
  }.freeze

  prepend_around_action :track_python_attachment_metadata_sql, :only => :show

  before_action :find_attachment, :only => [:show, :download, :thumbnail, :update, :destroy]
  before_action :find_container, :only => [:edit_all, :update_all, :download_all]
  before_action :find_downloadable_attachments, :only => :download_all
  before_action :find_editable_attachments, :only => [:edit_all, :update_all]
  before_action :file_readable, :read_authorize, :only => [:show, :download, :thumbnail]
  before_action :update_authorize, :only => :update
  before_action :delete_authorize, :only => :destroy
  before_action :authorize_global, :only => :upload

  # Disable check for same origin requests for JS files, i.e. attachments with
  # MIME type text/javascript.
  skip_after_action :verify_same_origin_request, :only => :download

  accept_api_auth :show, :download, :thumbnail, :upload, :update, :destroy

  def show
    return if python_attachment_metadata_preflight?

    respond_to do |format|
      format.html do
        if @attachment.container.respond_to?(:attachments)
          @attachments = @attachment.container.attachments.to_a
          if index = @attachments.index(@attachment)
            @paginator = Redmine::Pagination::Paginator.new(
              @attachments.size, 1, index+1
            )
          end
        end
        if @attachment.is_diff?
          @diff = File.read(@attachment.diskfile, :mode => "rb")
          @diff_type = params[:type] || User.current.pref[:diff_type] || 'inline'
          @diff_type = 'inline' unless %w(inline sbs).include?(@diff_type)
          # Save diff type as user preference
          if User.current.logged? && @diff_type != User.current.pref[:diff_type]
            User.current.pref[:diff_type] = @diff_type
            User.current.preference.save
          end
          render :action => 'diff'
        elsif @attachment.is_image?
          render :action => 'image'
        elsif @attachment.is_pdf?
          render :action => 'pdf'
        elsif @attachment.is_text? && @attachment.filesize <= Setting.file_max_size_displayed.to_i.kilobyte
          @content = File.read(@attachment.diskfile, :mode => "rb")
          render :action => 'file'
        elsif @content = @attachment.markdownized_preview_content
          render :action => 'markdownized'
        else
          render :action => 'other'
        end
      end
      format.api
    end
  end

  def download
    if @attachment.container.is_a?(Version) || @attachment.container.is_a?(Project)
      @attachment.increment_download
    end

    if stale?(:etag => @attachment.digest, :template => false)
      # images are sent inline
      send_file @attachment.diskfile, :filename => filename_for_content_disposition(@attachment.filename),
                                      :type => detect_content_type(@attachment),
                                      :disposition => disposition(@attachment)
    end
  end

  def thumbnail
    if (tbnail = @attachment.thumbnail(:size => params[:size]))
      if stale?(:etag => tbnail, :template => false)
        send_file(
          tbnail,
          :filename => filename_for_content_disposition(@attachment.filename),
          :type => detect_content_type(@attachment, true),
          :disposition => 'attachment')
      end
    else
      # No thumbnail for the attachment or thumbnail could not be created
      head :not_found
    end
  end

  def upload
    # Make sure that API users get used to set this content type
    # as it won't trigger Rails' automatic parsing of the request body for parameters
    unless request.media_type == 'application/octet-stream'
      head :not_acceptable
      return
    end

    @attachment = Attachment.new(:file => raw_request_body)
    @attachment.author = User.current
    @attachment.filename = params[:filename].presence || Redmine::Utils.random_hex(16)
    @attachment.content_type = params[:content_type].presence
    saved = @attachment.save

    respond_to do |format|
      format.js
      format.api do
        if saved
          render :action => 'upload', :status => :created
        else
          render_validation_errors(@attachment)
        end
      end
    end
  end

  # Edit all the attachments of a container
  def edit_all
  end

  # Update all the attachments of a container
  def update_all
    if Attachment.update_attachments(@attachments, update_all_params)
      redirect_back_or_default home_path
      return
    end
    render :action => 'edit_all'
  end

  def download_all
    zip_data = Attachment.archive_attachments(@attachments)
    if zip_data
      file_name = "#{@container.class.to_s.downcase}-#{@container.id}-attachments.zip"
      send_data(
        zip_data,
        :type => Redmine::MimeType.of(file_name),
        :filename => file_name
      )
    else
      render_404
    end
  end

  def update
    @attachment.safe_attributes = params[:attachment]
    saved = @attachment.save

    respond_to do |format|
      format.api do
        if saved
          render_api_ok
        else
          render_validation_errors(@attachment)
        end
      end
    end
  end

  def destroy
    if @attachment.container.respond_to?(:init_journal)
      @attachment.container.init_journal(User.current)
    end
    if @attachment.container
      # Make sure association callbacks are called
      @attachment.container.attachments.delete(@attachment)
    else
      @attachment.destroy
    end

    respond_to do |format|
      format.html {redirect_to_referer_or project_path(@project)}
      format.js
      format.api {render_api_ok}
    end
  end

  # Returns the menu item that should be selected when viewing an attachment
  def current_menu_item
    container = @attachment.try(:container) || @container

    if container
      case container
      when WikiPage
        :wiki
      when Message
        :boards
      when Project, Version
        :files
      else
        container.class.name.pluralize.downcase.to_sym
      end
    end
  end

  private

  def python_attachment_metadata_candidate_request?
    token = ENV['REDMINE_PYTHON_FRONT_ATTACHMENT_METADATA_CERTIFY_TOKEN']
    marker = request.headers['X-Redmine-Python-Attachment-Metadata-Preflight']
    id = params[:id]
    return false unless ENV['REDMINE_PYTHON_FRONT_ATTACHMENT_METADATA_CERTIFY'] == '1' &&
                        token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String) &&
                        ActiveSupport::SecurityUtils.secure_compare(token, marker) &&
                        id.is_a?(String) && id.match?(/\A[1-9][0-9]{0,18}\z/) &&
                        id.to_i <= 2**63 - 1 && request.get? &&
                        request.path == "/attachments/#{id}.json" && request.format.json? &&
                        request.query_string.empty? && request.content_length.to_i.zero?

    forbidden = %w[X-Redmine-API-Key Proxy-Authorization X-Redmine-Switch-User
                   X-Auth-Request-User X-Remote-User Remote-User X-Real-IP X-Original-URL
                   X-Rewrite-URL Forwarded If-Match If-None-Match If-Modified-Since
                   If-Unmodified-Since If-Range Range X-Redmine-Nometa]
    return false unless request.headers['Authorization'].nil? &&
                        forbidden.all? {|name| request.headers[name].nil?} &&
                        request.headers['Cookie'].blank? &&
                        python_attachment_metadata_forwarded_headers?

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
    true
  rescue IOError, SystemCallError
    false
  end

  def python_attachment_metadata_forwarded_headers?
    env = request.headers.env
    names = env.keys.grep(/\AHTTP_X_FORWARDED_/).sort
    return true if names.empty?

    expected = %w[HTTP_X_FORWARDED_FOR HTTP_X_FORWARDED_HOST
                  HTTP_X_FORWARDED_PORT HTTP_X_FORWARDED_PROTO]
    origin = ENV['REDMINE_PYTHON_FRONT_ATTACHMENT_METADATA_CERTIFY_ORIGIN']
    return false unless names == expected && origin&.start_with?('https://')

    host = origin.delete_prefix('https://')
    port = host.include?(':') ? host.split(':', 2).last : '443'
    peer = env['HTTP_X_FORWARDED_FOR']
    env['HTTP_X_FORWARDED_PROTO'] == 'https' &&
      env['HTTP_X_FORWARDED_HOST'] == host && env['HTTP_X_FORWARDED_PORT'] == port &&
      env['HTTP_HOST'] == host && peer.is_a?(String) && peer.bytesize <= 45 &&
      IPAddr.new(peer).to_s == peer
  rescue IPAddr::InvalidAddressError, IPAddr::AddressFamilyError
    false
  end

  def track_python_attachment_metadata_sql
    return yield unless python_attachment_metadata_candidate_request?

    @python_attachment_metadata_sql_wrote = false
    @python_attachment_metadata_session_before = request.session.to_hash.deep_dup
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      @python_attachment_metadata_sql_wrote = true unless /\ASELECT\b/i.match?(payload[:sql].to_s.lstrip)
    end
    begin
      yield
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def python_attachment_metadata_builtins?
    return false unless Digest::SHA256.file(
      Rails.root.join('app/controllers/attachments_controller.rb')
    ).hexdigest == Redmine::AttachmentMetadataOwnerGuard::CONTROLLER_SHA256

    return false unless PYTHON_ATTACHMENT_METADATA_FILES.all? do |file, expected|
      Digest::SHA256.file(Rails.root.join(file)).hexdigest == expected
    end

    methods = [
      [AttachmentsController, :show, AttachmentsController, 'app/controllers/attachments_controller.rb'],
      [AttachmentsController, :find_attachment, AttachmentsController, 'app/controllers/attachments_controller.rb'],
      [AttachmentsController, :file_readable, AttachmentsController, 'app/controllers/attachments_controller.rb'],
      [AttachmentsController, :read_authorize, AttachmentsController, 'app/controllers/attachments_controller.rb'],
      [AttachmentsController, :track_python_attachment_metadata_sql, AttachmentsController, 'app/controllers/attachments_controller.rb'],
      [AttachmentsController, :python_attachment_metadata_candidate_request?, AttachmentsController, 'app/controllers/attachments_controller.rb'],
      [AttachmentsController, :python_attachment_metadata_preflight?, AttachmentsController, 'app/controllers/attachments_controller.rb'],
      [AttachmentsController, :user_setup, ApplicationController, 'app/controllers/application_controller.rb'],
      [AttachmentsController, :check_if_login_required, ApplicationController, 'app/controllers/application_controller.rb'],
      [AttachmentsController, :sudo_mode, Redmine::SudoMode::Controller, 'lib/redmine/sudo_mode.rb'],
      [AttachmentsHelper, :render_api_attachment_attributes, AttachmentsHelper, 'app/helpers/attachments_helper.rb'],
      [Attachment, :visible?, Attachment, 'app/models/attachment.rb'],
      [Attachment, :readable?, Attachment, 'app/models/attachment.rb'],
      [Attachment, :thumbnailable?, Attachment, 'app/models/attachment.rb'],
      [Project, :attachments_visible?, Redmine::Acts::Attachable::InstanceMethods,
       'lib/plugins/acts_as_attachable/lib/acts_as_attachable.rb'],
      [Project, :visible?, Project, 'app/models/project.rb'],
      [Project, :allows_to?, Project, 'app/models/project.rb'],
      [Project, :module_enabled?, Project, 'app/models/project.rb'],
      [AnonymousUser, :builtin_role, AnonymousUser, 'app/models/anonymous_user.rb'],
      [AnonymousUser, :logged?, AnonymousUser, 'app/models/anonymous_user.rb'],
      [User, :allowed_to?, User, 'app/models/user.rb'],
      [Role, :has_permission?, Role, 'app/models/role.rb']
    ]
    return false unless methods.all? do |owner, name, expected_owner, file|
      method = owner.instance_method(name)
      method.owner == expected_owner && method.source_location&.first == Rails.root.join(file).to_s
    end

    expected_callbacks = [
      [:around, :track_python_attachment_metadata_sql],
      [:before, :guard_wiki_extensions_emoticon],
      [:around, :track_python_users_detail_sql],
      [:before, :guard_python_users_detail_builtins],
      [:around, :track_python_empty_search_sql],
      [:around, :track_python_queries_index_sql],
      [:before, :guard_python_queries_index_builtins],
      [:before, :verify_authenticity_token],
      [:after, :verify_same_origin_request],
      [:before, :api_session],
      [:before, :session_expiration],
      [:before, :user_setup],
      [:before, :check_if_login_required],
      [:before, :set_localization],
      [:before, :check_password_change],
      [:before, :check_twofa_activation],
      [:after, :record_project_usage],
      [:around, :sudo_mode],
      [:before, :find_attachment],
      [:before, :find_container],
      [:before, :find_downloadable_attachments],
      [:before, :find_editable_attachments],
      [:before, :file_readable],
      [:before, :read_authorize],
      [:before, :update_authorize],
      [:before, :delete_authorize],
      [:before, :authorize_global]
    ]
    self.class._process_action_callbacks.map {|callback| [callback.kind, callback.filter]} == expected_callbacks &&
      !Redmine::SudoMode.was_used?
  rescue NameError
    false
  end

  def python_attachment_metadata_origin
    origin = ENV['REDMINE_PYTHON_FRONT_ATTACHMENT_METADATA_CERTIFY_ORIGIN']
    return nil unless origin.is_a?(String) && origin.bytesize <= 256 && origin.ascii_only?

    host = '[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?'
    match = /\Ahttps?:\/\/(?:#{host})(?:\.(?:#{host}))*(?::([1-9][0-9]{0,4}))?\z/.match(origin)
    return nil unless match && (match[1].nil? || match[1].to_i <= 65_535)
    return nil unless request.base_url == origin &&
                      request.headers.env['HTTP_HOST'] == origin.sub(%r{\Ahttps?://}, '')

    origin
  end

  def python_attachment_metadata_id?(value)
    value.instance_of?(Integer) && value.between?(1, 2**63 - 1)
  end

  def python_attachment_metadata_text?(value, limit, required: false)
    value.instance_of?(String) && value.valid_encoding? && value.bytesize <= limit &&
      (!required || value.present?)
  end

  def python_attachment_metadata_digest(values)
    encoded = values.map do |value|
      case value
      when NilClass then 'N:'.b
      when Integer then "I#{value}:".b if value >= 0
      when String
        part = value.encode(Encoding::UTF_8).b
        "S#{part.bytesize}:".b + part
      end
    end
    return nil if encoded.any?(&:nil?)

    Digest::SHA256.hexdigest(encoded.join)
  end

  def python_attachment_metadata_preflight?
    return false unless python_attachment_metadata_candidate_request? &&
                        @python_attachment_metadata_sql_wrote == false &&
                        @python_attachment_metadata_session_before.instance_of?(Hash) &&
                        request.session.to_hash == @python_attachment_metadata_session_before &&
                        Rails.application.config.session_store == ActionDispatch::Session::CookieStore &&
                        ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i) &&
                        ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero? &&
                        ActiveSupport.escape_html_entities_in_json == true &&
                        ActiveSupport.escape_js_separators_in_json == true &&
                        ActiveSupport.use_standard_json_time_format == true &&
                        python_attachment_metadata_builtins? &&
                        Setting.rest_api_enabled? && !Setting.login_required? &&
                        Setting.user_format == :firstname_lastname &&
                        Redmine::PluginLoader.directories.empty? &&
                        Redmine::Plugin.registered_plugins.empty?

    listeners = Redmine::Hook.listeners
    expected_listeners = [Redmine::Hook::ViewListener,
                          Redmine::PluginCompatibility::MegaCalendarIssueGuard::HeadHook]
    return false unless listeners.instance_of?(Array) &&
                        [[], expected_listeners].include?(listeners.map(&:class))

    origin = python_attachment_metadata_origin
    return false unless origin

    anonymous = User.current
    return false unless anonymous.instance_of?(AnonymousUser) && anonymous.persisted? &&
                        python_attachment_metadata_id?(anonymous.id) &&
                        anonymous.status == 0 && anonymous.lastname == 'Anonymous' &&
                        AnonymousUser.unscoped.limit(2).pluck(:id, :lastname) ==
                          [[anonymous.id, 'Anonymous']]

    role = anonymous.builtin_role
    return false unless role.instance_of?(Role) && python_attachment_metadata_id?(role.id) &&
                        role.builtin == Role::BUILTIN_ANONYMOUS &&
                        role.has_permission?(:view_files) &&
                        Role.unscoped.where(builtin: Role::BUILTIN_ANONYMOUS).limit(2).pluck(:id) == [role.id] &&
                        !Member.unscoped.joins(:principal).
                          where(users: {type: ['AnonymousUser', 'GroupAnonymous']}).exists?

    project = @attachment.container
    return false unless project.instance_of?(Project) &&
                        python_attachment_metadata_id?(project.id) &&
                        project.status == Project::STATUS_ACTIVE && project.is_public? &&
                        project.parent_id.nil? && project.module_enabled?(:files) &&
                        project.visible?(anonymous) && @attachment.visible?(anonymous) &&
                        !Version.unscoped.where(project_id: project.id).exists?

    module_ids = EnabledModule.unscoped.where(project_id: project.id, name: 'files').limit(2).pluck(:id)
    return false unless module_ids.length == 1 && python_attachment_metadata_id?(module_ids.first)

    row = Role.connection.select_one(
      'SELECT permissions, settings, issues_visibility, time_entries_visibility ' \
      "FROM roles WHERE id = #{role.id} LIMIT 1"
    )
    return false unless row &&
                        python_attachment_metadata_text?(row['permissions'], 16_384, required: true) &&
                        (row['settings'].nil? || python_attachment_metadata_text?(row['settings'], 16_384)) &&
                        [row['issues_visibility'], row['time_entries_visibility']].all? do |value|
                          value.nil? || python_attachment_metadata_text?(value, 32)
                        end

    setting_rows = Setting.connection.select_all(
      "SELECT name, value FROM settings WHERE name IN " \
      "('login_required', 'rest_api_enabled', 'user_format') ORDER BY name LIMIT 4"
    ).to_a
    return false unless setting_rows.length <= 3 &&
                        setting_rows.pluck('name').uniq.length == setting_rows.length

    settings = setting_rows.to_h {|item| [item['name'], item['value']]}
    return false unless settings.fetch('login_required', nil).in?([nil, '0']) &&
                        settings['rest_api_enabled'] == '1' &&
                        settings.fetch('user_format', nil).in?([nil, 'firstname_lastname'])

    attachment = @attachment
    return false unless attachment.instance_of?(Attachment) &&
                        python_attachment_metadata_id?(attachment.id) &&
                        attachment.id.to_s == params[:id] &&
                        attachment.container_type == 'Project' &&
                        attachment.container_id == project.id &&
                        python_attachment_metadata_text?(attachment.filename, 128, required: true) &&
                        attachment.filename.match?(/\A[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.zip\z/) &&
                        attachment.filesize.instance_of?(Integer) &&
                        attachment.filesize.between?(0, 2**63 - 1) &&
                        %w[application/octet-stream application/zip].include?(attachment.content_type) &&
                        (attachment.description.nil? ||
                         python_attachment_metadata_text?(attachment.description, 4096)) &&
                        attachment.digest.instance_of?(String) &&
                        attachment.digest.match?(/\A(?:[0-9a-f]{32}|[0-9a-f]{40}|[0-9a-f]{64})\z/) &&
                        attachment.downloads.instance_of?(Integer) &&
                        attachment.downloads.between?(0, 2**63 - 1) &&
                        attachment.thumbnailable? == false

    author = attachment.author
    return false unless author.instance_of?(User) && author.active? &&
                        python_attachment_metadata_id?(author.id) &&
                        python_attachment_metadata_text?(author.firstname, 4096, required: true) &&
                        python_attachment_metadata_text?(author.lastname, 4096, required: true) &&
                        author.name == "#{author.firstname} #{author.lastname}"

    created_on = attachment.created_on
    return false unless created_on.is_a?(Time) && created_on.utc_offset.zero? &&
                        created_on.nsec.zero?

    content_url = download_named_attachment_url(attachment, attachment.filename)
    return false unless content_url ==
                        "#{origin}/attachments/download/#{attachment.id}/#{attachment.filename}"

    values = [
      'attachment-metadata-v1', anonymous.id, 0, 'Anonymous', role.id,
      row['permissions'], row['settings'], row['issues_visibility'],
      row['time_entries_visibility'], settings['login_required'],
      settings['rest_api_enabled'], settings['user_format'], project.id,
      1, 1, module_ids.first, origin, attachment.id, 'Project', project.id,
      attachment.filename, attachment.filesize, attachment.content_type,
      attachment.description, content_url, author.id, author.name,
      created_on.utc.iso8601, attachment.digest, attachment.downloads
    ]
    digest = python_attachment_metadata_digest(values)
    return false unless digest && @python_attachment_metadata_sql_wrote == false &&
                        request.session.to_hash == @python_attachment_metadata_session_before &&
                        !Redmine::SudoMode.was_used?

    head :no_content,
         'Cache-Control' => 'private, no-store',
         'X-Redmine-Python-Attachment-Metadata-Preflight' => 'approved',
         'X-Redmine-Python-Attachment-Metadata-Attachment-ID' => attachment.id.to_s,
         'X-Redmine-Python-Attachment-Metadata-Project-ID' => project.id.to_s,
         'X-Redmine-Python-Attachment-Metadata-Anonymous-ID' => anonymous.id.to_s,
         'X-Redmine-Python-Attachment-Metadata-Role-ID' => role.id.to_s,
         'X-Redmine-Python-Attachment-Metadata-Origin' => origin,
         'X-Redmine-Python-Attachment-Metadata-Digest' => digest
    true
  rescue ArgumentError, EncodingError, TypeError, IOError, SystemCallError,
         ActiveRecord::ActiveRecordError, NameError
    false
  end

  def find_attachment
    @attachment = Attachment.find(params[:id])
    # Show 404 if the filename in the url is wrong
    raise ActiveRecord::RecordNotFound if params[:filename] && params[:filename] != @attachment.filename

    @project = @attachment.project
  rescue ActiveRecord::RecordNotFound
    render_404
  end

  def find_editable_attachments
    @attachments = @container.attachments.select(&:editable?)
    render_404 if @attachments.empty?
  end

  def find_container
    # object_type is constrained to valid values in routes
    klass = params[:object_type].to_s.singularize.classify.constantize
    @container = klass.find(params[:object_id])
    unless @container.visible?
      render_403
      return
    end
    if @container.respond_to?(:project)
      @project = @container.project
    end
  rescue ActiveRecord::RecordNotFound
    render_404
  end

  def find_downloadable_attachments
    unless @container.try(:attachments_visible?)
      deny_access
      return
    end

    @attachments = @container.attachments.select(&:readable?)
    bulk_download_max_size = Setting.bulk_download_max_size.to_i.kilobytes
    if @attachments.sum(&:filesize) > bulk_download_max_size
      flash[:error] = l(:error_bulk_download_size_too_big,
                        :max_size => number_to_human_size(bulk_download_max_size.to_i))
      redirect_back_or_default(container_url, referer: true)
      return
    end
  end

  def container_url
    case @container
    when Message
      url_for(@container.event_url)
    when Project
      # project attachments are listed in the files view
      project_files_url(@container)
    when Version
      # version attachments are listed in its project's files view
      project_files_url(@container.project)
    when WikiPage
      project_wiki_page_url @container.wiki.project, @container
    else
      url_for(@container)
    end
  end

  # Checks that the file exists and is readable
  def file_readable
    if @attachment.readable?
      true
    else
      logger.error "Cannot send attachment, #{@attachment.diskfile} does not exist or is unreadable."
      render_404
    end
  end

  def read_authorize
    @attachment.visible? ? true : deny_access
  end

  def update_authorize
    @attachment.editable? ? true : deny_access
  end

  def delete_authorize
    @attachment.deletable? ? true : deny_access
  end

  def detect_content_type(attachment, is_thumb = false)
    content_type = attachment.content_type
    if content_type.blank? || content_type == "application/octet-stream"
      content_type =
        Redmine::MimeType.of(attachment.filename).presence ||
        "application/octet-stream"
    end

    if is_thumb && !content_type.start_with?("image/")
      # Thumbnails of non-image files are stored in PNG format
      content_type = "image/png"
    end

    content_type
  end

  def disposition(attachment)
    if attachment.is_pdf?
      'inline'
    else
      'attachment'
    end
  end

  # Returns attachments param for #update_all
  def update_all_params
    params.permit(:attachments => [:filename, :description]).require(:attachments)
  end

  # Get an IO-like object for the request body which is usable to create a new
  # attachment. We try to avoid having to read the whole body into memory.
  def raw_request_body
    if request.body.respond_to?(:size)
      request.body
    else
      request.raw_post
    end
  end

  def send_file(path, options={})
    headers['content-security-policy'] = "default-src 'none'; style-src 'unsafe-inline'; sandbox"
    super
  end
end
