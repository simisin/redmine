# frozen_string_literal: true

# Redmine - project management software
# Copyright (C) 2026 Redmine contributors
#
# This program is free software; you can redistribute it and/or
# modify it under the terms of the GNU General Public License
# as published by the Free Software Foundation; either version 2
# of the License, or (at your option) any later version.

require_relative '../../../../test_helper'
require 'redmine/plugin_compatibility/auto_assign_issue_guard'
require 'tmpdir'

class AutoAssignIssueGuardTest < ActiveSupport::TestCase
  Guard = Redmine::PluginCompatibility::AutoAssignIssueGuard

  def test_absent_plugin_does_not_change_time_entry
    Redmine::Plugin.stubs(:installed?).with(:redmine_auto_assign).returns(false)
    before = TimeEntry.ancestors.dup

    Guard.install!

    assert_equal before, TimeEntry.ancestors
  end

  def test_wrong_version_fails_closed
    plugin = Struct.new(:version).new('other')
    Redmine::Plugin.stubs(:installed?).with(:redmine_auto_assign).returns(true)
    Redmine::Plugin.stubs(:find).with(:redmine_auto_assign).returns(plugin)

    assert_raises Guard::SourceMismatch do
      Guard.install!
    end
  end

  def test_changed_source_fails_closed
    Dir.mktmpdir('auto-assign-guard') do |root|
      plugin_dir = File.join(root, 'redmine_auto_assign')
      FileUtils.mkdir_p(plugin_dir)
      File.write(File.join(plugin_dir, 'init.rb'), 'synthetic fixture')
      Redmine::PluginLoader.stubs(:directory).returns(root)
      Redmine::Plugin.stubs(:installed?).with(:redmine_auto_assign).returns(true)
      Redmine::Plugin.stubs(:find).with(:redmine_auto_assign).returns(
        Struct.new(:version, :directory).new(Guard::PLUGIN_VERSION, plugin_dir)
      )

      assert_raises(Guard::SourceMismatch) { Guard.install! }
    end
  end

  def test_symlinked_plugin_directory_fails_closed
    Dir.mktmpdir('auto-assign-guard') do |root|
      target = File.join(root, 'source')
      FileUtils.mkdir_p(target)
      plugin_dir = File.join(root, 'redmine_auto_assign')
      File.symlink(target, plugin_dir)
      Redmine::PluginLoader.stubs(:directory).returns(root)
      Redmine::Plugin.stubs(:installed?).with(:redmine_auto_assign).returns(true)
      Redmine::Plugin.stubs(:find).with(:redmine_auto_assign).returns(
        Struct.new(:version, :directory).new(Guard::PLUGIN_VERSION, plugin_dir)
      )

      assert_raises(Guard::SourceMismatch) { Guard.install! }
    end
  end

  def test_issue_editor_is_allowed
    issue = Issue.find(1)
    entry = entry_for(User.find(3))

    assert Guard.allowed?(entry, issue)
  end

  def test_time_logger_without_issue_edit_permission_is_denied
    Role.find(2).remove_permission!(:edit_issues, :edit_own_issues)
    issue = Issue.find(1)
    entry = entry_for(User.find(3))

    assert_not entry.user.allowed_to?(:edit_issues, issue.project)
    assert_not issue.attributes_editable?(entry.user)
    assert_not Guard.allowed?(entry, issue)
  end

  def test_both_distinct_actors_must_be_allowed
    issue = Issue.find(1)
    entry = entry_for(User.find(3))
    entry.author = User.find(2)
    assert Guard.allowed?(entry, issue)

    Role.find(2).remove_permission!(:edit_issues, :edit_own_issues)
    entry.user = User.find(3)
    entry.author = User.find(2)
    assert_not Guard.allowed?(entry, issue)

    entry.user = User.find(2)
    entry.author = User.find(3)
    assert_not Guard.allowed?(entry, issue)
  end

  def test_missing_issue_or_mismatched_project_is_denied
    entry = entry_for(User.find(3))
    issue = Issue.find(1)

    assert_not Guard.allowed?(entry, nil)
    entry.project_id = 2
    assert_not Guard.allowed?(entry, issue)
  end

  def test_callback_condition_accepts_create_and_rejects_update
    create_model = Class.new(ApplicationRecord) do
      self.abstract_class = true
      after_commit :synthetic_callback, on: :create
    end
    update_model = Class.new(ApplicationRecord) do
      self.abstract_class = true
      after_commit :synthetic_callback, on: :update
    end

    create_callback = create_model._commit_callbacks.find { |callback| callback.filter == :synthetic_callback }
    update_callback = update_model._commit_callbacks.find { |callback| callback.filter == :synthetic_callback }
    assert_equal 2, create_callback.instance_variable_get(:@if).size
    assert_equal 2, update_callback.instance_variable_get(:@if).size
    assert Guard.send(:create_only_callback?, create_callback)
    assert_not Guard.send(:create_only_callback?, update_callback)
  end

  private

  def entry_for(user)
    TimeEntry.new(issue_id: 1, project_id: 1, author: user, user: user)
  end
end
