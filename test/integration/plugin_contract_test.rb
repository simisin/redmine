# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../test_helper'

class PluginContractTest < Redmine::IntegrationTest
  def setup
    @original_loader_directory = Redmine::PluginLoader.directory
    @original_plugin_directory = Redmine::Plugin.directory
    @original_registered_plugins = Redmine::Plugin.registered_plugins
    @original_listener_classes = Redmine::Hook.listeners.map(&:class)

    Redmine::Plugin.clear
    fixture_directory = Rails.root.join('test/fixtures/plugin_contract_plugins')
    Redmine::PluginLoader.directory = fixture_directory
    Redmine::Plugin.directory = fixture_directory
    Redmine::PluginLoader.load
    Redmine::PluginLoader.directories.each(&:run_initializer)
    RedmineApp::Application.instance.routes_reloader.reload!
  end

  def teardown
    Redmine::Plugin.clear
    Redmine::PluginLoader.directory = @original_loader_directory
    Redmine::Plugin.directory = @original_plugin_directory
    Redmine::PluginLoader.load
    Redmine::PluginLoader.directories.each(&:run_initializer)
    RedmineApp::Application.instance.routes_reloader.reload!
    Redmine::Hook.clear_listeners
    @original_listener_classes.each { |listener_class| Redmine::Hook.add_listener(listener_class) }
    Redmine::Plugin.instance_variable_set(:@registered_plugins, @original_registered_plugins)
    assert_same @original_registered_plugins, Redmine::Plugin.registered_plugins
  end

  def test_plugin_route_updates_issue_for_authorized_user
    issue = Issue.find(1)
    log_user('jsmith', 'jsmith')

    patch "/plugin_contract/issues/#{issue.id}", params: {subject: 'Changed by plugin route'}

    assert_response :success
    assert_equal 'Changed by plugin route', issue.reload.subject
    assert_equal issue.id, response.parsed_body.fetch('id')
  end

  def test_plugin_route_denies_read_only_member_write
    issue = Issue.find(1)
    original_subject = issue.subject
    viewer = User.find(7)
    view_role = Role.generate!(permissions: [:view_issues])
    Member.create!(user: viewer, project: issue.project, role_ids: [view_role.id])
    assert issue.visible?(viewer)
    assert_not viewer.allowed_to?(:edit_issues, issue.project)
    log_user('someone', 'foo')

    patch "/plugin_contract/issues/#{issue.id}", params: {subject: 'Unauthorized change'}

    assert_response :forbidden
    assert_equal original_subject, issue.reload.subject
  end

  def test_plugin_hook_changes_persisted_core_issue_creation
    log_user('jsmith', 'jsmith')

    assert_difference 'Issue.count', 1 do
      post '/issues', params: {
        project_id: 1,
        issue: {tracker_id: 2, subject: 'Plugin hook contract', description: 'Hook write'}
      }
    end

    assert_response :redirect
    assert_equal 'Changed by plugin hook', Issue.order(:id).last.subject
  end
end
