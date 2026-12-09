# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'json'
require 'time'
require 'uri'
require 'redmine/git_host/azure_push'
require 'redmine/git_host/bitbucket_push'

module Redmine
  module GitHost
    module ChangeRequest
      GITHUB_ACTIONS = %w[opened reopened edited synchronize closed converted_to_draft ready_for_review].freeze
      BITBUCKET_EVENTS = %w[pullrequest:created pullrequest:updated pullrequest:fulfilled pullrequest:rejected].freeze
      AZURE_EVENTS = %w[git.pullrequest.created git.pullrequest.updated].freeze
      GITLAB_STATES = {'opened' => 'open', 'locked' => 'open', 'closed' => 'closed', 'merged' => 'merged'}.freeze
      BITBUCKET_STATES = {'OPEN' => 'open', 'DECLINED' => 'closed', 'SUPERSEDED' => 'closed', 'MERGED' => 'merged'}.freeze
      AZURE_STATES = {'active' => 'open', 'abandoned' => 'closed', 'completed' => 'merged'}.freeze
      MAX_NUMBER = (2**63) - 1

      module_function

      def normalize(connection, headers, body)
        return unless connection.sync_enabled?

        case connection.provider
        when 'github'
          return unless header(headers, 'x-github-event') == 'pull_request'

          github(connection, JSON.parse(body, max_nesting: 32))
        when 'gitlab'
          return unless header(headers, 'x-gitlab-event') == 'Merge Request Hook'

          gitlab(connection, JSON.parse(body, max_nesting: 32))
        when 'bitbucket'
          event = header(headers, 'x-event-key')
          return unless BITBUCKET_EVENTS.include?(event)

          bitbucket(connection, event, JSON.parse(body, max_nesting: 32))
        when 'azure_devops'
          payload = JSON.parse(body, max_nesting: 32)
          return unless payload.is_a?(Hash) && AZURE_EVENTS.include?(payload['eventType'])

          azure(connection, payload)
        end
      rescue JSON::ParserError, URI::InvalidURIError, ArgumentError, RangeError, TypeError
        :invalid
      end

      def header(headers, name)
        headers.find { |key, _| key.casecmp?(name) }&.last
      end

      def github(connection, payload)
        return :invalid unless payload.is_a?(Hash) && payload['repository'].is_a?(Hash) && payload['pull_request'].is_a?(Hash)
        return :invalid unless connection.provider_instance == 'github.com'

        repository = payload['repository']
        full_name = repository['full_name']
        return :wrong_repository unless repository['id'].is_a?(Integer) && repository['id'].positive? &&
                                        repository['id'].to_s == connection.external_repository_id &&
                                        full_name.is_a?(String) && full_name.match?(/\A[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+\z/) &&
                                        !full_name.split('/').intersect?(%w[. ..]) &&
                                        canonical_https?(repository['html_url'], 'github.com', "/#{full_name}")

        request = payload['pull_request']
        number = payload['number']
        return :invalid unless request['number'] == number
        return nil unless GITHUB_ACTIONS.include?(payload['action'])
        return :invalid unless %w[open closed].include?(request['state']) && [true, false].include?(request['merged'])

        state = request['merged'] ? 'merged' : request['state']
        return :invalid if request['merged'] && request['state'] != 'closed'
        return :invalid if payload['action'] == 'closed' && state == 'open'

        action = case payload['action']
                 when 'opened', 'reopened' then 'opened'
                 when 'closed' then state == 'merged' ? 'merged' : 'closed'
                 else 'updated'
                 end
        attributes(number, request['title'], state, action,
                   "https://github.com/#{full_name}/pull/#{number}", request['updated_at'])
      end

      def gitlab(connection, payload)
        return :invalid unless payload.is_a?(Hash) && payload['object_kind'] == 'merge_request' &&
                               payload['event_type'] == 'merge_request' && payload['project'].is_a?(Hash) &&
                               payload['object_attributes'].is_a?(Hash)

        project = payload['project']
        namespace = project['path_with_namespace']
        return :invalid unless namespace.is_a?(String) && namespace.bytesize <= 255 &&
                               namespace.split('/', -1).size >= 2 &&
                               namespace.split('/', -1).all? { |part| part.match?(/\A[A-Za-z0-9_.-]+\z/) && !%w[. ..].include?(part) }
        return :invalid unless project['id'].is_a?(Integer) && project['id'].positive? && payload['project_id'] == project['id']
        return :wrong_repository unless project['id'].to_s == connection.external_repository_id &&
                                        canonical_https?(project['web_url'], connection.provider_instance, "/#{namespace}")

        request = payload['object_attributes']
        state = GITLAB_STATES[request['state']]
        return :invalid unless state

        action = case request['action']
                 when 'open', 'reopen' then 'opened'
                 when 'merge' then 'merged'
                 when 'close' then 'closed'
                 else 'updated'
                 end
        attributes(request['iid'], request['title'], state, action,
                   "#{project['web_url']}/-/merge_requests/#{request['iid']}", request['updated_at'])
      end

      def bitbucket(connection, event, payload)
        return :invalid unless payload.is_a?(Hash) && payload['repository'].is_a?(Hash) && payload['pullrequest'].is_a?(Hash)
        return :wrong_repository unless Redmine::GitHost::BitbucketPush.bound_repository?(connection, payload['repository'])

        request = payload['pullrequest']
        state = BITBUCKET_STATES[request['state']]
        return :invalid unless state

        action = {
          'pullrequest:created' => 'opened', 'pullrequest:updated' => 'updated',
          'pullrequest:fulfilled' => 'merged', 'pullrequest:rejected' => 'closed'
        }.fetch(event)
        return :invalid if action == 'merged' && state != 'merged'
        return :invalid if action == 'closed' && state != 'closed'

        attributes(request['id'], request['title'], state, action,
                   "https://bitbucket.org/#{payload['repository']['full_name']}/pull-requests/#{request['id']}",
                   request['updated_on'])
      end

      def azure(connection, payload)
        return :invalid unless payload['publisherId'] == 'tfs' && payload['resource'].is_a?(Hash) &&
                               payload['resourceContainers'].is_a?(Hash)

        request = payload['resource']
        repository = request['repository']
        account = payload.dig('resourceContainers', 'account')
        return :invalid unless repository.is_a?(Hash) && account.is_a?(Hash)
        return :wrong_repository unless Redmine::GitHost::AzurePush.bound_repository?(connection, repository, account)

        state = AZURE_STATES[request['status']]
        return :invalid unless state

        action = payload['eventType'] == 'git.pullrequest.created' ? 'opened' : 'updated'
        attributes(request['pullRequestId'], request['title'], state, action,
                   "#{repository['remoteUrl']}/pullrequest/#{request['pullRequestId']}", payload['createdDate'])
      end

      def attributes(number, title, state, action, url, event_time)
        return :invalid unless number.is_a?(Integer) && number.positive? && number <= MAX_NUMBER
        return :invalid unless title.is_a?(String) && title.present? && title.bytesize <= 255 && !title.include?("\0")
        return :invalid unless url.is_a?(String) && url.bytesize <= 2048
        return :invalid unless event_time.is_a?(String) && event_time.bytesize <= 64

        parsed_time = Time.iso8601(event_time)
        return :invalid unless parsed_time.year.between?(2000, 2100)

        {number: number, title: title, state: state, action: action, url: url, event_at: parsed_time}
      end

      def canonical_https?(value, host, path)
        return false unless value.is_a?(String)

        uri = URI.parse(value)
        uri.is_a?(URI::HTTPS) && uri.host&.downcase == host && uri.port == 443 &&
          uri.userinfo.nil? && uri.query.nil? && uri.fragment.nil? && uri.path == path
      end
    end
  end
end
