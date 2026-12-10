# frozen_string_literal: true

# Redmine - project management software
# Copyright (C) 2026  Redmine contributors
#
# This program is free software; you can redistribute it and/or
# modify it under the terms of the GNU General Public License
# as published by the Free Software Foundation; either version 2
# of the License, or (at your option) any later version.

require_relative '../../../../test_helper'
require 'redmine/plugin_compatibility/mega_calendar_issue_guard'
require 'tmpdir'

class MegaCalendarGuardProbeController < ApplicationController
  class_attribute :change_calls, default: 0
  class_attribute :last_actor_id

  def change_issue
    self.class.change_calls += 1
    self.class.last_actor_id = User.current.id
    render plain: 'Updated.'
  end
end

MegaCalendarGuardProbeController.prepend(
  Redmine::PluginCompatibility::MegaCalendarIssueGuard::ControllerMethods
)
MegaCalendarGuardProbeController.accept_api_auth :change_issue

class MegaCalendarIssueGuardTest < Redmine::ControllerTest
  tests MegaCalendarGuardProbeController

  def setup
    super
    @original_guard_active = Redmine::PluginCompatibility::MegaCalendarIssueGuard.active?
    @routes = ActionDispatch::Routing::RouteSet.new
    @routes.draw do
      get '/calendar/change_issue', to: 'mega_calendar_guard_probe#change_issue'
      patch '/calendar/change_issue', to: 'mega_calendar_guard_probe#change_issue'
      post '/calendar/change_issue', to: 'mega_calendar_guard_probe#change_issue'
      put '/calendar/change_issue', to: 'mega_calendar_guard_probe#change_issue'
      delete '/calendar/change_issue', to: 'mega_calendar_guard_probe#change_issue'
    end
    Redmine::PluginCompatibility::MegaCalendarIssueGuard.stubs(:route_enabled?).returns(true)
    MegaCalendarGuardProbeController.change_calls = 0
    MegaCalendarGuardProbeController.last_actor_id = nil
  end

  def teardown
    Redmine::PluginCompatibility::MegaCalendarIssueGuard.instance_variable_set(:@active, @original_guard_active)
    super
  end

  def test_absent_plugin_does_not_install_guard
    Redmine::Plugin.stubs(:installed?).with(:mega_calendar).returns(false)
    before = MegaCalendarGuardProbeController.ancestors.dup

    Redmine::PluginCompatibility::MegaCalendarIssueGuard.install!

    assert_equal before, MegaCalendarGuardProbeController.ancestors
    assert_not Redmine::PluginCompatibility::MegaCalendarIssueGuard.active?
  end

  def test_other_plugin_version_does_not_install_guard
    plugin = Struct.new(:version).new('9.0.0')
    Redmine::Plugin.stubs(:installed?).with(:mega_calendar).returns(true)
    Redmine::Plugin.stubs(:find).with(:mega_calendar).returns(plugin)

    Redmine::PluginCompatibility::MegaCalendarIssueGuard.install!

    assert_not Redmine::PluginCompatibility::MegaCalendarIssueGuard.active?
  end

  def test_same_version_from_other_source_fails_closed
    plugin = Struct.new(:version, :directory).new('2.0.4', Rails.root.join('plugins', 'other').to_s)
    Redmine::Plugin.stubs(:installed?).with(:mega_calendar).returns(true)
    Redmine::Plugin.stubs(:find).with(:mega_calendar).returns(plugin)

    assert_raises Redmine::PluginCompatibility::MegaCalendarIssueGuard::SourceMismatch do
      Redmine::PluginCompatibility::MegaCalendarIssueGuard.install!
    end
  end

  def test_source_closure_detects_added_and_changed_files
    Dir.mktmpdir do |directory|
      File.write(File.join(directory, 'init.rb'), "one\n")
      guard = Redmine::PluginCompatibility::MegaCalendarIssueGuard
      original = guard.source_closure(directory)

      File.write(File.join(directory, 'extra.rb'), "two\n")
      assert_not_equal original, guard.source_closure(directory)

      File.delete(File.join(directory, 'extra.rb'))
      File.write(File.join(directory, 'init.rb'), "changed\n")
      assert_not_equal original, guard.source_closure(directory)
    end
  end

  def test_source_closure_rejects_symlinks
    Dir.mktmpdir do |directory|
      File.write(File.join(directory, 'init.rb'), "one\n")
      File.symlink('init.rb', File.join(directory, 'alias.rb'))

      assert_raises Redmine::PluginCompatibility::MegaCalendarIssueGuard::SourceMismatch do
        Redmine::PluginCompatibility::MegaCalendarIssueGuard.source_closure(directory)
      end
    end
  end

  def test_get_and_head_never_reach_the_write_action
    @request.session[:user_id] = 1

    get :change_issue, params: {id: '1'}
    assert_response :method_not_allowed
    head :change_issue, params: {id: '1'}
    assert_response :method_not_allowed
    assert_equal 0, MegaCalendarGuardProbeController.change_calls
  end

  def test_other_methods_never_reach_the_write_action
    prepare_session_patch

    post :change_issue, params: {id: '1'}
    assert_response :method_not_allowed
    put :change_issue, params: {id: '1'}
    assert_response :method_not_allowed
    delete :change_issue, params: {id: '1'}
    assert_response :method_not_allowed
    assert_equal 0, MegaCalendarGuardProbeController.change_calls
  end

  def test_session_patch_reaches_action_with_valid_token_and_issue_rights
    prepare_session_patch

    patch :change_issue, params: {id: '1'}

    assert_response :success
    assert_equal 1, MegaCalendarGuardProbeController.change_calls
  end

  def test_session_patch_denies_missing_token
    @request.session[:user_id] = 1
    Setting.stubs(:plugin_mega_calendar).returns({'allowed_users' => ['1']})

    patch :change_issue, params: {id: '1'}

    assert_response :forbidden
    assert_equal 0, MegaCalendarGuardProbeController.change_calls
  end

  def test_session_patch_denies_actor_outside_plugin_allowlist
    prepare_session_patch
    Setting.stubs(:plugin_mega_calendar).returns({'allowed_users' => ['2']})

    patch :change_issue, params: {id: '1'}

    assert_response :forbidden
    assert_equal 0, MegaCalendarGuardProbeController.change_calls
  end

  def test_session_patch_denies_issue_that_is_not_visible
    prepare_session_patch
    Issue.any_instance.stubs(:visible?).returns(false)

    patch :change_issue, params: {id: '1'}

    assert_response :forbidden
    assert_equal 0, MegaCalendarGuardProbeController.change_calls
  end

  def test_session_patch_denies_read_only_dates
    prepare_session_patch
    Issue.any_instance.stubs(:safe_attribute_names).returns(%w[subject description])

    patch :change_issue, params: {id: '1'}

    assert_response :forbidden
    assert_equal 0, MegaCalendarGuardProbeController.change_calls
  end

  def test_session_patch_rejects_key_parameter_even_with_valid_token
    prepare_session_patch

    patch :change_issue, params: {id: '1', key: ''}

    assert_response :forbidden
    assert_equal 0, MegaCalendarGuardProbeController.change_calls
  end

  def test_session_patch_rejects_out_of_range_issue_id_before_lookup
    prepare_session_patch
    Issue.stubs(:lock).raises('issue lookup must not run')

    patch :change_issue, params: {id: '9223372036854775808'}

    assert_response :forbidden
    assert_equal 0, MegaCalendarGuardProbeController.change_calls
  end

  def test_api_patch_requires_header_owner_to_match_core_actor
    prepare_api_patch

    patch :change_issue, params: {id: '1'}, format: :json

    assert_response :success
    assert_equal 1, MegaCalendarGuardProbeController.change_calls
    assert_equal 1, MegaCalendarGuardProbeController.last_actor_id
  end

  def test_explicit_json_uses_api_identity_even_with_another_session
    prepare_api_patch
    @request.session[:user_id] = 2

    patch :change_issue, params: {id: '1'}, format: :json

    assert_response :success
    assert_equal 1, MegaCalendarGuardProbeController.last_actor_id
  end

  def test_accept_json_without_api_format_cannot_use_header_key_and_session
    prepare_session_patch
    @request.headers['Accept'] = 'application/json'
    @request.headers['X-Redmine-API-Key'] = 'unit-test-key'
    User.stubs(:find_by_api_key).with('unit-test-key').returns(User.find(1))

    patch :change_issue, params: {id: '1'}

    assert_response :forbidden
    assert_equal 0, MegaCalendarGuardProbeController.change_calls
  end

  def test_explicit_json_cannot_fall_back_to_session_without_header_key
    prepare_session_patch

    patch :change_issue, params: {id: '1'}, format: :json

    assert_response :forbidden
    assert_equal 0, MegaCalendarGuardProbeController.change_calls
  end

  def test_api_patch_rejects_body_key_even_when_header_is_valid
    prepare_api_patch

    patch :change_issue, params: {id: '1', key: ''}, format: :json

    assert_response :forbidden
    assert_equal 0, MegaCalendarGuardProbeController.change_calls
  end

  def test_api_patch_rejects_header_owner_mismatch
    prepare_api_patch
    User.expects(:find_by_api_key).with('unit-test-key').twice.returns(User.find(1), User.find(2))

    patch :change_issue, params: {id: '1'}, format: :json

    assert_response :forbidden
    assert_equal 1, User.current.id
    assert_equal 0, MegaCalendarGuardProbeController.change_calls
  end

  def test_guard_prepend_is_idempotent
    guard = Redmine::PluginCompatibility::MegaCalendarIssueGuard::ControllerMethods
    assert_equal 1, MegaCalendarGuardProbeController.ancestors.count(guard)
    MegaCalendarGuardProbeController.prepend(guard) unless MegaCalendarGuardProbeController.ancestors.first == guard
    assert_equal 1, MegaCalendarGuardProbeController.ancestors.count(guard)
  end

  private

  def prepare_session_patch
    @request.session[:user_id] = 1
    @request.headers['X-CSRF-Token'] = 'valid-test-token'
    Setting.stubs(:plugin_mega_calendar).returns({'allowed_users' => ['1']})
    MegaCalendarGuardProbeController.any_instance.stubs(:valid_authenticity_token?).returns(true)
  end

  def prepare_api_patch
    @request.headers['X-Redmine-API-Key'] = 'unit-test-key'
    Setting.stubs(:plugin_mega_calendar).returns({'allowed_users' => ['1']})
    Setting.stubs(:rest_api_enabled?).returns(true)
    User.stubs(:find_by_api_key).with('unit-test-key').returns(User.find(1))
  end
end
