# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'json'

module Redmine
  module GitHost
    class MirrorRegistry
      class InvalidRegistry < StandardError; end

      MAX_REGISTRY_BYTES = 64 * 1024

      def initialize(path: ENV['REDMINE_GIT_SYNC_REGISTRY'], root: ENV['REDMINE_GIT_SYNC_MIRROR_ROOT'])
        @root = validate_root(root)
        @repositories = load_registry(path)
      end

      def validate_repository!(repository)
        raise InvalidRegistry, 'Mirror repository is invalid' unless repository.is_a?(Repository::Git) && repository.persisted?

        expected = validate_mirror_path(@repositories[repository.id.to_s])
        actual = validate_mirror_path(repository.url)
        expected_stat = File.stat(expected)
        actual_stat = File.stat(actual)
        raise InvalidRegistry, 'Mirror repository does not match binding' unless expected == actual &&
          expected_stat.dev == actual_stat.dev && expected_stat.ino == actual_stat.ino

        actual
      end

      private

      def validate_root(value)
        raise InvalidRegistry, 'Mirror root is unavailable' unless value.is_a?(String) && value.start_with?('/')
        raise InvalidRegistry, 'Mirror root is unsafe' unless File.realpath(value) == File.expand_path(value)

        stat = File.lstat(value)
        raise InvalidRegistry, 'Mirror root is unsafe' unless Process.euid.positive? && stat.directory? && stat.uid != Process.euid &&
          (stat.mode & 0o022).zero?

        File.expand_path(value)
      rescue Errno::ENOENT, Errno::EACCES, Errno::ELOOP
        raise InvalidRegistry, 'Mirror root is unavailable'
      end

      def load_registry(path)
        raise InvalidRegistry, 'Mirror registry is unavailable' unless path.is_a?(String) && path.start_with?('/')

        parent = File.dirname(path)
        raise InvalidRegistry, 'Mirror registry is unsafe' unless File.realpath(parent) == File.expand_path(parent)

        parent_stat = File.lstat(parent)
        raise InvalidRegistry, 'Mirror registry is unsafe' unless parent_stat.directory? &&
          parent_stat.uid == Process.euid && (parent_stat.mode & 0o077).zero?

        raw = File.open(path, File::RDONLY | File::NOFOLLOW) do |file|
          stat = file.stat
          raise InvalidRegistry, 'Mirror registry is unsafe' unless stat.file? && stat.uid == Process.euid &&
            stat.nlink == 1 && (stat.mode & 0o777) == 0o600 && (1..MAX_REGISTRY_BYTES).cover?(stat.size)

          file.read
        end
        parsed = JSON.parse(raw, max_nesting: 4)
        raise InvalidRegistry, 'Mirror registry is invalid' unless parsed.is_a?(Hash) &&
          parsed.keys.sort == %w[repositories version] && parsed['version'] == 1 && parsed['repositories'].is_a?(Hash)
        raise InvalidRegistry, 'Mirror registry is invalid' if parsed['repositories'].size > 10_000
        raise InvalidRegistry, 'Mirror registry is invalid' unless parsed['repositories'].all? do |id, value|
          id.is_a?(String) && id.match?(/\A[1-9][0-9]{0,18}\z/) && value.is_a?(String) && value.bytesize <= 4096
        end

        parsed['repositories']
      rescue Errno::ENOENT, Errno::EACCES, Errno::ELOOP, JSON::ParserError
        raise InvalidRegistry, 'Mirror registry is unavailable'
      end

      def validate_mirror_path(value)
        raise InvalidRegistry, 'Mirror repository is unavailable' unless value.is_a?(String) && value.start_with?('/')

        expanded = File.expand_path(value)
        raise InvalidRegistry, 'Mirror repository is unsafe' unless value == expanded && expanded.start_with?("#{@root}/")
        raise InvalidRegistry, 'Mirror repository is unsafe' unless File.realpath(expanded) == expanded

        root_stat = File.lstat(@root)
        relative_parts = expanded.delete_prefix("#{@root}/").split('/')
        current = @root
        relative_parts.each do |part|
          current = File.join(current, part)
          stat = File.lstat(current)
          raise InvalidRegistry, 'Mirror repository is unsafe' unless stat.directory? &&
            stat.uid == root_stat.uid && (stat.mode & 0o022).zero?
        end
        head = File.lstat(File.join(expanded, 'HEAD'))
        objects = File.lstat(File.join(expanded, 'objects'))
        refs = File.lstat(File.join(expanded, 'refs'))
        config = File.lstat(File.join(expanded, 'config'))
        required = [head, objects, refs, config]
        raise InvalidRegistry, 'Mirror repository is invalid' unless head.file? && objects.directory? &&
          refs.directory? && config.file? && required.all? { |stat| stat.uid == root_stat.uid && (stat.mode & 0o022).zero? }

        packed_refs_path = File.join(expanded, 'packed-refs')
        if File.exist?(packed_refs_path) || File.symlink?(packed_refs_path)
          packed_refs = File.lstat(packed_refs_path)
          raise InvalidRegistry, 'Mirror repository is invalid' unless packed_refs.file? &&
            packed_refs.uid == root_stat.uid && (packed_refs.mode & 0o022).zero?

          File.open(packed_refs_path, File::RDONLY | File::NOFOLLOW) do |file|
            raise InvalidRegistry, 'Mirror repository is invalid' if
              file.each_line.any? { |line| line.match?(/\A[0-9a-f]{40,64} refs\/replace\//) }
          end
        end
        alternates_path = File.join(expanded, 'objects', 'info', 'alternates')
        raise InvalidRegistry, 'Mirror repository is invalid' if File.exist?(alternates_path) || File.symlink?(alternates_path)

        %w[info/grafts shallow commondir refs/replace].each do |relative|
          unsafe_path = File.join(expanded, relative)
          raise InvalidRegistry, 'Mirror repository is invalid' if File.exist?(unsafe_path) || File.symlink?(unsafe_path)
        end

        expanded
      rescue Errno::ENOENT, Errno::EACCES, Errno::ELOOP
        raise InvalidRegistry, 'Mirror repository is unavailable'
      end
    end
  end
end
