# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'uri'

module Redmine
  module GitHost
    module AzurePush
      GUID = /\A[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\z/
      ORGANIZATION = /\A[a-z0-9](?:[a-z0-9-]{0,47}[a-z0-9])?\z/
      SHA = /\A[0-9a-f]{40}\z/
      ZERO_SHA = '0' * 40

      module_function

      def normalize(connection, payload, safe_ref:)
        return :invalid unless payload.is_a?(Hash)
        return unless payload['eventType'] == 'git.push'
        return :invalid unless payload['publisherId'] == 'tfs'

        repository = payload.dig('resource', 'repository')
        account = payload.dig('resourceContainers', 'account')
        return :invalid unless repository.is_a?(Hash) && account.is_a?(Hash)
        return :wrong_repository unless bound_repository?(connection, repository, account)

        updates = payload.dig('resource', 'refUpdates')
        return :invalid unless updates.is_a?(Array)
        return unless updates.size == 1

        update = updates.first
        return :invalid unless update.is_a?(Hash)

        ref = update['name']
        before = update['oldObjectId']
        after = update['newObjectId']
        return :invalid unless safe_ref.call(ref) && before.is_a?(String) && SHA.match?(before) &&
                               after.is_a?(String) && SHA.match?(after)
        return if after == ZERO_SHA

        {sync_status: 'pending', ref: ref, before_sha: before, after_sha: after}
      rescue URI::InvalidURIError, TypeError
        :invalid
      end

      def bound_repository?(connection, repository, account)
        id = repository['id']
        return false unless id.is_a?(String) && GUID.match?(id.downcase) &&
                            id.downcase == connection.external_repository_id

        remote = URI.parse(repository['remoteUrl'].to_s)
        account_url = URI.parse(account['baseUrl'].to_s)
        return false unless canonical_url?(remote) && canonical_url?(account_url)

        remote_parts = remote.path.split('/', -1)
        account_parts = account_url.path.split('/', -1)
        return false unless remote_parts.size == 5 && remote_parts.first.empty? &&
                            remote_parts.drop(1).all? { |part| !part.empty? && part != '.' && part != '..' } &&
                            remote_parts[3] == '_git' && account_parts.first == '' &&
                            [2, 3].include?(account_parts.size) && account_parts[1].to_s != '' &&
                            (account_parts.size == 2 || account_parts[2].empty?) &&
                            remote_parts[1].downcase == account_parts[1].downcase

        organization = remote_parts[1].downcase
        ORGANIZATION.match?(organization) && connection.provider_instance == "dev.azure.com/#{organization}"
      end

      def canonical_url?(uri)
        uri.is_a?(URI::HTTPS) && uri.host == 'dev.azure.com' && uri.port == 443 &&
          uri.userinfo.nil? && uri.query.nil? && uri.fragment.nil?
      end
    end
  end
end
