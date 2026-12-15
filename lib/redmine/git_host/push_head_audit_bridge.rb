# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'redmine/git_host/repository_lock'
require 'redmine/git_host/change_request_readback_bridge'
require 'digest'
require 'time'

module Redmine
  module GitHost
    module PushHeadAuditBridge
      class Refused < StandardError; end

      MAX_ID = (2**63) - 1
      UUID4 = /\A[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\z/
      SHA256 = /\A[0-9a-f]{64}\z/
      SHA1 = /\A(?!0{40}\z)[0-9a-f]{40}\z/
      PATH_PART = /\A[A-Za-z0-9][A-Za-z0-9_.-]*\z/
      GUID = /\A[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\z/
      BITBUCKET_UUID = /\A\{[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\}\z/
      REQUEST_DOMAIN = "redmine.git_host.push_head_audit.request.v1\0".b.freeze
      SAFE_REF = /\Arefs\/heads\/[A-Za-z0-9][A-Za-z0-9._\/-]{0,200}\z/
      UTC_SECONDS = /\A\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\z/
      UTC_MICROS = /\A\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z\z/
      FINAL_KEYS = %w[policy_sha256 connection_id repository_id project_id provider provider_instance
                      external_project_id external_repository_id repository_path remote ref
                      binding_sha256 checkpoint_ref checkpoint_sha
                      work_present binding_config_sha256 mirror_config_sha256
                      binding_file_identity_sha256 mirror_file_identity_sha256
                      classification provider_head_sha checked_at config_checked_at].freeze
      BINDING_KEYS = %w[connection_id repository_id project_id provider provider_instance
                        external_repository_id checkpoint_ref checkpoint_sha binding_sha256
                        work_present].freeze
      ALLOWED_ADAPTERS = %w[SQLite PostgreSQL Mysql2 Trilogy].freeze

      module_function

      def valid_id?(value)
        value.is_a?(Integer) && value.positive? && value <= MAX_ID
      end

      def valid_identity?(run_id, fingerprint, deployment_id, generation)
        run_id.is_a?(String) && UUID4.match?(run_id) &&
          fingerprint.is_a?(String) && SHA256.match?(fingerprint) &&
          deployment_id.is_a?(String) && UUID4.match?(deployment_id) &&
          valid_id?(generation)
      end

      def reserve(run_id, fingerprint, deployment_id, generation)
        raise Refused unless valid_identity?(run_id, fingerprint, deployment_id, generation)

        existing = GitHostPushHeadAuditFence.find_by(run_id: run_id)
        return existing_fence(existing, fingerprint, deployment_id, generation) if existing

        GitHostPushHeadAuditFence.create!(
          run_id: run_id, request_fingerprint: fingerprint,
          deployment_id: deployment_id, policy_generation: generation,
          status: 'reserved'
        )
        {status: 'reserved', run_id: run_id, request_fingerprint: fingerprint}
      rescue ActiveRecord::RecordNotUnique
        existing_fence(GitHostPushHeadAuditFence.find_by(run_id: run_id),
                       fingerprint, deployment_id, generation)
      end

      def existing_fence(fence, fingerprint, deployment_id, generation)
        raise Refused unless fence && fence.request_fingerprint == fingerprint &&
                             fence.deployment_id == deployment_id &&
                             fence.policy_generation == generation

        {status: 'existing', run_id: fence.run_id, request_fingerprint: fingerprint,
         fence_status: fence.status}
      end

      def receipt(run_id, fingerprint, deployment_id, generation)
        raise Refused unless valid_identity?(run_id, fingerprint, deployment_id, generation)

        fence = GitHostPushHeadAuditFence.find_by(run_id: run_id)
        raise Refused unless fence && fence.request_fingerprint == fingerprint &&
                             fence.deployment_id == deployment_id &&
                             fence.policy_generation == generation

        row = GitHostPushHeadAuditRun.find_by(run_id: run_id)
        case fence.status
        when 'reserved', 'aborted'
          raise Refused if row

          {status: fence.status, run_id: run_id, request_fingerprint: fingerprint}
        when 'committed'
          raise Refused unless row && row.request_fingerprint == fingerprint &&
                               row.deployment_id == deployment_id &&
                               row.policy_generation == generation &&
                               row.authoritative == false

          {
            status: 'committed', run_id: run_id, request_fingerprint: fingerprint,
            connection_id: row.git_host_connection_id, repository_id: row.repository_id,
            provider: row.provider, ref: row.ref,
            classification: row.classification, checkpoint_sha: row.checkpoint_sha,
            provider_head_sha: row.provider_head_sha, work_present: row.work_present,
            checked_at: row.checked_at&.utc&.iso8601(6),
            config_checked_at: row.config_checked_at.utc.iso8601(6),
            recorded_at: row.recorded_at.utc.iso8601(6), authoritative: false
          }
        else
          raise Refused
        end
      end

      def abort(run_id, fingerprint, deployment_id, generation, repository_id)
        raise Refused unless valid_identity?(run_id, fingerprint, deployment_id, generation) &&
                             valid_id?(repository_id)

        RepositoryLock.with_lock(repository_id, wait_timeout: 5) do
          fence_transaction do
            claim_fence!(run_id, fingerprint, deployment_id, generation, 'aborted')
            raise Refused if GitHostPushHeadAuditRun.exists?(run_id: run_id)

            {status: 'aborted', run_id: run_id, request_fingerprint: fingerprint}
          end
        end
      end

      def final_insert(run_id, fingerprint, deployment_id, generation, data)
        raise Refused unless valid_identity?(run_id, fingerprint, deployment_id, generation)

        validate_final_data!(data)
        raise Refused unless request_fingerprint(run_id, deployment_id, generation, data) == fingerprint

        repository_id = data.fetch('repository_id')
        RepositoryLock.with_lock(repository_id, wait_timeout: 5) do
          fence_transaction do
            claim_fence!(run_id, fingerprint, deployment_id, generation, 'committed')
            repository = Repository.lock.find_by(id: repository_id)
            connection = GitHostConnection.lock.find_by(id: data.fetch('connection_id'))
            raise Refused unless repository.is_a?(Repository::Git) && connection&.repository_id == repository_id

            current = ChangeRequestReadbackBridge.sync_binding(connection.id, repository_id)
            expected = data.slice(*BINDING_KEYS)
            raise Refused unless current[:status] == 'ready' &&
                                 current.slice(*BINDING_KEYS.map(&:to_sym)).transform_keys(&:to_s) == expected &&
                                 (current[:checkpoint_ref].nil? || data.fetch('ref') == current[:checkpoint_ref])
            raise Refused unless classification_matches?(data)
            raise Refused if GitHostPushHeadAuditRun.where(git_host_connection_id: connection.id).count >= 100_000
            raise Refused if GitHostPushHeadAuditRun.exists?(run_id: run_id)

            db_now = GitHostPushHeadAuditRun.type_for_attribute('recorded_at').deserialize(
              ActiveRecord::Base.connection.select_value('SELECT CURRENT_TIMESTAMP')
            )
            row = GitHostPushHeadAuditRun.new(
              run_id: run_id, git_host_connection_id: connection.id, repository_id: repository.id,
              deployment_id: deployment_id, policy_generation: generation,
              provider: data.fetch('provider'), ref: data.fetch('ref'),
              request_fingerprint: fingerprint, binding_digest: data.fetch('binding_sha256'),
              binding_config_sha256: data.fetch('binding_config_sha256'),
              mirror_config_sha256: data.fetch('mirror_config_sha256'),
              binding_file_identity_sha256: data.fetch('binding_file_identity_sha256'),
              mirror_file_identity_sha256: data.fetch('mirror_file_identity_sha256'),
              checkpoint_sha: data['checkpoint_sha'], provider_head_sha: data['provider_head_sha'],
              work_present: data.fetch('work_present'), classification: data.fetch('classification'),
              checked_at: data['checked_at'] && parse_utc(data['checked_at'], UTC_SECONDS, 0),
              config_checked_at: parse_utc(data.fetch('config_checked_at'), UTC_MICROS, 6),
              recorded_at: db_now, authoritative: false
            )
            raise Refused unless row.valid?

            GitHostPushHeadAuditRun.insert_all!([row.attributes.except('id', 'created_at', 'updated_at')])
            receipt(run_id, fingerprint, deployment_id, generation)
          end
        end
      end

      def validate_final_data!(data)
        raise Refused unless data.is_a?(Hash) && data.keys.sort == FINAL_KEYS.sort &&
                             %w[connection_id repository_id project_id].all? { |key| valid_id?(data[key]) } &&
                             GitHostConnection::PROVIDERS.include?(data['provider']) &&
                             data['provider_instance'].is_a?(String) &&
                             data['external_repository_id'].is_a?(String) &&
                             data['external_repository_id'].bytesize.between?(1, 64) &&
                             data['policy_sha256'].is_a?(String) && SHA256.match?(data['policy_sha256']) &&
                             valid_binding_config?(data) &&
                             data['work_present'].in?([true, false]) &&
                             data['binding_sha256'].is_a?(String) && SHA256.match?(data['binding_sha256']) &&
                             %w[binding_config_sha256 mirror_config_sha256 binding_file_identity_sha256
                                mirror_file_identity_sha256].all? { |key| data[key].is_a?(String) && SHA256.match?(data[key]) } &&
                             valid_ref?(data['ref']) &&
                             (data['checkpoint_ref'].nil? || valid_ref?(data['checkpoint_ref'])) &&
                             (data['checkpoint_sha'].nil? || valid_sha1?(data['checkpoint_sha'])) &&
                             (data['checkpoint_ref'].nil? == data['checkpoint_sha'].nil?) &&
                             (data['checkpoint_ref'].nil? || data['checkpoint_ref'] == data['ref']) &&
                             (data['provider_head_sha'].nil? || valid_sha1?(data['provider_head_sha'])) &&
                             %w[queued_work uninitialized matching_at_read head_diverged_at_read].include?(data['classification'])

        parse_utc(data.fetch('config_checked_at'), UTC_MICROS, 6)
        parse_utc(data['checked_at'], UTC_SECONDS, 0) unless data['checked_at'].nil?
      end

      def valid_binding_config?(data)
        provider = data['provider']
        path = data['repository_path']
        return false unless path.is_a?(String) && path.ascii_only? && path.bytesize.between?(3, 255)

        parts = path.split('/')
        count = {'github' => 2, 'gitlab' => (2..8), 'bitbucket' => 2, 'azure_devops' => 3}[provider]
        return false unless count && (count.is_a?(Range) ? count.cover?(parts.length) : parts.length == count) &&
                            parts.all? { |part| PATH_PART.match?(part) && part != '.' && part != '..' }

        instance = data['provider_instance']
        external_id = data['external_repository_id']
        project_id = data['external_project_id']
        valid_provider = case provider
                         when 'github'
                           instance == 'github.com' && project_id.nil? && external_id.match?(/\A[1-9][0-9]{0,19}\z/)
                         when 'gitlab'
                           instance == 'gitlab.com' && project_id.nil? && external_id.match?(/\A[1-9][0-9]{0,19}\z/)
                         when 'bitbucket'
                           instance == 'bitbucket.org' && project_id.nil? && BITBUCKET_UUID.match?(external_id)
                         when 'azure_devops'
                           instance == "dev.azure.com/#{parts.first}" && GUID.match?(external_id) &&
                             project_id.is_a?(String) && GUID.match?(project_id)
                         end
        return false unless valid_provider

        expected_remote = if provider == 'azure_devops'
                            "https://dev.azure.com/#{parts[0]}/#{parts[1]}/_git/#{parts[2]}"
                          else
                            "https://#{instance}/#{path}.git"
                          end
        data['remote'] == expected_remote
      end

      def request_fingerprint(run_id, deployment_id, generation, data)
        raise Refused unless valid_id?(generation)

        raw = lambda do |kind, value|
          bytes = case kind
                  when 'V' then [value.delete('-')].pack('H*')
                  when 'U' then [value].pack('Q>')
                  when 'H', 'O' then [value].pack('H*')
                  when 'S' then value.b
                  when 'B' then value ? "\x01".b : "\x00".b
                  else ''.b
                  end
          [kind, bytes]
        end
        fields = [
          raw.call('V', run_id), raw.call('V', deployment_id), raw.call('U', generation),
          raw.call('H', data.fetch('policy_sha256')),
          *%w[connection_id repository_id project_id].map { |key| raw.call('U', data.fetch(key)) },
          *%w[provider provider_instance].map { |key| raw.call('S', data.fetch(key)) },
          data['external_project_id'].nil? ? raw.call('N', nil) : raw.call('S', data.fetch('external_project_id')),
          *%w[external_repository_id repository_path remote ref].map { |key| raw.call('S', data.fetch(key)) },
          raw.call('H', data.fetch('binding_sha256')),
          data['checkpoint_ref'].nil? ? raw.call('N', nil) : raw.call('S', data.fetch('checkpoint_ref')),
          data['checkpoint_sha'].nil? ? raw.call('N', nil) : raw.call('O', data.fetch('checkpoint_sha')),
          raw.call('B', data.fetch('work_present')),
          *%w[binding_config_sha256 mirror_config_sha256 binding_file_identity_sha256
              mirror_file_identity_sha256].map { |key| raw.call('H', data.fetch(key)) }
        ]
        raise Refused unless fields.length == 22 && fields.all? { |_kind, bytes| bytes.bytesize <= 4096 }

        wire = REQUEST_DOMAIN.dup << [fields.length].pack('n')
        fields.each_with_index do |(kind, bytes), index|
          wire << [index + 1].pack('n') << kind << [bytes.bytesize].pack('N') << bytes
        end
        Digest::SHA256.hexdigest(wire)
      end

      def valid_sha1?(value)
        value.is_a?(String) && SHA1.match?(value)
      end

      def valid_ref?(value)
        value.is_a?(String) && SAFE_REF.match?(value) && !value.include?('..') && !value.include?('//') &&
          !value.end_with?('.', '/') && value.split('/').none? do |part|
            part.end_with?('.lock') || part.start_with?('.')
          end
      end

      def parse_utc(value, shape, precision)
        raise Refused unless value.is_a?(String) && shape.match?(value)

        parsed = Time.iso8601(value).utc
        raise Refused unless parsed.iso8601(precision) == value

        parsed
      rescue ArgumentError
        raise Refused
      end

      def classification_matches?(data)
        case data.fetch('classification')
        when 'queued_work'
          data.fetch('work_present') == true && data['provider_head_sha'].nil? && data['checked_at'].nil?
        when 'uninitialized'
          data.fetch('work_present') == false && data['checkpoint_ref'].nil? &&
            data['checkpoint_sha'].nil? && data['provider_head_sha'].nil? && data['checked_at'].nil?
        when 'matching_at_read', 'head_diverged_at_read'
          data.fetch('work_present') == false && data['checkpoint_ref'] == data['ref'] &&
            valid_sha1?(data['checkpoint_sha']) && valid_sha1?(data['provider_head_sha']) &&
            !data['checked_at'].nil? &&
            (data.fetch('classification') == 'matching_at_read') ==
              (data['checkpoint_sha'] == data['provider_head_sha'])
        else
          false
        end
      end

      def fence_transaction
        connection = ActiveRecord::Base.connection
        raise Refused unless ALLOWED_ADAPTERS.include?(connection.adapter_name) && connection.open_transactions.zero?

        if connection.adapter_name == 'SQLite'
          method = connection.method(:begin_db_transaction)
          source = method.source_location&.first
          raise Refused unless ActiveRecord::VERSION::STRING == '8.1.4.1' &&
                               method.owner.name == 'ActiveRecord::ConnectionAdapters::SQLite3::DatabaseStatements' &&
                               source&.end_with?('/active_record/connection_adapters/sqlite3/database_statements.rb')
        end
        # Preserve a zero-argument yield inside the transaction.
        # rubocop:disable Style/ExplicitBlockArgument
        connection.transaction { yield }
        # rubocop:enable Style/ExplicitBlockArgument
      end

      def claim_fence!(run_id, fingerprint, deployment_id, generation, target)
        raise Refused unless %w[committed aborted].include?(target)

        changed = GitHostPushHeadAuditFence.where(
          run_id: run_id, request_fingerprint: fingerprint,
          deployment_id: deployment_id, policy_generation: generation,
          status: 'reserved'
        ).update_all(status: target)
        raise Refused unless changed == 1
      end
    end
  end
end
