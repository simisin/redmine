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

require 'redmine/my_account_owner_guard'

class MyController < ApplicationController
  self.main_menu = false
  prepend_around_action :track_python_my_account_sql, only: :account
  before_action :require_login
  # let user change user's password when user has to
  skip_before_action :check_password_change, :check_twofa_activation, :only => :password

  accept_api_auth :account

  before_action :deny_account_modification_via_oauth, only: :account

  require_sudo_mode :account, only: :put
  require_sudo_mode :reset_atom_key, :reset_api_key, :show_api_key, :destroy

  helper :issues
  helper :users
  helper :custom_fields
  helper :queries
  helper :activities

  def index
    page
    render :action => 'page'
  end

  # Show user's page
  def page
    @user = User.current
    @groups = @user.pref.my_page_groups
    @blocks = @user.pref.my_page_layout
  end

  # Edit user's account
  def account
    @user = User.current
    @pref = @user.pref
    return if python_my_account_preflight?

    if request.put?
      @user.safe_attributes = params[:user]
      @user.pref.safe_attributes = params[:pref]
      mail_changed = @user.mail_changed?
      if @user.save
        @user.pref.save
        if mail_changed
          # The session token was destroyed by the email address change, generate a new one
          renew_session_token
        end
        respond_to do |format|
          format.html do
            flash[:notice] = l(:notice_account_updated)
            redirect_to my_account_path
          end
          format.api  {render_api_ok}
        end
        return
      else
        respond_to do |format|
          format.html {render :action => :account}
          format.api  {render_validation_errors(@user)}
        end
      end
    end
  end

  # Destroys user's account
  def destroy
    @user = User.current
    unless @user.own_account_deletable?
      redirect_to my_account_path
      return
    end

    if request.post? && params[:confirm]
      @user.destroy
      if @user.destroyed?
        logout_user
        flash[:notice] = l(:notice_account_deleted)
      end
      redirect_to home_path
    end
  end

  # Manage user's password
  def password
    @user = User.current
    unless @user.change_password_allowed?
      flash[:error] = l(:notice_can_t_change_password)
      redirect_to my_account_path
      return
    end
    if request.post?
      if !@user.check_password?(params[:password])
        flash.now[:error] = l(:notice_account_wrong_password)
      elsif params[:password] == params[:new_password]
        flash.now[:error] = l(:notice_new_password_must_be_different)
      else
        @user.password, @user.password_confirmation = params[:new_password], params[:new_password_confirmation]
        @user.must_change_passwd = false
        if @user.save
          # The session token was destroyed by the password change, generate a new one
          renew_session_token
          Mailer.deliver_password_updated(@user, User.current)
          flash[:notice] = l(:notice_account_password_updated)
          redirect_to my_account_path
        end
      end
    end
    no_store
  end

  # Create a new feeds key
  def reset_atom_key
    if request.post?
      if User.current.atom_token
        User.current.atom_token.destroy
        User.current.reload
      end
      User.current.atom_key
      flash[:notice] = l(:notice_feeds_access_key_reseted)
    end
    redirect_to my_account_path
  end

  def show_api_key
    @user = User.current
  end

  # Create a new API key
  def reset_api_key
    if request.post?
      if User.current.api_token
        User.current.api_token.destroy
        User.current.reload
      end
      User.current.api_key
      flash[:notice] = l(:notice_api_access_key_reseted)
    end
    redirect_to my_account_path
  end

  def update_page
    @user = User.current
    block_settings = params[:settings] || {}

    block_settings.each do |block, settings|
      @user.pref.update_block_settings(block, settings.to_unsafe_hash)
    end
    @user.pref.save
    @updated_blocks = block_settings.keys
  end

  # Add a block to user's page
  # The block is added on top of the page
  # params[:block] : id of the block to add
  def add_block
    @user = User.current
    @block = params[:block]
    if @user.pref.add_block @block
      @user.pref.save
      respond_to do |format|
        format.html {redirect_to my_page_path}
        format.js
      end
    else
      render_error :status => 422
    end
  end

  # Remove a block to user's page
  # params[:block] : id of the block to remove
  def remove_block
    @user = User.current
    @block = params[:block]
    @user.pref.remove_block @block
    @user.pref.save
    respond_to do |format|
      format.html {redirect_to my_page_path}
      format.js
    end
  end

  # Change blocks order on user's page
  # params[:group] : group to order (top, left or right)
  # params[:blocks] : array of block ids of the group
  def order_blocks
    @user = User.current
    @user.pref.order_blocks params[:group], params[:blocks]
    @user.pref.save
    head :ok
  end

  private

  def track_python_my_account_sql
    return yield unless request.get? && request.path == '/my/account.json' &&
                        request.headers['X-Redmine-Python-My-Account-Preflight']

    @python_my_account_sql_wrote = false
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      @python_my_account_sql_wrote = true unless /\ASELECT\b/i.match?(payload[:sql].to_s.lstrip)
    end
    begin
      yield
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def python_my_account_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_MY_ACCOUNT_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-My-Account-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_MY_ACCOUNT_OWNER'] == '1' &&
                        token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) &&
                        marker.is_a?(String) &&
                        ActiveSupport::SecurityUtils.secure_compare(token, marker)

    return false unless request.get? && request.format.json? &&
                        request.path == '/my/account.json' && request.query_string.empty? &&
                        request.content_length.to_i.zero? &&
                        request.authorization.to_s.match?(/\ABearer [A-Za-z0-9._~+\/-]{20,256}\z/)

    unsupported_headers = %w[
      Cookie Proxy-Authorization X-Redmine-API-Key X-Redmine-Switch-User
      X-Auth-Request-User X-Remote-User Remote-User X-Redmine-Nometa
      If-Match If-None-Match If-Modified-Since If-Unmodified-Since If-Range Range
    ]
    return false if unsupported_headers.any? {|name| request.headers[name].present?}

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
    return false unless @python_my_account_sql_wrote == false &&
                        ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i) &&
                        ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero? &&
                        Setting.rest_api_enabled? &&
                        Redmine::PluginLoader.directories.empty? &&
                        Redmine::Plugin.registered_plugins.empty?
    return false unless python_my_account_builtins?

    user = @user
    return false unless user.instance_of?(User) && user.active? &&
                        user.authorized_by_oauth? && user[:admin] == false &&
                        user.admin? == false && user.id.is_a?(Integer) &&
                        user.id.between?(1, 2**63 - 1) &&
                        !UserCustomField.exists? && user.custom_values.empty? &&
                        user.visible_custom_field_values.empty?

    preferences = UserPreference.where(user_id: user.id).limit(2).to_a
    return false unless preferences.length == 1 && @pref.persisted? &&
                        @pref.id == preferences.first.id

    addresses = EmailAddress.where(user_id: user.id, is_default: true).limit(2).to_a
    return false unless addresses.length == 1 && user.email_address&.id == addresses.first.id &&
                        user.mail == addresses.first.address

    strings = [user.login, user.firstname, user.lastname, user.mail]
    return false unless strings.all? do |value|
      value.is_a?(String) && value.valid_encoding? && value.bytesize <= 4096
    end

    dates = [user.created_on, user.last_login_on]
    return false unless dates.first.is_a?(Time) &&
                        dates.compact.all? {|value| value.is_a?(Time) && value.utc_offset.zero? && value.nsec.zero?}

    setting_rows = Setting.where(name: 'rest_api_enabled').pluck(:name, :value)
    return false unless setting_rows == [['rest_api_enabled', '1']]

    values = [
      'my-account-oauth-v1', user.id, 'User', 1, 0,
      user.login, user.firstname, user.lastname, @pref.id,
      addresses.first.id, user.mail, user.created_on.utc.iso8601,
      user.last_login_on ? user.last_login_on.utc.iso8601 : 'nil',
      'rest_api_enabled=1', 'user_custom_fields=0', 'target_custom_values=0'
    ]
    digest_input = values.map do |value|
      case value
      when Integer then "I#{value}:".b
      when String
        encoded = value.encode(Encoding::UTF_8).b
        "S#{encoded.bytesize}:".b + encoded
      end
    end.join
    return false unless @python_my_account_sql_wrote == false && !Redmine::SudoMode.was_used?

    head :no_content,
         'Cache-Control' => 'private, no-store',
         'X-Redmine-Python-My-Account-Preflight' => 'approved',
         'X-Redmine-Python-My-Account-User-ID' => user.id.to_s,
         'X-Redmine-Python-My-Account-Digest' => Digest::SHA256.hexdigest(digest_input)
    true
  rescue ArgumentError, EncodingError, IOError, SystemCallError, TypeError,
         ActiveRecord::ActiveRecordError, NameError
    false
  end

  def python_my_account_builtins?
    guard_method = Redmine::MyAccountOwnerGuard.method(:controller_current?)
    return false unless guard_method.owner == Redmine::MyAccountOwnerGuard.singleton_class &&
                        guard_method.source_location&.first ==
                          Rails.root.join('lib/redmine/my_account_owner_guard.rb').to_s
    return false unless Redmine::MyAccountOwnerGuard.controller_current?

    files = {
      'app/controllers/application_controller.rb' => 'fac0335e0a8c9f9d282d11d23f89c7335ba4e9a87348c012ed33a3276996bbd7',
      'app/controllers/users_controller.rb' => '178e736f5fcf90530ca9acd99e04c5982cc9b836bccf712da504c4165e16a95b',
      'app/views/my/account.api.rsb' => '65ddf934ee24c172d8f062523c9f0a9a20b1fa31406aa20aa60ccecbddfcf1ad',
      'app/models/user.rb' => '5d5d7c2a8d25421392107007c4daca50f88ff43c6b2d824aef60096f7c70cef1',
      'app/models/principal.rb' => '10ac0cae5e0240e949eb075f762fec811944cf806c18a669feb18cb47645ba1f',
      'app/models/user_preference.rb' => '6f484115c4e17783987dab4e0742bd3b6fc10ea85dabc667cf5b55801b78b831',
      'app/models/email_address.rb' => '0c82ce216ee25af620fe313635fa3dc73a4645ae59668bfa71aa2061e4de669d',
      'app/models/setting.rb' => 'e63d0bd1c8a9f7631018d52219583e340435c5689494a901d9f16c4ad13e04f2',
      'lib/redmine/views/builders/structure.rb' => '33fd36e7993d53b0adff93b1c65790befeb625bfbe372a79adb75499bb88981b',
      'lib/redmine/views/builders/json.rb' => '119d4369ff99807077bc78684be8270d61d88e10ae302405a5697f8a7dee5fd9',
      'lib/plugins/acts_as_customizable/lib/acts_as_customizable.rb' => 'ccf990a00649e91a45943af9dd6a4676b10c50fcfe7bdeace9b61bbea42fed41',
      'app/helpers/custom_fields_helper.rb' => '30d135fe40ed69d9a04373c2f40942b2db9537cdbd96fef65adc4d82ebe88a02',
      'lib/redmine/sudo_mode.rb' => '67b387c23c01b5f9b38eb34a797c66334c4a068bd3c595a34bb4ad0da83a2b21',
      'config/initializers/30-redmine.rb' => '582e77116b221708857c7af34db93fe097c46ba6d1cafa7030d2b64ef190d40d',
      'config/routes.rb' => '345f9869e4307b5766cd63e8c71b2b2c7f2c317ba04e9c81e557432478a85709'
    }
    return false unless files.all? do |file, digest|
      Digest::SHA256.file(Rails.root.join(file)).hexdigest == digest
    end

    methods = [
      [MyController, :account, MyController, 'app/controllers/my_controller.rb'],
      [MyController, :track_python_my_account_sql, MyController, 'app/controllers/my_controller.rb'],
      [MyController, :python_my_account_preflight?, MyController, 'app/controllers/my_controller.rb'],
      [ApplicationController, :find_current_user, ApplicationController, 'app/controllers/application_controller.rb'],
      [ApplicationController, :user_setup, ApplicationController, 'app/controllers/application_controller.rb'],
      [ApplicationController, :record_project_usage, ApplicationController, 'app/controllers/application_controller.rb'],
      [ApplicationController, :require_login, ApplicationController, 'app/controllers/application_controller.rb'],
      [User, :mail, User, 'app/models/user.rb'],
      [User, :admin?, User, 'app/models/user.rb'],
      [User, :authorized_by_oauth?, User, 'app/models/user.rb'],
      [User, :pref, User, 'app/models/user.rb'],
      [Principal, :active?, Principal, 'app/models/principal.rb'],
      [CustomFieldsHelper, :render_api_custom_values, CustomFieldsHelper, 'app/helpers/custom_fields_helper.rb']
    ]
    return false unless methods.all? do |klass, name, owner, file|
      method = klass.instance_method(name)
      method.owner == owner && method.source_location&.first == Rails.root.join(file).to_s
    end
    return false unless UsersController.instance_method(:python_users_index_json_encoder?).owner == UsersController &&
                        UsersController.allocate.send(:python_users_index_json_encoder?)

    callbacks = self.class._process_action_callbacks.map do |callback|
      filter = callback.filter
      if filter.is_a?(Redmine::SudoMode::Controller::SudoRequestFilter)
        [callback.kind, :sudo_request, filter.parameters, filter.request_methods]
      else
        [callback.kind, filter]
      end
    end
    callbacks == Redmine::MyAccountOwnerGuard::EXPECTED_CALLBACKS &&
      !Redmine::SudoMode.was_used?
  rescue NameError, SystemCallError, IOError
    false
  end

  # Account writes are gated only by login, not by any permission, so an OAuth
  # token's scope cannot restrict them. Allowing them would let a narrowly
  # scoped token take over the account (e.g. change the email, then request a
  # password reset), so account changes are denied for OAuth clients.
  def deny_account_modification_via_oauth
    render_403 if request.put? && User.current.authorized_by_oauth?
  end
end
