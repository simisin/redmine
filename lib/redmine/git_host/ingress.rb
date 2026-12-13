# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'digest'
require 'json'
require 'uri'
require 'securerandom'
require 'redmine/git_host/azure_push'
require 'redmine/git_host/bitbucket_push'
require 'redmine/git_host/change_request'
require 'redmine/git_host/db_identity'

module Redmine
  module GitHost
    class Ingress
      MAX_BODY_BYTES = BodyGate::MAX_BODY_BYTES
      RAW_HEADERS_KEY = 'redmine.git_host.raw_headers'
      TLS_VERIFIED_KEY = 'redmine.git_host.tls_verified'
      DELIVERY_HEADER = {
        'github' => 'x-github-delivery',
        'gitlab' => 'webhook-id',
        'bitbucket' => 'x-request-uuid'
      }.freeze
      AUTH_SNAPSHOT_EXCLUDED = %w[secret_ciphertext updated_at].freeze

      def call(env)
        body = env[BodyGate::BOUNDED_BODY_KEY]
        return response(503) unless body.is_a?(String) && body.bytesize <= MAX_BODY_BYTES
        return response(503) unless env[TLS_VERIFIED_KEY] == true && env[RAW_HEADERS_KEY].is_a?(Array)

        connection = find_connection(env['action_dispatch.request.path_parameters'])
        return response(404) unless connection

        verified_connection = connection.attributes.except(*AUTH_SNAPSHOT_EXCLUDED).deep_dup.freeze

        headers = env[RAW_HEADERS_KEY]
        return response(401) unless WebhookVerification.verify(
          provider: connection.provider.to_sym,
          secret: connection.secret,
          body: body,
          headers: headers,
          tls_verified: true
        )

        delivery_id = delivery_id_for(connection.provider, headers, body)
        return response(400) unless delivery_id

        digest = Digest::SHA256.hexdigest(body)
        replay_key = if connection.provider == 'gitlab'
                       "id:#{Digest::SHA256.hexdigest(delivery_id)}"
                     else
                       "body:#{digest}"
                     end
        sync_attributes = sync_attributes_for(connection, headers, body)
        return response(400) if sync_attributes == :invalid
        return response(403) if sync_attributes == :wrong_repository

        change_request = Redmine::GitHost::ChangeRequest.normalize(connection, headers, body) unless sync_attributes
        return response(400) if change_request == :invalid
        return response(403) if change_request == :wrong_repository

        record_delivery(connection, body, headers, verified_connection, delivery_id, digest, replay_key,
                        sync_attributes || {}, change_request)
      end

      private

      def response(status)
        [status, {'content-type' => 'text/plain', 'content-length' => '0', 'cache-control' => 'no-store'}, []]
      end

      def find_connection(path_parameters)
        return unless path_parameters.is_a?(Hash)

        project_id = path_parameters[:project_id] || path_parameters['project_id']
        public_id = path_parameters[:public_id] || path_parameters['public_id']
        return unless project_id.is_a?(String) && public_id.is_a?(String)
        return unless public_id.b.match?(/\A[0-9a-f]{48}\z/)

        project = Project.find_by(identifier: project_id)
        return unless project&.active? && project.module_enabled?('repository')

        GitHostConnection.active.find_by(project_id: project.id, public_id: public_id)
      end

      def delivery_id_for(provider, headers, body)
        id = if provider == 'azure_devops'
               payload = JSON.parse(body, max_nesting: 32)
               payload['id'] if payload.is_a?(Hash)
             else
               name = DELIVERY_HEADER.fetch(provider)
               headers.find { |header, _| header.casecmp?(name) }&.last
             end
        id if id.is_a?(String) && id.b.match?(/\A[!-~]{1,128}\z/)
      rescue JSON::ParserError, KeyError
        nil
      end

      def sync_attributes_for(connection, headers, body)
        return unless connection.sync_enabled?

        case connection.provider
        when 'github'
          github_sync_attributes(connection, headers, body)
        when 'gitlab'
          gitlab_sync_attributes(connection, headers, body)
        when 'bitbucket'
          Redmine::GitHost::BitbucketPush.normalize(
            connection, headers, JSON.parse(body, max_nesting: 32),
            safe_ref: method(:safe_branch_ref?)
          )
        when 'azure_devops'
          Redmine::GitHost::AzurePush.normalize(
            connection, JSON.parse(body, max_nesting: 32),
            safe_ref: method(:safe_branch_ref?)
          )
        else
          :invalid
        end
      rescue JSON::ParserError
        :invalid
      end

      def github_sync_attributes(connection, headers, body)
        return :invalid unless connection.provider_instance == 'github.com'

        event = headers.find { |name, _| name.casecmp?('x-github-event') }&.last
        return unless event == 'push'

        payload = JSON.parse(body, max_nesting: 32)
        return :invalid unless payload.is_a?(Hash) && payload['repository'].is_a?(Hash)

        remote = payload['repository']
        origin = URI.parse(remote['html_url'].to_s)
        return :wrong_repository unless remote['id'].is_a?(Integer) && remote['id'].positive? &&
                                        remote['id'].to_s == connection.external_repository_id &&
                                        origin.is_a?(URI::HTTPS) && origin.host == 'github.com' &&
                                        origin.port == 443 && origin.userinfo.nil? && origin.query.nil? && origin.fragment.nil? &&
                                        origin.path == "/#{remote['full_name']}" &&
                                        remote['full_name'].is_a?(String) && remote['full_name'].match?(/\A[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+\z/)
        return :invalid unless [true, false].include?(payload['deleted']) && [true, false].include?(payload['forced'])
        return if payload['deleted'] || payload['forced']

        ref = payload['ref']
        after = payload['after']
        return :invalid unless safe_branch_ref?(ref) && after.is_a?(String) &&
                               after.match?(/\A[0-9a-f]{40}\z/) && after != '0' * 40

        {sync_status: 'pending', ref: ref, after_sha: after}
      rescue JSON::ParserError, URI::InvalidURIError
        :invalid
      end

      def gitlab_sync_attributes(connection, headers, body)
        event = headers.find { |name, _| name.casecmp?('x-gitlab-event') }&.last
        return unless event == 'Push Hook'

        payload = JSON.parse(body, max_nesting: 32)
        return :invalid unless payload.is_a?(Hash) && payload['object_kind'] == 'push' &&
                               payload['event_name'] == 'push' && payload['project'].is_a?(Hash)

        project = payload['project']
        namespace = project['path_with_namespace']
        return :invalid unless safe_gitlab_namespace?(namespace) && project['web_url'].is_a?(String)
        return :invalid unless project['id'].is_a?(Integer) && project['id'].positive? &&
                               payload['project_id'] == project['id']

        origin = URI.parse(project['web_url'])
        return :wrong_repository unless project['id'].to_s == connection.external_repository_id &&
                                        origin.is_a?(URI::HTTPS) && origin.host&.downcase == connection.provider_instance &&
                                        origin.port == 443 && origin.userinfo.nil? &&
                                        origin.query.nil? && origin.fragment.nil? &&
                                        origin.path == "/#{namespace}"

        ref = payload['ref']
        before = payload['before']
        after = payload['after']
        return :invalid unless safe_branch_ref?(ref) &&
                               before.is_a?(String) && before.match?(/\A[0-9a-f]{40}\z/) &&
                               after.is_a?(String) && after.match?(/\A[0-9a-f]{40}\z/)
        return if after == '0' * 40 && payload['checkout_sha'].nil?
        return :invalid unless payload['checkout_sha'] == after && after != '0' * 40

        {sync_status: 'pending', ref: ref, before_sha: before, after_sha: after}
      rescue JSON::ParserError, URI::InvalidURIError
        :invalid
      end

      def safe_gitlab_namespace?(namespace)
        return false unless namespace.is_a?(String) && namespace.bytesize <= 255

        parts = namespace.split('/', -1)
        parts.size >= 2 && parts.all? do |part|
          part.match?(/\A[A-Za-z0-9_.-]+\z/) && part != '.' && part != '..'
        end
      end

      def safe_branch_ref?(ref)
        return false unless ref.is_a?(String) && ref.match?(/\Arefs\/heads\/[A-Za-z0-9][A-Za-z0-9._\/-]{0,200}\z/)

        !ref.include?('..') && !ref.include?('//') && !ref.end_with?('.', '/') &&
          ref.split('/').none? { |part| part.end_with?('.lock') || part.start_with?('.') }
      end

      def record_delivery(connection, body, headers, verified_connection, delivery_id, digest, replay_key,
                          sync_attributes, change_request)
        GitHostDelivery.transaction do
          connection.lock!
          project = Project.find_by(id: connection.project_id)
          return response(503) unless connection.attributes.except(*AUTH_SNAPSHOT_EXCLUDED) == verified_connection &&
            connection.active? && project&.active? && project.module_enabled?('repository')

          return response(401) unless WebhookVerification.verify(
            provider: connection.provider.to_sym,
            secret: connection.secret,
            body: body,
            headers: headers,
            tls_verified: true
          )

          current_id = delivery_id_for(connection.provider, headers, body)
          current_digest = Digest::SHA256.hexdigest(body)
          current_replay_key = if connection.provider == 'gitlab'
                                 "id:#{Digest::SHA256.hexdigest(current_id)}" if current_id
                               else
                                 "body:#{current_digest}"
                               end
          current_sync = sync_attributes_for(connection, headers, body)
          current_change_request = Redmine::GitHost::ChangeRequest.normalize(connection, headers, body) unless current_sync
          return response(503) unless current_id == delivery_id && current_digest == digest &&
            current_replay_key == replay_key && current_sync != :invalid && current_sync != :wrong_repository &&
            current_change_request != :invalid && current_change_request != :wrong_repository &&
            (current_sync || {}) == sync_attributes && current_change_request == change_request

          delivery = connection.deliveries.create!(
            delivery_id: delivery_id,
            body_sha256: digest,
            replay_key: replay_key,
            received_at: Time.current,
            **sync_attributes
          )
          if change_request.is_a?(Hash)
            event = connection.change_request_events.create!(git_host_delivery: delivery, **change_request)
            GitHostChangeRequestRefreshRequest.create!(
              git_host_connection: connection, git_host_change_request_event: event,
              number: event.number, run_id: SecureRandom.uuid,
              db_identity_sha256: DbIdentity.sha256(connection), enqueued_at: Time.current
            )
          end
        end
        response(202)
      rescue ActiveRecord::RecordNotUnique
        prior_by_id = connection.deliveries.find_by(delivery_id: delivery_id)
        return response(409) if prior_by_id && prior_by_id.body_sha256 != digest

        response(connection.deliveries.exists?(replay_key: replay_key) ? 200 : 409)
      rescue ActiveRecord::RecordNotFound, ActiveRecord::StatementInvalid
        response(503)
      end
    end
  end
end
