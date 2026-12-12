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
require 'redmine/views/builders/json'

class UsersController < ApplicationController
  PYTHON_USERS_INDEX_VIEW_SHA256 = '6ae7761d391770ab538265788509ac978a4f81dfd00aa58a63d600eacbeda4fc'
  PYTHON_USERS_INDEX_STRUCTURE_SHA256 = '33fd36e7993d53b0adff93b1c65790befeb625bfbe372a79adb75499bb88981b'
  PYTHON_USERS_INDEX_JSON_SHA256 = '119d4369ff99807077bc78684be8270d61d88e10ae302405a5697f8a7dee5fd9'
  PYTHON_USERS_INDEX_AS_JSON_SHA256 = 'fb318589f6f1c6fe97bbafaf0b2e93528f53aa518f359fc83ffeda01521cae1c'
  PYTHON_USERS_INDEX_ENCODING_SHA256 = '429aa42e84467324d7bdef291fc6e1e695dceb2882a3826e43170a6a4fef765f'
  PYTHON_USERS_INDEX_JSON_CODER_SHA256 = '4517bbea2ec577573dae3b065171e9c2fb73c2b47952a0359c7ae13e8c9dafb1'
  PYTHON_USERS_INDEX_JSON_STATE_SHA256 = '4eb20f9738d4be3df512b1e7adfef44e6dc72c47167c340b2eb27d1a79ff679f'
  PYTHON_USERS_INDEX_JSON_V3_CODER_SHA256 = 'f8567b712f3bfada3c3a49c5795c98f515a0b0e39f10d46f2982b469526df0de'
  PYTHON_USERS_INDEX_JSON_V3_STATE_SHA256 = '103dae0b2e13aa9dd5e9985f83480c3db34522f4a6601b4ccc3b4108de0b4ec3'
  PYTHON_USERS_INDEX_MAX_ROWS = 25
  PYTHON_USERS_INDEX_MAX_TEXT_BYTES = 4096

  layout 'admin'
  self.main_menu = false

  prepend_around_action :track_python_users_index_sql, :only => :index
  before_action :require_admin, :except => :show
  before_action lambda {find_user(false)}, :only => :show
  before_action :find_user, :only => [:edit, :update, :destroy]
  accept_api_auth :index, :show, :create, :update, :destroy

  helper :sort
  include SortHelper
  helper :custom_fields
  include CustomFieldsHelper
  include UsersHelper
  helper :principal_memberships
  helper :activities
  include ActivitiesHelper
  helper :queries
  include QueriesHelper
  helper :user_queries
  include UserQueriesHelper

  require_sudo_mode :create, :update, :destroy

  def index
    use_session = !request.format.csv?
    retrieve_query(UserQuery, use_session)

    # API backwards compatibility: handle legacy filter parameters
    unless request.format.html?
      if name = params[:name].presence
        @query.add_filter 'name', '~', [name]
      end
      if group_id = params[:group_id].presence
        @query.add_filter 'is_member_of_group', '=', [group_id]
      end
    end

    if @query.valid?
      scope = @query.results_scope

      @user_count = scope.count

      respond_to do |format|
        format.html do
          @limit = per_page_option
          @user_pages = Paginator.new @user_count, @limit, params['page']
          @offset ||= @user_pages.offset
          @users = scope.limit(@limit).offset(@offset).to_a
          render :layout => !request.xhr?
        end
        format.csv do
          # Export all entries
          entries = scope.to_a
          send_data(query_to_csv(entries, @query, params), :type => 'text/csv; header=present', :filename => "#{filename_for_export(@query, 'users')}.csv")
        end
        format.api do
          @offset, @limit = api_offset_and_limit
          @users = scope.limit(@limit).offset(@offset).to_a
          return if python_users_index_preflight?
        end
      end
    else
      respond_to do |format|
        format.html {render :layout => !request.xhr?}
        format.csv {head :unprocessable_content}
        format.api {render_validation_errors(@query)}
      end
    end
  end

  def show
    unless @user.visible?
      render_404
      return
    end

    return if python_users_detail_preflight?

    # show projects based on current user visibility
    @memberships = @user.memberships.visible.preload(:roles, :project).to_a

    @issue_counts = {}
    @issue_counts[:assigned] = {
      :total  => Issue.visible.assigned_to(@user).count,
      :open   => Issue.visible.open.assigned_to(@user).count
    }
    @issue_counts[:reported] = {
      :total  => Issue.visible.where(:author_id => @user.id).count,
      :open   => Issue.visible.open.where(:author_id => @user.id).count
    }

    respond_to do |format|
      format.html do
        events = Redmine::Activity::Fetcher.new(User.current, :author => @user).events(nil, nil, :limit => 10)
        @events_by_day = events.group_by {|event| User.current.time_to_date(event.event_datetime)}
        render :layout => 'base'
      end
      format.api
    end
  end

  def new
    @user = User.new(:language => Setting.default_language,
                     :mail_notification => Setting.default_notification_option)
    @user.safe_attributes = params[:user]
    @auth_sources = AuthSource.all

    no_store
  end

  def create
    @user = User.new(:language => Setting.default_language,
                     :mail_notification => Setting.default_notification_option,
                     :admin => false)
    @user.safe_attributes = params[:user]
    unless @user.auth_source_id
      @user.password              = params[:user][:password]
      @user.password_confirmation = params[:user][:password_confirmation]
    end
    @user.pref.safe_attributes = params[:pref]

    if @user.save
      Mailer.deliver_account_information(@user, @user.password) if params[:send_information]

      respond_to do |format|
        format.html do
          flash[:notice] =
            l(:notice_user_successful_create,
              :id => view_context.link_to(@user.login, user_path(@user)))
          if params[:continue]
            attrs = {:generate_password => @user.generate_password}
            redirect_to new_user_path(:user => attrs)
          else
            redirect_to edit_user_path(@user)
          end
        end
        format.api {render :action => 'show', :status => :created, :location => user_url(@user)}
      end
    else
      @auth_sources = AuthSource.all
      # Clear password input
      @user.password = @user.password_confirmation = nil

      respond_to do |format|
        format.html do
          no_store
          render :action => 'new'
        end

        format.api do
          render_validation_errors(@user)
        end
      end
    end
  end

  def edit
    @auth_sources = AuthSource.all
    @membership ||= Member.new

    no_store
  end

  def update
    is_updating_password = params[:user][:password].present? && (@user.auth_source_id.nil? || params[:user][:auth_source_id].blank?)
    if is_updating_password
      @user.password, @user.password_confirmation = params[:user][:password], params[:user][:password_confirmation]
    end
    @user.safe_attributes = params[:user]
    # Was the account actived ? (do it before User#save clears the change)
    was_activated = (@user.status_change == [User::STATUS_REGISTERED, User::STATUS_ACTIVE])
    mail_changed = @user.mail_changed?
    # TODO: Similar to My#account
    @user.pref.safe_attributes = params[:pref]

    if @user.save
      @user.pref.save

      if mail_changed && @user == User.current
        # The session token was destroyed by the email address change, generate a new one
        renew_session_token
      end

      Mailer.deliver_password_updated(@user, User.current) if is_updating_password
      if was_activated
        Mailer.deliver_account_activated(@user)
      elsif @user.active? && params[:send_information] && @user != User.current
        Mailer.deliver_account_information(@user, @user.password)
      end

      respond_to do |format|
        format.html do
          flash[:notice] = l(:notice_successful_update)
          redirect_to_referer_or edit_user_path(@user)
        end
        format.api  {render_api_ok}
      end
    else
      @auth_sources = AuthSource.all
      @membership ||= Member.new
      # Clear password input
      @user.password = @user.password_confirmation = nil

      respond_to do |format|
        format.html do
          no_store
          render :action => :edit
        end
        format.api do
          render_validation_errors(@user)
        end
      end
    end
  end

  def destroy
    return render_error status: 422 if @user == User.current && !@user.own_account_deletable?

    if api_request? || params[:lock] || params[:confirm] == @user.login
      if params[:lock]
        @user.update_attribute :status, User::STATUS_LOCKED
        flash[:notice] = l(:notice_successful_update)
      else
        @user.destroy
        flash[:notice] = l(:notice_successful_delete)
      end
      respond_to do |format|
        format.html {redirect_back_or_default(users_path)}
        format.api  {render_api_ok}
      end
    end
  end

  def bulk_destroy
    @users = User.logged.where(id: params[:ids]).where.not(id: User.current)
    (render_404; return) unless @users.any?

    if params[:confirm] == I18n.t(:general_text_Yes)
      @users.destroy_all
      flash[:notice] = l(:notice_successful_delete)
      redirect_to users_path
    end
  end

  def bulk_lock
    bulk_update_status(params[:ids], User::STATUS_LOCKED)
  end

  def bulk_unlock
    bulk_update_status(params[:ids], User::STATUS_ACTIVE)
  end

  private

  def python_users_index_marked?
    action_name == 'index' && request.get? && request.path == '/users.json' &&
      request.headers['X-Redmine-Python-Users-Index-Preflight'].present?
  end

  def track_python_users_index_sql
    return yield unless python_users_index_marked?

    @python_users_index_sql_wrote = false
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      sql = payload[:sql].to_s.lstrip
      @python_users_index_sql_wrote = true unless /\ASELECT\b/i.match?(sql)
    end
    begin
      yield
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def python_users_index_builtin_method?(owner, method_name, expected_owner, relative_file)
    method = owner.instance_method(method_name)
    method.owner == expected_owner && method.source_location&.first == Rails.root.join(relative_file).to_s
  end

  def python_users_index_builtins?
    return false unless python_users_index_builtin_method?(
      UsersController, :index, UsersController, 'app/controllers/users_controller.rb'
    ) && python_users_index_builtin_method?(
      UsersController, :record_project_usage, ApplicationController,
      'app/controllers/application_controller.rb'
    ) && python_users_index_builtin_method?(
      UsersController, :retrieve_query, QueriesHelper, 'app/helpers/queries_helper.rb'
    ) && python_users_index_builtin_method?(
      UserQuery, :results_scope, UserQuery, 'app/models/user_query.rb'
    ) && python_users_index_builtin_method?(
      UserQuery, :base_scope, UserQuery, 'app/models/user_query.rb'
    ) && python_users_index_builtin_method?(
      UserQuery, :default_sort_criteria, UserQuery, 'app/models/user_query.rb'
    ) && python_users_index_builtin_method?(
      User, :mail, User, 'app/models/user.rb'
    ) && python_users_index_builtin_method?(
      User, :admin?, User, 'app/models/user.rb'
    ) && python_users_index_builtin_method?(
      ApplicationHelper, :api_meta, ApplicationHelper, 'app/helpers/application_helper.rb'
    ) && python_users_index_builtin_method?(
      ApplicationHelper, :include_in_api_response?, ApplicationHelper, 'app/helpers/application_helper.rb'
    ) && python_users_index_builtin_method?(
      CustomFieldsHelper, :render_api_custom_values, CustomFieldsHelper,
      'app/helpers/custom_fields_helper.rb'
    ) && python_users_index_builtin_method?(
      Redmine::Views::Builders::Structure, :encode_value, Redmine::Views::Builders::Structure,
      'lib/redmine/views/builders/structure.rb'
    ) && python_users_index_builtin_method?(
      Redmine::Views::Builders::Json, :output, Redmine::Views::Builders::Json,
      'lib/redmine/views/builders/json.rb'
    )
    return false unless User.instance_method(:visible_custom_field_values).source_location&.first ==
                        Rails.root.join('lib/plugins/acts_as_customizable/lib/acts_as_customizable.rb').to_s
    return false unless python_users_index_json_builder?

    Digest::SHA256.file(Rails.root.join('app/views/users/index.api.rsb')).hexdigest ==
      PYTHON_USERS_INDEX_VIEW_SHA256
  end

  def python_users_index_json_builder?
    structure = Redmine::Views::Builders::Structure
    builder = Redmine::Views::Builders::Json
    structure_file = Rails.root.join('lib/redmine/views/builders/structure.rb').to_s
    builder_file = Rails.root.join('lib/redmine/views/builders/json.rb').to_s
    {structure => [:initialize, :array, :method_missing, :encode_value],
     builder => [:initialize, :jsonp, :output]}.all? do |klass, names|
      file = klass == structure ? structure_file : builder_file
      names.all? do |name|
        method = klass.instance_method(name)
        method.owner == klass && method.source_location&.first == file
      end
    end &&
      Digest::SHA256.file(structure_file).hexdigest == PYTHON_USERS_INDEX_STRUCTURE_SHA256 &&
      Digest::SHA256.file(builder_file).hexdigest == PYTHON_USERS_INDEX_JSON_SHA256 &&
      python_users_index_json_encoder?
  end

  def python_users_index_json_encoder?
    return false unless ActiveSupport.escape_html_entities_in_json == true &&
                        ActiveSupport.escape_js_separators_in_json == true

    encoding = ActiveSupport::JSON::Encoding
    expected = if encoding.const_defined?(:JSONGemCoderEncoder, false)
                 encoding.const_get(:JSONGemCoderEncoder, false)
               else
                 encoding.const_get(:JSONGemEncoder, false)
               end
    return false unless ActiveSupport.json_encoder == expected

    spec = Gem.loaded_specs['activesupport']
    json_spec = Gem.loaded_specs['json']
    return false unless spec && spec.version.to_s == '8.1.4.1' && json_spec

    case json_spec.version.to_s
    when '2.21.2'
      coder_sha = PYTHON_USERS_INDEX_JSON_CODER_SHA256
      state_sha = PYTHON_USERS_INDEX_JSON_STATE_SHA256
      extra_state_options = {}
    when '3.3.0'
      coder_sha = PYTHON_USERS_INDEX_JSON_V3_CODER_SHA256
      state_sha = PYTHON_USERS_INDEX_JSON_V3_STATE_SHA256
      extra_state_options = {rfc8785: false, allow_duplicate_key: false}
    else
      return false
    end

    json_file = File.join(spec.full_gem_path, 'lib/active_support/core_ext/object/json.rb')
    encoding_file = File.join(spec.full_gem_path, 'lib/active_support/json/encoding.rb')
    coder_file = File.join(json_spec.full_gem_path, 'lib/json/common.rb')
    state_file = File.join(json_spec.full_gem_path, 'lib/json/ext/generator/state.rb')
    hash_method = Hash.instance_method(:to_json)
    encoder_method = expected.instance_method(:encode)
    cached = encoding.instance_variable_get(:@encoder_without_options)
    cached_method = cached.method(:encode)
    coder = expected.const_get(:CODER, false)
    coder_method = coder.method(:dump)
    state = coder.instance_variable_get(:@state)
    state_options = state.to_h
    expected_state_options = {
      indent: '', space: '', space_before: '', object_nl: '', array_nl: '',
      allow_nan: false, ascii_only: false, max_nesting: 100,
      script_safe: false, strict: true, depth: 0,
      buffer_initial_length: 1024, sort_keys: false
    }.merge(extra_state_options)
    return false unless hash_method.owner == ActiveSupport::ToJsonWithActiveSupportEncoder &&
                        hash_method.source_location&.first == json_file &&
                        ActiveSupport::JSON.method(:encode).source_location&.first == encoding_file &&
                        encoding.method(:encode_without_options).source_location&.first == encoding_file &&
                        encoder_method.owner == expected && encoder_method.source_location&.first == encoding_file &&
                        cached_method.owner == expected && cached_method.source_location&.first == encoding_file &&
                        coder_method.owner == JSON::Coder && coder_method.source_location&.first == coder_file &&
                        state.instance_of?(JSON::Ext::Generator::State) && state.frozen? &&
                        state.method(:generate).owner == JSON::Ext::Generator::State &&
                        state.method(:generate).source_location.nil? &&
                        state.method(:to_h).owner == JSON::Ext::Generator::State &&
                        state.method(:to_h).source_location&.first == state_file &&
                        state_options[:as_json].instance_of?(Proc) &&
                        state_options[:as_json].source_location == [encoding_file, 152] &&
                        state_options.except(:as_json) == expected_state_options &&
                        cached.instance_of?(expected) && cached.instance_variable_get(:@options) == {} &&
                        cached.instance_variable_get(:@escape) == true &&
                        Digest::SHA256.file(json_file).hexdigest == PYTHON_USERS_INDEX_AS_JSON_SHA256 &&
                        Digest::SHA256.file(encoding_file).hexdigest == PYTHON_USERS_INDEX_ENCODING_SHA256 &&
                        Digest::SHA256.file(coder_file).hexdigest == coder_sha &&
                        Digest::SHA256.file(state_file).hexdigest == state_sha

    {'probe' => "&<>\u2028\u2029"}.to_json == '{"probe":"\u0026\u003c\u003e\u2028\u2029"}'
  rescue NameError, TypeError, SystemCallError, IOError
    false
  end

  def python_users_index_text?(value)
    value.is_a?(String) && value.valid_encoding? && value.bytesize <= PYTHON_USERS_INDEX_MAX_TEXT_BYTES
  end

  def python_users_index_time(value, required: false)
    return nil if value.nil? && !required
    return false unless value.is_a?(Time) && value.utc_offset.zero?

    formatted = value.xmlschema(0)
    return false unless python_users_index_text?(formatted) && formatted.bytesize <= 64

    formatted
  end

  def python_users_index_digest(values)
    encoded = values.map do |value|
      case value
      when Integer then "I#{value}:".b
      when String
        text = value.encode(Encoding::UTF_8).b
        "S#{text.bytesize}:".b + text
      when NilClass then 'N:'.b
      when TrueClass then 'T:'.b
      when FalseClass then 'F:'.b
      end
    end
    return nil if encoded.any?(&:nil?)

    Digest::SHA256.hexdigest(encoded.join)
  end

  def python_users_index_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_USERS_INDEX_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Users-Index-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_USERS_INDEX_OWNER'] == '1'
    return false unless token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String)
    return false unless request.get? && request.format.json? && request.path == '/users.json' &&
                        request.query_string.empty? && request.content_length.to_i.zero?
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
    return false unless @python_users_index_sql_wrote == false && @project.nil?
    return false unless ActiveSupport::SecurityUtils.secure_compare(token, marker)
    return false unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    return false unless ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero?
    return false unless Setting.rest_api_enabled? && !Setting.gravatar_enabled? &&
                        !UserCustomField.exists? && Redmine::PluginLoader.directories.empty? &&
                        Redmine::Plugin.registered_plugins.empty?
    return false unless python_users_index_builtins?

    admin = User.current
    return false unless admin.instance_of?(User) && admin.persisted? && admin.active? && admin.admin? &&
                        admin.id.instance_of?(Integer) && admin.id.between?(1, 2**63 - 1) &&
                        User.where(id: admin.id, type: 'User', status: Principal::STATUS_ACTIVE, admin: true).
                          limit(2).pluck(:id) == [admin.id]

    filters = @query.filters if @query.instance_of?(UserQuery)
    status_filter = filters['status'] if filters.is_a?(Hash)
    return false unless @query.instance_of?(UserQuery) && @query.new_record? && @query.name == '_' &&
                        @query.project.nil? && @query.group_by.blank? &&
                        filters.is_a?(Hash) && filters.keys == ['status'] && status_filter.is_a?(Hash) &&
                        status_filter[:operator] == '=' && status_filter[:values].is_a?(Array) &&
                        status_filter[:values].map(&:to_s) == [Principal::STATUS_ACTIVE.to_s] &&
                        @query.sort_criteria.to_a == [['login', 'asc']]
    return false unless @offset == 0 && @limit == 25 &&
                        @user_count.instance_of?(Integer) && @user_count.between?(1, PYTHON_USERS_INDEX_MAX_ROWS) &&
                        @users.instance_of?(Array) && @users.length == @user_count &&
                        @users.map(&:class).uniq == [User]

    ids = @users.map(&:id)
    return false unless ids.all? {|id| id.instance_of?(Integer) && id.between?(1, 2**63 - 1)} &&
                        ids.uniq.length == ids.length &&
                        User.where(type: 'User', status: Principal::STATUS_ACTIVE).
                          limit(PYTHON_USERS_INDEX_MAX_ROWS + 1).pluck(:id).sort == ids.sort

    values = ['users-index-v1', admin.id, @user_count, @offset, @limit,
              'rest_api_enabled=1', 'gravatar_enabled=0', 'user_custom_fields=0']
    @users.each do |user|
      return false unless user[:type] == 'User' && user.status == Principal::STATUS_ACTIVE &&
                          user.admin?.in?([true, false]) &&
                          [user.login, user.firstname, user.lastname, user.twofa_scheme].all? do |value|
                            value.nil? || python_users_index_text?(value)
                          end
      return false unless [user.login, user.firstname, user.lastname].all? do |value|
        python_users_index_text?(value) && value.present?
      end

      custom_values = user.visible_custom_field_values
      return false unless custom_values.instance_of?(Array) && custom_values.empty?

      email_rows = EmailAddress.where(user_id: user.id, is_default: true).limit(2).pluck(:id, :address)
      return false unless email_rows.length == 1 && email_rows.first.first.instance_of?(Integer) &&
                          email_rows.first.first.between?(1, 2**63 - 1) &&
                          python_users_index_text?(email_rows.first.last) &&
                          user.email_address&.id == email_rows.first.first && user.mail == email_rows.first.last

      dates = [user.created_on, user.updated_on, user.last_login_on, user.passwd_changed_on]
      formatted = dates.each_with_index.map do |value, index|
        python_users_index_time(value, required: index < 2)
      end
      return false if formatted.any?(false)

      values.push(user.id, 'User', user.status, user.login, user.admin?,
                  user.firstname, user.lastname, user.mail, *formatted,
                  user.twofa_scheme, email_rows.first.first, 1)
    end
    return false if @python_users_index_sql_wrote

    digest = python_users_index_digest(values)
    return false unless digest

    head :no_content,
         'Cache-Control' => 'no-cache',
         'X-Redmine-Python-Users-Index-Preflight' => 'approved',
         'X-Redmine-Python-Users-Index-Admin-ID' => admin.id.to_s,
         'X-Redmine-Python-Users-Index-IDs' => ids.join(','),
         'X-Redmine-Python-Users-Index-Count' => @user_count.to_s,
         'X-Redmine-Python-Users-Index-Offset' => @offset.to_s,
         'X-Redmine-Python-Users-Index-Limit' => @limit.to_s,
         'X-Redmine-Python-Users-Index-Digest' => digest
    true
  rescue ArgumentError, EncodingError, TypeError, ActiveRecord::ActiveRecordError
    false
  end

  def python_users_detail_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_USERS_DETAIL_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Users-Detail-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_USERS_DETAIL_OWNER'] == '1'
    return false unless token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String)
    return false unless request.get? && request.format.json? &&
                        request.path == "/users/#{@user.id}.json" &&
                        params[:id].to_s == @user.id.to_s &&
                        request.query_string.empty? && request.content_length.to_i.zero?
    return false if request.authorization.present? || request.headers['Cookie'].present? ||
                    request.headers['Proxy-Authorization'].present? ||
                    request.headers['X-Redmine-API-Key'].present? ||
                    request.headers['X-Redmine-Switch-User'].present? ||
                    request.headers['X-Auth-Request-User'].present? ||
                    request.headers['X-Remote-User'].present?

    unsupported_headers = %w[If-Match If-None-Match If-Modified-Since If-Unmodified-Since If-Range Range X-Redmine-Nometa]
    return false if unsupported_headers.any? {|name| !request.headers[name].nil?}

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
    return false unless @python_users_detail_builtins.is_a?(Array) &&
                        @python_users_detail_builtins.length == 3 &&
                        @python_users_detail_sql_wrote == false
    return false unless ActiveSupport::SecurityUtils.secure_compare(token, marker)
    return false unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    return false unless ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero?
    return false unless Setting.rest_api_enabled? && !Setting.login_required? && !Setting.gravatar_enabled?
    return false unless Redmine::PluginLoader.directories.empty? && Redmine::Plugin.registered_plugins.empty?

    anonymous = User.current
    anonymous_id, role_id, group_id = @python_users_detail_builtins
    return false unless anonymous.instance_of?(AnonymousUser) && anonymous.id == anonymous_id &&
                        anonymous.status == Principal::STATUS_ANONYMOUS &&
                        !Member.where(user_id: anonymous_id).exists?
    return false unless @user.instance_of?(User) && @user.active? && @user.id.is_a?(Integer) &&
                        @user.id.positive? && @user.id <= 2**63 - 1
    return false unless !UserCustomField.exists? && @user.custom_values.empty?

    preferences = UserPreference.where(user_id: @user.id).limit(2).to_a
    return false unless preferences.length == 1 && preferences.first.hide_mail == true &&
                        @user.pref.persisted? && @user.pref.id == preferences.first.id &&
                        @user.pref.hide_mail == true

    addresses = EmailAddress.where(user_id: @user.id, is_default: true).limit(2).to_a
    return false unless addresses.length == 1 && @user.email_address&.id == addresses.first.id

    address = addresses.first
    return false unless address.address.is_a?(String) && address.address.valid_encoding? &&
                        address.address.bytesize <= 4096

    attributes = [@user.login, @user.firstname, @user.lastname]
    return false unless attributes.all? {|value| value.is_a?(String) && value.valid_encoding? && value.bytesize <= 4096}

    dates = [@user.created_on, @user.updated_on, @user.last_login_on, @user.passwd_changed_on]
    return false unless dates.first(2).all?(&:present?) &&
                        dates.compact.all? {|value| value.usec.zero?}

    setting_rows = Setting.where(name: %w[rest_api_enabled login_required gravatar_enabled]).pluck(:name, :value)
    return false unless setting_rows.group_by(&:first).values.all? {|rows| rows.length == 1}

    settings = setting_rows.to_h
    return false unless settings['rest_api_enabled'] == '1' &&
                        settings.fetch('login_required', '0') == '0' &&
                        settings.fetch('gravatar_enabled', '0') == '0'

    values = ['users-detail-v1', anonymous_id, role_id, group_id, 'all',
              'rest_api_enabled=1', 'login_required=0', 'gravatar_enabled=0',
              @user.id, 'User', Principal::STATUS_ACTIVE, *attributes,
              *dates.map {|value| value ? value.utc.iso8601 : 'nil'},
              preferences.first.id, 1, address.id, address.address, 1,
              'user_custom_fields=0', 'target_custom_values=0', 'anonymous_memberships=0']
    digest_input = values.map do |value|
      case value
      when Integer then "I#{value}:".b
      when String
        encoded = value.encode(Encoding::UTF_8).b
        "S#{encoded.bytesize}:".b + encoded
      end
    end.join
    return false if @python_users_detail_sql_wrote

    head :no_content,
         'X-Redmine-Python-Users-Detail-Preflight' => 'approved',
         'X-Redmine-Python-Users-Detail-User-ID' => @user.id.to_s,
         'X-Redmine-Python-Users-Detail-Anonymous-ID' => anonymous_id.to_s,
         'X-Redmine-Python-Users-Detail-Digest' => Digest::SHA256.hexdigest(digest_input)
    true
  rescue ArgumentError, EncodingError, TypeError, ActiveRecord::ActiveRecordError
    false
  end

  def find_user(logged = true)
    if params[:id] == 'current'
      require_login || return
      @user = User.current
    elsif logged
      @user = User.logged.find(params[:id])
    else
      @user = User.find(params[:id])
    end
  rescue ActiveRecord::RecordNotFound
    render_404
  end

  def bulk_update_status(user_ids, status)
    users = User.logged.where(id: user_ids).where.not(id: User.current)
    (render_404; return) unless users.any?

    users.each {|user| user.update_attribute(:status, status)}
    flash[:notice] = l(:notice_successful_update)
    redirect_to users_path
  end
end
