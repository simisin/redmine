# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'uri'

module Redmine
  module GitHost
    module BitbucketPush
      UUID = /\A\{[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\}\z/
      FULL_NAME = /\A[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+\z/
      SHA = /\A[0-9a-f]{40}\z/
      ZERO_SHA = '0' * 40

      module_function

      def normalize(connection, headers, payload, safe_ref:)
        return :invalid unless connection.provider_instance == 'bitbucket.org'

        event = headers.find { |name, _| name.casecmp?('x-event-key') }&.last
        return unless event == 'repo:push'

        return :invalid unless payload.is_a?(Hash) && payload['repository'].is_a?(Hash)

        repository = payload['repository']
        return :wrong_repository unless bound_repository?(connection, repository)

        changes = payload.dig('push', 'changes')
        return :invalid unless changes.is_a?(Array)
        return unless changes.size == 1

        change = changes.first
        return :invalid unless change.is_a?(Hash) && booleans?(change)
        return if change['forced'] || change['closed']

        new_ref = change['new']
        return :invalid unless new_ref.is_a?(Hash)
        return unless new_ref['type'] == 'branch'

        branch = new_ref['name']
        ref = "refs/heads/#{branch}"
        after = new_ref.dig('target', 'hash')
        return :invalid unless safe_ref.call(ref) && after.is_a?(String) && SHA.match?(after) && after != ZERO_SHA

        before = before_sha(change, branch)
        return :invalid if before == :invalid

        {sync_status: 'pending', ref: ref, before_sha: before, after_sha: after}
      rescue URI::InvalidURIError, TypeError
        :invalid
      end

      def bound_repository?(connection, repository)
        uuid = repository['uuid']
        full_name = repository['full_name']
        link = repository.dig('links', 'html', 'href')
        return false unless uuid.is_a?(String) && UUID.match?(uuid.downcase) &&
                            uuid.downcase == connection.external_repository_id &&
                            repository['scm'] == 'git' && full_name.is_a?(String) &&
                            FULL_NAME.match?(full_name) &&
                            full_name.split('/').none? { |part| part == '.' || part == '..' } &&
                            link.is_a?(String)

        uri = URI.parse(link)
        uri.is_a?(URI::HTTPS) && uri.host == 'bitbucket.org' && uri.port == 443 &&
          uri.userinfo.nil? && uri.query.nil? && uri.fragment.nil? &&
          uri.path.delete_suffix('/') == "/#{full_name}"
      end

      def booleans?(change)
        %w[created closed forced].all? { |key| [true, false].include?(change[key]) }
      end

      def before_sha(change, branch)
        return ZERO_SHA if change['created'] && change['old'].nil?
        return :invalid if change['created']

        old_ref = change['old']
        return :invalid unless old_ref.is_a?(Hash) && old_ref['type'] == 'branch' && old_ref['name'] == branch

        value = old_ref.dig('target', 'hash')
        value.is_a?(String) && SHA.match?(value) ? value : :invalid
      end
    end
  end
end
