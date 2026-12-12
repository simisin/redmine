# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'base64'
require 'digest'
require 'json'
require 'openssl'

module Redmine
  module GitHost
    class RecoveryConfiguration
      class Invalid < StandardError; end

      class UniqueHash < Hash
        def []=(key, value)
          raise Invalid, 'Duplicate recovery configuration key' if key?(key)

          super
        end
      end

      PATH = '/etc/redmine/git-host-recovery/verification.json'
      LAUNCH_PATH = '/etc/redmine/git-host-recovery/rails-launch.json'
      KEYS = %w[deployment_id key_id public_key_spki repository_lock_dir version].freeze
      LAUNCH_KEYS = %w[env version].freeze
      BOOT_KEYS = %w[DATABASE_URL RAILS_MASTER_KEY SECRET_KEY_BASE].freeze
      UUID = /\A[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\z/

      def self.configured?
        File.lstat(PATH)
        true
      rescue Errno::ENOENT
        false
      end

      def self.admin_files!
        ['/etc', '/etc/redmine'].each do |parent|
          stat = File.lstat(parent)
          raise Invalid, 'Unsafe recovery configuration parent' unless stat.directory? && !stat.symlink? &&
            stat.uid.zero? && (stat.mode & 0o022).zero?
        end
        admin = File.lstat(File.dirname(PATH))
        raise Invalid, 'Unsafe recovery administrator directory' unless admin.directory? && !admin.symlink? &&
          admin.uid != Process.euid && (admin.mode & 0o022).zero?

        files = [PATH, LAUNCH_PATH].map do |path|
          stat = File.lstat(path)
          raise Invalid, 'Unsafe recovery administrator file' unless stat.file? && !stat.symlink? &&
            stat.uid == admin.uid && stat.nlink == 1 && (stat.mode & 0o022).zero? &&
            stat.size.between?(1, 4096)

          stat
        end
        launch = files.last
        raise Invalid, 'Unsafe Rails launch access' unless (launch.mode & 0o777) == 0o640 &&
          launch.gid == Process.egid

        [admin, *files]
      end
      private_class_method :admin_files!

      def self.admin_identity(admin, verifier, launch)
        [admin, verifier, launch].flat_map { |stat| [stat.dev, stat.ino, stat.uid, stat.gid, stat.mode, stat.size] }
      end
      private_class_method :admin_identity

      def self.read!
        admin, stat, launch_stat = admin_files!

        raw = File.open(PATH, File::RDONLY | File::NOFOLLOW) do |file|
          current = file.stat
          raise Invalid, 'Recovery configuration changed' unless [stat.dev, stat.ino, stat.uid, stat.mode, stat.size] ==
            [current.dev, current.ino, current.uid, current.mode, current.size]

          file.read(4097)
        end
        raise Invalid, 'Oversized recovery configuration' if raw.bytesize > 4096

        data = JSON.parse(raw, object_class: UniqueHash, max_nesting: 4)
        raise Invalid, 'Noncanonical recovery configuration' unless raw.ascii_only? &&
          JSON.generate(data.sort.to_h) == raw
        raise Invalid, 'Invalid recovery configuration' unless data.is_a?(Hash) && data.keys.sort == KEYS &&
          data['version'] == 1 && data['deployment_id'].is_a?(String) && UUID.match?(data['deployment_id']) &&
          data['key_id'].is_a?(String) && data['key_id'].match?(/\A[A-Za-z0-9_-]{1,64}\z/)

        key_bytes = Base64.strict_decode64(data.fetch('public_key_spki'))
        key = OpenSSL::PKey.read(key_bytes)
        raise Invalid, 'Invalid recovery public key' unless key.oid == 'ED25519' && key.public_to_der == key_bytes

        directory = data['repository_lock_dir']
        raise Invalid, 'Invalid recovery lock directory' unless directory.is_a?(String) && directory.start_with?('/') &&
          directory == File.expand_path(directory) && directory.bytesize <= 4096

        ancestor_path = File.dirname(directory)
        until ancestor_path == '/'
          ancestor = File.lstat(ancestor_path)
          raise Invalid, 'Unsafe recovery lock directory ancestor' unless ancestor.directory? && !ancestor.symlink? &&
            [0, admin.uid].include?(ancestor.uid) && (ancestor.mode & 0o022).zero?

          ancestor_path = File.dirname(ancestor_path)
        end
        parent = File.dirname(directory)
        parent_stat = File.lstat(parent)
        dir_stat = File.lstat(directory)
        raise Invalid, 'Unsafe recovery lock directory' unless File.realpath(parent) == parent &&
          parent_stat.directory? && [0, admin.uid].include?(parent_stat.uid) && (parent_stat.mode & 0o022).zero? &&
          File.realpath(directory) == directory && dir_stat.directory? &&
          dir_stat.uid == Process.euid && (dir_stat.mode & 0o777) == 0o700

        [data, [*admin_identity(admin, stat, launch_stat), Digest::SHA256.hexdigest(raw),
                dir_stat.dev, dir_stat.ino]]
      rescue SystemCallError, IOError, ArgumentError, JSON::ParserError, OpenSSL::PKey::PKeyError, KeyError
        raise Invalid, 'Recovery configuration unavailable'
      end

      def self.lock_directory
        return unless configured?

        read!.first.fetch('repository_lock_dir')
      end

      def self.read_launch!
        admin, verifier_stat, stat = admin_files!
        raw = File.open(LAUNCH_PATH, File::RDONLY | File::NOFOLLOW) do |file|
          current = file.stat
          raise Invalid, 'Rails launch file changed' unless [stat.dev, stat.ino, stat.uid, stat.mode, stat.size] ==
            [current.dev, current.ino, current.uid, current.mode, current.size]

          file.read(4097)
        end
        raise Invalid, 'Oversized Rails launch file' if raw.bytesize > 4096

        data = JSON.parse(raw, object_class: UniqueHash, max_nesting: 4)
        raise Invalid, 'Invalid Rails launch file' unless data.is_a?(Hash) && data.keys.sort == LAUNCH_KEYS &&
          data['version'] == 1 && data['env'].is_a?(Hash) &&
          (data['env'].keys - BOOT_KEYS).empty? && data['env'].all? { |_key, value| value.is_a?(String) && !value.include?("\0") }

        canonical = {'env' => data['env'].sort.to_h, 'version' => 1}
        raise Invalid, 'Noncanonical Rails launch file' unless raw.ascii_only? && JSON.generate(canonical) == raw

        [data, [*admin_identity(admin, verifier_stat, stat), Digest::SHA256.hexdigest(raw)]]
      rescue SystemCallError, IOError, ArgumentError, JSON::ParserError, KeyError
        raise Invalid, 'Rails launch file unavailable'
      end
    end
  end
end
