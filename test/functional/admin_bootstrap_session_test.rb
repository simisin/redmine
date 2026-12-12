# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../test_helper'

class AdminBootstrapSessionTest < Redmine::ControllerTest
  tests WelcomeController

  def setup
    @original_session_verification = Rails.application.config.redmine_verify_sessions
    Rails.application.config.redmine_verify_sessions = false
  end

  def teardown
    Rails.application.config.redmine_verify_sessions = @original_session_verification
  end

  def test_synthetic_administrator_session_receives_a_valid_token
    get :index, session: {user_id: 1}

    assert_response :ok
    assert_not_nil session[:tk]
  end

  def test_explicit_missing_administrator_token_is_not_replaced
    get :index, session: {user_id: 1, tk: nil}

    assert_response :found
    assert_nil session[:tk]
  end

  def test_explicit_invalid_administrator_token_is_not_replaced
    before = Token.where(user_id: 1, action: 'session').count
    get :index, session: {user_id: 1, tk: 'invalid'}

    assert_response :found
    assert_nil session[:tk]
    assert_equal before, Token.where(user_id: 1, action: 'session').count
  end

  def test_synthetic_nonadministrator_session_does_not_receive_a_token
    get :index, session: {user_id: 2}

    assert_response :ok
    assert_nil session[:tk]
  end
end
