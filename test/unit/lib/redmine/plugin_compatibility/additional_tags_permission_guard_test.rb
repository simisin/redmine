# frozen_string_literal: true

# Redmine - project management software
# Copyright (C) 2026  Redmine contributors
#
# This program is free software; you can redistribute it and/or
# modify it under the terms of the GNU General Public License
# as published by the Free Software Foundation; either version 2
# of the License, or (at your option) any later version.

require_relative '../../../../test_helper'
require 'redmine/plugin_compatibility/additional_tags_permission_guard'

class AdditionalTagsGuardProbeController < ApplicationController
  before_action :find_issues, only: :update

  class_attribute :update_calls, default: 0

  def update
    self.class.update_calls += 1
    flash[:notice] = t(:notice_tags_added)
    render plain: 'Updated.'
  end

  def url_for(options = nil)
    return '/additional_tags_guard_probe' if options.is_a?(Hash) &&
      options[:controller] == 'additional_tags_guard_probe' && options[:action] == 'update'

    super
  end
end

AdditionalTagsGuardProbeController.prepend(
  Redmine::PluginCompatibility::AdditionalTagsPermissionGuard::ControllerMethods
)

class AdditionalTagsPermissionGuardTest < Redmine::ControllerTest
  tests AdditionalTagsGuardProbeController

  def setup
    super
    @routes = ActionDispatch::Routing::RouteSet.new
    @routes.draw { post '/additional_tags_guard_probe', to: 'additional_tags_guard_probe#update' }
    AdditionalTagsGuardProbeController.update_calls = 0
  end

  def test_absent_plugin_is_a_no_op
    Redmine::Plugin.stubs(:installed?).with(:additional_tags).returns(false)
    before = AdditionalTagsGuardProbeController.ancestors.dup

    Redmine::PluginCompatibility::AdditionalTagsPermissionGuard.install!

    assert_equal before, AdditionalTagsGuardProbeController.ancestors
    assert_nil Rails.application.config.x.additional_tags_permission_guard.presence
  end

  def test_wrong_version_does_not_install_a_guard
    plugin = Struct.new(:version).new('9.0.0')
    Redmine::Plugin.stubs(:installed?).with(:additional_tags).returns(true)
    Redmine::Plugin.stubs(:find).with(:additional_tags).returns(plugin)
    before = AdditionalTagsGuardProbeController.ancestors.dup

    Redmine::PluginCompatibility::AdditionalTagsPermissionGuard.install!

    assert_equal before, AdditionalTagsGuardProbeController.ancestors
  end

  def test_same_version_with_other_source_fails_closed
    plugin = Struct.new(:version, :directory).new('4.6.0', Rails.root.join('plugins', 'other').to_s)
    Redmine::Plugin.stubs(:installed?).with(:additional_tags).returns(true)
    Redmine::Plugin.stubs(:find).with(:additional_tags).returns(plugin)

    assert_raises Redmine::PluginCompatibility::AdditionalTagsPermissionGuard::SourceMismatch do
      Redmine::PluginCompatibility::AdditionalTagsPermissionGuard.install!
    end
  end

  def test_core_authentication_precedes_issue_count_gate
    filters = AdditionalTagsGuardProbeController._process_action_callbacks.filter_map do |callback|
      callback.filter if callback.kind == :before
    end
    assert_operator filters.index(:user_setup), :<, filters.index(:find_issues)
    assert_operator filters.index(:check_if_login_required), :<, filters.index(:find_issues)
    assert_operator filters.index(:check_twofa_activation), :<, filters.index(:find_issues)
    Redmine::PluginCompatibility::AdditionalTagsPermissionGuard.verify_callback_order!(
      AdditionalTagsGuardProbeController
    )
  end

  def test_anonymous_over_limit_request_keeps_login_response
    with_settings login_required: '0' do
      post :update, params: {ids: Array.new(201, '1')}
    end

    assert_response :redirect
    assert_match %r{/login}, response.location
    assert_equal 0, AdditionalTagsGuardProbeController.update_calls
  end

  def test_anonymous_over_limit_request_with_required_login_keeps_login_response
    with_settings login_required: '1' do
      post :update, params: {ids: Array.new(201, '1')}
    end

    assert_response :redirect
    assert_match %r{/login}, response.location
    assert_equal 0, AdditionalTagsGuardProbeController.update_calls
  end

  def test_anonymous_over_limit_ajax_request_returns_unauthorized
    @request.headers['X-Requested-With'] = 'XMLHttpRequest'
    with_settings login_required: '0' do
      post :update, params: {ids: Array.new(201, '1')}, format: :js
    end

    assert_response :unauthorized
    assert_equal 0, AdditionalTagsGuardProbeController.update_calls
  end

  def test_anonymous_over_limit_api_request_keeps_core_denial
    with_settings login_required: '0' do
      post :update, params: {ids: Array.new(201, '1')}, format: :json
    end

    assert_includes [401, 403], response.status
    assert_equal 0, AdditionalTagsGuardProbeController.update_calls
  end

  def test_authenticated_over_limit_request_stops_before_issue_lookup
    @request.session[:user_id] = 1
    Issue.stubs(:find_with_preloads).raises('issue lookup must not run')

    post :update, params: {ids: Array.new(201, '1')}

    assert_response :content_too_large
    assert_equal 0, AdditionalTagsGuardProbeController.update_calls
  end

  def test_denied_issue_does_not_reach_update
    @request.session[:user_id] = 1
    User.any_instance.stubs(:allowed_to?).returns(true)
    User.any_instance.stubs(:allowed_to?).with(:edit_issue_tags, anything).returns(false)

    post :update, params: {ids: ['1']}

    assert_response :forbidden
    assert_equal 0, AdditionalTagsGuardProbeController.update_calls
  end

  def test_duplicate_issue_ids_fail_before_update
    @request.session[:user_id] = 1
    User.any_instance.stubs(:allowed_to?).returns(true)

    post :update, params: {ids: ['1', '1']}

    assert_response :forbidden
    assert_equal 0, AdditionalTagsGuardProbeController.update_calls
  end

  def test_malformed_issue_id_fails_before_database_lookup
    @request.session[:user_id] = 1
    Issue.stubs(:find_with_preloads).raises('issue lookup must not run')

    post :update, params: {ids: ['invalid-id']}

    assert_response :forbidden
    assert_equal 0, AdditionalTagsGuardProbeController.update_calls
  end

  def test_out_of_range_issue_id_fails_before_database_lookup
    @request.session[:user_id] = 1
    Issue.stubs(:find_with_preloads).raises('issue lookup must not run')

    post :update, params: {ids: ['9223372036854775808']}

    assert_response :forbidden
    assert_equal 0, AdditionalTagsGuardProbeController.update_calls
  end

  def test_authorization_budget_has_an_aggregate_deadline
    controller = AdditionalTagsGuardProbeController.new
    started = Process.clock_gettime(Process::CLOCK_MONOTONIC) - 6

    assert_raises Redmine::PluginCompatibility::AdditionalTagsPermissionGuard::AuthorizationBudgetExceeded do
      controller.send(:guard_budget!, started)
    end
  end

  def test_prepend_is_idempotent_for_the_synthetic_controller
    guard = Redmine::PluginCompatibility::AdditionalTagsPermissionGuard::ControllerMethods
    assert_equal 1, AdditionalTagsGuardProbeController.ancestors.count(guard)
    AdditionalTagsGuardProbeController.prepend(guard) unless AdditionalTagsGuardProbeController.ancestors.first == guard
    assert_equal 1, AdditionalTagsGuardProbeController.ancestors.count(guard)
  end

  def test_allowed_issue_runs_update_once
    @request.session[:user_id] = 1
    User.any_instance.stubs(:allowed_to?).returns(true)

    post :update, params: {ids: ['1']}

    assert_response :success
    assert_equal 1, AdditionalTagsGuardProbeController.update_calls
  end
end
