# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'redmine/git_host/mirror_registry'
require 'redmine/git_host/repository_lock'
require 'redmine/git_host/db_identity'
require 'redmine/git_host/push_head_apply_bridge'
require 'time'

module Redmine
  module GitHost
    class SyncBridge
      PAGE_SIZE = 100
      MAX_ID = 9_223_372_036_854_775_807

      def self.dispatch(args)
        case args
        in ['list', pending_cursor, repository_cursor]
          list(parse_id(pending_cursor, allow_zero: true), parse_id(repository_cursor, allow_zero: true))
        in ['import', delivery_id, checkpoint]
          import(parse_id(delivery_id), parse_checkpoint(checkpoint))
        in ['satisfy', delivery_id]
          satisfy(parse_id(delivery_id))
        in ['reconcile', repository_id]
          reconcile(parse_id(repository_id))
        in ['fail', delivery_id, code]
          fail_delivery(parse_id(delivery_id), code)
        in ['retry', delivery_id]
          retry_delivery(parse_id(delivery_id))
        in ['inspect', connection_id, repository_id]
          inspect_mirror(parse_id(connection_id), parse_id(repository_id))
        in ['target', connection_id, repository_id, delivery_id]
          target(parse_id(connection_id), parse_id(repository_id), parse_id(delivery_id))
        in ['next', connection_id, repository_id]
          next_target(parse_id(connection_id), parse_id(repository_id))
        in ['application_target', application_id]
          PushHeadApplyBridge.target(parse_id(application_id))
        in ['application_import', application_id, checkpoint]
          PushHeadApplyBridge.import(parse_id(application_id), parse_checkpoint(checkpoint))
        in ['application_fail', application_id, code]
          PushHeadApplyBridge.fail_application(parse_id(application_id), code)
        in ['application_receipt', run_id, connection_id, repository_id]
          PushHeadApplyBridge.receipt(run_id, parse_id(connection_id), parse_id(repository_id))
        else
          raise ArgumentError, 'Invalid Git host sync command'
        end
      end

      def self.list(pending_cursor, repository_cursor)
        scope = GitHostDelivery.ready.joins(:git_host_connection).
          where(git_host_connections: {active: true, sync_enabled: true}).
          where.not(git_host_connections: {repository_id: nil}).
          where('git_host_deliveries.id > ?', pending_cursor).
          order('git_host_deliveries.id ASC').limit(PAGE_SIZE).
          includes(git_host_connection: :repository)
        pending = scope.map do |delivery|
          connection = delivery.git_host_connection
          repository = connection.repository
          {
            id: delivery.id,
            connection_id: connection.id,
            repository_id: connection.repository_id,
            provider: connection.provider,
            ref: delivery.ref,
            before: delivery.before_sha,
            after: delivery.after_sha,
            checkpoint_ref: repository&.git_host_checkpoint_ref,
            checkpoint_sha: repository&.git_host_checkpoint_sha
          }
        end

        {
          pending: pending,
          repositories: [],
          next_pending_cursor: pending.size == PAGE_SIZE ? pending.last[:id] : nil,
          next_repository_cursor: nil
        }
      end

      def self.import(delivery_id, expected_checkpoint_sha)
        raise ArgumentError, 'Invalid checkpoint SHA' unless valid_checkpoint_sha?(expected_checkpoint_sha)

        delivery = GitHostDelivery.find_by(id: delivery_id)
        return {status: 'skipped'} unless delivery
        return {status: 'completed'} if delivery.sync_status == 'completed'
        return {status: 'skipped'} unless delivery.sync_status == 'pending'

        repository = bound_repository(delivery.git_host_connection)
        return {status: 'skipped'} unless repository

        RepositoryLock.with_lock(repository.id) do
          status = Repository.transaction do
            repository.reload.lock!
            locked_delivery = GitHostDelivery.lock.find_by(id: delivery_id)
            next 'skipped' unless locked_delivery&.sync_status == 'pending' &&
                                  bound_repository(locked_delivery.git_host_connection)&.id == repository.id &&
                                  checkpoint_matches?(repository, locked_delivery.ref, expected_checkpoint_sha)

            repository.fetch_changesets(max_new_revisions: Repository::Git::MAX_SYNC_REVISIONS, registry: MirrorRegistry.new)
            raise ActiveRecord::Rollback unless Changeset.exists?(repository_id: repository.id, scmid: locked_delivery.after_sha)

            repository.update_columns(
              git_host_checkpoint_ref: locked_delivery.ref,
              git_host_checkpoint_sha: locked_delivery.after_sha
            )
            locked_delivery.update!(
              sync_status: 'completed', processed_at: Time.current,
              next_retry_at: nil, last_error_code: nil
            )
            'completed'
          end
          {status: status || 'pending'}
        end
      end

      def self.satisfy(delivery_id)
        delivery = GitHostDelivery.find_by(id: delivery_id)
        return {status: 'skipped'} unless delivery

        repository = bound_repository(delivery.git_host_connection)
        return {status: 'skipped'} unless repository

        RepositoryLock.with_lock(repository.id) do
          status = Repository.transaction do
            repository.reload.lock!
            locked_delivery = GitHostDelivery.lock.find_by(id: delivery_id)
            next 'skipped' unless locked_delivery &&
                                  bound_repository(locked_delivery.git_host_connection)&.id == repository.id
            next 'completed' if locked_delivery.sync_status == 'completed'
            next 'skipped' unless locked_delivery.sync_status == 'pending'
            next 'pending' unless Changeset.exists?(repository_id: repository.id, scmid: locked_delivery.after_sha)

            locked_delivery.update!(
              sync_status: 'completed', processed_at: Time.current,
              next_retry_at: nil, last_error_code: nil
            )
            'completed'
          end
          {status: status}
        end
      end

      def self.reconcile(_repository_id)
        {status: 'skipped'}
      end

      def self.inspect_mirror(connection_id, repository_id)
        RepositoryLock.with_lock(repository_id, wait_timeout: 5) do
          Repository.transaction do
            connection = GitHostConnection.find_by(id: connection_id)
            repository = bound_repository(connection)
            raise ArgumentError, 'Invalid Git host sync binding' unless repository&.id == repository_id

            MirrorRegistry.new.validate_repository!(repository)
            ref, sha = checked_checkpoint(repository)

            cursor, work = GitHostDelivery.where(git_host_connection_id: connection_id).pick(
              Arel.sql('MAX(id)'),
              Arel.sql("MAX(CASE WHEN sync_status IN ('pending', 'failed') THEN 1 ELSE 0 END)")
            )
            {
              connection_id: connection_id, repository_id: repository_id,
              provider: connection.provider, identity: DbIdentity.sha256(connection),
              checkpoint_ref: ref, checkpoint_sha: sha,
              delivery_cursor: cursor, work_present: work == 1
            }
          end
        end
      end

      def self.target(connection_id, repository_id, delivery_id, include_imported: false)
        RepositoryLock.with_lock(repository_id, wait_timeout: 5) do
          Repository.transaction do
            connection, repository, checkpoint_ref, checkpoint_sha = checked_target_binding(connection_id, repository_id)
            delivery = GitHostDelivery.ready.lock.find_by(id: delivery_id, git_host_connection_id: connection.id)
            build_target(connection, repository, checkpoint_ref, checkpoint_sha, delivery, include_imported: include_imported)
          end
        end
      end

      def self.next_target(connection_id, repository_id)
        RepositoryLock.with_lock(repository_id, wait_timeout: 5) do
          Repository.transaction do
            connection, repository, checkpoint_ref, checkpoint_sha = checked_target_binding(connection_id, repository_id)
            if checkpoint_ref.nil?
              {status: 'empty'}
            else
              delivery = GitHostDelivery.ready.where(git_host_connection_id: connection.id, ref: checkpoint_ref).
                order(:id).limit(1).lock.first
              if delivery
                build_target(connection, repository, checkpoint_ref, checkpoint_sha, delivery, include_imported: true)
              else
                {status: 'empty'}
              end
            end
          end
        end
      end

      def self.build_target(connection, repository, checkpoint_ref, checkpoint_sha, delivery, include_imported:)
        raise ArgumentError, 'Invalid Git host sync target' unless delivery &&
          (checkpoint_ref.nil? || checkpoint_ref == delivery.ref) &&
          %w[github gitlab bitbucket azure_devops].include?(connection.provider) &&
          delivery.ref.is_a?(String) && delivery.ref.match?(/\Arefs\/heads\/[A-Za-z0-9][A-Za-z0-9._\/-]{0,200}\z/) &&
          delivery.after_sha.is_a?(String) && delivery.after_sha.match?(/\A[0-9a-f]{40}\z/) &&
          delivery.after_sha != '0' * 40 &&
          ((connection.provider == 'github' && delivery.before_sha.nil?) ||
           (connection.provider != 'github' && delivery.before_sha.is_a?(String) &&
            delivery.before_sha.match?(/\A[0-9a-f]{40}\z/)))

        result = {
          status: 'ready', connection_id: connection.id, repository_id: repository.id,
          delivery_id: delivery.id, provider: connection.provider, ref: delivery.ref,
          before: delivery.before_sha, after: delivery.after_sha,
          checkpoint_ref: checkpoint_ref, checkpoint_sha: checkpoint_sha,
          identity: DbIdentity.sha256(connection),
          observed_at: Time.current.utc.iso8601, authoritative: false
        }
        result[:already_imported] = Changeset.exists?(repository_id: repository.id, scmid: delivery.after_sha) if include_imported
        result
      end
      private_class_method :build_target

      def self.checked_target_binding(connection_id, repository_id)
        repository = Repository.lock.find_by(id: repository_id)
        connection = GitHostConnection.find_by(id: connection_id)
        raise ArgumentError, 'Invalid Git host sync target' unless repository &&
          bound_repository(connection)&.id == repository.id && connection.repository_id == repository.id

        MirrorRegistry.new.validate_repository!(repository)
        checkpoint_ref, checkpoint_sha = checked_checkpoint(repository)
        [connection, repository, checkpoint_ref, checkpoint_sha]
      end
      private_class_method :checked_target_binding

      def self.checked_checkpoint(repository)
        ref = repository.git_host_checkpoint_ref
        sha = repository.git_host_checkpoint_sha
        valid_pair = (ref.nil? && sha.nil?) ||
          (ref.is_a?(String) && ref.bytesize <= 255 && ref.match?(/\Arefs\/heads\/[A-Za-z0-9][A-Za-z0-9._\/-]{0,200}\z/) &&
           sha.is_a?(String) && valid_checkpoint_sha?(sha))
        raise ArgumentError, 'Invalid Git host sync checkpoint' unless valid_pair

        history = Changeset.where(repository_id: repository.id)
        consistent = sha ? history.exists?(scmid: sha) : !history.exists?
        raise ArgumentError, 'Invalid Git host sync checkpoint' unless consistent

        [ref, sha]
      end
      private_class_method :checked_checkpoint

      def self.fail_delivery(delivery_id, code)
        raise ArgumentError, 'Invalid Git host sync error code' unless GitHostDelivery::ERROR_CODES.include?(code)

        delivery = GitHostDelivery.find_by(id: delivery_id)
        return {status: 'skipped'} unless delivery
        return {status: 'completed'} if delivery.sync_status == 'completed'
        return {status: 'skipped'} unless delivery.sync_status == 'pending'

        delivery.with_lock do
          if delivery.sync_status == 'pending'
            count = [delivery.attempt_count + 1, GitHostDelivery::MAX_ATTEMPTS].min
            if count == GitHostDelivery::MAX_ATTEMPTS
              delivery.update!(sync_status: 'failed', attempt_count: count, next_retry_at: nil, last_error_code: code)
            else
              delay = [30 * (2**[count - 1, 7].min), 3600].min
              delivery.update!(attempt_count: count, next_retry_at: Time.current + delay, last_error_code: code)
            end
          end
        end
        {status: delivery.sync_status}
      end

      def self.retry_delivery(delivery_id)
        delivery = GitHostDelivery.find_by(id: delivery_id)
        return {status: 'skipped'} unless delivery&.sync_status == 'failed'

        delivery.with_lock do
          delivery.update!(sync_status: 'pending', attempt_count: 0, next_retry_at: nil, last_error_code: nil) if delivery.sync_status == 'failed'
        end
        {status: delivery.sync_status}
      end

      def self.parse_id(value, allow_zero: false)
        raise ArgumentError, 'Invalid numeric ID' unless value.is_a?(String) && value.match?(/\A(?:0|[1-9][0-9]{0,18})\z/)

        id = value.to_i
        raise ArgumentError, 'Invalid numeric ID' unless id <= MAX_ID && (allow_zero || id.positive?)

        id
      end
      private_class_method :parse_id

      def self.parse_checkpoint(value)
        return if value == '-'
        raise ArgumentError, 'Invalid checkpoint SHA' unless value.is_a?(String) && value.match?(/\A[0-9a-f]{40}\z/)

        value
      end
      private_class_method :parse_checkpoint

      def self.valid_checkpoint_sha?(value)
        value.nil? || (value.is_a?(String) && value.match?(/\A[0-9a-f]{40}\z/))
      end
      private_class_method :valid_checkpoint_sha?

      def self.checkpoint_matches?(repository, ref, expected_sha)
        return repository.git_host_checkpoint_ref.nil? && repository.git_host_checkpoint_sha.nil? if expected_sha.nil?

        repository.git_host_checkpoint_ref == ref && repository.git_host_checkpoint_sha == expected_sha
      end
      private_class_method :checkpoint_matches?

      def self.bound_repository(connection)
        return unless connection&.active? && connection.sync_enabled? && connection.project&.active? &&
          connection.project.module_enabled?('repository')

        repository = connection.repository
        return unless repository.is_a?(Repository::Git) && repository.project_id == connection.project_id &&
                      repository.git_host_reference_only?
        return unless GitHostConnection.active.where(repository_id: repository.id, sync_enabled: true).count == 1

        repository
      end
      private_class_method :bound_repository
    end
  end
end
