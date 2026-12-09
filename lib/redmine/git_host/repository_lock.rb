# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'pathname'

module Redmine
  module GitHost
    class RepositoryLock
      class UnsafeLock < StandardError; end

      THREAD_KEY = :redmine_git_host_repository_locks

      def self.held?(repository_id)
        Thread.current.thread_variable_get(THREAD_KEY)&.key?(repository_id) || false
      end

      def self.with_lock(repository_id)
        raise UnsafeLock, 'Repository ID is invalid' unless repository_id.is_a?(Integer) && repository_id.positive?

        held = Thread.current.thread_variable_get(THREAD_KEY) || {}
        return yield if held.key?(repository_id)

        directory = ENV['REDMINE_GIT_SYNC_REPOSITORY_LOCK_DIR'] || Rails.root.join('tmp', 'git_host_sync_locks').to_s
        raise UnsafeLock, 'Repository lock directory is invalid' unless Pathname.new(directory).absolute? &&
          File.expand_path(directory) == directory

        parent = File.dirname(directory)
        parent_stat = File.lstat(parent)
        raise UnsafeLock, 'Repository lock parent is unsafe' unless File.realpath(parent) == File.expand_path(parent) &&
          parent_stat.directory? && parent_stat.uid == Process.euid && (parent_stat.mode & 0o022).zero?

        begin
          Dir.mkdir(directory, 0o700)
        rescue Errno::EEXIST
          nil
        end
        directory_stat = File.lstat(directory)
        raise UnsafeLock, 'Repository lock directory is unsafe' unless File.realpath(directory) == directory &&
          directory_stat.directory? && directory_stat.uid == Process.euid && (directory_stat.mode & 0o777) == 0o700

        path = File.join(directory, "repo-#{repository_id}.lock")
        flags = File::RDWR | File::CREAT
        flags |= File::NOFOLLOW if File.const_defined?(:NOFOLLOW)
        File.open(path, flags, 0o600) do |file|
          file_stat = file.stat
          current = File.lstat(path)
          raise UnsafeLock, 'Repository lock file is unsafe' unless valid_file?(file_stat, directory_stat) &&
            valid_file?(current, directory_stat) && file_stat.dev == current.dev && file_stat.ino == current.ino

          raise UnsafeLock, 'Repository lock is unavailable' unless file.flock(File::LOCK_EX)

          latest_directory = File.lstat(directory)
          latest_file = File.lstat(path)
          raise UnsafeLock, 'Repository lock path changed' unless latest_directory.dev == directory_stat.dev &&
            latest_directory.ino == directory_stat.ino && latest_file.dev == file_stat.dev && latest_file.ino == file_stat.ino

          held[repository_id] = true
          Thread.current.thread_variable_set(THREAD_KEY, held)
          begin
            yield
          ensure
            held.delete(repository_id)
            Thread.current.thread_variable_set(THREAD_KEY, nil) if held.empty?
            file.flock(File::LOCK_UN)
          end
        end
      rescue SystemCallError, IOError
        raise UnsafeLock, 'Repository lock is unavailable'
      end

      def self.valid_file?(stat, directory_stat)
        stat.file? && stat.uid == Process.euid && stat.uid == directory_stat.uid &&
          (stat.mode & 0o777) == 0o600 && stat.nlink == 1
      end
      private_class_method :valid_file?
    end
  end
end
