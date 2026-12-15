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
require 'redmine/news_detail_xml_owner_guard'
require 'redmine/project_news_index_xml_owner_guard'
require 'redmine/news_global_index_xml_owner_guard'

class NewsController < ApplicationController
  PYTHON_GLOBAL_NEWS_INDEX_FILES = {
    'app/controllers/application_controller.rb' => 'fac0335e0a8c9f9d282d11d23f89c7335ba4e9a87348c012ed33a3276996bbd7',
    'app/views/news/index.api.rsb' => '8575f500c07fb9930339f697c04c7eb7164df9dafe564b0d8337faf2d2c63c1f', # gitleaks:allow -- public source SHA-256
    'app/models/news.rb' => 'ebf3c5c6d68428d9f07b06845dc2c543cd60363cce05b4c252be88740c3c827c',
    'app/models/anonymous_user.rb' => '59ff50ff55861ffb4be7c55947050ae54aba30bdb8a23f7967f8d3e71af7c24d',
    'app/models/project.rb' => '0a75d07b23a91abe8b32ef12c0cd2e02be62b5b1defb150e383161913120441d',
    'app/models/user.rb' => '5d5d7c2a8d25421392107007c4daca50f88ff43c6b2d824aef60096f7c70cef1',
    'app/models/role.rb' => '2318e1f369678c93da97794fd71cfc4caf6ff17931806603d87b0da51b4510cb',
    'app/helpers/application_helper.rb' => '46d0656476f8373d51f0fb5162a18790e7ae21fd8d9ce5b16fa14574e6a24947',
    'lib/redmine/views/builders/structure.rb' => '33fd36e7993d53b0adff93b1c65790befeb625bfbe372a79adb75499bb88981b',
    'lib/redmine/views/builders/json.rb' => '119d4369ff99807077bc78684be8270d61d88e10ae302405a5697f8a7dee5fd9',
    'lib/redmine/sudo_mode.rb' => '67b387c23c01b5f9b38eb34a797c66334c4a068bd3c595a34bb4ad0da83a2b21',
    'app/controllers/issues_controller.rb' => 'cae8a0af21c1082b485c76d489ba4a99754c20badeae94d1bd9a1dda724db36b'
  }.freeze
  PYTHON_GLOBAL_NEWS_INDEX_SOURCE_SHA = '6b4f581d34e038b7b078a6e5cc281a69bbee082668ca5d9a61d31d4ed0d09b3f'
  PYTHON_GLOBAL_NEWS_CERT_SOURCE_SHA = '80d4e9a2b165a38b0bc801989d4a6904c0410ade4bdce806b2e7b91265a078b1'
  PYTHON_GLOBAL_NEWS_INDEX_CALLBACKS = %w[
    before:guard_python_news_detail_xml_builtins
    around:track_python_news_detail_xml_sql
    around:track_python_project_news_index_xml_sql
    around:track_python_global_news_index_sql
    around:track_python_news_global_index_xml_sql
    before:guard_wiki_extensions_emoticon
    around:track_python_users_detail_sql
    before:guard_python_users_detail_builtins
    around:track_python_empty_search_sql
    around:track_python_queries_index_sql
    before:guard_python_queries_index_builtins
    before:verify_authenticity_token
    after:verify_same_origin_request
    before:api_session
    before:session_expiration
    before:user_setup
    before:check_if_login_required
    before:set_localization
    before:check_password_change
    before:check_twofa_activation
    after:record_project_usage
    around:sudo_mode
    before:find_model_object
    before:find_project_from_association
    before:find_project_by_project_id
    before:authorize
    before:find_optional_project
  ].freeze

  self.model_object = News

  prepend_around_action :track_python_news_global_index_xml_sql, :only => :index
  prepend_around_action :track_python_global_news_index_sql, :only => :index
  prepend_around_action :track_python_project_news_index_xml_sql, :only => :index
  prepend_around_action :track_python_news_detail_xml_sql, :only => :show
  prepend_before_action :guard_python_news_detail_xml_builtins, :only => :show

  default_search_scope :news
  before_action :find_model_object, :except => [:new, :create, :index]
  before_action :find_project_from_association, :except => [:new, :create, :index]
  before_action :find_project_by_project_id, :only => :create
  before_action :authorize, :except => [:index, :new]
  before_action :find_optional_project, :only => [:index, :new]
  accept_atom_auth :index
  accept_api_auth :index, :show, :create, :update, :destroy

  helper :watchers
  helper :attachments

  def index
    return if api_request? && python_news_index_preflight?

    case params[:format]
    when 'xml', 'json'
      @offset, @limit = api_offset_and_limit
    else
      @limit =  10
    end

    scope = @project ? @project.news.visible : News.visible

    @news_count = scope.count
    @news_pages = Paginator.new @news_count, @limit, params['page']
    @offset ||= @news_pages.offset
    @newss = scope.includes([:author, :project]).
                      order("#{News.table_name}.created_on DESC").
                      limit(@limit).
                      offset(@offset).
                      to_a
    return if api_request? && python_project_news_index_xml_preflight?
    return if request.format.xml? && python_news_global_index_xml_preflight?

    if api_request? && request.headers['X-Redmine-Python-News-Global-Index-Preflight'].present?
      certification_methods = [
        :track_python_global_news_index_sql, :python_global_news_index_candidate_request?,
        :python_global_news_index_preflight?, :python_global_news_index_builtins?,
        :python_global_news_index_callbacks?, :python_global_news_index_builtin_hooks?,
        :python_global_news_index_digest
      ].all? do |name|
        next false unless NewsController.private_method_defined?(name) || NewsController.method_defined?(name)

        implementation = NewsController.instance_method(name)
        implementation.owner == NewsController &&
          implementation.source_location&.first == Rails.root.join('app/controllers/news_controller.rb').to_s
      end
      return if certification_methods && python_global_news_index_preflight?
    end

    respond_to do |format|
      format.html do
        @news = News.new # for adding news inline
        render :layout => false if request.xhr?
      end
      format.api
      format.atom do
        render_feed(
          @newss,
          :title =>
            (@project ? @project.name : Setting.app_title) +
              ": #{l(:label_news_plural)}"
        )
      end
    end
  end

  def show
    return if api_request? && python_news_detail_xml_preflight?
    return if api_request? && python_news_detail_preflight?

    @comments = @news.comments.preload(:commented).to_a
    @comments.reverse! if User.current.wants_comments_in_reverse_order?

    Comment.preload_reaction_details(@comments)
  end

  def new
    raise ::Unauthorized unless User.current.allowed_to?(:manage_news, @project, :global => true)

    @news = News.new(:project => @project, :author => User.current)
  end

  def create
    @news = News.new(:project => @project, :author => User.current)
    @news.safe_attributes = params[:news]
    @news.save_attachments(params[:attachments] || (params[:news] && params[:news][:uploads]))
    if @news.save
      respond_to do |format|
        format.html do
          render_attachment_warning_if_needed(@news)
          flash[:notice] = l(:notice_successful_create)
          redirect_to params[:cross_project] ? news_index_path : project_news_index_path(@project)
        end
        format.api  {render_api_ok}
      end
    else
      respond_to do |format|
        format.html {render :action => 'new'}
        format.api  {render_validation_errors(@news)}
      end
    end
  end

  def edit
  end

  def update
    @news.safe_attributes = params[:news]
    @news.save_attachments(params[:attachments] || (params[:news] && params[:news][:uploads]))
    if @news.save
      respond_to do |format|
        format.html do
          render_attachment_warning_if_needed(@news)
          flash[:notice] = l(:notice_successful_update)
          redirect_to news_path(@news)
        end
        format.api  {render_api_ok}
      end
    else
      respond_to do |format|
        format.html {render :action => 'edit'}
        format.api  {render_validation_errors(@news)}
      end
    end
  end

  def destroy
    @news.destroy
    respond_to do |format|
      format.html do
        flash[:notice] = l(:notice_successful_delete)
        redirect_to project_news_index_path(@project)
      end
      format.api  {render_api_ok}
    end
  end

  private

  def python_global_news_index_candidate_request?
    token = ENV['REDMINE_PYTHON_FRONT_NEWS_GLOBAL_INDEX_CERTIFY_TOKEN']
    marker = request.headers['X-Redmine-Python-News-Global-Index-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_NEWS_GLOBAL_INDEX_CERTIFY'] == '1' &&
                        token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String) &&
                        ActiveSupport::SecurityUtils.secure_compare(token, marker) &&
                        request.get? && request.path == '/news.json' &&
                        request.format.json? && request.query_string.empty? &&
                        request.content_length.to_i.zero?

    forbidden = %w[X-Redmine-API-Key Proxy-Authorization X-Redmine-Switch-User
                   X-Auth-Request-User X-Remote-User Remote-User X-Real-IP X-Original-URL
                   X-Rewrite-URL Forwarded If-Match If-None-Match If-Modified-Since
                   If-Unmodified-Since If-Range Range X-Redmine-Nometa
                   X-Redmine-Python-News-Index-Preflight]
    return false unless request.headers['Authorization'].nil? &&
                        forbidden.all? {|name| request.headers[name].nil?} &&
                        request.headers['Cookie'].blank?

    forwarded = request.headers.env.select {|name, _value| name.start_with?('HTTP_X_FORWARDED_')}
    if forwarded.any?
      allowed = %w[HTTP_X_FORWARDED_FOR HTTP_X_FORWARDED_HOST
                   HTTP_X_FORWARDED_PORT HTTP_X_FORWARDED_PROTO]
      return false unless forwarded.keys.sort == allowed.sort

      host = request.headers.env['HTTP_HOST']
      remote = forwarded['HTTP_X_FORWARDED_FOR']
      port = forwarded['HTTP_X_FORWARDED_PORT']
      return false unless host.is_a?(String) &&
                          host.match?(/\A[a-z0-9.-]+(?::[0-9]{1,5})?\z/i) &&
                          forwarded['HTTP_X_FORWARDED_HOST'] == host &&
                          forwarded['HTTP_X_FORWARDED_PROTO'] == 'https' &&
                          port.is_a?(String) && port.match?(/\A[1-9][0-9]{0,4}\z/) &&
                          port.to_i.between?(1, 65535) && port == (host.split(':', 2)[1] || '443') &&
                          remote.is_a?(String) && remote.bytesize <= 45 &&
                          remote.match?(/\A[0-9a-f:.]+\z/i)

      IPAddr.new(remote)
    end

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
  rescue ArgumentError, IOError, SystemCallError
    false
  end

  def track_python_global_news_index_sql
    return yield unless python_global_news_index_candidate_request?

    @python_global_news_index_sql_wrote = false
    @python_global_news_index_session_before = request.session.to_hash.deep_dup
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      @python_global_news_index_sql_wrote = true unless /\ASELECT\b/i.match?(payload[:sql].to_s.lstrip)
    end
    begin
      yield
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def python_global_news_index_builtins?
    return false unless PYTHON_GLOBAL_NEWS_INDEX_FILES.all? do |file, expected|
      Digest::SHA256.file(Rails.root.join(file)).hexdigest == expected
    end

    controller_source = File.binread(Rails.root.join('app/controllers/news_controller.rb'))
    index_source = controller_source[/\n  def index\n.*?(?=\n  def show\n)/m]
    certificate_source = controller_source[/\n  def python_global_news_index_candidate_request\?\n.*?(?=\n  def python_news_index_preflight\?\n)/m]
    return false unless index_source &&
                        Digest::SHA256.hexdigest(index_source) == PYTHON_GLOBAL_NEWS_INDEX_SOURCE_SHA &&
                        certificate_source &&
                        Digest::SHA256.hexdigest(certificate_source) == PYTHON_GLOBAL_NEWS_CERT_SOURCE_SHA

    methods = [
      [NewsController, :index, NewsController, 'app/controllers/news_controller.rb'],
      [NewsController, :track_python_global_news_index_sql, NewsController, 'app/controllers/news_controller.rb'],
      [NewsController, :python_global_news_index_candidate_request?, NewsController, 'app/controllers/news_controller.rb'],
      [NewsController, :python_global_news_index_preflight?, NewsController, 'app/controllers/news_controller.rb'],
      [NewsController, :find_optional_project, ApplicationController, 'app/controllers/application_controller.rb'],
      [NewsController, :authorize_global, ApplicationController, 'app/controllers/application_controller.rb'],
      [NewsController, :api_offset_and_limit, ApplicationController, 'app/controllers/application_controller.rb'],
      [NewsController, :record_project_usage, ApplicationController, 'app/controllers/application_controller.rb'],
      [NewsController, :sudo_mode, Redmine::SudoMode::Controller, 'lib/redmine/sudo_mode.rb'],
      [NewsController, :sudo_timestamp_valid?, Redmine::SudoMode::Controller, 'lib/redmine/sudo_mode.rb'],
      [NewsController, :update_sudo_timestamp!, Redmine::SudoMode::Controller, 'lib/redmine/sudo_mode.rb'],
      [NewsController, :track_python_users_detail_sql, ApplicationController, 'app/controllers/application_controller.rb'],
      [NewsController, :track_python_empty_search_sql, ApplicationController, 'app/controllers/application_controller.rb'],
      [NewsController, :track_python_queries_index_sql, ApplicationController, 'app/controllers/application_controller.rb'],
      [ApplicationHelper, :api_meta, ApplicationHelper, 'app/helpers/application_helper.rb'],
      [User, :name, User, 'app/models/user.rb'],
      [User, :allowed_to?, User, 'app/models/user.rb'],
      [AnonymousUser, :logged?, AnonymousUser, 'app/models/anonymous_user.rb'],
      [Redmine::Views::Builders::Structure, :encode_value,
       Redmine::Views::Builders::Structure, 'lib/redmine/views/builders/structure.rb'],
      [Redmine::Views::Builders::Json, :output,
       Redmine::Views::Builders::Json, 'lib/redmine/views/builders/json.rb'],
      [IssuesController, :python_issue_detail_json_encoder?, IssuesController, 'app/controllers/issues_controller.rb']
    ]
    return false unless methods.all? do |owner, name, expected_owner, file|
      method = owner.instance_method(name)
      method.owner == expected_owner && method.source_location&.first == Rails.root.join(file).to_s
    end

    actionpack = Gem.loaded_specs['actionpack']
    return false unless actionpack&.version.to_s == '8.1.4.1'

    forgery_source = File.join(actionpack.full_gem_path,
                               'lib/action_controller/metal/request_forgery_protection.rb')
    forgery_method = NewsController.instance_method(:verify_same_origin_request)
    return false unless forgery_method.owner == ActionController::RequestForgeryProtection &&
                        forgery_method.source_location&.first == forgery_source &&
                        Digest::SHA256.file(forgery_source).hexdigest ==
                          '01af4e9a30bc81f78ead041c27f8571c9f01a68f94d6c9450abd2e594209d051'

    sudo_method = Redmine::SudoMode.method(:was_used?)
    sudo_method.owner == Redmine::SudoMode.singleton_class &&
      sudo_method.source_location&.first == Rails.root.join('lib/redmine/sudo_mode.rb').to_s &&
      IssuesController.allocate.send(:python_issue_detail_json_encoder?)
  rescue NameError
    false
  end

  def python_global_news_index_callbacks?
    NewsController._process_action_callbacks.map do |callback|
      return false unless callback.filter.instance_of?(Symbol)

      "#{callback.kind}:#{callback.filter}"
    end == PYTHON_GLOBAL_NEWS_INDEX_CALLBACKS
  end

  def python_global_news_index_builtin_hooks?
    expected = [Redmine::Hook::ViewListener,
                Redmine::PluginCompatibility::MegaCalendarIssueGuard::HeadHook]
    listeners = Redmine::Hook.listeners
    listeners.instance_of?(Array) && [[], expected].include?(listeners.map(&:class))
  end

  def python_global_news_index_digest(values)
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

  def python_global_news_index_preflight?
    return false unless python_global_news_index_candidate_request?
    return false unless @python_global_news_index_sql_wrote == false &&
                        request.session.to_hash == @python_global_news_index_session_before &&
                        Rails.application.config.session_store == ActionDispatch::Session::CookieStore &&
                        ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i) &&
                        ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero? &&
                        ActiveSupport.escape_html_entities_in_json == true &&
                        ActiveSupport.escape_js_separators_in_json == true &&
                        ActiveSupport.use_standard_json_time_format == true &&
                        python_global_news_index_callbacks? &&
                        python_global_news_index_builtins? &&
                        Setting.rest_api_enabled? && !Setting.login_required? &&
                        Setting.user_format == :firstname_lastname &&
                        Redmine::PluginLoader.directories.empty? &&
                        Redmine::Plugin.registered_plugins.empty? &&
                        python_global_news_index_builtin_hooks? &&
                        !Redmine::SudoMode.was_used?

    anonymous = User.current
    return false unless @project.nil? && anonymous.instance_of?(AnonymousUser) &&
                        anonymous.persisted? && !anonymous.logged? && anonymous.oauth_scope.nil? &&
                        anonymous.id.instance_of?(Integer) && anonymous.id.between?(1, 2**63 - 1) &&
                        anonymous.status == Principal::STATUS_ANONYMOUS && anonymous.lastname == 'Anonymous' &&
                        AnonymousUser.unscoped.limit(2).pluck(:id, :lastname) == [[anonymous.id, 'Anonymous']]

    role = anonymous.builtin_role
    return false unless role.instance_of?(Role) && role.id.instance_of?(Integer) &&
                        role.id.between?(1, 2**63 - 1) && role.builtin == Role::BUILTIN_ANONYMOUS &&
                        role.has_permission?(:view_news) &&
                        Role.where(builtin: Role::BUILTIN_ANONYMOUS).limit(2).pluck(:id) == [role.id] &&
                        !Member.joins(:principal).where(users: {type: ['AnonymousUser', 'GroupAnonymous']}).exists?

    group_ids = GroupAnonymous.unscoped.where(type: 'GroupAnonymous').limit(2).pluck(:id)
    return false unless group_ids.one? && group_ids.first.instance_of?(Integer) &&
                        group_ids.first.between?(1, 2**63 - 1)

    group_id = group_ids.first

    role_row = Role.connection.select_one(
      "SELECT permissions, settings FROM roles WHERE id = #{role.id} LIMIT 1"
    )
    return false unless role_row &&
                        role_row['permissions'] == role.read_attribute_before_type_cast(:permissions) &&
                        role_row['settings'] == role.read_attribute_before_type_cast(:settings) &&
                        role_row['permissions'].is_a?(String) && role_row['permissions'].bytesize <= 16384 &&
                        (role_row['settings'].nil? ||
                         (role_row['settings'].is_a?(String) && role_row['settings'].bytesize <= 16384))

    return false unless @offset == 0 && @limit == 25 &&
                        @news_count.instance_of?(Integer) && @news_count.between?(0, 25) &&
                        @newss.instance_of?(Array) && @newss.length == @news_count &&
                        News.unscoped.count == @news_count &&
                        !Attachment.where(container_type: 'News').exists? &&
                        !Comment.where(commented_type: 'News').exists?

    project = @newss.first&.project
    project_id = 0
    project_name = nil
    module_id = 0
    if project
      return false unless project.instance_of?(Project) && project.active? && project.is_public? &&
                          project.parent_id.nil? && project.module_enabled?(:news) &&
                          anonymous.allowed_to?(:view_news, project)

      project_id = project.id
      project_name = project.name
      module_record = project.enabled_module('news')
      module_id = module_record&.id
      return false unless [project_id, module_id].all? do |id|
        id.instance_of?(Integer) && id.between?(1, 2**63 - 1)
      end && project_name.is_a?(String) && project_name.present? &&
             project_name.valid_encoding? && project_name.bytesize <= 4096 &&
             EnabledModule.where(project_id: project_id, name: 'news').
               limit(2).pluck(:id) == [module_id]
    end

    values = ['global-news-index-v1', anonymous.id, group_id, role.id,
              role_row['permissions'], role_row['settings'], @news_count, 0, 25,
              project_id, project_name, module_id]
    timestamps = []
    projected_items = []
    @newss.each do |news|
      return false unless news.instance_of?(News) && news.project_id == project_id &&
                          news.project == project && news.comments_count == 0 &&
                          news.id.instance_of?(Integer) && news.id.between?(1, 2**63 - 1)

      author = news.author
      return false unless author.instance_of?(User) && author.active? &&
                          author.id.instance_of?(Integer) && author.id.between?(1, 2**63 - 1) &&
                          news.author_id == author.id &&
                          author.name == "#{author.firstname} #{author.lastname}"

      names = [author.firstname, author.lastname, author.name]
      return false unless names.all? do |name|
        name.is_a?(String) && name.present? && name.valid_encoding? && name.bytesize <= 4096
      end

      text = [[news.title, 4096, true], [news.summary, 4096, false],
              [news.description, 49152, true]]
      return false unless text.all? do |value, maximum, required|
        if value.nil?
          !required
        else
          value.is_a?(String) && (!required || value.present?) &&
            value.valid_encoding? && value.bytesize <= maximum
        end
      end
      return false unless news.created_on.is_a?(Time) && news.created_on.utc_offset.zero? &&
                          news.created_on.nsec.zero?

      created_on = news.created_on.utc.iso8601
      timestamps << created_on
      values.push(news.id, project_id, author.id, author.name, news.title, news.summary,
                  news.description, created_on, 0)
      projected_items << {
        id: news.id, project: {id: project_id, name: project_name},
        author: {id: author.id, name: author.name}, title: news.title,
        summary: news.summary, description: news.description, created_on: created_on
      }
    end
    return false unless timestamps == timestamps.uniq.sort.reverse &&
                        @python_global_news_index_sql_wrote == false &&
                        request.session.to_hash == @python_global_news_index_session_before

    projection = {news: projected_items, total_count: @news_count, offset: 0, limit: 25}
    return false if projection.to_json.bytesize > 256 * 1024

    digest = python_global_news_index_digest(values)
    return false unless digest && !Redmine::SudoMode.was_used? &&
                        @python_global_news_index_sql_wrote == false &&
                        request.session.to_hash == @python_global_news_index_session_before

    head :no_content,
         'Cache-Control' => 'private, no-store',
         'X-Redmine-Python-News-Global-Index-Preflight' => 'approved',
         'X-Redmine-Python-News-Global-Index-IDs' => @newss.map(&:id).join(','),
         'X-Redmine-Python-News-Global-Index-Count' => @news_count.to_s,
         'X-Redmine-Python-News-Global-Index-Project-ID' => project_id.to_s,
         'X-Redmine-Python-News-Global-Index-Anonymous-ID' => anonymous.id.to_s,
         'X-Redmine-Python-News-Global-Index-Group-ID' => group_id.to_s,
         'X-Redmine-Python-News-Global-Index-Role-ID' => role.id.to_s,
         'X-Redmine-Python-News-Global-Index-Role-Digest' => Digest::SHA256.hexdigest(role_row['permissions']),
         'X-Redmine-Python-News-Global-Index-Digest' => digest
    true
  rescue ArgumentError, EncodingError, TypeError, IOError, SystemCallError, ActiveRecord::ActiveRecordError
    false
  end

  def python_news_index_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_NEWS_INDEX_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-News-Index-Preflight']
    user = User.current
    return false unless @project && @project.id.is_a?(Integer) && @project.id.positive?
    return false unless request.get? && request.format.json? && request.query_string.empty?
    return false unless request.path == "/projects/#{@project.id}/news.json" && params[:project_id].to_s == @project.id.to_s
    return false unless user.instance_of?(AnonymousUser) && user.id.is_a?(Integer) && user.id.positive?

    unsupported_headers = %w[If-Match If-None-Match If-Modified-Since If-Unmodified-Since If-Range Range X-Redmine-Nometa]
    return false if unsupported_headers.any? {|name| !request.headers[name].nil?}
    return false unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    return false unless Setting.rest_api_enabled? && !Setting.login_required? && Setting.user_format == :firstname_lastname
    return false unless ENV['TZ'] == 'UTC' && Time.now.getlocal.utc_offset.zero?
    return false unless @project.active? && @project.is_public? && @project.enabled_module('news')

    group_ids = GroupAnonymous.unscoped.where(:type => 'GroupAnonymous').limit(2).pluck(:id)
    roles = Role.unscoped.where(:builtin => Role::BUILTIN_ANONYMOUS).limit(2).to_a
    return false unless group_ids.one? && roles.one?

    group_id, role = group_ids.first, roles.first
    return false unless group_id.is_a?(Integer) && group_id.positive? && role.id.is_a?(Integer) && role.id.positive?
    return false if Member.where(:project_id => @project.id, :user_id => [user.id, group_id]).exists?
    return false unless user.allowed_to?(:view_news, @project) && role.allowed_to?(:view_news)

    raw_permissions = role.read_attribute_before_type_cast(:permissions)
    return false unless raw_permissions.is_a?(String)
    return false unless token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker

    plugin_directories = Redmine::PluginLoader.directories
    return false unless plugin_directories.is_a?(Array) && plugin_directories.empty?
    return false unless Redmine::Plugin.registered_plugins.empty?
    return false unless ActiveSupport::SecurityUtils.secure_compare(token, marker)

    head :no_content,
         'X-Redmine-Python-News-Index-Preflight' => 'approved',
         'X-Redmine-Python-News-Index-Project-ID' => @project.id.to_s,
         'X-Redmine-Python-News-Index-Anonymous-ID' => user.id.to_s,
         'X-Redmine-Python-News-Index-Group-ID' => group_id.to_s,
         'X-Redmine-Python-News-Index-Role-ID' => role.id.to_s,
         'X-Redmine-Python-News-Index-Role-Digest' => Digest::SHA256.hexdigest(raw_permissions)
    true
  end

  def python_project_news_index_xml_candidate_request?
    action_name == 'index' && request.get? && request.format.xml? &&
      request.headers['X-Redmine-Python-Project-News-Index-Xml-Preflight'].present?
  end

  def track_python_project_news_index_xml_sql
    return yield unless python_project_news_index_xml_candidate_request?

    @python_project_news_index_xml_sql_wrote = false
    @python_project_news_index_xml_session_before = request.session.to_hash.deep_dup
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      sql = payload[:sql].to_s.lstrip
      readonly_schema = %w[users roles settings news projects enabled_modules members
                           member_roles comments reactions].any? do |table|
        sql == %(PRAGMA table_xinfo("#{table}"))
      end
      readonly_select = /\ASELECT\b/i.match?(sql) && !/;|--|\/\*|\*\//.match?(sql)
      @python_project_news_index_xml_sql_wrote = true unless readonly_select || readonly_schema
    end
    begin
      yield
      if @python_project_news_index_xml_approved &&
         (@python_project_news_index_xml_sql_wrote ||
          request.session.to_hash != @python_project_news_index_xml_session_before)
        response.headers.keys.grep(/\AX-Redmine-Python-Project-News-Index-Xml-/i).each do |name|
          response.headers.delete(name)
        end
      end
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def python_project_news_index_xml_digest(values)
    encoded = "redmine.news.index.xml.approval.v1\0".b + [values.length].pack('n')
    values.each do |value|
      kind, raw = case value
                  when nil then ['N', ''.b]
                  when true then ['B', "\1".b]
                  when false then ['B', "\0".b]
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

  def python_project_news_index_xml_text?(value, max_bytes, required: false)
    return !required if value.nil?
    return false unless value.is_a?(String) && (!required || !value.empty?) &&
                        value.valid_encoding? && value.bytesize <= max_bytes

    value.each_codepoint.all? do |point|
      [9, 10, 13].include?(point) ||
        (point.between?(32, 0xd7ff) && !point.between?(0x80, 0x9f)) ||
        point.between?(0xe000, 0xfffd) || point.between?(0x10000, 0x10ffff)
    end
  end

  def python_project_news_index_xml_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_PROJECT_NEWS_INDEX_XML_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Project-News-Index-Xml-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_PROJECT_NEWS_INDEX_XML_OWNER'] == '1' &&
                        token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String) &&
                        ActiveSupport::SecurityUtils.secure_compare(token, marker)
    return false unless @project.instance_of?(Project) && @project.id.is_a?(Integer) &&
                        @project.id.between?(1, 2**63 - 1) &&
                        request.path == "/projects/#{@project.id}/news.xml" &&
                        params[:project_id].to_s == @project.id.to_s &&
                        request.query_string.empty? && request.content_length.to_i.zero? &&
                        request.headers['Accept-Encoding'] == 'identity'
    return false unless request.env.keys.grep(/\AHTTP_X_REDMINE_PYTHON_/).sort ==
                        %w[HTTP_X_REDMINE_PYTHON_PROJECT_NEWS_INDEX_XML_PREFLIGHT]

    identity_headers = %w[Authorization Proxy-Authorization Cookie X-Redmine-API-Key
                          X-Redmine-Switch-User X-Auth-Request-User X-Remote-User Remote-User
                          Forwarded X-Real-IP X-Original-URL X-Rewrite-URL X-Redmine-Nometa]
    return false unless identity_headers.all? {|name| request.headers[name].blank?}
    return false if %w[If-Match If-None-Match If-Modified-Since If-Unmodified-Since
                       If-Range Range].any? {|name| request.headers[name].present?}
    return false unless request.env.keys.grep(/\AHTTP_X_FORWARDED_/).sort == %w[
      HTTP_X_FORWARDED_FOR HTTP_X_FORWARDED_HOST HTTP_X_FORWARDED_PORT HTTP_X_FORWARDED_PROTO
    ]

    expected_host = ENV['REDMINE_PYTHON_FRONT_PROJECT_NEWS_INDEX_XML_PUBLIC_HOST'].to_s
    return false unless expected_host.match?(/\A[a-z0-9.-]+(?::[0-9]{1,5})?\z/i) &&
                        request.get_header('HTTP_HOST') == expected_host &&
                        request.get_header('HTTP_X_FORWARDED_HOST') == expected_host &&
                        request.get_header('HTTP_X_FORWARDED_PROTO') == 'https' &&
                        request.get_header('HTTP_X_FORWARDED_PORT') ==
                          (expected_host.split(':', 2)[1] || '443')

    peer = request.get_header('HTTP_X_FORWARDED_FOR').to_s
    return false unless peer.bytesize.between?(3, 45) && !peer.match?(/[\s,]/) && IPAddr.new(peer).to_s

    if (body = request.body)
      return false unless body.respond_to?(:pos) && body.respond_to?(:seek)

      position = body.pos
      begin
        body.rewind
        return false unless body.read(1).to_s.empty?
      ensure
        body.seek(position)
      end
    end
    return false unless @python_project_news_index_xml_sql_wrote == false &&
                        request.session.to_hash == @python_project_news_index_xml_session_before &&
                        ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i) &&
                        ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero? &&
                        Setting.rest_api_enabled? && !Setting.login_required? &&
                        Setting.user_format == :firstname_lastname &&
                        Redmine::ProjectNewsIndexXmlOwnerGuard.current?(self)

    anonymous = User.current
    return false unless anonymous.instance_of?(AnonymousUser) && anonymous.persisted? &&
                        !anonymous.logged? && !anonymous.admin? && anonymous.oauth_scope.nil? &&
                        anonymous.id.is_a?(Integer) && anonymous.id.between?(1, 2**63 - 1) &&
                        anonymous.status == Principal::STATUS_ANONYMOUS &&
                        anonymous.lastname == 'Anonymous'

    role = anonymous.builtin_role
    return false unless role.instance_of?(Role) && role.id.is_a?(Integer) &&
                        role.id.between?(1, 2**63 - 1) &&
                        role.builtin == Role::BUILTIN_ANONYMOUS &&
                        role.allowed_to?(:view_news) && anonymous.allowed_to?(:view_news, @project)

    anonymous_ids = Principal.unscoped.where(:type => 'AnonymousUser').limit(2).pluck(:id)
    group_ids = Principal.unscoped.where(:type => 'GroupAnonymous').limit(2).pluck(:id)
    role_ids = Role.unscoped.where(:builtin => Role::BUILTIN_ANONYMOUS).limit(2).pluck(:id)
    return false unless anonymous_ids == [anonymous.id] && group_ids.one? &&
                        group_ids.first.is_a?(Integer) && group_ids.first.positive? &&
                        role_ids == [role.id]
    return false if Member.where(:project_id => @project.id,
                                 :user_id => [anonymous.id, group_ids.first]).exists?

    module_rows = EnabledModule.where(:project_id => @project.id, :name => 'news').limit(2).pluck(:id)
    return false unless @project.active? && @project.is_public? && @project.parent_id.nil? &&
                        @project.enabled_module('news') && module_rows.one? &&
                        python_project_news_index_xml_text?(@project.name, 4096, required: true)

    raw_role = ActiveRecord::Base.connection.select_one(
      "SELECT permissions, settings FROM roles WHERE id = #{role.id} LIMIT 1"
    )
    return false unless raw_role && raw_role['permissions'].is_a?(String) &&
                        raw_role['permissions'].bytesize <= 16_384 &&
                        (raw_role['settings'].nil? || raw_role['settings'].is_a?(String) &&
                          raw_role['settings'].bytesize <= 16_384)
    return false unless @offset == 0 && @limit == 25 &&
                        @news_count.is_a?(Integer) && @news_count.between?(0, 25) &&
                        @newss.is_a?(Array) && @newss.length == @news_count &&
                        @project.news.visible.count == @news_count &&
                        @newss.map(&:created_on).uniq.length == @newss.length

    values = ['redmine.news.index.xml.approval.v1', @project.id, expected_host,
              anonymous.id, role.id, group_ids.first, raw_role['permissions'],
              raw_role['settings'], module_rows.first, @project.name, @news_count, 0, 25]
    @newss.each do |news|
      return false unless news.instance_of?(News) && news.project_id == @project.id &&
                          news.id.is_a?(Integer) && news.id.between?(1, 2**63 - 1) &&
                          news.author.instance_of?(User) && news.author.id == news.author_id &&
                          news.author_id.is_a?(Integer) && news.author_id.between?(1, 2**63 - 1) &&
                          news.created_on.is_a?(Time) && news.created_on.usec.zero?

      author = news.author
      fields = [[news.title, 4096, true], [news.summary, 4096, false],
                [news.description, 4096, true], [author.firstname, 4096, true],
                [author.lastname, 4096, true], [author.name, 8193, true]]
      return false unless fields.all? do |value, limit, required|
        python_project_news_index_xml_text?(value, limit, required: required)
      end

      values.push(news.id, author.id, news.title, news.summary, news.description,
                  news.created_on.utc.iso8601, author.firstname, author.lastname,
                  author.name)
    end
    digest = python_project_news_index_xml_digest(values)
    return false unless digest

    head :no_content,
         'Cache-Control' => 'private, no-store',
         'X-Redmine-Python-Project-News-Index-Xml-Preflight' => 'approved',
         'X-Redmine-Python-Project-News-Index-Xml-Project-ID' => @project.id.to_s,
         'X-Redmine-Python-Project-News-Index-Xml-Digest' => digest
    @python_project_news_index_xml_approved = true
    true
  rescue ArgumentError, EncodingError, TypeError, IOError, SystemCallError, ActiveRecord::ActiveRecordError
    false
  end

  def python_news_global_index_xml_candidate_request?
    action_name == 'index' && request.get? && request.format.xml? &&
      request.path == '/news.xml' &&
      !request.headers['X-Redmine-Python-News-Global-Index-Xml-Preflight'].nil?
  end

  def track_python_news_global_index_xml_sql
    return yield unless python_news_global_index_xml_candidate_request?

    @python_news_global_index_xml_sql_wrote = false
    @python_news_global_index_xml_session_before = request.session.to_hash.deep_dup
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      sql = payload[:sql].to_s.lstrip
      readonly_schema = %w[users roles settings news projects enabled_modules members
                           attachments comments].any? do |table|
        sql == %(PRAGMA table_xinfo("#{table}"))
      end
      readonly_select = /\ASELECT\b/i.match?(sql) && !/;|--|\/\*|\*\//.match?(sql)
      @python_news_global_index_xml_sql_wrote = true unless readonly_select || readonly_schema
    end
    begin
      yield
      if @python_news_global_index_xml_approved &&
         (@python_news_global_index_xml_sql_wrote ||
          request.session.to_hash != @python_news_global_index_xml_session_before)
        response.headers.keys.grep(/\AX-Redmine-Python-News-Global-Index-Xml-/i).each do |name|
          response.headers.delete(name)
        end
      end
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def python_news_global_index_xml_digest(values)
    encoded = "redmine.news.global.index.xml.approval.v1\0".b
    encoded << [values.length].pack('n')
    values.each do |value|
      kind, raw = case value
                  when nil then ['N', ''.b]
                  when Integer
                    return nil unless value.between?(-(2**63 - 1), 2**63 - 1)

                    ['I', value.to_s.b]
                  when String then ['S', value.encode(Encoding::UTF_8).b]
                  else return nil
                  end
      encoded << kind << [raw.bytesize].pack('N') << raw
    end
    Digest::SHA256.hexdigest(encoded)
  end

  def python_news_global_index_xml_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_NEWS_GLOBAL_INDEX_XML_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-News-Global-Index-Xml-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_NEWS_GLOBAL_INDEX_XML_OWNER'] == '1' &&
                        token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String) &&
                        ActiveSupport::SecurityUtils.secure_compare(token, marker)
    return false unless request.get? && request.format.xml? && request.path == '/news.xml' &&
                        request.query_string.empty? && request.content_length.to_i.zero? &&
                        request.headers['Accept-Encoding'] == 'identity' && @project.nil? &&
                        request.env.keys.grep(/\AHTTP_X_REDMINE_PYTHON_/).sort == %w[
                          HTTP_X_REDMINE_PYTHON_NEWS_GLOBAL_INDEX_XML_PREFLIGHT
                        ]

    forbidden = %w[Authorization Proxy-Authorization Cookie X-Redmine-API-Key
                   X-Redmine-Switch-User X-Auth-Request-User X-Remote-User Remote-User
                   API-Key X-API-Key X-Auth-Token X-Access-Token Forwarded X-Real-IP
                   X-Original-URL X-Rewrite-URL X-Redmine-Nometa If-Match If-None-Match
                   If-Modified-Since If-Unmodified-Since If-Range Range]
    return false if forbidden.any? {|name| request.env.key?("HTTP_#{name.upcase.tr('-', '_')}")}
    return false unless request.env.keys.grep(/\AHTTP_X_FORWARDED_/).sort == %w[
      HTTP_X_FORWARDED_FOR HTTP_X_FORWARDED_HOST HTTP_X_FORWARDED_PORT HTTP_X_FORWARDED_PROTO
    ]

    host = ENV['REDMINE_PYTHON_FRONT_NEWS_GLOBAL_INDEX_XML_PUBLIC_HOST'].to_s
    return false unless host.match?(/\A[a-z0-9.-]+(?::[0-9]{1,5})?\z/i) &&
                        request.get_header('HTTP_HOST') == host &&
                        request.get_header('HTTP_X_FORWARDED_HOST') == host &&
                        request.get_header('HTTP_X_FORWARDED_PROTO') == 'https' &&
                        request.get_header('HTTP_X_FORWARDED_PORT') ==
                          (host.split(':', 2)[1] || '443') && request.base_url == "https://#{host}"

    peer = request.get_header('HTTP_X_FORWARDED_FOR').to_s
    return false unless peer.bytesize.between?(3, 45) && !peer.match?(/[\s,]/) &&
                        IPAddr.new(peer).to_s == peer

    if (body = request.body)
      return false unless body.respond_to?(:pos) && body.respond_to?(:seek)

      position = body.pos
      begin
        body.rewind
        return false unless body.read(1).to_s.empty?
      ensure
        body.seek(position)
      end
    end

    return false unless @python_news_global_index_xml_sql_wrote == false &&
                        request.session.to_hash == @python_news_global_index_xml_session_before &&
                        Rails.application.config.session_store == ActionDispatch::Session::CookieStore &&
                        ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i) &&
                        ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero? &&
                        Setting.rest_api_enabled? && !Setting.login_required? &&
                        Setting.user_format == :firstname_lastname &&
                        Redmine::NewsGlobalIndexXmlOwnerGuard.current?(self)

    anonymous = User.current
    return false unless anonymous.instance_of?(AnonymousUser) && anonymous.persisted? &&
                        anonymous.status == Principal::STATUS_ANONYMOUS &&
                        !anonymous.logged? && anonymous.oauth_scope.nil? &&
                        anonymous.lastname == 'Anonymous' &&
                        anonymous.id.instance_of?(Integer) &&
                        anonymous.id.between?(1, 2**63 - 1)

    anonymous_rows = User.unscoped.where(:type => 'AnonymousUser').limit(2).
      pluck(:id, :type, :status, :lastname)
    return false unless anonymous_rows == [[anonymous.id, 'AnonymousUser',
                                            Principal::STATUS_ANONYMOUS, 'Anonymous']]

    group_rows = Principal.unscoped.where(:type => 'GroupAnonymous').limit(2).
      pluck(:id, :type, :status)
    return false unless group_rows.length == 1 &&
                        group_rows.first[0].instance_of?(Integer) &&
                        group_rows.first[0].between?(1, 2**63 - 1)

    group_id, group_type, group_status = group_rows.first
    role_rows = Role.unscoped.where(:builtin => Role::BUILTIN_ANONYMOUS).limit(2).to_a
    return false unless role_rows.length == 1 &&
                        role_rows.first.id == anonymous.builtin_role.id &&
                        role_rows.first.has_permission?(:view_news)

    role = role_rows.first
    role_id = role.id
    return false unless role_id.instance_of?(Integer) && role_id.between?(1, 2**63 - 1) &&
                        !Member.unscoped.where(:user_id => [anonymous.id, group_id]).exists?

    role_raw = Role.connection.select_one(
      "SELECT permissions, settings FROM roles WHERE id = #{role_id} LIMIT 1"
    )
    return false unless role_raw && role_raw['permissions'].instance_of?(String) &&
                        role_raw['permissions'].valid_encoding? &&
                        role_raw['permissions'].bytesize.between?(1, 16_384) &&
                        (role_raw['settings'].nil? ||
                         (role_raw['settings'].instance_of?(String) &&
                          role_raw['settings'].valid_encoding? &&
                          role_raw['settings'].bytesize <= 16_384))

    setting_values = %w[rest_api_enabled login_required user_format].map do |name|
      rows = Setting.unscoped.where(:name => name).limit(2).pluck(:value)
      return false if rows.length > 1

      rows.first
    end
    return false unless setting_values[0] == '1' &&
                        [nil, '0'].include?(setting_values[1]) &&
                        [nil, 'firstname_lastname'].include?(setting_values[2]) &&
                        @offset == 0 && @limit == 25 &&
                        @news_count.instance_of?(Integer) && @news_count.between?(0, 25) &&
                        @newss.instance_of?(Array) && @newss.length == @news_count &&
                        News.unscoped.count == @news_count &&
                        News.visible.count == @news_count &&
                        !Attachment.where(:container_type => 'News').exists? &&
                        !Comment.where(:commented_type => 'News').exists?

    project = @newss.first&.project
    project_id = 0
    project_name = nil
    project_status = nil
    project_public = nil
    project_parent_id = nil
    module_id = nil
    module_name = nil
    if project
      return false unless project.instance_of?(Project) && project.active? &&
                          project.is_public? && project.parent_id.nil? &&
                          project.module_enabled?(:news) &&
                          anonymous.allowed_to?(:view_news, project) &&
                          python_project_news_index_xml_text?(project.name, 4096, required: true)

      project_id = project.id
      project_name = project.name
      project_status = project.status
      project_public = project.is_public? ? 1 : 0
      project_parent_id = project.parent_id
      return false unless project_id.instance_of?(Integer) &&
                          project_id.between?(1, 2**63 - 1)

      modules = EnabledModule.unscoped.where(:project_id => project_id,
                                             :name => 'news').limit(2).pluck(:id, :name)
      return false unless modules.length == 1 && modules.first[0].instance_of?(Integer) &&
                          modules.first[0].between?(1, 2**63 - 1)

      module_id, module_name = modules.first
    end
    return false if @news_count.positive? && project.nil?

    values = ['redmine.news.global.index.xml.approval.v1', host,
              anonymous.id, anonymous.type, anonymous.status, anonymous.lastname,
              group_id, group_type, group_status, role_id, role.builtin,
              role_raw['permissions'], role_raw['settings'], *setting_values,
              project_id, project_name, project_status, project_public,
              project_parent_id, module_id, module_name, @news_count, 0, 25]
    timestamps = []
    @newss.each do |news|
      return false unless news.instance_of?(News) &&
                          news.id.instance_of?(Integer) && news.id.between?(1, 2**63 - 1) &&
                          news.project_id == project_id && news.project == project &&
                          news.comments_count == 0

      author = news.author
      return false unless author.instance_of?(User) && author.active? &&
                          author.status == Principal::STATUS_ACTIVE &&
                          author.id.instance_of?(Integer) && author.id.between?(1, 2**63 - 1) &&
                          news.author_id == author.id &&
                          author.name == "#{author.firstname} #{author.lastname}"

      text = [[news.title, 4096, true], [news.summary, 4096, false],
              [news.description, 49_152, true], [author.firstname, 4096, true],
              [author.lastname, 4096, true], [author.name, 8193, true]]
      return false unless text.all? do |value, maximum, required|
        python_project_news_index_xml_text?(value, maximum, required: required)
      end
      return false unless news.created_on.is_a?(Time) &&
                          news.created_on.utc_offset.zero? && news.created_on.nsec.zero?

      created_on = news.created_on.utc.iso8601
      timestamps << created_on
      values.push(news.id, project_id, author.id, author.type, author.status,
                  author.firstname, author.lastname, author.name,
                  news.title, news.summary, news.description, created_on)
    end
    return false unless timestamps == timestamps.uniq.sort.reverse &&
                        @python_news_global_index_xml_sql_wrote == false &&
                        request.session.to_hash == @python_news_global_index_xml_session_before

    digest = python_news_global_index_xml_digest(values)
    return false unless digest

    head :no_content,
         'Cache-Control' => 'private, no-store',
         'X-Redmine-Python-News-Global-Index-Xml-Preflight' => 'approved',
         'X-Redmine-Python-News-Global-Index-Xml-Count' => @news_count.to_s,
         'X-Redmine-Python-News-Global-Index-Xml-Project-ID' => project_id.to_s,
         'X-Redmine-Python-News-Global-Index-Xml-Digest' => digest
    @python_news_global_index_xml_approved = true
    true
  rescue ArgumentError, EncodingError, TypeError, IOError, SystemCallError,
         ActiveRecord::ActiveRecordError
    false
  end

  def python_news_detail_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_NEWS_DETAIL_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-News-Detail-Preflight']
    return false unless @news && @project && @news.id.is_a?(Integer) && @news.id.positive?
    return false unless request.get? && request.format.json? && request.query_string.empty?
    return false unless request.path == "/news/#{@news.id}.json" && params[:id].to_s == @news.id.to_s
    return false unless @news.project_id == @project.id && @news.author.instance_of?(User)
    return false unless @news.author_id == @news.author.id && @news.author_id.is_a?(Integer) && @news.author_id.positive?

    unsupported_headers = %w[If-Match If-None-Match If-Modified-Since If-Unmodified-Since If-Range Range X-Redmine-Nometa]
    return false if unsupported_headers.any? {|name| !request.headers[name].nil?}
    return false unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    return false unless Setting.rest_api_enabled? && Setting.user_format == :firstname_lastname
    return false unless ENV['TZ'] == 'UTC' && Time.now.getlocal.utc_offset.zero?
    return false unless @project.active? && @project.is_public? && @project.enabled_module('news')
    return false unless token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker

    plugin_directories = Redmine::PluginLoader.directories
    return false unless plugin_directories.is_a?(Array) && plugin_directories.empty?
    return false unless Redmine::Plugin.registered_plugins.empty?
    return false unless ActiveSupport::SecurityUtils.secure_compare(token, marker)

    head :no_content,
         'X-Redmine-Python-News-Detail-Preflight' => 'approved',
         'X-Redmine-Python-News-Detail-Project-ID' => @project.id.to_s,
         'X-Redmine-Python-News-Detail-Author-ID' => @news.author_id.to_s
    true
  end

  def news_detail_xml_marked?
    action_name == 'show' && request.get? &&
      request.headers['X-Redmine-Python-News-Detail-Xml-Preflight'].present?
  end

  def track_python_news_detail_xml_sql
    return yield unless news_detail_xml_marked?

    @python_news_detail_xml_sql_wrote = false
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      sql = payload[:sql].to_s.lstrip
      readonly_schema = %w[users roles settings news projects enabled_modules members
                           member_roles comments attachments reactions user_preferences].any? do |table|
        sql == %(PRAGMA table_xinfo("#{table}"))
      end
      readonly_select = /\ASELECT\b/i.match?(sql) && !/;|--|\/\*|\*\//.match?(sql)
      @python_news_detail_xml_sql_wrote = true unless readonly_select || readonly_schema
    end
    begin
      yield
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def guard_python_news_detail_xml_builtins
    return unless news_detail_xml_marked?

    anonymous = Principal.unscoped.where(:type => 'AnonymousUser', :lastname => 'Anonymous').
                limit(2).pluck(:id, :status)
    roles = Role.unscoped.where(:builtin => Role::BUILTIN_ANONYMOUS).limit(2).pluck(:id)
    groups = Principal.unscoped.where(:type => 'GroupAnonymous').limit(2).pluck(:id)
    if anonymous.length == 1 && anonymous.first.second == Principal::STATUS_ANONYMOUS &&
       [roles, groups].all? {|ids| ids.length == 1 && ids.first.is_a?(Integer)}
      @python_news_detail_xml_builtins = [anonymous.first.first, roles.first, groups.first]
    end
  end

  def python_news_detail_xml_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_NEWS_DETAIL_XML_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-News-Detail-Xml-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_NEWS_DETAIL_XML_OWNER'] == '1' &&
                        token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String) &&
                        ActiveSupport::SecurityUtils.secure_compare(token, marker)
    return false unless request.get? && request.format.xml? &&
                        @news.instance_of?(News) && @project.instance_of?(Project) &&
                        @news.id.is_a?(Integer) && @news.id.between?(1, 2**63 - 1) &&
                        request.path == "/news/#{@news.id}.xml" && params[:id].to_s == @news.id.to_s &&
                        request.query_string.empty? && request.content_length.to_i.zero? &&
                        request.headers['Accept-Encoding'] == 'identity'

    identity_headers = %w[Authorization Proxy-Authorization Cookie X-Redmine-API-Key
                          X-Redmine-Switch-User X-Auth-Request-User X-Remote-User Remote-User
                          Forwarded X-Real-IP X-Original-URL X-Rewrite-URL X-Redmine-Nometa]
    return false unless identity_headers.all? {|name| request.headers[name].blank?}
    return false if %w[If-Match If-None-Match If-Modified-Since If-Unmodified-Since
                       If-Range Range].any? {|name| request.headers[name].present?}
    return false unless request.env.keys.grep(/\AHTTP_X_FORWARDED_/).sort == %w[
      HTTP_X_FORWARDED_FOR HTTP_X_FORWARDED_HOST HTTP_X_FORWARDED_PORT HTTP_X_FORWARDED_PROTO
    ]

    expected_host = ENV['REDMINE_PYTHON_FRONT_NEWS_DETAIL_XML_PUBLIC_HOST'].to_s
    return false unless expected_host.match?(/\A[a-z0-9.-]+(?::[0-9]{1,5})?\z/i) &&
                        request.get_header('HTTP_HOST') == expected_host &&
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
    return false unless @python_news_detail_xml_builtins.is_a?(Array) &&
                        @python_news_detail_xml_builtins.length == 3 &&
                        @python_news_detail_xml_sql_wrote == false &&
                        ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i) &&
                        ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero? &&
                        Setting.rest_api_enabled? && !Setting.login_required? &&
                        Setting.user_format == :firstname_lastname &&
                        Redmine::PluginLoader.directories == [] &&
                        Redmine::Plugin.registered_plugins.empty? &&
                        Redmine::NewsDetailXmlOwnerGuard.current?(self)

    anonymous = User.current
    anonymous_id, role_id, group_id = @python_news_detail_xml_builtins
    return false unless anonymous.instance_of?(AnonymousUser) && anonymous.persisted? &&
                        !anonymous.logged? && !anonymous.admin? &&
                        anonymous.id == anonymous_id &&
                        anonymous.status == Principal::STATUS_ANONYMOUS &&
                        anonymous.lastname == 'Anonymous' &&
                        Principal.unscoped.where(:type => 'AnonymousUser', :lastname => 'Anonymous').
                          limit(2).pluck(:id, :status) == [[anonymous_id, Principal::STATUS_ANONYMOUS]] &&
                        Role.unscoped.where(:builtin => Role::BUILTIN_ANONYMOUS).limit(2).pluck(:id) == [role_id] &&
                        Principal.unscoped.where(:type => 'GroupAnonymous').limit(2).pluck(:id) == [group_id]

    role = Role.find_by(:id => role_id, :builtin => Role::BUILTIN_ANONYMOUS)
    return false unless role && anonymous.builtin_role.id == role_id &&
                        role.allowed_to?(:view_news) && anonymous.allowed_to?(:view_news, @project) &&
                        @news.visible?(anonymous) &&
                        Member.where(:user_id => [anonymous_id, group_id]).none?

    settings = Setting.where(:name => %w[login_required rest_api_enabled reactions_enabled user_format]).
               order(:name, :id).pluck(:name, :value)
    return false unless settings == [['login_required', '0'], ['reactions_enabled', '1'],
                                     ['rest_api_enabled', '1'],
                                     ['user_format', 'firstname_lastname']] ||
                        settings == [['login_required', '0'], ['reactions_enabled', '0'],
                                     ['rest_api_enabled', '1'],
                                     ['user_format', 'firstname_lastname']]
    return false unless @project.id.is_a?(Integer) && @project.id.between?(1, 2**63 - 1) &&
                        @news.project_id == @project.id &&
                        @project.active? && @project.is_public? && @project.visible?(anonymous) &&
                        @project.parent_id.nil? && @project.parent.nil? &&
                        @project.enabled_module('news') &&
                        EnabledModule.where(:project_id => @project.id, :name => 'news').count == 1

    author = @news.author
    return false unless author.instance_of?(User) && author.id.is_a?(Integer) &&
                        author.id.between?(1, 2**63 - 1) && @news.author_id == author.id &&
                        !@news.comments.exists? && !@news.attachments.exists?

    raw_permission_bytes = ActiveRecord::Base.connection.select_value(
      ActiveRecord::Base.send(:sanitize_sql_array,
                              ['SELECT length(CAST(permissions AS BLOB)) FROM roles WHERE id = ?', role_id])
    )
    return false unless raw_permission_bytes.nil? ||
                        raw_permission_bytes.is_a?(Integer) && raw_permission_bytes <= 16_384

    raw_permissions = ActiveRecord::Base.connection.select_value(
      ActiveRecord::Base.send(:sanitize_sql_array, ['SELECT permissions FROM roles WHERE id = ?', role_id])
    )
    return false unless raw_permissions.nil? || raw_permissions.is_a?(String) &&
                        raw_permissions.valid_encoding? && raw_permissions.bytesize <= 16_384

    fields = [@news.title, @news.summary, @news.description, @project.name,
              author.firstname, author.lastname, author.name]
    limits = [4096, 4096, 48 * 1024, 4096, 4096, 4096, 8192]
    return false unless fields.zip(limits).all? do |value, limit|
      value.nil? || value.is_a?(String) && value.valid_encoding? &&
        value.bytesize <= limit && value.each_codepoint.all? do |point|
          [9, 10, 13].include?(point) ||
            (point.between?(32, 0xd7ff) && !point.between?(0x80, 0x9f)) ||
            point.between?(0xe000, 0xfffd) || point.between?(0x10000, 0x10ffff)
        end
    end
    return false unless [fields[0], fields[2], fields[3], fields[4], fields[5], fields[6]].all?(String) &&
                        @news.created_on.is_a?(Time) && @news.created_on.usec.zero?

    values = ['redmine.news.detail.xml.approval.v1', @news.id, expected_host,
              @project.id, author.id, anonymous_id, role_id, group_id, raw_permissions,
              'login_required=0', 'rest_api_enabled=1', 'user_format=firstname_lastname',
              "reactions_enabled=#{settings[1][1]}", true, true, true, true,
              *fields, @news.created_on.utc.iso8601,
              'comments=0', 'attachments=0', 'anonymous_memberships=0',
              'group_anonymous_memberships=0']
    return false unless @python_news_detail_xml_sql_wrote == false && !Redmine::SudoMode.was_used?

    framed = "redmine.news.detail.xml.approval.v1\0".b + [values.length].pack('n')
    values.each do |value|
      kind, raw = case value
                  when nil then ['N', ''.b]
                  when true then ['B', "\x01".b]
                  when false then ['B', "\x00".b]
                  when Integer then ['I', value.to_s.b]
                  when String then ['S', value.encode(Encoding::UTF_8).b]
                  end
      return false unless kind && raw && raw.bytesize <= 2**32 - 1

      framed << kind.b << [raw.bytesize].pack('N') << raw
    end
    head :no_content,
         'Cache-Control' => 'private, no-store',
         'X-Redmine-Python-News-Detail-Xml-Preflight' => 'approved',
         'X-Redmine-Python-News-Detail-Xml-Id' => @news.id.to_s,
         'X-Redmine-Python-News-Detail-Xml-Digest' => Digest::SHA256.hexdigest(framed)
    true
  rescue ArgumentError, EncodingError, IOError, SystemCallError, TypeError,
         ActiveRecord::ActiveRecordError
    false
  end
end
