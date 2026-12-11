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
    module AutoAssignIssueGuard
      PLUGIN_VERSION = '2026.10.0'
      SOURCE_ROOT = '1ebf2a543c9125bc8b68328c481340c224277a2959c5f9683394085fce0492a4'
      SOURCE_FILES = 7
      SOURCE_BYTES = 12_432
      CALLBACK_SOURCE = 'lib/auto_assign/patches/time_entry_patch.rb'

      class SourceMismatch < StandardError; end

      class << self
        def install!
          return unless Redmine::Plugin.installed?(:redmine_auto_assign)

          plugin = Redmine::Plugin.find(:redmine_auto_assign)
          raise SourceMismatch, 'Unsupported Auto Assign version' unless plugin.version.to_s == PLUGIN_VERSION

          callback_file = verified_source!(plugin)
          guarded = TimeEntry <= EntryMethods
          raise SourceMismatch, 'Unexpected Auto Assign guard order' if guarded && TimeEntry.ancestors.first != EntryMethods

          verify_callback!(callback_file, guarded: guarded)
          TimeEntry.prepend(EntryMethods) unless guarded
          verify_callback!(callback_file, guarded: true)
        end

        def verify_runtime!
          plugin = Redmine::Plugin.find(:redmine_auto_assign)
          raise SourceMismatch, 'Unsupported Auto Assign version' unless plugin.version.to_s == PLUGIN_VERSION

          callback_file = verified_source!(plugin)
          verify_callback!(callback_file, guarded: true)
        end

        def allowed?(entry, issue)
          return false unless entry && issue && issue.project_id == entry.project_id
          return false unless entry.author_id && entry.user_id && entry.issue_id == issue.id

          actors = [entry.author, entry.user]
          return false unless actors.all? { |actor| actor&.active? && issue.visible?(actor) }

          actors.all? { |actor| issue.attributes_editable?(actor) }
        end

        private

        def verified_source!(plugin)
          loader_dir = File.expand_path(Redmine::PluginLoader.directory.to_s)
          plugin_dir = File.join(loader_dir, 'redmine_auto_assign')
          raise SourceMismatch, 'Unexpected Auto Assign directory' unless plugin.directory.to_s == plugin_dir
          raise SourceMismatch, 'Auto Assign directory is a symlink' if File.symlink?(plugin_dir)
          raise SourceMismatch, 'Auto Assign directory escapes the loader' unless
            File.realpath(plugin_dir) == File.join(File.realpath(loader_dir), 'redmine_auto_assign')
          raise SourceMismatch, 'Auto Assign source changed' unless
            source_closure(plugin_dir) == [SOURCE_ROOT, SOURCE_FILES, SOURCE_BYTES]

          File.join(plugin_dir, CALLBACK_SOURCE)
        rescue Errno::ENOENT, Errno::EACCES => e
          raise SourceMismatch, "Auto Assign source unavailable: #{e.class.name}"
        end

        def source_closure(plugin_dir)
          files = []
          Find.find(plugin_dir) do |path|
            next if path == plugin_dir

            relative = path.delete_prefix("#{plugin_dir}/")
            raise SourceMismatch, 'Symlink in Auto Assign source' if File.symlink?(path)

            if relative == '.git'
              Find.prune if File.directory?(path)
              next
            end
            next if File.directory?(path)
            raise SourceMismatch, 'Unexpected Auto Assign source entry' unless File.file?(path)

            files << [relative, path]
          end

          digest = Digest::SHA256.new
          bytes = 0
          files.sort_by { |relative, _| relative.b }.each do |relative, path|
            size = File.size(path)
            bytes += size
            digest.update(relative.b)
            digest.update("\0")
            digest.update(size.to_s)
            digest.update("\0")
            digest.update(Digest::SHA256.file(path).hexdigest)
            digest.update("\n")
          end
          [digest.hexdigest, files.length, bytes]
        end

        def verify_callback!(callback_file, guarded:)
          callbacks = TimeEntry._commit_callbacks.select { |callback| callback.filter == :assign_issue }
          raise SourceMismatch, 'Unexpected Auto Assign callback' unless callbacks.size == 1

          callback = callbacks.first
          raise SourceMismatch, 'Unexpected Auto Assign callback conditions' unless
            callback.kind == :after && create_only_callback?(callback) &&
            callback.instance_variable_get(:@unless) == []

          method = TimeEntry.instance_method(:assign_issue)
          if guarded
            raise SourceMismatch, 'Auto Assign guard was bypassed' unless method.owner == EntryMethods

            method = method.super_method
          end
          raise SourceMismatch, 'Unexpected Auto Assign method owner' unless
            method&.owner == AutoAssign::Patches::TimeEntryPatch
          raise SourceMismatch, 'Unexpected Auto Assign method source' unless
            method.source_location && File.realpath(method.source_location.first) == File.realpath(callback_file)
        rescue Errno::ENOENT, NameError
          raise SourceMismatch, 'Auto Assign callback source unavailable'
        end

        def create_only_callback?(callback)
          conditions = callback.instance_variable_get(:@if)
          return false unless conditions.is_a?(Array) && conditions.size == 2

          source = ActiveRecord::Transactions::ClassMethods.instance_method(:set_callback).source_location&.first
          return false unless source

          conditions.all? do |condition|
            condition.is_a?(Proc) && condition.source_location&.first == source &&
              condition.binding.local_variable_defined?(:fire_on) &&
              condition.binding.local_variable_get(:fire_on) == [:create]
          end
        end
      end

      module EntryMethods
        def assign_issue
          AutoAssignIssueGuard.verify_runtime!
          TimeEntry.transaction do
            target = Issue.lock.find_by(id: issue_id)
            entry = TimeEntry.lock.find_by(id: id)
            unless target && entry && [entry.issue_id, entry.project_id, entry.author_id, entry.user_id] ==
                           [issue_id, project_id, author_id, user_id]
              Rails.logger.warn('Auto Assign compatibility guard: denied')
              next
            end

            unless AutoAssignIssueGuard.allowed?(entry, target)
              Rails.logger.warn('Auto Assign compatibility guard: denied')
              next
            end

            super()
          end
        rescue StandardError
          Rails.logger.warn('Auto Assign compatibility guard: denied')
          nil
        end
      end
    end
  end
end
