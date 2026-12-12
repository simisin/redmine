# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'redmine/git_host/change_request_observation'
require 'redmine/git_host/db_identity'

module Redmine
  module GitHost
    module ChangeRequestReadbackBridge
      MAX_ID = (2**63) - 1

      module_function

      def details(connection_id, number)
        return {status: 'unavailable'} unless valid_id?(connection_id) && valid_id?(number)

        connection = GitHostConnection.includes(:project, :repository).find_by(id: connection_id)
        return {status: 'unavailable'} unless bound?(connection)

        {
          status: 'ready', connection_id: connection.id, project_id: connection.project_id,
          provider: connection.provider, provider_instance: connection.provider_instance,
          external_repository_id: connection.external_repository_id,
          number: number,
          observation: ChangeRequestObservation.resolve(connection, number)
        }
      end

      def binding_details(connection_id)
        return {status: 'unavailable'} unless valid_id?(connection_id)

        connection = GitHostConnection.includes(:project, :repository).find_by(id: connection_id)
        return {status: 'unavailable'} unless bound?(connection)

        binding_metadata(connection)
      end

      def sync_binding(connection_id, repository_id)
        return {status: 'unavailable'} unless valid_id?(connection_id) && valid_id?(repository_id)

        connection = GitHostConnection.includes(:project, :repository).find_by(id: connection_id)
        return {status: 'unavailable'} unless bound?(connection) && connection.repository_id == repository_id

        repository = connection.repository
        ref = repository.git_host_checkpoint_ref
        sha = repository.git_host_checkpoint_sha
        valid_pair = (ref.nil? && sha.nil?) ||
          (ref.is_a?(String) && ref.bytesize <= 255 &&
           ref.match?(/\Arefs\/heads\/[A-Za-z0-9][A-Za-z0-9._\/-]{0,200}\z/) &&
           sha.is_a?(String) && sha.match?(/\A[0-9a-f]{40}\z/) && sha != '0' * 40)
        return {status: 'unavailable'} unless valid_pair

        history = repository.changesets
        return {status: 'unavailable'} unless sha ? history.exists?(scmid: sha) : !history.exists?

        binding_metadata(connection).merge(
          repository_id: repository_id, checkpoint_ref: ref, checkpoint_sha: sha,
          binding_sha256: DbIdentity.sha256(connection),
          work_present: connection.deliveries.where(sync_status: %w[pending failed]).exists?
        )
      end

      def observed_numbers(connection_id, numbers)
        return {status: 'unavailable'} unless valid_id?(connection_id) && numbers.is_a?(Array) &&
                                            numbers.length <= 10 && numbers.uniq.length == numbers.length &&
                                            numbers.all? { |number| valid_id?(number) }

        connection = GitHostConnection.includes(:project, :repository).find_by(id: connection_id)
        return {status: 'unavailable'} unless bound?(connection)

        binding_metadata(connection).merge(
          observed_numbers: connection.change_request_events.where(number: numbers).distinct.pluck(:number).sort
        )
      end

      def known_page(connection_id, after_number)
        return {status: 'unavailable'} unless valid_id?(connection_id) && valid_cursor?(after_number)

        connection = GitHostConnection.includes(:project, :repository).find_by(id: connection_id)
        return {status: 'unavailable'} unless bound?(connection)

        numbers = connection.change_request_events.where('number > ?', after_number)
                            .distinct.order(:number).limit(11).pluck(:number)
        has_more = numbers.length > 10
        numbers = numbers.first(10)
        observations = numbers.map do |number|
          observation = ChangeRequestObservation.resolve(connection, number)
          return {status: 'unavailable'} unless observation

          {
            number: number, status: observation[:status],
            state: observation[:status] == 'observed' ? observation[:state] : nil,
            event_at: observation[:event_at]
          }
        end
        binding_metadata(connection).merge(
          after_number: after_number, numbers: numbers,
          has_more: has_more, observations: observations
        )
      end

      def binding_metadata(connection)
        {
          status: 'ready', connection_id: connection.id, project_id: connection.project_id,
          provider: connection.provider, provider_instance: connection.provider_instance,
          external_repository_id: connection.external_repository_id
        }
      end

      def valid_id?(value)
        value.is_a?(Integer) && value.positive? && value <= MAX_ID
      end

      def valid_cursor?(value)
        value.is_a?(Integer) && value >= 0 && value <= MAX_ID
      end

      def bound?(connection)
        return false unless connection&.active? && connection.sync_enabled? && connection.project&.active? &&
                            connection.project.module_enabled?('repository')

        repository = connection.repository
        repository.is_a?(Repository::Git) && repository.project_id == connection.project_id &&
          repository.git_host_reference_only? &&
          GitHostConnection.active.where(repository_id: repository.id, sync_enabled: true).count == 1
      end
    end
  end
end
