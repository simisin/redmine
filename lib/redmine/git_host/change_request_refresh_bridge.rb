# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'redmine/git_host/change_request_readback_bridge'
require 'redmine/git_host/db_identity'
require 'redmine/git_host/repository_lock'

module Redmine
  module GitHost
    module ChangeRequestRefreshBridge
      MAX_ID = (2**63) - 1
      LOCK_WAIT_SECONDS = 0.5
      RETRY_DELAYS = [5.minutes, 15.minutes, 60.minutes].freeze

      class Refused < StandardError; end

      module_function

      def valid_id?(value)
        value.is_a?(Integer) && value.positive? && value <= MAX_ID
      end

      def next_request(connection_id)
        raise Refused unless valid_id?(connection_id)

        connection = GitHostConnection.includes(:project, :repository).find_by(id: connection_id)
        return {status: 'idle'} unless ChangeRequestReadbackBridge.bound?(connection)

        request = GitHostChangeRequestRefreshRequest.ready.where(git_host_connection_id: connection_id)
          .order(:id).first
        return {status: 'idle'} unless request

        event = request.git_host_change_request_event
        delivery = event&.git_host_delivery
        raise Refused unless valid_request?(request, event, delivery, connection)

        {
          status: 'ready', connection_id: connection.id, repository_id: connection.repository_id,
          request_id: request.id, event_id: event.id, number: request.number,
          run_id: request.run_id, db_identity_sha256: request.db_identity_sha256
        }
      end

      def complete(connection_id, request_id, run_id)
        with_locked_request(connection_id, request_id, run_id) do |request, event, delivery, connection, repository|
          run = GitHostChangeRequestProviderSnapshotRun.lock.find_by(
            git_host_connection_id: connection.id, run_id: run_id
          )
          raise Refused unless run && run.repository_id == repository.id &&
                               run.db_identity_sha256 == request.db_identity_sha256 &&
                               run.after_number == request.number - 1 && run.item_count.between?(1, 10) &&
                               run.recorded_at >= delivery.received_at &&
                               run.snapshots.lock.order(:number).first&.number == event.number

          unless request.status == 'completed'
            request.update!(status: 'completed', processed_at: Time.current, next_retry_at: nil,
                            last_error_code: nil)
          end
          {status: 'completed'}
        end
      end

      def fail_request(connection_id, request_id, run_id, code)
        raise Refused unless valid_id?(connection_id) && valid_id?(request_id) &&
                             GitHostChangeRequestRefreshRequest::UUID_V4.match?(run_id) &&
                             GitHostChangeRequestRefreshRequest::ERROR_CODES.include?(code)

        GitHostChangeRequestRefreshRequest.transaction do
          request = GitHostChangeRequestRefreshRequest.lock.find_by(id: request_id)
          raise Refused unless request && request.git_host_connection_id == connection_id &&
                               request.run_id == run_id
          next {status: request.status} unless request.status == 'pending'

          attempts = request.attempt_count + 1
          raise Refused if attempts > GitHostChangeRequestRefreshRequest::MAX_ATTEMPTS

          if attempts == GitHostChangeRequestRefreshRequest::MAX_ATTEMPTS
            request.update!(status: 'failed', attempt_count: attempts, next_retry_at: nil,
                            last_error_code: code, processed_at: Time.current)
          else
            request.update!(attempt_count: attempts, next_retry_at: Time.current + RETRY_DELAYS[attempts - 1],
                            last_error_code: code)
          end
          {status: request.status}
        end
      end

      def retry_failed(connection_id, request_id, expected_run_id, new_run_id, binding)
        raise Refused unless valid_id?(connection_id) && valid_id?(request_id) &&
                             GitHostChangeRequestRefreshRequest::UUID_V4.match?(expected_run_id) &&
                             GitHostChangeRequestRefreshRequest::UUID_V4.match?(new_run_id) &&
                             expected_run_id != new_run_id && binding.is_a?(Hash)

        with_locked_request_identity(connection_id, request_id) do |request, _event, _delivery, connection, _repository|
          raise Refused unless binding == {
            project_id: connection.project_id, provider: connection.provider,
            provider_instance: connection.provider_instance,
            external_repository_id: connection.external_repository_id
          }

          if request.operator_retry_count == 1 && request.previous_run_id == expected_run_id &&
             request.run_id == new_run_id
            raise Refused unless request.operator_retried_at &&
                                 GitHostChangeRequestRefreshRequest::ERROR_CODES.include?(request.previous_error_code)

            next {status: request.status, replayed: true, authoritative: false}
          end

          raise Refused unless request.status == 'failed' &&
                               request.attempt_count == GitHostChangeRequestRefreshRequest::MAX_ATTEMPTS &&
                               request.operator_retry_count == 0 && request.run_id == expected_run_id &&
                               request.previous_run_id.nil? && request.previous_error_code.nil? &&
                               request.operator_retried_at.nil? && request.processed_at &&
                               GitHostChangeRequestRefreshRequest::ERROR_CODES.include?(request.last_error_code)
          raise Refused if GitHostChangeRequestRefreshRequest.where(
            git_host_connection_id: connection_id, run_id: new_run_id
          ).exists? || GitHostChangeRequestRefreshRequest.where(
            git_host_connection_id: connection_id, previous_run_id: new_run_id
          ).exists? || GitHostChangeRequestProviderSnapshotRun.where(
            git_host_connection_id: connection_id, run_id: new_run_id
          ).exists?

          updated = GitHostChangeRequestRefreshRequest.where(
            id: request_id, git_host_connection_id: connection_id,
            status: 'failed', attempt_count: GitHostChangeRequestRefreshRequest::MAX_ATTEMPTS,
            operator_retry_count: 0, run_id: expected_run_id
          ).update_all(
            status: 'pending', attempt_count: 0, operator_retry_count: 1,
            previous_run_id: expected_run_id, previous_error_code: request.last_error_code,
            operator_retried_at: Time.current, run_id: new_run_id, next_retry_at: nil,
            processed_at: nil, last_error_code: nil
          )
          raise Refused unless updated == 1

          {status: 'pending', replayed: false, authoritative: false}
        end
      end

      def inspect_failed(connection_id, request_id, binding)
        raise Refused unless valid_id?(connection_id) && valid_id?(request_id) && binding.is_a?(Hash)

        with_locked_request_identity(connection_id, request_id) do |request, _event, _delivery, connection, _repository|
          raise Refused unless binding == {
            project_id: connection.project_id, provider: connection.provider,
            provider_instance: connection.provider_instance,
            external_repository_id: connection.external_repository_id
          }
          raise Refused unless request.status == 'failed' &&
                               request.attempt_count == GitHostChangeRequestRefreshRequest::MAX_ATTEMPTS &&
                               request.operator_retry_count == 0 && request.previous_run_id.nil? &&
                               request.previous_error_code.nil? && request.operator_retried_at.nil? &&
                               request.processed_at && request.next_retry_at.nil? &&
                               GitHostChangeRequestRefreshRequest::ERROR_CODES.include?(request.last_error_code)

          {
            status: 'failed', connection_id: connection.id, request_id: request.id,
            run_id: request.run_id, authoritative: false
          }
        end
      end

      def with_locked_request(connection_id, request_id, run_id)
        raise Refused unless valid_id?(connection_id) && valid_id?(request_id) &&
                             GitHostChangeRequestRefreshRequest::UUID_V4.match?(run_id)

        with_locked_request_identity(connection_id, request_id) do |request, event, delivery, connection, repository|
          raise Refused unless request.run_id == run_id

          yield request, event, delivery, connection, repository
        end
      end

      def with_locked_request_identity(connection_id, request_id)
        raise Refused unless valid_id?(connection_id) && valid_id?(request_id)

        candidate = GitHostChangeRequestRefreshRequest.find_by(id: request_id)
        repository_id = candidate&.git_host_connection&.repository_id
        raise Refused unless candidate&.git_host_connection_id == connection_id && valid_id?(repository_id)

        RepositoryLock.with_lock(repository_id, wait_timeout: LOCK_WAIT_SECONDS) do
          Repository.transaction do
            repository = Repository.lock.find_by(id: repository_id)
            connection = GitHostConnection.lock.find_by(id: connection_id)
            request = GitHostChangeRequestRefreshRequest.lock.find_by(id: request_id)
            event = GitHostChangeRequestEvent.lock.find_by(id: request&.git_host_change_request_event_id)
            delivery = GitHostDelivery.lock.find_by(id: event&.git_host_delivery_id)
            raise Refused unless repository.is_a?(Repository::Git) && connection&.repository_id == repository.id &&
                                 request&.git_host_connection_id == connection.id &&
                                 valid_request?(request, event, delivery, connection)

            yield request, event, delivery, connection, repository
          end
        end
      end

      def valid_request?(request, event, delivery, connection)
        return false unless request && event && delivery && connection &&
                            ChangeRequestReadbackBridge.bound?(connection)

        request.git_host_connection_id == connection.id &&
          event.git_host_connection_id == connection.id &&
          delivery.git_host_connection_id == connection.id &&
          delivery.id == event.git_host_delivery_id &&
          event.id == request.git_host_change_request_event_id &&
          event.number == request.number && valid_id?(request.number) &&
          GitHostChangeRequestRefreshRequest::UUID_V4.match?(request.run_id) &&
          request.db_identity_sha256 == DbIdentity.sha256(connection)
      end
      private_class_method :valid_request?
    end
  end
end
