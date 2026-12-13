# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../test_helper'
require_relative '../../db/migrate/20261212020000_rotate_default_administrator_password'
require 'redmine/initial_admin_bootstrap'

class AdminBootstrapSecurityTest < Redmine::IntegrationTest
  def setup
    @original_session_verification = Rails.application.config.redmine_verify_sessions
  end

  def teardown
    Rails.application.config.redmine_verify_sessions = @original_session_verification
  end

  def test_rotated_default_password_cannot_sign_in_before_operator_reset
    administrator = User.find_by!(login: 'admin')
    assert administrator.check_password?('admin')

    with_settings password_required_char_classes: Setting::PASSWORD_CHAR_CLASSES.keys do
      RotateDefaultAdministratorPassword.new.up
    end
    assert_not administrator.reload.check_password?('admin')

    post '/login', params: {username: 'admin', password: 'admin'}
    assert_response :ok
    assert_nil session[:user_id]

    password = 'Unique bootstrap secret 2026!'
    Redmine::InitialAdminBootstrap.reset!(password)
    post '/login', params: {username: 'admin', password: password}
    assert_response :found
    assert_equal administrator.id, session[:user_id]

    get '/my/account'
    assert_redirected_to '/my/password'
  end

  def test_builtin_administrator_session_token_is_checked_when_general_verification_is_disabled
    Rails.application.config.redmine_verify_sessions = false
    log_user('admin', 'admin')
    administrator = User.find_by!(login: 'admin')
    Token.where(user_id: administrator.id, action: 'session').delete_all

    get '/my/account'

    assert_response :found
    assert_includes flash[:error], 'Your session has expired'
  end

  def test_nonadministrator_session_behavior_is_unchanged_when_general_verification_is_disabled
    Rails.application.config.redmine_verify_sessions = false
    log_user('jsmith', 'jsmith')
    Token.where(user_id: 2, action: 'session').delete_all

    get '/my/account'

    assert_response :ok
  end

  def test_password_change_is_required_for_existing_administrator_session_without_pwd_flag
    log_user('admin', 'admin')
    administrator = User.find_by!(login: 'admin')
    administrator.update_columns(must_change_passwd: true)
    session.delete(:pwd)

    get '/my/account'
    assert_redirected_to '/my/password'
    get '/my/password'
    assert_response :ok
  end

  def test_pending_reset_rejects_administrator_api_key_and_atom_key
    administrator = User.find_by!(login: 'admin')
    api_key = administrator.api_key
    atom_key = administrator.atom_key
    administrator.update_columns(must_change_passwd: true)

    with_settings rest_api_enabled: '1' do
      get '/users/current.json', headers: {'X-Redmine-API-Key' => api_key}
      assert_response :forbidden
      get '/users/current.json', headers: {
        'X-Redmine-API-Key' => api_key, 'X-Redmine-Switch-User' => 'jsmith'
      }
      assert_response :forbidden
    end
    get "/issues/4.atom?key=#{atom_key}"
    assert_response :forbidden
  end

  def test_pending_reset_rejects_administrator_oauth_access
    administrator = User.find_by!(login: 'admin')
    application = Doorkeeper::Application.create!(
      name: 'Bootstrap API Test', redirect_uri: 'http://localhost/callback', scopes: 'admin view_issues'
    )
    token = Doorkeeper::AccessToken.create!(
      application_id: application.id, resource_owner_id: administrator.id,
      scopes: 'admin view_issues', expires_in: 7200
    )
    administrator.update_columns(must_change_passwd: true)

    with_settings rest_api_enabled: '1' do
      get '/my/account.json', headers: {'Authorization' => "Bearer #{token.plaintext_token}"}
      assert_response :forbidden
      get '/my/account.json', headers: {
        'Authorization' => "Bearer #{token.plaintext_token}",
        'X-Redmine-Switch-User' => 'jsmith'
      }
      assert_response :forbidden
    end
  end
end
