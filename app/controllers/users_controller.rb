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

class UsersController < ApplicationController
  layout 'admin'
  self.main_menu = false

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
