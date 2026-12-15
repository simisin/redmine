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
require 'redmine/views/builders/json'
require 'redmine/project_files_index_xml_owner_guard'

class FilesController < ApplicationController
  PYTHON_FILES_INDEX_FILES = {
    'app/controllers/application_controller.rb' => 'fac0335e0a8c9f9d282d11d23f89c7335ba4e9a87348c012ed33a3276996bbd7',
    'app/views/files/index.api.rsb' => %w[53dd78c74a42a9ff 962e8a5413ae6e77
                                          8874dccf26e9b763 a6bd94c70105768b].join,
    'app/helpers/attachments_helper.rb' => 'efe0195094bf223c05c8c50f4e8723b6f60d1dccf6944f253b93ec44b58ebdbb',
    'app/helpers/sort_helper.rb' => '2b385b2edee694b4d9aa6a4c12a78aebfae3d21f575ae91c3aa789a9a62e0cb7',
    'app/models/attachment.rb' => '165c4b3e946fecc49948394c4265a0615494b7cc27dace34f10da2b05a9c39fe',
    'app/models/project.rb' => '0a75d07b23a91abe8b32ef12c0cd2e02be62b5b1defb150e383161913120441d',
    'app/models/user.rb' => '5d5d7c2a8d25421392107007c4daca50f88ff43c6b2d824aef60096f7c70cef1',
    'app/models/anonymous_user.rb' => '59ff50ff55861ffb4be7c55947050ae54aba30bdb8a23f7967f8d3e71af7c24d',
    'app/models/role.rb' => '2318e1f369678c93da97794fd71cfc4caf6ff17931806603d87b0da51b4510cb',
    'app/models/setting.rb' => 'e63d0bd1c8a9f7631018d52219583e340435c5689494a901d9f16c4ad13e04f2',
    'app/models/enabled_module.rb' => '44251488b8dff9c0ed134116a344c14dfdfd0f142c5c67d84646743549365092',
    'app/models/version.rb' => '6b636b84a82447434b3b5ec149eefa08a774c6a1973d1f2ffbeb6656131177bf',
    'config/settings.yml' => '3dcd873378ca5eef3aa83129465c5e3683d05d57b0c26ecfcc442dd814e970f3',
    'config/routes.rb' => '345f9869e4307b5766cd63e8c71b2b2c7f2c317ba04e9c81e557432478a85709',
    'lib/redmine/views/builders/structure.rb' => '33fd36e7993d53b0adff93b1c65790befeb625bfbe372a79adb75499bb88981b',
    'lib/redmine/views/builders/json.rb' => '119d4369ff99807077bc78684be8270d61d88e10ae302405a5697f8a7dee5fd9',
    'lib/redmine/hook/view_listener.rb' => 'ab6edc6ebe80e3b377bb5c7688fa494d7bdc70bbd931a7bd01d9404c16409a1a',
    'lib/redmine/sudo_mode.rb' => '67b387c23c01b5f9b38eb34a797c66334c4a068bd3c595a34bb4ad0da83a2b21',
    'lib/redmine/plugin_compatibility/mega_calendar_issue_guard.rb' => 'a0a6d4e8cd26fe4df2844045dc7c70227967153f0e7a0cdae74b30803815f0e5'
  }.freeze

  menu_item :files

  prepend_around_action :track_python_files_index_sql, :only => :index
  prepend_before_action :guard_python_project_files_index_xml_builtins, :only => :index
  prepend_around_action :track_python_project_files_index_xml_sql, :only => :index

  before_action :find_project_by_project_id
  before_action :authorize
  accept_api_auth :index, :create

  helper :attachments
  helper :sort
  include SortHelper

  def index
    sort_init 'filename', 'asc'
    sort_update 'filename' => "#{Attachment.table_name}.filename",
                'created_on' => "#{Attachment.table_name}.created_on",
                'size' => "#{Attachment.table_name}.filesize",
                'downloads' => "#{Attachment.table_name}.downloads"

    @containers = [Project.includes(:attachments).
                     references(:attachments).reorder(sort_clause).find(@project.id)]
    @containers += @project.versions.includes(:attachments).
                    references(:attachments).reorder(sort_clause).to_a.sort.reverse
    return if python_files_index_preflight?
    return if python_project_files_index_xml_preflight?

    respond_to do |format|
      format.html {render :layout => !request.xhr?}
      format.api
    end
  end

  def new
    @versions = @project.versions.sorted
  end

  def create
    version_id = params[:version_id] || (params[:file] && params[:file][:version_id])
    container = version_id.blank? ? @project : @project.versions.find_by_id(version_id)
    attachments = Attachment.attach_files(container, (params[:attachments] || (params[:file] && params[:file][:token] && params)))
    render_attachment_warning_if_needed(container)

    if attachments[:files].present?
      if Setting.notified_events.include?('file_added')
        Mailer.deliver_attachments_added(attachments[:files])
      end
      respond_to do |format|
        format.html do
          flash[:notice] = l(:label_file_added)
          redirect_to project_files_path(@project)
        end
        format.api {render_api_ok}
      end
    else
      respond_to do |format|
        format.html do
          flash.now[:error] = l(:label_attachment) + " " + l('activerecord.errors.messages.invalid')
          new
          render :action => 'new'
        end
        format.api {render :status => :bad_request}
      end
    end
  end

  private

  def python_project_files_index_xml_candidate_request?
    action_name == 'index' && request.get? && request.format.xml? &&
      request.path.match?(%r{\A/projects/[1-9][0-9]{0,18}/files\.xml\z}) &&
      !request.headers['X-Redmine-Python-Project-Files-Index-Xml-Preflight'].nil?
  end

  def guard_python_project_files_index_xml_builtins
    return unless python_project_files_index_xml_candidate_request?

    token = ENV['REDMINE_PYTHON_FRONT_PROJECT_FILES_INDEX_XML_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Project-Files-Index-Xml-Preflight']
    return unless ENV['REDMINE_PYTHON_FRONT_PROJECT_FILES_INDEX_XML_OWNER'] == '1' &&
                  token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String) &&
                  ActiveSupport::SecurityUtils.secure_compare(token, marker)

    principals = Principal.unscoped.where(:type => 'AnonymousUser', :lastname => 'Anonymous').
      limit(2).pluck(:id, :status)
    roles = Role.unscoped.where(:builtin => Role::BUILTIN_ANONYMOUS).limit(2).pluck(:id)
    if principals.length == 1 && principals.first.second == Principal::STATUS_ANONYMOUS &&
       roles.length == 1 && [principals.first.first, roles.first].all? do |id|
         id.instance_of?(Integer) && id.between?(1, 2**63 - 1)
       end
      @python_project_files_index_xml_builtins = [principals.first.first, roles.first]
    else
      head :no_content, 'Cache-Control' => 'private, no-store'
    end
  end

  def track_python_project_files_index_xml_sql
    return yield unless python_project_files_index_xml_candidate_request?

    @python_project_files_index_xml_sql_wrote = false
    @python_project_files_index_xml_session_before = request.session.to_hash.deep_dup
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      sql = payload[:sql].to_s.lstrip
      readonly_schema = %w[users roles settings projects enabled_modules versions
                           attachments members].any? do |table|
        sql == %(PRAGMA table_xinfo("#{table}"))
      end
      readonly_select = /\ASELECT\b/i.match?(sql) && !/;|--|\/\*|\*\//.match?(sql)
      @python_project_files_index_xml_sql_wrote = true unless readonly_select || readonly_schema
    end
    begin
      yield
      if @python_project_files_index_xml_approved &&
         (@python_project_files_index_xml_sql_wrote ||
          request.session.to_hash != @python_project_files_index_xml_session_before)
        response.headers.keys.grep(/\AX-Redmine-Python-Project-Files-Index-Xml-/i).each do |name|
          response.headers.delete(name)
        end
      end
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def python_project_files_index_xml_digest(values)
    encoded = "redmine.files.index.xml.approval.v1\0".b + [values.length].pack('n')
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

  def python_project_files_index_xml_text?(value, limit, required: false)
    return !required if value.nil?
    return false unless value.instance_of?(String) && value.valid_encoding? &&
                        value.bytesize <= limit && (!required || !value.empty?)

    value.each_codepoint.all? do |point|
      [9, 10, 13].include?(point) ||
        (point.between?(32, 0xd7ff) && !point.between?(0x80, 0x9f)) ||
        point.between?(0xe000, 0xfffd) || point.between?(0x10000, 0x10ffff)
    end
  end

  def python_project_files_index_xml_session_restorable?
    baseline = @python_project_files_index_xml_session_before
    current = request.session.to_hash
    key = sort_name
    baseline.instance_of?(Hash) && key == 'files_index_sort' &&
      !baseline.key?(key) && !baseline.key?(key.to_sym) &&
      current.except(key, key.to_sym) == baseline
  end

  def python_project_files_index_xml_restore_session
    return false unless python_project_files_index_xml_session_restorable?

    request.session.delete(sort_name)
    request.session.to_hash == @python_project_files_index_xml_session_before
  end

  def python_project_files_index_xml_preflight?
    return false unless python_project_files_index_xml_candidate_request? &&
                        @python_project_files_index_xml_builtins.is_a?(Array) &&
                        @python_project_files_index_xml_builtins.length == 2

    token = ENV['REDMINE_PYTHON_FRONT_PROJECT_FILES_INDEX_XML_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Project-Files-Index-Xml-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_PROJECT_FILES_INDEX_XML_OWNER'] == '1' &&
                        token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String) &&
                        ActiveSupport::SecurityUtils.secure_compare(token, marker) &&
                        ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i) &&
                        ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero? &&
                        Setting.rest_api_enabled? && !Setting.login_required? &&
                        Setting.user_format == :firstname_lastname &&
                        Rails.application.config.session_store == ActionDispatch::Session::CookieStore

    project_id = params[:project_id]
    return false unless project_id.is_a?(String) &&
                        project_id.match?(/\A[1-9][0-9]{0,18}\z/) &&
                        request.path == "/projects/#{project_id}/files.xml" &&
                        request.query_string.empty? && request.content_length.to_i.zero? &&
                        request.headers['Accept-Encoding'] == 'identity' &&
                        request.env.keys.grep(/\AHTTP_X_REDMINE_PYTHON_/).sort == %w[
                          HTTP_X_REDMINE_PYTHON_PROJECT_FILES_INDEX_XML_PREFLIGHT
                        ]

    forbidden = %w[Authorization Proxy-Authorization Cookie X-Redmine-API-Key
                   X-Redmine-Switch-User X-Auth-Request-User X-Remote-User Remote-User
                   Forwarded X-Real-IP X-Original-URL X-Rewrite-URL X-Redmine-Nometa
                   If-Match If-None-Match If-Modified-Since If-Unmodified-Since
                   If-Range Range]
    return false if forbidden.any? do |name|
      request.env.key?("HTTP_#{name.upcase.tr('-', '_')}")
    end
    return false unless request.env.keys.grep(/\AHTTP_X_FORWARDED_/).sort == %w[
      HTTP_X_FORWARDED_FOR HTTP_X_FORWARDED_HOST HTTP_X_FORWARDED_PORT HTTP_X_FORWARDED_PROTO
    ]

    host = ENV['REDMINE_PYTHON_FRONT_PROJECT_FILES_INDEX_XML_PUBLIC_HOST'].to_s
    return false unless host.match?(/\A[a-z0-9.-]+(?::[0-9]{1,5})?\z/i) &&
                        request.get_header('HTTP_HOST') == host &&
                        request.get_header('HTTP_X_FORWARDED_HOST') == host &&
                        request.get_header('HTTP_X_FORWARDED_PROTO') == 'https' &&
                        request.get_header('HTTP_X_FORWARDED_PORT') ==
                          (host.split(':', 2)[1] || '443')

    peer = request.get_header('HTTP_X_FORWARDED_FOR').to_s
    return false unless peer.bytesize.between?(3, 45) && !peer.match?(/[\s,]/) &&
                        IPAddr.new(peer).to_s == peer

    if (body = request.body)
      return false unless body.respond_to?(:pos) && body.respond_to?(:seek)

      position = body.pos
      begin
        body.rewind
        has_body = !body.read(1).to_s.empty?
      ensure
        body.seek(position)
      end
      return false if has_body
    end

    user = User.current
    return false unless user.instance_of?(AnonymousUser) &&
                        user.id == @python_project_files_index_xml_builtins[0] &&
                        user.status == Principal::STATUS_ANONYMOUS && !user.logged? &&
                        !user.admin? && user.oauth_scope.nil? && user.lastname == 'Anonymous'

    role = user.builtin_role
    return false unless role.instance_of?(Role) &&
                        role.id == @python_project_files_index_xml_builtins[1] &&
                        role.builtin == Role::BUILTIN_ANONYMOUS &&
                        role.allowed_to?(:view_files) && user.allowed_to?(:view_files, @project) &&
                        Role.unscoped.where(:builtin => Role::BUILTIN_ANONYMOUS).
                          limit(2).pluck(:id) == [role.id]

    groups = Principal.unscoped.where(:type => 'GroupAnonymous').limit(2).pluck(:id)
    return false if groups.length > 1 || Member.where(:user_id => [user.id, groups.first || 0]).exists?

    project = @project
    return false unless project.instance_of?(Project) && project.id.to_s == project_id &&
                        project.active? && project.is_public? && project.parent_id.nil? &&
                        project.visible?(user) && project.module_enabled?(:files) &&
                        !Version.unscoped.where(:project_id => project.id).exists?

    modules = EnabledModule.unscoped.where(:project_id => project.id, :name => 'files').
      limit(2).pluck(:id)
    return false unless modules.length == 1 && python_files_index_id?(modules.first) &&
                        sort_name == 'files_index_sort' &&
                        @sort_criteria.instance_of?(Redmine::SortCriteria) &&
                        @sort_criteria.to_a == [['filename', 'asc']] &&
                        @containers.instance_of?(Array) && @containers.length == 1 &&
                        @containers.first.instance_of?(Project) &&
                        @containers.first.id == project.id

    attachments = @containers.first.attachments.to_a
    # Exact class identity is part of the approval boundary.
    # rubocop:disable Style/PredicateWithKind
    return false unless attachments.length <= 25 &&
                        attachments.all? {|item| item.instance_of?(Attachment)} &&
                        python_files_index_raw_metadata?(project, user, modules.first, attachments)
    # rubocop:enable Style/PredicateWithKind

    ids = attachments.map(&:id)
    selected = Attachment.unscoped.where(:container_type => 'Project', :container_id => project.id).
      order(Arel.sql('filename COLLATE BINARY ASC, id ASC')).limit(26).pluck(:id)
    return false unless ids == selected && ids.uniq == ids

    settings = python_files_index_settings
    origin = request.base_url
    return false unless settings && host.bytesize <= 256 &&
                        origin == "https://#{host}" &&
                        request.get_header('HTTP_HOST') == host &&
                        python_project_files_index_xml_session_restorable? &&
                        @python_project_files_index_xml_sql_wrote == false &&
                        !Redmine::SudoMode.was_used? &&
                        Redmine::PluginLoader.directories.empty? &&
                        Redmine::Plugin.registered_plugins.empty? &&
                        python_files_index_builtin_hooks? &&
                        python_files_index_builtins? &&
                        python_files_index_after_actions? &&
                        python_files_index_around_actions?

    guard = Redmine::ProjectFilesIndexXmlOwnerGuard
    method = guard.method(:current?)
    return false unless method.owner == guard.singleton_class &&
                        method.source_location&.first ==
                          Rails.root.join('lib/redmine/project_files_index_xml_owner_guard.rb').to_s &&
                        guard.current?(self)

    raw_permissions = role.read_attribute_before_type_cast(:permissions)
    raw_settings = role.read_attribute_before_type_cast(:settings)
    issue_visibility = role.read_attribute_before_type_cast(:issues_visibility)
    time_visibility = role.read_attribute_before_type_cast(:time_entries_visibility)
    return false unless python_project_files_index_xml_text?(raw_permissions, 16384, required: true) &&
                        python_project_files_index_xml_text?(raw_settings, 16384) &&
                        [issue_visibility, time_visibility].all? do |value|
                          python_project_files_index_xml_text?(value, 32)
                        end

    values = ['redmine.files.index.xml.approval.v1', user.id, 0, 'Anonymous', role.id,
              raw_permissions, raw_settings, issue_visibility, time_visibility,
              *settings, project.id, 1, 1, modules.first, origin, attachments.length]
    names = []
    estimated_bytes = 64
    attachments.each do |attachment|
      return false unless python_files_index_id?(attachment.id) &&
                          attachment.container_type == 'Project' &&
                          attachment.container_id == project.id &&
                          python_project_files_index_xml_text?(attachment.filename, 128, required: true) &&
                          attachment.filename.match?(/\A[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.zip\z/) &&
                          attachment.filesize.instance_of?(Integer) &&
                          attachment.filesize.between?(0, 2**63 - 1) &&
                          %w[application/octet-stream application/zip].include?(attachment.content_type) &&
                          python_project_files_index_xml_text?(attachment.description, 4096) &&
                          attachment.digest.instance_of?(String) &&
                          attachment.digest.match?(/\A(?:[0-9a-f]{32}|[0-9a-f]{40}|[0-9a-f]{64})\z/) &&
                          attachment.downloads.instance_of?(Integer) &&
                          attachment.downloads.between?(0, 2**63 - 1) &&
                          !attachment.thumbnailable?

      author = attachment.author
      return false unless author.instance_of?(User) && author.active? &&
                          python_files_index_id?(author.id) &&
                          python_project_files_index_xml_text?(author.firstname, 4096, required: true) &&
                          python_project_files_index_xml_text?(author.lastname, 4096, required: true) &&
                          author.name == "#{author.firstname} #{author.lastname}"

      created = attachment.created_on
      return false unless created.is_a?(Time) && created.utc_offset.zero? && created.nsec.zero?

      content_url = download_named_attachment_url(attachment, attachment.filename)
      return false unless content_url ==
                          "#{origin}/attachments/download/#{attachment.id}/#{attachment.filename}"

      names << attachment.filename
      values.push(attachment.id, attachment.filename, attachment.filesize,
                  attachment.content_type, attachment.description, content_url,
                  author.id, author.name, created.utc.iso8601,
                  attachment.digest, attachment.downloads)
      estimated_bytes += 300 + attachment.filename.bytesize +
                         attachment.description.to_s.bytesize + content_url.bytesize +
                         author.name.bytesize
      return false if estimated_bytes > 60 * 1024
    end
    return false unless names == names.uniq.sort &&
                        @python_project_files_index_xml_sql_wrote == false &&
                        python_project_files_index_xml_session_restorable? &&
                        !Redmine::SudoMode.was_used?

    digest = python_project_files_index_xml_digest(values)
    return false unless digest && python_project_files_index_xml_restore_session

    @python_project_files_index_xml_approved = true
    head :no_content,
         'Cache-Control' => 'private, no-store',
         'X-Redmine-Python-Project-Files-Index-Xml-Preflight' => 'approved',
         'X-Redmine-Python-Project-Files-Index-Xml-Project-ID' => project.id.to_s,
         'X-Redmine-Python-Project-Files-Index-Xml-Anonymous-ID' => user.id.to_s,
         'X-Redmine-Python-Project-Files-Index-Xml-Role-ID' => role.id.to_s,
         'X-Redmine-Python-Project-Files-Index-Xml-Digest' => digest
    true
  rescue ArgumentError, EncodingError, TypeError, IOError, SystemCallError,
         ActiveRecord::ActiveRecordError, NameError
    false
  end

  def python_files_index_candidate_request?
    token = ENV['REDMINE_PYTHON_FRONT_FILES_INDEX_CERTIFY_TOKEN']
    marker = request.headers['X-Redmine-Python-Files-Index-Preflight']
    project_id = params[:project_id]
    return false unless ENV['REDMINE_PYTHON_FRONT_FILES_INDEX_CERTIFY'] == '1' &&
                        token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String) &&
                        ActiveSupport::SecurityUtils.secure_compare(token, marker) &&
                        project_id.is_a?(String) && project_id.match?(/\A[1-9][0-9]{0,18}\z/) &&
                        request.get? && request.path == "/projects/#{project_id}/files.json" &&
                        request.format.json? && request.query_string.empty? &&
                        request.content_length.to_i.zero?

    forbidden = %w[X-Redmine-API-Key Proxy-Authorization X-Redmine-Switch-User
                   X-Auth-Request-User X-Remote-User Remote-User X-Real-IP X-Original-URL
                   X-Rewrite-URL Forwarded If-Match If-None-Match If-Modified-Since
                   If-Unmodified-Since If-Range Range X-Redmine-Nometa]
    return false unless request.headers['Authorization'].nil? &&
                        forbidden.all? {|name| request.headers[name].nil?} &&
                        request.headers['Cookie'].blank? &&
                        python_files_index_forwarded_headers?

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

  def python_files_index_forwarded_headers?
    env = request.headers.env
    names = env.keys.grep(/\AHTTP_X_FORWARDED_/).sort
    return true if names.empty?

    expected = %w[HTTP_X_FORWARDED_FOR HTTP_X_FORWARDED_HOST
                  HTTP_X_FORWARDED_PORT HTTP_X_FORWARDED_PROTO]
    origin = ENV['REDMINE_PYTHON_FRONT_FILES_INDEX_CERTIFY_ORIGIN']
    return false unless names == expected && origin&.start_with?('https://')

    host = origin.delete_prefix('https://')
    port = host.include?(':') ? host.split(':', 2).last : '443'
    peer = env['HTTP_X_FORWARDED_FOR']
    names == expected && env['HTTP_X_FORWARDED_PROTO'] == 'https' &&
      env['HTTP_X_FORWARDED_HOST'] == host && env['HTTP_X_FORWARDED_PORT'] == port &&
      env['HTTP_HOST'] == host && peer.is_a?(String) && peer.bytesize <= 45 &&
      IPAddr.new(peer).to_s == peer
  rescue IPAddr::InvalidAddressError, IPAddr::AddressFamilyError
    false
  end

  def track_python_files_index_sql
    return yield unless python_files_index_candidate_request?

    @python_files_index_sql_wrote = false
    @python_files_index_session_before = request.session.to_hash.deep_dup
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      @python_files_index_sql_wrote = true unless /\ASELECT\b/i.match?(payload[:sql].to_s.lstrip)
    end
    begin
      yield
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def python_files_index_builtin_method?(owner, name, expected_owner, file)
    method = owner.instance_method(name)
    method.owner == expected_owner && method.source_location&.first == Rails.root.join(file).to_s
  end

  def python_files_index_builtins?
    return false unless PYTHON_FILES_INDEX_FILES.all? do |file, expected|
      Digest::SHA256.file(Rails.root.join(file)).hexdigest == expected
    end

    methods = [
      [FilesController, :index, FilesController, 'app/controllers/files_controller.rb'],
      [FilesController, :track_python_files_index_sql, FilesController, 'app/controllers/files_controller.rb'],
      [FilesController, :python_files_index_candidate_request?, FilesController, 'app/controllers/files_controller.rb'],
      [FilesController, :python_files_index_forwarded_headers?, FilesController, 'app/controllers/files_controller.rb'],
      [FilesController, :python_files_index_restore_session, FilesController, 'app/controllers/files_controller.rb'],
      [FilesController, :sort_init, SortHelper, 'app/helpers/sort_helper.rb'],
      [FilesController, :sort_update, SortHelper, 'app/helpers/sort_helper.rb'],
      [FilesController, :sort_clause, SortHelper, 'app/helpers/sort_helper.rb'],
      [FilesController, :sort_name, SortHelper, 'app/helpers/sort_helper.rb'],
      [FilesController, :find_project_by_project_id, ApplicationController, 'app/controllers/application_controller.rb'],
      [FilesController, :authorize, ApplicationController, 'app/controllers/application_controller.rb'],
      [FilesController, :record_project_usage, ApplicationController, 'app/controllers/application_controller.rb'],
      [FilesController, :track_python_users_detail_sql, ApplicationController, 'app/controllers/application_controller.rb'],
      [FilesController, :track_python_empty_search_sql, ApplicationController, 'app/controllers/application_controller.rb'],
      [FilesController, :track_python_queries_index_sql, ApplicationController, 'app/controllers/application_controller.rb'],
      [FilesController, :sudo_mode, Redmine::SudoMode::Controller, 'lib/redmine/sudo_mode.rb'],
      [FilesController, :sudo_timestamp_valid?, Redmine::SudoMode::Controller, 'lib/redmine/sudo_mode.rb'],
      [FilesController, :update_sudo_timestamp!, Redmine::SudoMode::Controller, 'lib/redmine/sudo_mode.rb'],
      [AttachmentsHelper, :render_api_attachment_attributes, AttachmentsHelper, 'app/helpers/attachments_helper.rb'],
      [Attachment, :thumbnailable?, Attachment, 'app/models/attachment.rb'],
      [Attachment, :image?, Attachment, 'app/models/attachment.rb'],
      [Project, :allows_to?, Project, 'app/models/project.rb'],
      [Project, :module_enabled?, Project, 'app/models/project.rb'],
      [User, :allowed_to?, User, 'app/models/user.rb'],
      [AnonymousUser, :builtin_role, AnonymousUser, 'app/models/anonymous_user.rb'],
      [AnonymousUser, :logged?, AnonymousUser, 'app/models/anonymous_user.rb'],
      [Role, :has_permission?, Role, 'app/models/role.rb'],
      [IssuesController, :python_issue_detail_json_encoder?, IssuesController, 'app/controllers/issues_controller.rb']
    ]
    methods.all? do |owner, name, expected_owner, file|
      python_files_index_builtin_method?(owner, name, expected_owner, file)
    end && IssuesController.allocate.send(:python_issue_detail_json_encoder?)
  rescue NameError
    false
  end

  def python_files_index_builtin_hooks?
    expected = [Redmine::Hook::ViewListener,
                Redmine::PluginCompatibility::MegaCalendarIssueGuard::HeadHook]
    listeners = Redmine::Hook.listeners
    listeners.instance_of?(Array) && [[], expected].include?(listeners.map(&:class))
  end

  def python_files_index_after_actions?
    callbacks = self.class._process_action_callbacks.select {|callback| callback.kind == :after}
    return false unless callbacks.map(&:filter) == [:verify_same_origin_request, :record_project_usage]

    csrf = self.class.instance_method(:verify_same_origin_request)
    actionpack = Gem.loaded_specs['actionpack']
    return false unless actionpack && actionpack.version.to_s == '8.1.4.1'

    csrf_file = File.join(actionpack.full_gem_path, 'lib/action_controller/metal/request_forgery_protection.rb')
    csrf.owner == ActionController::RequestForgeryProtection &&
      csrf.source_location&.first == csrf_file
  rescue NameError
    false
  end

  def python_files_index_around_actions?
    expected = [:track_python_project_files_index_xml_sql, :track_python_files_index_sql,
                :track_python_users_detail_sql,
                :track_python_empty_search_sql, :track_python_queries_index_sql, :sudo_mode]
    callbacks = self.class._process_action_callbacks.select {|callback| callback.kind == :around}
    was_used = Redmine::SudoMode.method(:was_used?)
    callbacks.map(&:filter) == expected &&
      was_used.owner == Redmine::SudoMode.singleton_class &&
      was_used.source_location&.first == Rails.root.join('lib/redmine/sudo_mode.rb').to_s &&
      !Redmine::SudoMode.was_used?
  rescue NameError
    false
  end

  def python_files_index_origin
    origin = ENV['REDMINE_PYTHON_FRONT_FILES_INDEX_CERTIFY_ORIGIN']
    return nil unless origin.is_a?(String) && origin.bytesize <= 256 && origin.ascii_only?

    host = '[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?'
    match = /\Ahttps?:\/\/(?:#{host})(?:\.(?:#{host}))*(?::([1-9][0-9]{0,4}))?\z/.match(origin)
    return nil unless match && (match[1].nil? || match[1].to_i <= 65_535)
    return nil unless request.base_url == origin &&
                      request.headers.env['HTTP_HOST'] == origin.sub(%r{\Ahttps?://}, '')

    origin
  end

  def python_files_index_session_restorable?
    baseline = @python_files_index_session_before
    current = request.session.to_hash
    name = sort_name
    baseline.instance_of?(Hash) && name == 'files_index_sort' &&
      !baseline.key?(name) && !baseline.key?(name.to_sym) &&
      current.except(name, name.to_sym) == baseline
  end

  def python_files_index_restore_session
    return false unless python_files_index_session_restorable?

    request.session.delete(sort_name)
    request.session.to_hash == @python_files_index_session_before
  end

  def python_files_index_id?(value)
    value.instance_of?(Integer) && value.between?(1, 2**63 - 1)
  end

  def python_files_index_text?(value, limit, required: false)
    value.instance_of?(String) && value.valid_encoding? && value.bytesize <= limit &&
      (!required || value.present?)
  end

  def python_files_index_digest(values)
    encoded = values.map do |value|
      case value
      when NilClass then 'N:'.b
      when Integer then "I#{value}:".b
      when String
        part = value.encode(Encoding::UTF_8).b
        "S#{part.bytesize}:".b + part
      end
    end
    return nil if encoded.any?(&:nil?)

    Digest::SHA256.hexdigest(encoded.join)
  end

  def python_files_index_settings
    names = %w[login_required rest_api_enabled user_format]
    rows = Setting.connection.select_all(
      "SELECT name, value, typeof(value) AS value_type FROM settings " \
      "WHERE name IN ('login_required', 'rest_api_enabled', 'user_format') " \
      'ORDER BY name LIMIT 4'
    ).to_a
    return nil unless rows.length <= 3 && rows.pluck('name').uniq.length == rows.length &&
                      rows.all? do |row|
                        (row['value'].nil? && row['value_type'] == 'null') ||
                          (python_files_index_text?(row['value'], 4096) && row['value_type'] == 'text')
                      end

    values = names.map {|name| rows.find {|row| row['name'] == name}&.fetch('value')}
    return nil unless values[0].in?([nil, '0']) && values[1] == '1' &&
                      values[2].in?([nil, 'firstname_lastname'])

    values
  end

  def python_files_index_raw_metadata?(project, anonymous, module_id, attachments)
    connection = ActiveRecord::Base.connection
    project_row = connection.select_one(
      "SELECT status, is_public, parent_id, typeof(status) AS status_type, " \
      "typeof(is_public) AS public_type, typeof(parent_id) AS parent_type " \
      "FROM projects WHERE id = #{project.id} LIMIT 1"
    )
    return false unless project_row &&
                        project_row.values_at('status', 'is_public', 'parent_id',
                                              'status_type', 'public_type', 'parent_type') ==
                          [1, 1, nil, 'integer', 'integer', 'null']

    anonymous_row = connection.select_one(
      "SELECT type, status, lastname, typeof(type) AS type_type, " \
      "typeof(status) AS status_type, typeof(lastname) AS lastname_type " \
      "FROM users WHERE id = #{anonymous.id} LIMIT 1"
    )
    return false unless anonymous_row &&
                        anonymous_row.values_at('type', 'status', 'lastname',
                                                'type_type', 'status_type', 'lastname_type') ==
                          ['AnonymousUser', 0, 'Anonymous', 'text', 'integer', 'text']

    module_rows = connection.select_all(
      "SELECT id, typeof(id) AS id_type FROM enabled_modules " \
      "WHERE project_id = #{project.id} AND name = 'files' LIMIT 2"
    ).to_a
    return false unless module_rows.length == 1 &&
                        module_rows.first['id'] == module_id &&
                        module_rows.first['id_type'] == 'integer'

    file_rows = connection.select_all(
      "SELECT id, typeof(container_id) AS container_id_type, " \
      "typeof(filename) AS filename_type, length(CAST(filename AS BLOB)) AS filename_bytes, " \
      "typeof(filesize) AS filesize_type, typeof(content_type) AS content_type_type, " \
      "length(CAST(content_type AS BLOB)) AS content_type_bytes, " \
      "typeof(description) AS description_type, length(CAST(description AS BLOB)) AS description_bytes, " \
      "typeof(digest) AS digest_type, length(CAST(digest AS BLOB)) AS digest_bytes, " \
      "typeof(downloads) AS downloads_type, typeof(author_id) AS author_id_type, " \
      "typeof(created_on) AS created_on_type, length(CAST(created_on AS BLOB)) AS created_on_bytes " \
      "FROM attachments WHERE container_type = 'Project' AND container_id = #{project.id} " \
      'ORDER BY filename COLLATE BINARY ASC, id ASC LIMIT 26'
    ).to_a
    return false unless file_rows.pluck('id') == attachments.map(&:id)
    return false unless file_rows.all? do |row|
      row['container_id_type'] == 'integer' &&
        row['filename_type'] == 'text' && row['filename_bytes'].between?(1, 128) &&
        row['filesize_type'] == 'integer' &&
        row['content_type_type'] == 'text' && row['content_type_bytes'].between?(1, 64) &&
        ((row['description_type'] == 'null' && row['description_bytes'].nil?) ||
         (row['description_type'] == 'text' && row['description_bytes'].between?(0, 4096))) &&
        row['digest_type'] == 'text' && row['digest_bytes'].in?([32, 40, 64]) &&
        row['downloads_type'] == 'integer' && row['author_id_type'] == 'integer' &&
        row['created_on_type'] == 'text' && row['created_on_bytes'].between?(1, 40)
    end

    author_ids = attachments.map(&:author_id).uniq
    return true if author_ids.empty?
    return false unless author_ids.all? {|id| python_files_index_id?(id)}

    author_ids.sort!

    authors = connection.select_all(
      "SELECT id, type, status, typeof(type) AS type_type, " \
      "typeof(status) AS status_type, typeof(firstname) AS firstname_type, " \
      "length(CAST(firstname AS BLOB)) AS firstname_bytes, " \
      "typeof(lastname) AS lastname_type, length(CAST(lastname AS BLOB)) AS lastname_bytes " \
      "FROM users WHERE id IN (#{author_ids.join(',')}) ORDER BY id LIMIT 26"
    ).to_a
    authors.pluck('id') == author_ids && authors.all? do |row|
      row['type'] == 'User' && row['status'] == 1 &&
        row['type_type'] == 'text' && row['status_type'] == 'integer' &&
        row['firstname_type'] == 'text' && row['firstname_bytes'].between?(1, 4096) &&
        row['lastname_type'] == 'text' && row['lastname_bytes'].between?(1, 4096)
    end
  end

  def python_files_index_preflight?
    return false unless python_files_index_candidate_request?
    return false unless @python_files_index_sql_wrote == false &&
                        python_files_index_session_restorable? &&
                        Rails.application.config.session_store == ActionDispatch::Session::CookieStore &&
                        ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i) &&
                        ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero? &&
                        ActiveSupport.escape_html_entities_in_json == true &&
                        ActiveSupport.escape_js_separators_in_json == true &&
                        ActiveSupport.use_standard_json_time_format == true &&
                        python_files_index_builtins? &&
                        Setting.rest_api_enabled? && !Setting.login_required? &&
                        Setting.user_format == :firstname_lastname &&
                        Redmine::PluginLoader.directories.empty? &&
                        Redmine::Plugin.registered_plugins.empty? &&
                        python_files_index_builtin_hooks? &&
                        python_files_index_after_actions? &&
                        python_files_index_around_actions?

    origin = python_files_index_origin
    settings = python_files_index_settings
    return false unless origin && settings

    anonymous = User.current
    return false unless anonymous.instance_of?(AnonymousUser) && anonymous.persisted? &&
                        anonymous.logged? == false && anonymous.oauth_scope.nil? &&
                        python_files_index_id?(anonymous.id) &&
                        anonymous.status == Principal::STATUS_ANONYMOUS &&
                        anonymous.lastname == 'Anonymous' &&
                        AnonymousUser.unscoped.limit(2).pluck(:id, :lastname) ==
                          [[anonymous.id, 'Anonymous']]

    role = anonymous.builtin_role
    return false unless role.instance_of?(Role) && python_files_index_id?(role.id) &&
                        role.builtin == Role::BUILTIN_ANONYMOUS &&
                        role.has_permission?(:view_files) &&
                        Role.unscoped.where(builtin: Role::BUILTIN_ANONYMOUS).limit(2).pluck(:id) == [role.id] &&
                        !Member.unscoped.joins(:principal).
                          where(users: {type: ['AnonymousUser', 'GroupAnonymous']}).exists?

    role_row = Role.connection.select_one(
      "SELECT permissions, settings, issues_visibility, time_entries_visibility, " \
      "builtin, typeof(builtin) AS builtin_type, typeof(permissions) AS permissions_type, " \
      "typeof(settings) AS settings_type, typeof(issues_visibility) AS issues_visibility_type, " \
      "typeof(time_entries_visibility) AS time_entries_visibility_type " \
      "FROM roles WHERE id = #{role.id} LIMIT 1"
    )
    return false unless role_row &&
                        role_row['builtin'] == 2 && role_row['builtin_type'] == 'integer' &&
                        role_row['permissions_type'] == 'text' &&
                        role_row['settings_type'] == (role_row['settings'].nil? ? 'null' : 'text') &&
                        role_row['issues_visibility_type'] ==
                          (role_row['issues_visibility'].nil? ? 'null' : 'text') &&
                        role_row['time_entries_visibility_type'] ==
                          (role_row['time_entries_visibility'].nil? ? 'null' : 'text') &&
                        role_row['permissions'] == role.read_attribute_before_type_cast(:permissions) &&
                        role_row['settings'] == role.read_attribute_before_type_cast(:settings) &&
                        python_files_index_text?(role_row['permissions'], 16_384, required: true) &&
                        (role_row['settings'].nil? || python_files_index_text?(role_row['settings'], 16_384)) &&
                        [role_row['issues_visibility'], role_row['time_entries_visibility']].all? do |value|
                          value.nil? || python_files_index_text?(value, 32)
                        end

    project = @project
    return false unless project.instance_of?(Project) && python_files_index_id?(project.id) &&
                        project.id.to_s == params[:project_id] &&
                        project.status == Project::STATUS_ACTIVE && project.is_public? &&
                        project.parent_id.nil? && project.module_enabled?(:files) &&
                        project.visible?(anonymous) &&
                        !Version.unscoped.where(project_id: project.id).exists?

    module_ids = EnabledModule.unscoped.where(project_id: project.id, name: 'files').limit(2).pluck(:id)
    return false unless module_ids.length == 1 && python_files_index_id?(module_ids.first)
    return false unless sort_name == 'files_index_sort' &&
                        @sort_criteria.instance_of?(Redmine::SortCriteria) &&
                        @sort_criteria.to_a == [['filename', 'asc']] &&
                        @containers.instance_of?(Array) && @containers.length == 1 &&
                        @containers.first.instance_of?(Project) &&
                        @containers.first.id == project.id

    attachments = @containers.first.attachments.to_a
    return false unless attachments.length <= 25 &&
                        attachments.map(&:class).all? {|klass| klass.eql?(Attachment)}
    return false unless python_files_index_raw_metadata?(
      project, anonymous, module_ids.first, attachments
    )

    ids = attachments.map(&:id)
    expected_ids = Attachment.unscoped.where(container_type: 'Project', container_id: project.id).
                     order(Arel.sql('filename COLLATE BINARY ASC, id ASC')).limit(26).pluck(:id)
    return false unless ids == expected_ids && ids.uniq == ids

    values = ['files-index-v1', anonymous.id, anonymous.status, anonymous.lastname,
              role.id, role_row['permissions'], role_row['settings'],
              role_row['issues_visibility'], role_row['time_entries_visibility'],
              *settings, project.id, project.status, 1, module_ids.first, origin, ids.length]
    names = []
    rendered_files = []
    attachments.each do |attachment|
      return false unless python_files_index_id?(attachment.id) &&
                          attachment.container_type == 'Project' &&
                          attachment.container_id == project.id &&
                          python_files_index_text?(attachment.filename, 128, required: true) &&
                          attachment.filename.match?(/\A[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.zip\z/) &&
                          attachment.filesize.instance_of?(Integer) &&
                          attachment.filesize.between?(0, 2**63 - 1) &&
                          %w[application/octet-stream application/zip].include?(attachment.content_type) &&
                          (attachment.description.nil? ||
                           python_files_index_text?(attachment.description, 4096)) &&
                          attachment.digest.instance_of?(String) &&
                          attachment.digest.match?(/\A(?:[0-9a-f]{32}|[0-9a-f]{40}|[0-9a-f]{64})\z/) &&
                          attachment.downloads.instance_of?(Integer) &&
                          attachment.downloads.between?(0, 2**63 - 1) &&
                          attachment.thumbnailable? == false

      author = attachment.author
      return false unless author.instance_of?(User) && author.active? &&
                          python_files_index_id?(author.id) &&
                          python_files_index_text?(author.firstname, 4096, required: true) &&
                          python_files_index_text?(author.lastname, 4096, required: true) &&
                          author.name == "#{author.firstname} #{author.lastname}"

      created_on = attachment.created_on
      return false unless created_on.is_a?(Time) && created_on.utc_offset.zero? &&
                          created_on.nsec.zero?

      content_url = download_named_attachment_url(attachment, attachment.filename)
      return false unless content_url ==
                          "#{origin}/attachments/download/#{attachment.id}/#{attachment.filename}"

      names << attachment.filename
      values.push(attachment.id, attachment.filename, attachment.filesize,
                  attachment.content_type, attachment.description, content_url,
                  author.id, author.name, created_on.utc.iso8601,
                  attachment.digest, attachment.downloads)
      rendered_files << {
        'id' => attachment.id, 'filename' => attachment.filename,
        'filesize' => attachment.filesize, 'content_type' => attachment.content_type,
        'description' => attachment.description, 'content_url' => content_url,
        'author' => {'id' => author.id, 'name' => author.name},
        'created_on' => created_on.utc.iso8601, 'digest' => attachment.digest,
        'downloads' => attachment.downloads
      }
    end
    return false unless names == names.uniq.sort &&
                        ActiveSupport::JSON.encode({'files' => rendered_files}).bytesize <= 65_536 &&
                        @python_files_index_sql_wrote == false &&
                        python_files_index_session_restorable?

    digest = python_files_index_digest(values)
    return false unless digest && @python_files_index_sql_wrote == false
    return false if Redmine::SudoMode.was_used?
    return false unless python_files_index_restore_session
    return false if Redmine::SudoMode.was_used?

    head :no_content,
         'Cache-Control' => 'no-store, private',
         'X-Redmine-Python-Files-Index-Preflight' => 'approved',
         'X-Redmine-Python-Files-Index-IDs' => ids.join(','),
         'X-Redmine-Python-Files-Index-Count' => ids.length.to_s,
         'X-Redmine-Python-Files-Index-Project-ID' => project.id.to_s,
         'X-Redmine-Python-Files-Index-Anonymous-ID' => anonymous.id.to_s,
         'X-Redmine-Python-Files-Index-Role-ID' => role.id.to_s,
         'X-Redmine-Python-Files-Index-Origin' => origin,
         'X-Redmine-Python-Files-Index-Digest' => digest
    true
  rescue ArgumentError, EncodingError, TypeError, IOError, SystemCallError,
         ActiveRecord::ActiveRecordError, NameError
    false
  end
end
