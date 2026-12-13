# frozen_string_literal: true

# Redmine - project management software
# Copyright (C) 2026 Redmine contributors
#
# This program is free software; you can redistribute it and/or
# modify it under the terms of the GNU General Public License
# as published by the Free Software Foundation; either version 2
# of the License, or (at your option) any later version.

require_relative '../../../../test_helper'
require 'redmine/plugin_compatibility/theme_changer_account_guard'
require 'tmpdir'

class ThemeChangerAccountGuardTest < ActiveSupport::TestCase
  Guard = Redmine::PluginCompatibility::ThemeChangerAccountGuard

  def test_absent_plugin_does_not_change_account_action
    Redmine::Plugin.stubs(:installed?).with(:redmine_theme_changer).returns(false)
    before = MyController.ancestors.dup

    Guard.install!

    assert_equal before, MyController.ancestors
  end

  def test_wrong_plugin_version_fails_closed
    plugin = Struct.new(:version).new('other')
    Redmine::Plugin.stubs(:installed?).with(:redmine_theme_changer).returns(true)
    Redmine::Plugin.stubs(:find).with(:redmine_theme_changer).returns(plugin)

    assert_raises(Guard::SourceMismatch) { Guard.install! }
  end

  def test_changed_plugin_source_fails_closed
    Dir.mktmpdir('theme-changer-guard') do |root|
      plugin_dir = File.join(root, 'redmine_theme_changer')
      FileUtils.mkdir_p(plugin_dir)
      File.write(File.join(plugin_dir, 'init.rb'), 'synthetic fixture')
      Redmine::PluginLoader.stubs(:directory).returns(root)
      Redmine::Plugin.stubs(:installed?).with(:redmine_theme_changer).returns(true)
      Redmine::Plugin.stubs(:find).with(:redmine_theme_changer).returns(
        Struct.new(:version, :directory).new(Guard::PLUGIN_VERSION, plugin_dir)
      )

      assert_raises(Guard::SourceMismatch) { Guard.install! }
    end
  end

  def test_symlinked_plugin_directory_fails_closed
    Dir.mktmpdir('theme-changer-guard') do |root|
      target = File.join(root, 'source')
      FileUtils.mkdir_p(target)
      plugin_dir = File.join(root, 'redmine_theme_changer')
      File.symlink(target, plugin_dir)
      Redmine::PluginLoader.stubs(:directory).returns(root)
      Redmine::Plugin.stubs(:installed?).with(:redmine_theme_changer).returns(true)
      Redmine::Plugin.stubs(:find).with(:redmine_theme_changer).returns(
        Struct.new(:version, :directory).new(Guard::PLUGIN_VERSION, plugin_dir)
      )

      assert_raises(Guard::SourceMismatch) { Guard.install! }
    end
  end

  def test_changed_core_account_action_fails_closed
    core_file = Rails.root.join(Guard::CORE_CONTROLLER).to_s
    Digest::SHA256.stubs(:file).with(core_file).returns(Struct.new(:hexdigest).new('changed'))

    assert_raises(Guard::SourceMismatch) { Guard.send(:verify_core!, guarded: false) }
  end

  def test_current_core_account_action_matches_reviewed_source
    assert_nil Guard.send(:verify_core!, guarded: false)
  end

  def test_pinned_symlink_with_a_live_target_fails_closed
    Dir.mktmpdir('theme-changer-guard') do |root|
      File.symlink(root, File.join(root, Guard::PINNED_SYMLINK))

      assert_raises(Guard::SourceMismatch) { Guard.send(:source_closure, root) }
    end
  end

  def test_unexpected_symlink_fails_closed
    Dir.mktmpdir('theme-changer-guard') do |root|
      File.symlink('missing', File.join(root, 'unexpected'))

      assert_raises(Guard::SourceMismatch) { Guard.send(:source_closure, root) }
    end
  end
end
