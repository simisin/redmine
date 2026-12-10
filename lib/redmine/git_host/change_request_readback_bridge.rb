# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'redmine/git_host/change_request_observation'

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

      def valid_id?(value)
        value.is_a?(Integer) && value.positive? && value <= MAX_ID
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
