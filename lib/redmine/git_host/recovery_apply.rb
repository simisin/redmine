# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'timeout'
require 'redmine/git_host/recovery_grant'
require 'redmine/git_host/repository_lock'
require 'redmine/git_host/mirror_registry'
require 'redmine/git_host/db_identity'
require 'redmine/git_host/recovery_configuration'

module Redmine
  module GitHost
    class RecoveryApply
      class Refused < StandardError; end
      MAX_REVISIONS = 1_000
      GIT_OUTPUT_BYTES = 64 * 1024

      def self.call(path, digest, launch_digest)
        raise Refused, 'Invalid Rails launch digest' unless launch_digest.is_a?(String) &&
          launch_digest.match?(/\A[0-9a-f]{64}\z/)

        launch, launch_identity = RecoveryConfiguration.read_launch!
        raise Refused, 'Rails launch changed' unless launch_identity.last == launch_digest &&
          RecoveryConfiguration::BOOT_KEYS.all? { |key| ENV[key] == launch.fetch('env')[key] }

        grant = RecoveryGrant.load!(path, digest)
        data = grant.payload
        repository_id = data.fetch('repository_id')
        raise Refused, 'Third-party plugins are not vetted for recovery' unless plugin_free?

        with_mirror_lock(repository_id) do |mirror|
          RepositoryLock.with_lock(repository_id) do
            Repository.transaction do
              repository = Repository.lock.find_by(id: repository_id)
              raise Refused, 'Recovery repository is unavailable' unless repository.is_a?(Repository::Git)

              connection = GitHostConnection.lock.find_by(id: data.fetch('connection_id'))
              raise Refused, 'Recovery binding changed' unless bound?(connection, repository, data)
              raise Refused, 'Signed webhook work is present' if connection.deliveries.where(sync_status: %w[pending failed]).exists?
              raise Refused, 'Third-party plugins are not vetted for recovery' unless plugin_free?

              existing = GitHostRecoveryRun.find_by(deployment_id: data['deployment_id'], nonce: data['nonce'])
              if existing
                raise Refused, 'Recovery nonce was reused' unless existing.grant_sha256 == grant.digest &&
                  existing.git_host_connection_id == connection.id && existing.repository_id == repository.id &&
                  existing.status == 'completed' && audit_matches?(existing, data, grant)

                return replay_status(existing, repository, connection, data, grant, mirror)
              end
              raise Refused, 'Recovery grant was reused' if GitHostRecoveryRun.exists?(grant_sha256: grant.digest)
              raise Refused, 'Recovery checkpoint changed' unless repository.git_host_checkpoint_ref == data['ref'] &&
                repository.git_host_checkpoint_sha == data['old_sha'] &&
                Changeset.exists?(repository_id: repository.id, scmid: data['old_sha'])

              raise Refused, 'Mirror binding changed' unless MirrorRegistry.new.validate_repository!(repository) == mirror

              allowed = verify_mirror!(mirror, data)
              before_rows = Changeset.where(repository_id: repository.id).pluck(:id, :scmid)
              raise Refused, 'Recovery history exceeds inspection bound' if before_rows.size > 100_000

              before_ids = before_rows.to_set(&:first)
              before_links = Changeset.joins(:issues).where(repository_id: repository.id).count
              repository.fetch_changesets(max_new_revisions: MAX_REVISIONS, registry: MirrorRegistry.new)
              raise Refused, 'Target Changeset was not imported' unless Changeset.exists?(repository_id: repository.id, scmid: data['target_sha'])

              after_rows = Changeset.where(repository_id: repository.id).pluck(:id, :scmid)
              new_rows = after_rows.each_with_object([]) do |row, fresh|
                fresh << row unless before_ids.include?(row.first)
              end
              count = new_rows.size
              raise Refused, 'Recovery imported unsigned revisions' unless
                after_rows.size == before_rows.size + count &&
                before_rows.to_set.subset?(after_rows.to_set) &&
                new_rows.all? { |_id, scmid| allowed.include?(scmid) }

              imported_counts = Changeset.where(repository_id: repository.id, scmid: allowed.to_a).group(:scmid).count
              raise Refused, 'Recovery import is incomplete' unless allowed.all? { |sha| imported_counts[sha] == 1 }

              links = Changeset.joins(:issues).where(repository_id: repository.id).count - before_links
              raise Refused, 'Recovery import exceeded scope' unless count.between?(1, MAX_REVISIONS) && links.between?(0, MAX_REVISIONS)
              raise Refused, 'Mirror revision set changed' unless verify_mirror!(mirror, data) == allowed

              grant.verifier_unchanged!
              raise Refused, 'Recovery grant expired' unless data['expires_at'] > Time.now.to_i
              raise Refused, 'Rails launch changed' unless RecoveryConfiguration.read_launch!.last == launch_identity &&
                RecoveryConfiguration::BOOT_KEYS.all? { |key| ENV[key] == launch.fetch('env')[key] }

              repository.update_columns(git_host_checkpoint_ref: data['ref'], git_host_checkpoint_sha: data['target_sha'])
              GitHostRecoveryRun.create!(
                git_host_connection: connection, repository: repository, deployment_id: data['deployment_id'],
                nonce: data['nonce'], grant_sha256: grant.digest, signer_fingerprint: grant.fingerprint,
                challenge: data['challenge'], snapshot_before_sha256: data['snapshot_before_sha256'],
                snapshot_after_sha256: data['snapshot_after_sha256'], observation_sha256: data['observation_sha256'],
                ref: data['ref'], old_sha: data['old_sha'], target_sha: data['target_sha'],
                status: 'completed', changeset_count: count, issue_link_count: links,
                issued_at: Time.at(data['issued_at']).utc, completed_at: Time.current
              )
              grant.verifier_unchanged!
              raise Refused, 'Recovery grant expired' unless data['expires_at'] > Time.now.to_i
              raise Refused, 'Rails launch changed' unless RecoveryConfiguration.read_launch!.last == launch_identity &&
                RecoveryConfiguration::BOOT_KEYS.all? { |key| ENV[key] == launch.fetch('env')[key] }

              {status: 'completed'}
            end
          end
        end
      end

      def self.with_mirror_lock(repository_id)
        repository = Repository.find_by(id: repository_id)
        raise Refused, 'Recovery repository unavailable' unless repository.is_a?(Repository::Git)

        mirror = MirrorRegistry.new.validate_repository!(repository)
        before = File.lstat(mirror)
        raise Refused, 'Unsafe mirror directory' unless before.directory? && !before.symlink?

        File.open(mirror, File::RDONLY | File::NOFOLLOW) do |file|
          opened = file.stat
          raise Refused, 'Mirror directory changed' unless [opened.dev, opened.ino] == [before.dev, before.ino]

          deadline = Process.clock_gettime(Process::CLOCK_MONOTONIC) + 5
          until file.flock(File::LOCK_EX | File::LOCK_NB)
            raise Refused, 'Mirror lock busy' if Process.clock_gettime(Process::CLOCK_MONOTONIC) >= deadline

            sleep 0.01
          end
          begin
            current = File.lstat(mirror)
            raise Refused, 'Mirror directory changed' unless [current.dev, current.ino] == [opened.dev, opened.ino]
            raise Refused, 'Mirror binding changed' unless MirrorRegistry.new.validate_repository!(repository) == mirror

            result = yield mirror
            current = File.lstat(mirror)
            raise Refused, 'Mirror directory changed' unless [current.dev, current.ino] == [opened.dev, opened.ino]

            result
          ensure
            file.flock(File::LOCK_UN)
          end
        end
      rescue SystemCallError, IOError
        raise Refused, 'Mirror lock unavailable'
      end
      private_class_method :with_mirror_lock

      def self.plugin_free?
        Redmine::Plugin.registered_plugins.empty? && Redmine::PluginLoader.directories.empty?
      end
      private_class_method :plugin_free?

      def self.bound?(connection, repository, data)
        connection&.active? && connection.sync_enabled? && connection.project&.active? &&
          connection.project.module_enabled?('repository') && connection.repository_id == repository.id &&
          connection.project_id == repository.project_id && repository.git_host_reference_only? &&
          GitHostConnection.active.where(repository_id: repository.id, sync_enabled: true).count == 1 &&
          data['project_id'] == connection.project_id && data['provider'] == connection.provider &&
          data['provider_instance'] == connection.provider_instance &&
          data['external_repository_id'] == connection.external_repository_id &&
          data['binding_sha256'] == DbIdentity.sha256(connection)
      end
      private_class_method :bound?

      def self.audit_matches?(row, data, grant)
        row.deployment_id == data['deployment_id'] && row.nonce == data['nonce'] &&
          row.grant_sha256 == grant.digest && row.signer_fingerprint == grant.fingerprint &&
          row.challenge == data['challenge'] && row.snapshot_before_sha256 == data['snapshot_before_sha256'] &&
          row.snapshot_after_sha256 == data['snapshot_after_sha256'] &&
          row.observation_sha256 == data['observation_sha256'] &&
          row.ref == data['ref'] && row.old_sha == data['old_sha'] &&
          row.target_sha == data['target_sha'] && row.issued_at.to_i == data['issued_at'] &&
          row.completed_at.present? && row.changeset_count.between?(1, MAX_REVISIONS) &&
          row.issue_link_count.between?(0, MAX_REVISIONS)
      end
      private_class_method :audit_matches?

      def self.replay_status(existing, repository, connection, data, grant, mirror)
        grant.verifier_unchanged!
        if repository.git_host_checkpoint_ref == data['ref'] &&
           repository.git_host_checkpoint_sha == data['target_sha'] &&
           Changeset.exists?(repository_id: repository.id, scmid: data['target_sha'])
          verify_mirror!(mirror, data)
          return {status: 'completed'}
        end

        later_delivery = connection.deliveries.where(
          sync_status: 'completed', ref: data['ref'], after_sha: repository.git_host_checkpoint_sha
        ).where('processed_at > ?', existing.completed_at).exists?
        if later_delivery && repository.git_host_checkpoint_ref == data['ref'] &&
           Changeset.exists?(repository_id: repository.id, scmid: repository.git_host_checkpoint_sha)
          verify_replay_head!(mirror, data['ref'], data['target_sha'], repository.git_host_checkpoint_sha)
          return {status: 'superseded'}
        end

        raise Refused, 'Recovery audit and checkpoint disagree'
      end
      private_class_method :replay_status

      def self.verify_replay_head!(mirror, ref, target, current)
        raise Refused, 'Recovery checkpoint changed' unless current.is_a?(String) && current.match?(/\A[0-9a-f]{40}\z/)

        lines = git!(mirror, 'for-each-ref', '--count=2', '--format=%(refname)%09%(objectname)', 'refs/heads').lines.map(&:strip)
        raise Refused, 'Mirror branch changed' unless lines == ["#{ref}\t#{current}"] &&
          git!(mirror, 'cat-file', '-t', target).strip == 'commit' &&
          git!(mirror, 'cat-file', '-t', current).strip == 'commit'

        git!(mirror, 'merge-base', '--is-ancestor', target, current)
      end
      private_class_method :verify_replay_head!

      def self.verify_mirror!(mirror, data)
        ref = data['ref']
        old_sha = data['old_sha']
        target = data['target_sha']
        lines = git!(mirror, 'for-each-ref', '--count=2', '--format=%(refname)%09%(objectname)', 'refs/heads').lines.map(&:strip)
        raise Refused, 'Mirror branch changed' unless lines == ["#{ref}\t#{target}"]

        [old_sha, target].each do |sha|
          raise Refused, 'Mirror commit missing' unless git!(mirror, 'cat-file', '-t', sha).strip == 'commit'
        end
        git!(mirror, 'merge-base', '--is-ancestor', old_sha, target)
        revisions = git!(mirror, 'rev-list', "--max-count=#{MAX_REVISIONS + 1}", "#{old_sha}..#{target}").lines.map(&:strip)
        raise Refused, 'Invalid recovery revision set' unless revisions.size.between?(1, MAX_REVISIONS) &&
          revisions.uniq.size == revisions.size && revisions.all? { |sha| sha.match?(/\A[0-9a-f]{40}\z/) }

        revisions.to_set
      end
      private_class_method :verify_mirror!

      def self.git!(mirror, *)
        environment = ENV.each_key.with_object({}) do |name, values|
          values[name] = nil if name.start_with?('GIT_')
        end
        environment.merge!(
          'GIT_NO_LAZY_FETCH' => '1', 'GIT_NO_REPLACE_OBJECTS' => '1',
          'GIT_OPTIONAL_LOCKS' => '0', 'GIT_TERMINAL_PROMPT' => '0',
          'GIT_CONFIG_NOSYSTEM' => '1', 'GIT_CONFIG_GLOBAL' => File::NULL,
          'HOME' => File::NULL, 'XDG_CONFIG_HOME' => File::NULL
        )
        reader, writer = IO.pipe
        pid = Process.spawn(environment, '/usr/bin/git', '-c', 'protocol.allow=never',
                            "--git-dir=#{mirror}", *, in: File::NULL, out: writer,
                            err: File::NULL, pgroup: true)
        writer.close
        output = nil
        status = nil
        begin
          Timeout.timeout(20) do
            output = reader.read(GIT_OUTPUT_BYTES + 1) || ''
            _, status = Process.wait2(pid)
          end
        rescue Timeout::Error
          begin
            Process.kill('KILL', -pid)
          rescue
            nil
          end
          begin
            Process.wait(pid)
          rescue
            nil
          end
          raise Refused, 'Mirror Git command timed out'
        ensure
          reader.close
          writer.close unless writer.closed?
        end
        raise Refused, 'Mirror Git command failed' unless status.success? && output.bytesize <= GIT_OUTPUT_BYTES && output.ascii_only?

        output
      rescue SystemCallError, IOError
        raise Refused, 'Mirror Git command unavailable'
      end
      private_class_method :git!
    end
  end
end
