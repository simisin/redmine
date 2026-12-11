# frozen_string_literal: true

# Redmine - project management software
# Copyright (C) 2026 Redmine contributors
#
# This program is free software; you can redistribute it and/or
# modify it under the terms of the GNU General Public License
# as published by the Free Software Foundation; either version 2
# of the License, or (at your option) any later version.

require 'digest'
require 'find'

module Redmine
  module PluginCompatibility
    module ThemeChangerAccountGuard
      PLUGIN_VERSION = '0.7.1'
      SOURCE_ROOT = '45e578f52633b90f5e0d3e6ed7fa8f797938c1f3aa6d1575db9503685ea64ada'
      SOURCE_FILES = 58
      SOURCE_BYTES = 70_868
      CORE_CONTROLLER = 'app/controllers/my_controller.rb'
      CORE_CONTROLLER_SHA256 = '4b20221420e64a52c633cc18ac01b16c23a837132445d277e22cb7df337e5003'
      PREFERENCE_PATCH = 'lib/theme_changer_user_preference_patch.rb'
      SETTING_MODEL = 'app/models/theme_changer_user_setting.rb'
      PINNED_SYMLINK = 'redmine_theme_changer'

      class SourceMismatch < StandardError; end

      class << self
        def install!
          return unless Redmine::Plugin.installed?(:redmine_theme_changer)

          verify_plugin!
          verify_core!(guarded: MyController <= AccountMethods)
          MyController.prepend(AccountMethods) unless MyController <= AccountMethods
          verify_core!(guarded: true)
        end

        def verify_runtime!
          verify_plugin!
          verify_core!(guarded: true)
        end

        private

        def verify_plugin!
          plugin = Redmine::Plugin.find(:redmine_theme_changer)
          raise SourceMismatch, 'Unsupported Theme Changer version' unless plugin.version.to_s == PLUGIN_VERSION

          loader_dir = File.expand_path(Redmine::PluginLoader.directory.to_s)
          plugin_dir = File.join(loader_dir, 'redmine_theme_changer')
          raise SourceMismatch, 'Unexpected Theme Changer directory' unless plugin.directory.to_s == plugin_dir
          raise SourceMismatch, 'Theme Changer directory is a symlink' if File.symlink?(plugin_dir)
          raise SourceMismatch, 'Theme Changer directory escapes the loader' unless
            File.realpath(plugin_dir) == File.join(File.realpath(loader_dir), 'redmine_theme_changer')
          raise SourceMismatch, 'Theme Changer source changed' unless
            source_closure(plugin_dir) == [SOURCE_ROOT, SOURCE_FILES, SOURCE_BYTES]

          setter = UserPreference.instance_method(:theme=)
          raise SourceMismatch, 'Unexpected Theme Changer preference setter' unless
            setter.owner == ThemeChangerUserPreferencePatch &&
            File.realpath(setter.source_location&.first) == File.realpath(File.join(plugin_dir, PREFERENCE_PATCH))

          model_method = ThemeChangerUserSetting.instance_method(:theme_name)
          raise SourceMismatch, 'Unexpected Theme Changer setting model' unless
            model_method.owner == ThemeChangerUserSetting &&
            File.realpath(model_method.source_location&.first) == File.realpath(File.join(plugin_dir, SETTING_MODEL))
        rescue Errno::ENOENT, Errno::EACCES, NameError, TypeError
          raise SourceMismatch, 'Theme Changer source unavailable'
        end

        def source_closure(plugin_dir)
          entries = []
          Find.find(plugin_dir) do |path|
            next if path == plugin_dir

            relative = path.delete_prefix("#{plugin_dir}/")
            if relative == '.git'
              Find.prune if File.directory?(path)
              next
            end

            stat = File.lstat(path)
            next if stat.directory?

            if stat.symlink?
              raise SourceMismatch, 'Unexpected Theme Changer symlink' unless
                relative == PINNED_SYMLINK && !File.exist?(path)

              mode = '120000'
              content = File.readlink(path).b
            elsif stat.file?
              mode = (stat.mode & 0o111).zero? ? '100644' : '100755'
              content = File.binread(path)
            else
              raise SourceMismatch, 'Unexpected Theme Changer source entry'
            end
            entries << [relative, mode, content]
          end

          digest = Digest::SHA256.new
          bytes = 0
          entries.sort_by { |relative, _, _| relative.b }.each do |relative, mode, content|
            bytes += content.bytesize
            digest.update(mode)
            digest.update("\0")
            digest.update(relative.b)
            digest.update("\0")
            digest.update(content.bytesize.to_s)
            digest.update("\0")
            digest.update(Digest::SHA256.hexdigest(content))
            digest.update("\n")
          end
          [digest.hexdigest, entries.length, bytes]
        end

        def verify_core!(guarded:)
          core_file = Rails.root.join(CORE_CONTROLLER).to_s
          raise SourceMismatch, 'Core account action changed' unless
            Digest::SHA256.file(core_file).hexdigest == CORE_CONTROLLER_SHA256

          method = MyController.instance_method(:account)
          if guarded
            raise SourceMismatch, 'Theme Changer guard was bypassed' unless
              MyController.ancestors.first == AccountMethods && method.owner == AccountMethods

            method = method.super_method
          end
          raise SourceMismatch, 'Unexpected core account action' unless
            method&.owner == MyController &&
            File.realpath(method.source_location&.first) == File.realpath(core_file)
        rescue Errno::ENOENT, Errno::EACCES, TypeError
          raise SourceMismatch, 'Core account action unavailable'
        end
      end

      module AccountMethods
        def account
          return super unless request.put?

          ThemeChangerAccountGuard.verify_runtime!
          ActiveRecord::Base.transaction do
            result = super
            raise ActiveRecord::Rollback unless successful_theme_changer_account_update?

            result
          end
        end

        private

        def successful_theme_changer_account_update?
          return false unless @user.instance_of?(User) && @user.id == User.current.id
          return false unless @user.persisted? && @user.errors.empty?

          if request.format.html?
            response.status == 302 && response.location == my_account_url
          elsif api_request?
            response.status == 204
          else
            false
          end
        end
      end
    end
  end
end
