# frozen_string_literal: true

require 'json'
require 'pathname'

module Redmine
  module ActiveStorageDiskRoot
    class UnsafeRoot < StandardError; end

    module_function

    def prepare!(files_root:, public_root:)
      files_path = Pathname.new(files_root).expand_path
      public_root = Pathname.new(public_root).realpath
      trusted_owners = [Process.uid, 0, Rails.root.realpath.stat.uid].uniq

      if files_path.symlink? && !trusted_owners.include?(files_path.lstat.uid)
        raise UnsafeRoot, 'Active Storage files symlink has unsafe ownership'
      end

      check_ancestors!(files_path.parent, trusted_owners)
      files_root = files_path.realpath
      check_ancestors!(files_root, trusted_owners)

      raise UnsafeRoot, 'Active Storage files root resolves under public/' if within?(files_root, public_root)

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

    def canonical_root
      @canonical_root ||= prepare!(
        files_root: Rails.root.join('files'),
        public_root: Rails.public_path
      )
    end

    def local_service_root
      canonical_root if Rails.application.config.active_storage.service == :local
    end

    def check_ancestors!(path, trusted_owners)
      return if Gem.win_platform?

      path.ascend do |ancestor|
        stat = ancestor.stat
        unless stat.directory? && trusted_owners.include?(stat.uid) && (stat.mode & 0o022).zero?
          raise UnsafeRoot, 'Active Storage files root has an unsafe ancestor'
        end
      end
    end

    def within?(path, root)
      path == root || path.to_s.start_with?("#{root}#{File::SEPARATOR}")
    end
  end
end

if Rails.application.config.active_storage.service == :local
  Redmine::ActiveStorageDiskRoot.canonical_root
end
