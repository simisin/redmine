# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'digest'
require 'json'
require 'io/wait'
require 'time'
require 'redmine/git_host/repository_lock'
require 'redmine/git_host/mirror_registry'
require 'redmine/git_host/change_request_readback_bridge'
require 'redmine/git_host/db_identity'

module Redmine
  module GitHost
    module PushHeadApplyBridge
      class Refused < StandardError; end

      MAX_ID = (2**63) - 1
      UUID4 = /\A[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\z/
      SHA256 = /\A[0-9a-f]{64}\z/
      SHA1 = /\A(?!0{40}\z)[0-9a-f]{40}\z/
      REF = /\Arefs\/heads\/[A-Za-z0-9][A-Za-z0-9._\/-]{0,200}\z/
      ROOT_POLICY_PATH = '/etc/redmine/git-host-push-head-apply/policy.json'
      GIT_PATH = '/usr/bin/git'
      ROOT_POLICY_KEYS = %w[bindings connection_ids deployment_id enabled generation provider_uid version].freeze
      ROOT_POLICY_BINDING_KEYS = %w[binding_config_path binding_config_sha256 binding_metadata_sha256
                                    connection_id external_project_id external_repository_id mirror
                                    mirror_config_path mirror_config_sha256 mirror_metadata_sha256
                                    project_id provider provider_instance ref remote repository_id
                                    repository_path token_file_path token_metadata_sha256].freeze
      GIT_ENV = {'PATH' => '/usr/bin:/bin', 'HOME' => '/nonexistent', 'LANG' => 'C',
                 'GIT_OPTIONAL_LOCKS' => '0', 'GIT_NO_LAZY_FETCH' => '1',
                 'GIT_NO_REPLACE_OBJECTS' => '1', 'GIT_CONFIG_NOSYSTEM' => '1',
                 'GIT_CONFIG_GLOBAL' => '/dev/null', 'GIT_CONFIG_COUNT' => '1',
                 'GIT_CONFIG_KEY_0' => 'protocol.allow',
                 'GIT_CONFIG_VALUE_0' => 'never'}.freeze
      PROVENANCE_KEYS = %w[audit_binding_config_sha256 audit_binding_file_identity_sha256
                           audit_mirror_config_sha256 audit_mirror_file_identity_sha256
                           provider_binding_config_sha256 provider_binding_file_identity_sha256
                           provider_mirror_config_sha256 provider_mirror_file_identity_sha256].freeze
      APPLY_KEYS = %w[run_id connection_id repository_id observed_head_sha
                      provider_observed_at deployment_id generation policy_sha256
                      provider_uid].concat(PROVENANCE_KEYS).freeze
      ERROR_CODES = %w[mirror_unavailable ref_missing commit_missing not_ancestor
                       git_failed bridge_failed import_failed timeout capacity_exceeded
                       sha_missing head_mismatch mirror_scope policy_changed
                       preimport_drift preimport_retryable].freeze

      module_function

      def valid_id?(value)
        value.is_a?(Integer) && value.positive? && value <= MAX_ID
      end

      def policy_canonical_json(value)
        case value
        when Hash
          '{' + value.sort.map { |key, item| "#{JSON.generate(key)}:#{policy_canonical_json(item)}" }.join(',') + '}'
        when Array
          '[' + value.map { |item| policy_canonical_json(item) }.join(',') + ']'
        else
          JSON.generate(value)
        end
      end

      def valid_policy_binding?(value)
        return false unless value.is_a?(Hash) && value.keys.sort == ROOT_POLICY_BINDING_KEYS &&
                            %w[connection_id project_id repository_id].all? { |key| valid_id?(value[key]) } &&
                            %w[github gitlab bitbucket azure_devops].include?(value['provider']) &&
                            REF.match?(value['ref'].to_s) &&
                            %w[binding_config_sha256 binding_metadata_sha256 mirror_config_sha256
                               mirror_metadata_sha256 token_metadata_sha256].all? do |key|
                              SHA256.match?(value[key].to_s)
                            end

        paths = %w[mirror binding_config_path mirror_config_path token_file_path].map { |key| value[key] }
        paths.uniq.length == paths.length && %w[mirror binding_config_path mirror_config_path token_file_path].all? do |key|
          path = value[key]
          path.is_a?(String) && path.ascii_only? && path.bytesize.between?(2, 512) &&
            path.start_with?('/') && !path.end_with?('/') && !path.include?('//') &&
            !path.split('/').intersect?(%w[. ..])
        end && value['remote'].is_a?(String) && value['remote'].ascii_only? &&
          value['remote'].start_with?('https://') && value['repository_path'].is_a?(String) &&
          value['repository_path'].ascii_only? && value['external_repository_id'].is_a?(String)
      end

      def checked_audit(run_id, connection_id, repository_id)
        raise Refused unless UUID4.match?(run_id.to_s) && valid_id?(connection_id) && valid_id?(repository_id)

        row = GitHostPushHeadAuditRun.find_by(run_id: run_id)
        raise Refused unless row && row.git_host_connection_id == connection_id &&
                             row.repository_id == repository_id && row.authoritative == false &&
                             row.classification == 'head_diverged_at_read' && row.work_present == false &&
                             row.checkpoint_sha.present? && row.provider_head_sha.present?

        row
      end

      def root_policy
        path = ROOT_POLICY_PATH
        parts = File.expand_path(path).split('/').reject(&:empty?)
        cursor = ''
        parts[0...-1].each do |part|
          cursor = "#{cursor}/#{part}"
          info = File.lstat(cursor)
          raise Refused unless info.directory? && info.uid.zero? && (info.mode & 0o022).zero? &&
                               File.realpath(cursor) == cursor
        end
        before = File.lstat(path)
        raise Refused unless before.file? && before.uid.zero? && before.nlink == 1 &&
                             (before.mode & 0o777) == 0o644 && before.size.between?(1, 32 * 1024)

        raw = File.open(path, File::RDONLY | File::NOFOLLOW) do |source|
          held = source.stat
          raise Refused unless [held.dev, held.ino, held.size, held.mtime, held.ctime] ==
                               [before.dev, before.ino, before.size, before.mtime, before.ctime]

          bytes = source.read((32 * 1024) + 1)
          after = source.stat
          raise Refused unless bytes.bytesize == before.size &&
                               [after.dev, after.ino, after.size, after.mtime, after.ctime] ==
                               [held.dev, held.ino, held.size, held.mtime, held.ctime]

          bytes
        end
        final = File.lstat(path)
        raise Refused unless [final.dev, final.ino, final.size, final.mtime, final.ctime] ==
                             [before.dev, before.ino, before.size, before.mtime, before.ctime]

        data = JSON.parse(raw, max_nesting: 5)
        raise Refused unless data.is_a?(Hash) && data.keys.sort == ROOT_POLICY_KEYS &&
                             raw.ascii_only? && data['version'].is_a?(Integer) && data['version'] == 2 &&
                             data['enabled'] == true &&
                             UUID4.match?(data['deployment_id'].to_s) &&
                             valid_id?(data['generation']) &&
                             data['provider_uid'].is_a?(Integer) && data['provider_uid'].between?(1, (2**31) - 1) &&
                             data['connection_ids'].is_a?(Array) &&
                             data['connection_ids'].length.between?(1, 32) &&
                             data['connection_ids'].all? { |id| valid_id?(id) } &&
                             data['connection_ids'] == data['connection_ids'].uniq.sort &&
                             data['bindings'].is_a?(Array) &&
                             data['bindings'].length == data['connection_ids'].length &&
                             data['bindings'].all? { |entry| valid_policy_binding?(entry) } &&
                             data['bindings'].pluck('connection_id') == data['connection_ids'] &&
                             data['bindings'].flat_map do |entry|
                               entry.values_at('binding_config_path', 'mirror_config_path', 'token_file_path')
                             end.uniq.length == data['bindings'].length * 3 &&
                             raw == policy_canonical_json(data)

        {deployment_id: data['deployment_id'], generation: data['generation'],
         provider_uid: data['provider_uid'], connection_ids: data['connection_ids'],
         sha256: Digest::SHA256.hexdigest(raw)}
      rescue SystemCallError, JSON::ParserError, ArgumentError, TypeError
        raise Refused
      end

      def receipt(run_id, connection_id, repository_id)
        RepositoryLock.with_lock(repository_id, wait_timeout: 5) do
          audit = checked_audit(run_id, connection_id, repository_id)
          row = GitHostPushHeadApplication.find_by(run_id: run_id)
          if row
            raise Refused unless row.git_host_connection_id == connection_id &&
                                 row.repository_id == repository_id && row.ref == audit.ref &&
                                 row.checkpoint_sha == audit.checkpoint_sha &&
                                 row.observed_head_sha == audit.provider_head_sha &&
                                 same_intent?(row, audit, row_intent(row))

            row.receipt
          else
            {status: 'absent', run_id: run_id}
          end
        end
      end

      def row_intent(row)
        {'deployment_id' => row.policy_deployment_id,
         'generation' => row.policy_generation,
         'policy_sha256' => row.policy_sha256,
         'provider_uid' => row.provider_uid,
         'observed_head_sha' => row.observed_head_sha,
         'provider_observed_at' => row.provider_observed_at.utc.iso8601}.merge(
           PROVENANCE_KEYS.index_with { |key| row.public_send(key) }
         )
      end

      def digest(domain, values)
        encoded = values.map do |value|
          text = value.nil? ? '-' : value.to_s
          "#{text.bytesize}:#{text}"
        end.join('|')
        Digest::SHA256.hexdigest("redmine.git_host.apply.#{domain}.v1\0#{encoded}")
      end

      def db_utc_now
        sql = case ActiveRecord::Base.connection.adapter_name
              when 'SQLite' then "SELECT CAST(strftime('%s', 'now') AS INTEGER)"
              when 'PostgreSQL' then 'SELECT floor(extract(epoch FROM CURRENT_TIMESTAMP))::bigint'
              when 'Mysql2', 'Trilogy' then 'SELECT UNIX_TIMESTAMP()'
              else raise Refused
              end
        value = ActiveRecord::Base.connection.select_value(sql).to_s
        raise Refused unless value.match?(/\A[1-9][0-9]{9,11}\z/)

        Time.at(value.to_i).utc
      end

      def guards_installed?
        db = ActiveRecord::Base.connection
        query = case db.adapter_name
                when 'SQLite'
                  "SELECT name FROM sqlite_master WHERE type = 'trigger' AND " \
                    "name IN ('git_host_app_immutable', 'git_host_app_no_delete')"
                when 'PostgreSQL'
                  "SELECT tgname FROM pg_trigger WHERE tgrelid = " \
                    "'git_host_push_head_applications'::regclass AND NOT tgisinternal " \
                    "AND tgname IN ('git_host_app_immutable', 'git_host_app_no_delete')"
                when 'Mysql2', 'Trilogy'
                  "SELECT TRIGGER_NAME FROM information_schema.TRIGGERS WHERE " \
                    "TRIGGER_SCHEMA = DATABASE() AND EVENT_OBJECT_TABLE = " \
                    "'git_host_push_head_applications' AND TRIGGER_NAME IN " \
                    "('git_host_app_immutable', 'git_host_app_no_delete')"
                else return false
                end
        db.select_values(query).sort == %w[git_host_app_immutable git_host_app_no_delete]
      rescue ActiveRecord::StatementInvalid
        false
      end

      def preflight(run_id, connection_id, repository_id)
        raise Refused unless guards_installed?

        RepositoryLock.with_lock(repository_id, wait_timeout: 5) do
          Repository.transaction do
            audit = checked_audit(run_id, connection_id, repository_id)
            raise Refused if GitHostPushHeadApplication.exists?(run_id: run_id)

            repository = Repository.lock.find_by(id: repository_id)
            connection = GitHostConnection.lock.find_by(id: connection_id)
            rails_policy = GitHostPushHeadApplyPolicy.lock.find_by(git_host_connection_id: connection_id)
            operator_policy = root_policy
            raise Refused unless connection && repository.is_a?(Repository::Git) &&
                                 connection.repository_id == repository.id &&
                                 connection.project_id == repository.project_id &&
                                 connection.active? && connection.sync_enabled? &&
                                 connection.project&.active? &&
                                 connection.project.module_enabled?('repository') &&
                                 repository.git_host_reference_only? &&
                                 GitHostConnection.active.where(repository_id: repository.id, sync_enabled: true).count == 1 &&
                                 rails_policy&.enabled? &&
                                 operator_policy[:connection_ids].include?(connection_id) &&
                                 rails_policy.deployment_id == operator_policy[:deployment_id] &&
                                 rails_policy.generation == operator_policy[:generation] &&
                                 rails_policy.policy_sha256 == operator_policy[:sha256] &&
                                 audit.deployment_id == operator_policy[:deployment_id] &&
                                 audit.policy_generation == operator_policy[:generation] &&
                                 audit.provider == connection.provider &&
                                 audit.ref == repository.git_host_checkpoint_ref &&
                                 audit.checkpoint_sha == repository.git_host_checkpoint_sha &&
                                 audit.binding_digest == DbIdentity.sha256(connection) &&
                                 !GitHostDelivery.where(git_host_connection_id: connection_id,
                                                        sync_status: %w[pending failed]).exists? &&
                                 !GitHostPushHeadApplication.where(git_host_connection_id: connection_id,
                                                                    status: %w[pending failed]).exists?

            binding = ChangeRequestReadbackBridge.sync_binding(connection_id, repository_id)
            raise Refused unless binding[:status] == 'ready' &&
                                 binding[:binding_sha256] == audit.binding_digest &&
                                 binding[:work_present] == false

            {status: 'ready', run_id: run_id, connection_id: connection_id,
             repository_id: repository_id, sync_binding: binding,
             mirror: MirrorRegistry.new.validate_repository!(repository),
             audit: {provider: audit.provider, ref: audit.ref,
                     checkpoint_sha: audit.checkpoint_sha,
                     provider_head_sha: audit.provider_head_sha,
                     checked_at: audit.checked_at&.utc&.iso8601,
                     request_fingerprint: audit.request_fingerprint,
                     binding_digest: audit.binding_digest,
                     binding_config_sha256: audit.binding_config_sha256,
                     binding_file_identity_sha256: audit.binding_file_identity_sha256,
                     mirror_config_sha256: audit.mirror_config_sha256,
                     mirror_file_identity_sha256: audit.mirror_file_identity_sha256},
             policy: {deployment_id: operator_policy[:deployment_id],
                      generation: operator_policy[:generation],
                      policy_sha256: operator_policy[:sha256],
                      provider_uid: operator_policy[:provider_uid]}}
          end
        end
      end

      def apply(data)
        raise Refused unless guards_installed?

        raise Refused unless data.is_a?(Hash) && data.keys.sort == APPLY_KEYS.sort &&
                             UUID4.match?(data['run_id'].to_s) && UUID4.match?(data['deployment_id'].to_s) &&
                             valid_id?(data['connection_id']) && valid_id?(data['repository_id']) &&
                             valid_id?(data['generation']) &&
                             data['provider_uid'].is_a?(Integer) && data['provider_uid'].between?(1, (2**31) - 1) &&
                             SHA256.match?(data['policy_sha256'].to_s) &&
                             PROVENANCE_KEYS.all? { |key| SHA256.match?(data[key].to_s) } &&
                             SHA1.match?(data['observed_head_sha'].to_s)

        observed_at = Time.iso8601(data['provider_observed_at']).utc
        raise Refused unless observed_at.iso8601 == data['provider_observed_at']

        RepositoryLock.with_lock(data['repository_id'], wait_timeout: 5) do
          Repository.transaction do
            audit = checked_audit(data['run_id'], data['connection_id'], data['repository_id'])
            prior = GitHostPushHeadApplication.lock.find_by(run_id: audit.run_id)
            return prior.receipt if prior && same_intent?(prior, audit, data)
            raise Refused if prior

            repository = Repository.lock.find_by(id: data['repository_id'])
            connection = GitHostConnection.lock.find_by(id: data['connection_id'])
            policy = GitHostPushHeadApplyPolicy.lock.find_by(git_host_connection_id: data['connection_id'])
            operator_policy = root_policy
            raise Refused unless repository.is_a?(Repository::Git) && connection && policy&.enabled? &&
                                 operator_policy[:connection_ids].include?(data['connection_id']) &&
                                 operator_policy[:deployment_id] == data['deployment_id'] &&
                                 operator_policy[:generation] == data['generation'] &&
                                 operator_policy[:sha256] == data['policy_sha256'] &&
                                 operator_policy[:provider_uid] == data['provider_uid'] &&
                                 connection.repository_id == repository.id && connection.active? &&
                                 connection.sync_enabled? && connection.project&.active? &&
                                 connection.project.module_enabled?('repository') &&
                                 repository.git_host_reference_only? &&
                                 GitHostConnection.active.where(repository_id: repository.id, sync_enabled: true).count == 1 &&
                                 policy.deployment_id == data['deployment_id'] &&
                                 policy.generation == data['generation'] &&
                                 policy.policy_sha256 == data['policy_sha256'] &&
                                 audit.deployment_id == data['deployment_id'] &&
                                 audit.policy_generation == data['generation'] &&
                                 audit.ref == repository.git_host_checkpoint_ref &&
                                 audit.checkpoint_sha == repository.git_host_checkpoint_sha &&
                                 audit.provider_head_sha == data['observed_head_sha'] &&
                                 data['audit_binding_config_sha256'] == audit.binding_config_sha256 &&
                                 data['audit_binding_file_identity_sha256'] == audit.binding_file_identity_sha256 &&
                                 data['audit_mirror_config_sha256'] == audit.mirror_config_sha256 &&
                                 data['audit_mirror_file_identity_sha256'] == audit.mirror_file_identity_sha256 &&
                                 Changeset.exists?(repository_id: repository.id, scmid: audit.checkpoint_sha)

            db_now = db_utc_now
            raise Refused unless audit.provider == connection.provider &&
                                 audit.checked_at && audit.checked_at <= db_now + 5.seconds &&
                                 audit.checked_at >= db_now - 120.seconds &&
                                 observed_at <= db_now + 5.seconds &&
                                 observed_at >= db_now - 120.seconds &&
                                 observed_at >= audit.checked_at

            binding = ChangeRequestReadbackBridge.sync_binding(connection.id, repository.id)
            raise Refused unless binding[:status] == 'ready' &&
                                 binding[:binding_sha256] == audit.binding_digest &&
                                 binding[:checkpoint_ref] == audit.ref &&
                                 binding[:checkpoint_sha] == audit.checkpoint_sha &&
                                 binding[:work_present] == false &&
                                 !GitHostDelivery.where(git_host_connection_id: connection.id,
                                                        sync_status: %w[pending failed]).exists? &&
                                 !GitHostPushHeadApplication.where(git_host_connection_id: connection.id,
                                                                    status: %w[pending failed]).exists?

            MirrorRegistry.new.validate_repository!(repository)

            intent = intent_digest(audit, data)
            target = digest('target', [connection.id, audit.ref, audit.checkpoint_sha, data['observed_head_sha']])
            existing_target = GitHostPushHeadApplication.lock.find_by(target_digest: target)
            if existing_target
              raise Refused unless same_target?(existing_target, audit, data)

              return existing_target.receipt
            end
            fingerprint = digest('observation', [intent, data['observed_head_sha'], observed_at.iso8601(6)])
            row = GitHostPushHeadApplication.create!(
              run_id: audit.run_id, git_host_connection_id: connection.id, repository_id: repository.id,
              ref: audit.ref, checkpoint_sha: audit.checkpoint_sha,
              observed_head_sha: data['observed_head_sha'], provider_observed_at: observed_at,
              recorded_at: db_now, policy_deployment_id: data['deployment_id'],
              policy_generation: data['generation'], policy_sha256: data['policy_sha256'],
              provider_uid: data['provider_uid'],
              binding_digest: audit.binding_digest, intent_digest: intent,
              audit_binding_config_sha256: data['audit_binding_config_sha256'],
              audit_binding_file_identity_sha256: data['audit_binding_file_identity_sha256'],
              audit_mirror_config_sha256: data['audit_mirror_config_sha256'],
              audit_mirror_file_identity_sha256: data['audit_mirror_file_identity_sha256'],
              provider_binding_config_sha256: data['provider_binding_config_sha256'],
              provider_binding_file_identity_sha256: data['provider_binding_file_identity_sha256'],
              provider_mirror_config_sha256: data['provider_mirror_config_sha256'],
              provider_mirror_file_identity_sha256: data['provider_mirror_file_identity_sha256'],
              observation_fingerprint: fingerprint, target_digest: target,
              status: 'pending', attempt_count: 0
            )
            row.receipt
          end
        end
      rescue ActiveRecord::RecordNotUnique
        RepositoryLock.with_lock(data.fetch('repository_id'), wait_timeout: 5) do
          audit = checked_audit(data.fetch('run_id'), data.fetch('connection_id'),
                                data.fetch('repository_id'))
          winner = GitHostPushHeadApplication.find_by(run_id: audit.run_id)
          raise Refused unless winner && same_intent?(winner, audit, data) &&
                               same_target?(winner, audit, data)

          winner.receipt
        end
      rescue ArgumentError, TypeError
        raise Refused
      end

      def intent_digest(audit, data)
        digest('intent', [audit.run_id, audit.request_fingerprint, audit.git_host_connection_id,
                          audit.repository_id, audit.ref, audit.checkpoint_sha,
                          audit.binding_digest, audit.binding_config_sha256,
                          audit.mirror_config_sha256, audit.binding_file_identity_sha256,
                          audit.mirror_file_identity_sha256, data['deployment_id'],
                          data['generation'], data['policy_sha256'], data['provider_uid'],
                          *PROVENANCE_KEYS.map { |key| data[key] }])
      end

      def same_intent?(row, audit, data, require_run: true)
        (!require_run || row.run_id == audit.run_id) &&
          row.git_host_connection_id == audit.git_host_connection_id &&
          row.repository_id == audit.repository_id && row.ref == audit.ref &&
          row.checkpoint_sha == audit.checkpoint_sha &&
          row.policy_deployment_id == data['deployment_id'] &&
          row.policy_generation == data['generation'] &&
          row.policy_sha256 == data['policy_sha256'] &&
          row.provider_uid == data['provider_uid'] &&
          row.observed_head_sha == data['observed_head_sha'] &&
          row.provider_observed_at.utc.iso8601 == data['provider_observed_at'] &&
          PROVENANCE_KEYS.all? { |key| row.public_send(key) == data[key] } &&
          row.intent_digest == intent_digest(audit, data) &&
          row.observation_fingerprint == digest(
            'observation', [row.intent_digest, row.observed_head_sha,
                            row.provider_observed_at.utc.iso8601(6)]
          )
      end

      def same_target?(row, audit, data)
        row.run_id == audit.run_id &&
          row.git_host_connection_id == audit.git_host_connection_id &&
          row.repository_id == audit.repository_id && row.ref == audit.ref &&
          row.checkpoint_sha == audit.checkpoint_sha &&
          row.observed_head_sha == data['observed_head_sha'] &&
          row.binding_digest == audit.binding_digest &&
          row.policy_deployment_id == data['deployment_id'] &&
          row.policy_generation == data['generation'] &&
          row.policy_sha256 == data['policy_sha256']
      end

      def target(application_id)
        raise Refused unless guards_installed?

        raise Refused unless valid_id?(application_id)

        row = GitHostPushHeadApplication.find_by(id: application_id)
        raise Refused unless row

        RepositoryLock.with_lock(row.repository_id, wait_timeout: 5) do
          Repository.transaction do
            row.reload.lock!
            raise Refused unless row.status == 'pending'

            operator = root_policy
            rails_policy = GitHostPushHeadApplyPolicy.find_by(git_host_connection_id: row.git_host_connection_id)
            policy_matches = rails_policy&.enabled? &&
                             operator[:connection_ids].include?(row.git_host_connection_id) &&
                             operator[:deployment_id] == row.policy_deployment_id &&
                             operator[:generation] == row.policy_generation &&
                             operator[:sha256] == row.policy_sha256 &&
                             rails_policy.deployment_id == row.policy_deployment_id &&
                             rails_policy.generation == row.policy_generation &&
                             rails_policy.policy_sha256 == row.policy_sha256
            next block_application_target!(row, 'policy_changed') unless policy_matches

            repository = Repository.lock.find_by(id: row.repository_id)
            connection = GitHostConnection.lock.find_by(id: row.git_host_connection_id)
            next block_application_target!(row, 'preimport_drift') unless current_binding?(row, repository, connection) &&
                                                                       repository.git_host_checkpoint_ref == row.ref &&
                                                                       repository.git_host_checkpoint_sha == row.checkpoint_sha
            raise Refused if GitHostDelivery.where(git_host_connection_id: connection.id,
                                                   sync_status: %w[pending failed]).exists?

            verify_local_mirror!(MirrorRegistry.new.validate_repository!(repository), row)
            {status: 'ready', application_id: row.id, connection_id: connection.id,
             repository_id: repository.id, ref: row.ref, checkpoint_sha: row.checkpoint_sha,
             observed_head_sha: row.observed_head_sha, target_digest: row.target_digest,
             policy_deployment_id: row.policy_deployment_id,
             policy_generation: row.policy_generation, policy_sha256: row.policy_sha256}
          end
        end
      end

      def block_application_target!(row, code)
        attempts = [row.attempt_count + 1, GitHostPushHeadApplication::MAX_ATTEMPTS].min
        row.update!(attempt_count: attempts, last_error_code: code, status: 'blocked')
        {status: 'blocked', application_id: row.id}
      end

      def active_policy?(row)
        policy = GitHostPushHeadApplyPolicy.find_by(git_host_connection_id: row.git_host_connection_id)
        operator = root_policy
        policy&.enabled? && operator[:connection_ids].include?(row.git_host_connection_id) &&
          operator[:deployment_id] == row.policy_deployment_id &&
          operator[:generation] == row.policy_generation &&
          operator[:sha256] == row.policy_sha256 &&
          policy.deployment_id == row.policy_deployment_id &&
          policy.generation == row.policy_generation && policy.policy_sha256 == row.policy_sha256
      rescue Refused
        false
      end

      def current_binding?(row, repository, connection)
        connection && repository.is_a?(Repository::Git) &&
          connection.repository_id == repository.id &&
          connection.project_id == repository.project_id &&
          connection.active? && connection.sync_enabled? &&
          connection.project&.active? && connection.project.module_enabled?('repository') &&
          repository.git_host_reference_only? &&
          GitHostConnection.active.where(repository_id: repository.id, sync_enabled: true).count == 1 &&
          DbIdentity.sha256(connection) == row.binding_digest
      rescue DbIdentity::InvalidIdentity
        false
      end

      def local_git_output(mirror, *)
        git = File.lstat(GIT_PATH)
        raise Refused unless git.file? && git.uid.zero? && (git.mode & 0o022).zero?

        reader, writer = IO.pipe
        child = nil
        reaped = false
        output = +''
        deadline = Process.clock_gettime(Process::CLOCK_MONOTONIC) + 5
        begin
          child = Process.spawn(GIT_ENV, GIT_PATH, "--git-dir=#{mirror}", *,
                                in: File::NULL, out: writer, err: File::NULL,
                                pgroup: true, unsetenv_others: true, close_others: true)
          writer.close
          loop do
            raise Refused if Process.clock_gettime(Process::CLOCK_MONOTONIC) >= deadline

            ready = reader.wait_readable(0.05)
            next unless ready

            chunk = reader.read_nonblock(129 - output.bytesize, exception: false)
            next if chunk == :wait_readable
            break if chunk.nil?

            output << chunk
            raise Refused if output.bytesize > 128
          end
          loop do
            waited, status = Process.waitpid2(child, Process::WNOHANG)
            if waited
              reaped = true
              raise Refused unless status.success?

              break
            end
            raise Refused if Process.clock_gettime(Process::CLOCK_MONOTONIC) >= deadline

            sleep 0.01
          end
          output
        rescue SystemCallError, IOError, ArgumentError
          raise Refused
        ensure
          if child && !reaped
            begin
              Process.kill('KILL', -child)
            rescue Errno::ESRCH
              nil
            end
            begin
              Process.waitpid(child)
            rescue Errno::ECHILD
              nil
            end
          end
          reader.close unless reader.closed?
          writer.close unless writer.closed?
        end
      end

      def verify_local_mirror!(mirror, row)
        raise Refused unless local_git_output(mirror, 'for-each-ref', '--count=2',
                                             '--format=%(refname)', 'refs/heads') == "#{row.ref}\n"
        raise Refused unless local_git_output(mirror, 'rev-parse', '--verify',
                                             '--end-of-options', "#{row.ref}^{commit}") ==
                             "#{row.observed_head_sha}\n"
        raise Refused unless local_git_output(mirror, 'merge-base', '--is-ancestor',
                                             row.checkpoint_sha, row.observed_head_sha).empty?
      end

      def import(application_id, expected_checkpoint_sha)
        raise Refused unless guards_installed?

        raise Refused unless valid_id?(application_id) && SHA1.match?(expected_checkpoint_sha.to_s)

        row = GitHostPushHeadApplication.find_by(id: application_id)
        raise Refused unless row

        RepositoryLock.with_lock(row.repository_id, wait_timeout: 5) do
          status = Repository.transaction do
            row.reload.lock!
            next 'completed' if row.status == 'completed'
            raise Refused unless row.status == 'pending' && row.checkpoint_sha == expected_checkpoint_sha &&
                                 active_policy?(row)

            repository = Repository.lock.find_by(id: row.repository_id)
            connection = GitHostConnection.lock.find_by(id: row.git_host_connection_id)
            raise Refused unless current_binding?(row, repository, connection) &&
                                 repository.git_host_checkpoint_ref == row.ref &&
                                 repository.git_host_checkpoint_sha == row.checkpoint_sha &&
                                 !GitHostDelivery.where(git_host_connection_id: connection.id,
                                                        sync_status: %w[pending failed]).exists?

            verify_local_mirror!(MirrorRegistry.new.validate_repository!(repository), row)
            repository.fetch_changesets(max_new_revisions: Repository::Git::MAX_SYNC_REVISIONS,
                                        registry: MirrorRegistry.new)
            verify_local_mirror!(MirrorRegistry.new.validate_repository!(repository), row)
            raise ActiveRecord::Rollback unless Changeset.exists?(repository_id: repository.id,
                                                                   scmid: row.observed_head_sha)

            repository.update_columns(git_host_checkpoint_ref: row.ref,
                                      git_host_checkpoint_sha: row.observed_head_sha)
            row.update!(status: 'completed', processed_at: Time.current,
                        last_error_code: nil)
            'completed'
          end
          {status: status || 'pending', application_id: application_id}
        end
      end

      def fail_application(application_id, code)
        raise Refused unless guards_installed?

        raise Refused unless valid_id?(application_id) && ERROR_CODES.include?(code)

        row = GitHostPushHeadApplication.find_by(id: application_id)
        raise Refused unless row

        RepositoryLock.with_lock(row.repository_id, wait_timeout: 5) do
          row.with_lock do
            if row.status == 'pending'
              attempts = [row.attempt_count + 1, GitHostPushHeadApplication::MAX_ATTEMPTS].min
              status = if %w[policy_changed preimport_drift].include?(code) ||
                          (code == 'preimport_retryable' && attempts == GitHostPushHeadApplication::MAX_ATTEMPTS)
                         'blocked'
                       elsif attempts == GitHostPushHeadApplication::MAX_ATTEMPTS
                         'failed'
                       else
                         'pending'
                       end
              row.update!(attempt_count: attempts, last_error_code: code, status: status)
            end
            {status: row.status, application_id: row.id}
          end
        end
      end
    end
  end
end
