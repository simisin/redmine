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
    module RedmineLogsFileGuard
      PLUGIN_VERSION = '0.4.0'
      SOURCE_ROOT = '348a0a53680d1782b4be728433c69df6927d4b909a230c68a1dc3e34293f59f4'
      SOURCE_FILES = 40
      SOURCE_BYTES = 50_137
      CONTROLLER_SOURCE = 'app/controllers/logs_controller.rb'
      MAX_PATH_BYTES = 4096
      MAX_DEPTH = 16
      MAX_ENTRIES = 4096
      LIST_BUDGET = 0.2

      class Rejected < StandardError; end
      class SourceMismatch < Rejected; end

      class << self
        def install!
          return unless Redmine::Plugin.installed?(:redmine_logs)

          plugin = Redmine::Plugin.find(:redmine_logs)
          raise SourceMismatch, 'Unsupported Redmine Logs version' unless plugin.version.to_s == PLUGIN_VERSION

          controller_file = verified_source!(plugin)
          controller = 'LogsController'.constantize
          verify_controller!(controller, controller_file)
          controller.prepend(ControllerMethods) unless controller.ancestors.first == ControllerMethods
          verify_callback_order!(controller)
          allowed_root!
        end

        def verified_source!(plugin)
          loader_dir = File.expand_path(Redmine::PluginLoader.directory.to_s)
          plugin_dir = File.join(loader_dir, 'redmine_logs')
          raise SourceMismatch, 'Unexpected Redmine Logs directory' unless plugin.directory.to_s == plugin_dir
          raise SourceMismatch, 'Redmine Logs directory is a symlink' if File.symlink?(plugin_dir)
          raise SourceMismatch, 'Redmine Logs directory escapes the loader' unless
            File.realpath(plugin_dir) == File.join(File.realpath(loader_dir), 'redmine_logs')

          raise SourceMismatch, 'Redmine Logs source changed' unless
            source_closure(plugin_dir) == [SOURCE_ROOT, SOURCE_FILES, SOURCE_BYTES]

          File.join(plugin_dir, CONTROLLER_SOURCE)
        rescue Errno::ENOENT, Errno::EACCES => e
          raise SourceMismatch, "Redmine Logs source unavailable: #{e.class.name}"
        end

        def source_closure(plugin_dir)
          files = []
          Find.find(plugin_dir) do |path|
            next if path == plugin_dir

            relative = path.delete_prefix("#{plugin_dir}/")
            raise SourceMismatch, 'Symlink in Redmine Logs source' if File.symlink?(path)

            if relative == '.git'
              raise SourceMismatch, 'Unexpected Git metadata entry' unless File.directory?(path)

              Find.prune
            end
            next if File.directory?(path)
            raise SourceMismatch, 'Unexpected Redmine Logs source entry' unless File.file?(path)

            files << [relative, path]
          end

          root = Digest::SHA256.new
          bytes = 0
          files.sort_by { |relative, _| relative.b }.each do |relative, path|
            size = File.size(path)
            bytes += size
            root.update(relative.b)
            root.update("\0")
            root.update(size.to_s)
            root.update("\0")
            root.update(Digest::SHA256.file(path).hexdigest)
            root.update("\n")
          end
          [root.hexdigest, files.length, bytes]
        end

        def verify_controller!(controller, controller_file)
          [:require_correct_path, :log_list, :index, :show, :download, :delete].each do |name|
            method = controller.instance_method(name)
            method = method.super_method while method&.owner == ControllerMethods
            source = method&.source_location&.first
            raise SourceMismatch, 'Unexpected Redmine Logs controller' unless
              source && File.realpath(source) == File.realpath(controller_file)
          end

          callbacks = controller._process_action_callbacks.select do |callback|
            callback.kind == :before && [:require_admin, :require_correct_path].include?(callback.filter)
          end
          raise SourceMismatch, 'Unexpected Redmine Logs callbacks' unless
            callbacks.map(&:filter) == [:require_admin, :require_correct_path]
        rescue Errno::ENOENT, NameError
          raise SourceMismatch, 'Redmine Logs controller unavailable'
        end

        def verify_callback_order!(controller)
          filters = controller._process_action_callbacks.select { |callback| callback.kind == :before }.map(&:filter)
          raise SourceMismatch, 'Redmine Logs authorization order changed' unless
            filters.index(:require_admin) && filters.index(:require_correct_path) &&
            filters.index(:require_admin) < filters.index(:require_correct_path)
        end

        def allowed_root!(plugin_root: nil, expected: nil)
          plugin_root ||= 'LogsController'.constantize.const_get(:LOGDIR, false)
          expected ||= Rails.root.join('log')
          raise Rejected, 'Redmine Logs root changed' unless
            File.realpath(plugin_root) == File.realpath(expected)

          [File.expand_path(plugin_root), File.realpath(expected)]
        rescue NameError, TypeError, ArgumentError, Errno::ENOENT, Errno::EACCES
          raise Rejected, 'Redmine Logs root unavailable'
        end

        def verified_root!
          raise Rejected, 'Redmine Logs plugin unavailable' unless Redmine::Plugin.installed?(:redmine_logs)

          plugin = Redmine::Plugin.find(:redmine_logs)
          raise Rejected, 'Redmine Logs version changed' unless plugin.version.to_s == PLUGIN_VERSION

          verified_source!(plugin)
          allowed_root!
        rescue SourceMismatch
          raise Rejected, 'Redmine Logs source changed'
        end

        def safe_file_path(raw, lexical_root:, canonical_root:)
          raise Rejected, 'Invalid Redmine Logs target' unless
            raw.is_a?(String) && raw.bytesize.between?(1, MAX_PATH_BYTES) && !raw.include?("\0")
          raise Rejected, 'Invalid Redmine Logs target' if raw.split(/[\\\/]/).include?('..')

          candidate = File.expand_path(raw, Rails.root)
          representation_root = if inside?(candidate, lexical_root)
                                  lexical_root
                                elsif inside?(candidate, canonical_root)
                                  canonical_root
                                end
          raise Rejected, 'Redmine Logs target is outside root' unless representation_root

          check_components!(candidate, representation_root, canonical_root)
          stat = File.lstat(candidate)
          raise Rejected, 'Redmine Logs target is not a regular file' unless stat.file?

          File.realpath(candidate)
        rescue ArgumentError, Errno::ENOENT, Errno::EACCES, Errno::ENOTDIR, Errno::ELOOP
          raise Rejected, 'Redmine Logs target unavailable'
        end

        def safe_log_paths(path, lexical_root:, canonical_root:, clock: nil)
          raise Rejected, 'Redmine Logs list root changed' unless File.expand_path(path) == lexical_root

          clock ||= -> { Process.clock_gettime(Process::CLOCK_MONOTONIC) }
          started = clock.call
          paths = []
          entries = 0
          visit = lambda do |directory, depth|
            raise Rejected, 'Redmine Logs listing budget exceeded' if clock.call - started > LIST_BUDGET

            check_components!(directory, lexical_root, canonical_root)
            Dir.each_child(directory) do |name|
              raise Rejected, 'Redmine Logs listing budget exceeded' if clock.call - started > LIST_BUDGET

              entries += 1
              raise Rejected, 'Redmine Logs listing limit exceeded' if entries > MAX_ENTRIES

              child = File.join(directory, name)
              stat = File.lstat(child)
              raise Rejected, 'Symlink in Redmine Logs listing' if stat.symlink?

              check_components!(child, lexical_root, canonical_root)
              next if name.start_with?('.')

              if stat.directory?
                raise Rejected, 'Redmine Logs listing depth exceeded' if depth >= MAX_DEPTH

                visit.call(child, depth + 1)
              elsif stat.file?
                paths << File.realpath(child)
              else
                raise Rejected, 'Unexpected Redmine Logs entry'
              end
            end
          end
          visit.call(lexical_root, 0)
          raise Rejected, 'Redmine Logs listing budget exceeded' if clock.call - started > LIST_BUDGET

          paths
        rescue ArgumentError, Errno::ENOENT, Errno::EACCES, Errno::ENOTDIR, Errno::ELOOP
          raise Rejected, 'Redmine Logs listing unavailable'
        end

        def check_components!(path, lexical_root, canonical_root)
          raise Rejected, 'Redmine Logs path is outside root' unless inside?(path, lexical_root)

          relative = path.delete_prefix(lexical_root).delete_prefix(File::SEPARATOR)
          current = lexical_root
          relative.split(File::SEPARATOR).reject(&:empty?).each do |part|
            current = File.join(current, part)
            raise Rejected, 'Symlink in Redmine Logs path' if File.lstat(current).symlink?
          end
          raise Rejected, 'Redmine Logs path is outside root' unless inside?(File.realpath(path), canonical_root)
        end

        def inside?(path, root)
          path == root || path.start_with?("#{root}#{File::SEPARATOR}")
        end
      end

      module ControllerMethods
        def require_correct_path
          guard_file_action!
          true
        rescue Rejected
          head :forbidden
        end

        def log_list(path)
          lexical_root, canonical_root = RedmineLogsFileGuard.verified_root!
          RedmineLogsFileGuard.safe_log_paths(
            path, lexical_root: lexical_root, canonical_root: canonical_root
          ).map { |filename| RedmineLogs::LogFile::LogFile.new(filename) }
        end

        def index
          guard_admin!
          super
        rescue Rejected
          head :forbidden
        end

        def show
          guard_file_action!
          super
        rescue Rejected
          head :forbidden
        end

        def download
          guard_file_action!
          super
        rescue Rejected
          head :forbidden
        end

        def delete
          guard_admin!
          return head(:method_not_allowed, 'Allow' => 'POST') unless request.post?
          return head(:not_acceptable) unless request.format.html?
          return head(:unprocessable_content) unless delete_csrf_verified?

          guard_file_action!
          super
        rescue Rejected
          head :forbidden
        end

        private

        def delete_csrf_verified?
          protect_against_forgery? && verified_request?
        rescue StandardError
          false
        end

        def guard_file_action!
          guard_admin!
          lexical_root, canonical_root = RedmineLogsFileGuard.verified_root!
          params[:path] = RedmineLogsFileGuard.safe_file_path(
            params[:path], lexical_root: lexical_root, canonical_root: canonical_root
          )
        end

        def guard_admin!
          raise Rejected, 'Redmine Logs administrator required' unless User.current&.admin?
        end
      end
    end
  end
end
