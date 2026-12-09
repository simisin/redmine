# frozen_string_literal: true

require 'pathname'

module Redmine
  module ActiveStorageDiskRoot
    class UnsafeRoot < StandardError; end

    module_function

    def prepare!(files_root:, public_root:)
      files_root = Pathname.new(files_root).realpath
      public_root = Pathname.new(public_root).realpath

      raise UnsafeRoot, 'Active Storage files root resolves under public/' if within?(files_root, public_root)

      unless Gem.win_platform?
        parent_stat = files_root.stat
        unless [Process.uid, 0].include?(parent_stat.uid) && (parent_stat.mode & 0o022).zero?
          raise UnsafeRoot, 'Active Storage files root has unsafe ownership or permissions'
        end
      end

      disk_root = files_root.join('active_storage')
      raise UnsafeRoot, 'Active Storage disk root is a symlink' if disk_root.symlink?

      if disk_root.exist?
        raise UnsafeRoot, 'Active Storage disk root is not a directory' unless disk_root.directory?
      else
        Dir.mkdir(disk_root, 0o700)
      end

      resolved_root = disk_root.realpath
      unless resolved_root.parent == files_root && !within?(resolved_root, public_root)
        raise UnsafeRoot, 'Active Storage disk root escapes private files root'
      end

      unless Gem.win_platform?
        root_stat = resolved_root.stat
        unless root_stat.uid == Process.uid && (root_stat.mode & 0o077).zero?
          raise UnsafeRoot, 'Active Storage disk root must be owned by the service account and owner-only'
        end
      end

      resolved_root
    end

    def within?(path, root)
      path == root || path.to_s.start_with?("#{root}#{File::SEPARATOR}")
    end
  end
end

if Rails.application.config.active_storage.service == :local
  Redmine::ActiveStorageDiskRoot.prepare!(
    files_root: Rails.root.join('files'),
    public_root: Rails.public_path
  )
end
