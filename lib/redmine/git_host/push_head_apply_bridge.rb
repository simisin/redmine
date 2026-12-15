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
      RECONCILIATION_TICKETS = '/etc/redmine/git-host-push-head-apply/reconciliation-tickets'
      RECONCILIATION_PROOFS = '/var/lib/redmine-git-host-push-head-apply/reconciliation-proofs'
      RECONCILIATION_TICKET_KEYS = %w[application_id attempt_count expires_at fresh_audit_run_id
                                      issued_at last_error_code operator_id reason run_id status
                                      target_digest ticket_id version].freeze
      RECONCILIATION_COMMIT_KEYS = %w[application_id archive_id archive_sha256 fresh_audit_id
                                      observation_output_sha256 observed proof_fingerprint
                                      proof_record_sha256 proof_run_id provider_gid provider_uid
                                      ticket_id].freeze
      RECONCILIATION_OBSERVATION_KEYS = %w[authoritative binding_semantic checked_at connection_id
                                           mirror_semantic persisted provider provider_binding_config_sha256
                                           provider_binding_file_identity_sha256
                                           provider_binding_metadata_sha256 provider_head_sha
                                           provider_mirror_config_sha256
                                           provider_mirror_file_identity_sha256
                                           provider_mirror_metadata_sha256 provider_token_metadata_sha256
                                           ref repository_id source].freeze
      ARCHIVE_ID = /\A([0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12})-([0-9a-f]{32})\z/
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
         sha256: Digest::SHA256.hexdigest(raw), bindings: data['bindings']}
      rescue SystemCallError, JSON::ParserError, ArgumentError, TypeError
        raise Refused
      end

      def root_reconciliation_file(directory, basename, mode, max_bytes, expected_gid: nil)
        raise Refused unless basename.is_a?(String) && basename.ascii_only? &&
                             basename.match?(/\A[a-z0-9-]+\.json\z/)

        path = "#{directory}/#{basename}"
        cursor = ''
        File.expand_path(directory).split('/').reject(&:empty?).each do |part|
          cursor = "#{cursor}/#{part}"
          info = File.lstat(cursor)
          raise Refused unless info.directory? && info.uid.zero? &&
                               (info.mode & 0o022).zero? && File.realpath(cursor) == cursor
        end
        parent = File.lstat(directory)
        raise Refused unless (parent.mode & 0o777) == (mode == 0o644 ? 0o755 : 0o750) &&
                             (expected_gid.nil? ? parent.gid.zero? : parent.gid == expected_gid)

        before = File.lstat(path)
        raise Refused unless before.file? && before.uid.zero? && before.nlink == 1 &&
                             (before.mode & 0o777) == mode &&
                             (expected_gid.nil? ? before.gid.zero? : before.gid == expected_gid) &&
                             before.size.between?(1, max_bytes)

        raw = File.open(path, File::RDONLY | File::NOFOLLOW | File::NONBLOCK) do |source|
          held = source.stat
          raise Refused unless [held.dev, held.ino, held.size, held.mtime, held.ctime] ==
                               [before.dev, before.ino, before.size, before.mtime, before.ctime]

          bytes = source.read(max_bytes + 1)
          final = source.stat
          raise Refused unless bytes.bytesize == held.size &&
                               [final.dev, final.ino, final.size, final.mtime, final.ctime] ==
                               [held.dev, held.ino, held.size, held.mtime, held.ctime]

          bytes
        end
        after = File.lstat(path)
        raise Refused unless [after.dev, after.ino, after.size, after.mtime, after.ctime] ==
                             [before.dev, before.ino, before.size, before.mtime, before.ctime]

        raw
      rescue SystemCallError, ArgumentError, IOError
        raise Refused
      end

      def reconciliation_ticket(ticket_id, application_id, allow_expired: false)
        raise Refused unless UUID4.match?(ticket_id.to_s) && valid_id?(application_id)

        raw = root_reconciliation_file(RECONCILIATION_TICKETS, "#{ticket_id}.json", 0o644, 2048)
        data = JSON.parse(raw, max_nesting: 4)
        strings_valid = %w[ticket_id run_id target_digest last_error_code fresh_audit_run_id
                           reason operator_id issued_at expires_at status].all? do |key|
          data.is_a?(Hash) && data[key].instance_of?(String)
        end
        raise Refused unless data.is_a?(Hash) && data.keys.sort == RECONCILIATION_TICKET_KEYS &&
                             raw.ascii_only? && raw == policy_canonical_json(data) &&
                             strings_valid &&
                             data['version'].instance_of?(Integer) && data['version'] == 1 &&
                             data['ticket_id'] == ticket_id && data['application_id'].instance_of?(Integer) &&
                             data['application_id'] == application_id && data['status'] == 'blocked' &&
                             UUID4.match?(data['run_id'].to_s) &&
                             UUID4.match?(data['fresh_audit_run_id'].to_s) &&
                             data['run_id'] != data['fresh_audit_run_id'] &&
                             SHA256.match?(data['target_digest'].to_s) &&
                             data['attempt_count'].instance_of?(Integer) &&
                             data['attempt_count'].between?(1, GitHostPushHeadApplication::MAX_ATTEMPTS) &&
                             GitHostPushHeadApplicationReconciliation::REASONS[data['last_error_code']] == data['reason'] &&
                             (data['last_error_code'] != 'preimport_retryable' ||
                              data['attempt_count'] == GitHostPushHeadApplication::MAX_ATTEMPTS) &&
                             GitHostPushHeadApplicationReconciliation::OPERATOR_ID.match?(data['operator_id'].to_s)

        issued = Time.iso8601(data['issued_at']).utc
        expires = Time.iso8601(data['expires_at']).utc
        now = db_utc_now
        raise Refused unless issued.iso8601 == data['issued_at'] &&
                             expires.iso8601 == data['expires_at'] &&
                             expires > issued && expires <= issued + 120.seconds &&
                             issued <= now + 5.seconds && (allow_expired || expires > now)

        [data, Digest::SHA256.hexdigest(raw), expires]
      rescue JSON::ParserError, ArgumentError, TypeError
        raise Refused
      end

      def reconciliation_archive(archive_id, archive_sha256, ticket_id, application_id,
                                 proof_run_id, proof_fingerprint, proof_record_sha256,
                                 observation_output_sha256, provider_uid, provider_gid,
                                 observed)
        raise Refused unless ARCHIVE_ID.match?(archive_id.to_s) &&
                             archive_id.start_with?("#{proof_run_id}-") &&
                             UUID4.match?(proof_run_id.to_s) &&
                             [archive_sha256, proof_fingerprint, proof_record_sha256,
                              observation_output_sha256].all? { |hash| SHA256.match?(hash.to_s) }

        raw = root_reconciliation_file(RECONCILIATION_PROOFS, "#{archive_id}.json",
                                       0o640, 4096, expected_gid: Process.gid)
        archive = JSON.parse(raw, max_nesting: 5)
        raise Refused unless archive.is_a?(Hash) &&
                             archive.keys.sort == %w[application_id archive_sha256 attestation
                                                     proof_nonce proof_run_id ticket_id version] &&
                             archive['version'].instance_of?(Integer) && archive['version'] == 1 &&
                             archive['ticket_id'] == ticket_id &&
                             archive['application_id'].instance_of?(Integer) &&
                             archive['application_id'] == application_id &&
                             archive['proof_run_id'] == proof_run_id &&
                             archive['proof_nonce'] == ARCHIVE_ID.match(archive_id)[2] &&
                             archive['archive_sha256'] == archive_sha256 &&
                             raw == "#{policy_canonical_json(archive)}\n"

        body = archive.except('archive_sha256')
        raise Refused unless Digest::SHA256.hexdigest(policy_canonical_json(body)) == archive_sha256

        proof = archive['attestation']
        raise Refused unless proof.is_a?(Hash) &&
                             proof.keys.sort == %w[boot_id broker_instance cgroup_dev cgroup_inode
                                                   cgroup_path child_pid exit_code fingerprint
                                                   launcher_instance nonce output_sha256 pidfd_inode
                                                   record_sha256 run_id state target_gid target_uid] &&
                             proof['state'] == 'reaped' && proof['exit_code'].instance_of?(Integer) &&
                             proof['exit_code'].zero? && proof['run_id'] == proof_run_id &&
                             proof['nonce'] == archive['proof_nonce'] &&
                             proof['fingerprint'] == proof_fingerprint &&
                             proof['record_sha256'] == proof_record_sha256 &&
                             proof['output_sha256'] == observation_output_sha256 &&
                             proof['target_uid'].instance_of?(Integer) &&
                             proof['target_uid'] == provider_uid &&
                             proof['target_gid'].instance_of?(Integer) &&
                             proof['target_gid'] == provider_gid &&
                             proof['cgroup_path'] ==
                               "/sys/fs/cgroup/redmine-git-host-rails-launcher/#{archive_id}" &&
                             Digest::SHA256.hexdigest(policy_canonical_json(proof.except('record_sha256'))) ==
                               proof_record_sha256 &&
                             (observed.nil? ||
                              observed.is_a?(Hash) &&
                                Digest::SHA256.hexdigest("#{policy_canonical_json(observed)}\n") ==
                                  observation_output_sha256)

        proof
      rescue JSON::ParserError, ArgumentError, TypeError
        raise Refused
      end

      def reconciliation_guards_installed?
        return false unless guards_installed?

        db = ActiveRecord::Base.connection
        table = 'git_host_push_head_application_reconciliations'
        query = case db.adapter_name
                when 'SQLite'
                  "SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = '#{table}'"
                when 'PostgreSQL'
                  "SELECT tgname FROM pg_trigger WHERE tgrelid = '#{table}'::regclass AND NOT tgisinternal"
                when 'Mysql2', 'Trilogy'
                  "SELECT TRIGGER_NAME FROM information_schema.TRIGGERS WHERE " \
                    "TRIGGER_SCHEMA = DATABASE() AND EVENT_OBJECT_TABLE = '#{table}'"
                else return false
                end
        names = db.select_values(query)
        %w[git_host_reconciliation_no_update git_host_reconciliation_no_delete].all? do |name|
          names.include?(name)
        end
      rescue ActiveRecord::StatementInvalid
        false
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

      def reconcile_receipt(ticket_id, application_id)
        raise Refused unless reconciliation_guards_installed?

        ticket, ticket_sha256, = reconciliation_ticket(ticket_id, application_id,
                                                        allow_expired: true)
        recorded = GitHostPushHeadApplicationReconciliation.find_by(ticket_id: ticket_id)
        if recorded
          raise Refused unless recorded.application_id == application_id &&
                               recorded.ticket_sha256 == ticket_sha256 &&
                               recorded.application.run_id == ticket['run_id'] &&
                               recorded.application.target_digest == ticket['target_digest']

          reconciliation_window(recorded.application)

          {status: 'already_recorded', ticket_id: ticket_id,
           application_id: application_id, reconciliation_id: recorded.id,
           valid_until: recorded.valid_until.utc.iso8601}
        else
          {status: 'absent', ticket_id: ticket_id, application_id: application_id}
        end
      end

      def reconcile_preflight(ticket_id, application_id)
        raise Refused unless reconciliation_guards_installed?

        ticket, = reconciliation_ticket(ticket_id, application_id)
        row = GitHostPushHeadApplication.find_by(id: application_id)
        raise Refused unless row

        snapshot = preflight(ticket['fresh_audit_run_id'], row.git_host_connection_id,
                             row.repository_id)
        raise Refused unless snapshot[:status] == 'ready'

        RepositoryLock.with_lock(row.repository_id, wait_timeout: 5) do
          row.reload.lock!
          original = checked_audit(row.run_id, row.git_host_connection_id, row.repository_id)
          raise Refused unless row.status == 'blocked' && row.processed_at.nil? &&
                               row.run_id == ticket['run_id'] &&
                               row.target_digest == ticket['target_digest'] &&
                               row.last_error_code == ticket['last_error_code'] &&
                               row.attempt_count == ticket['attempt_count'] &&
                               same_intent?(row, original, row_intent(row)) &&
                               !GitHostPushHeadApplicationReconciliation.exists?(ticket_id: ticket_id) &&
                               active_policy?(row)

          prior_window = reconciliation_window(row)
          raise Refused if row.last_error_code == 'reconciliation_expired' &&
                           prior_window != :expired

          fresh = checked_audit(ticket['fresh_audit_run_id'], row.git_host_connection_id,
                                row.repository_id)
          raise Refused unless fresh.id != original.id &&
                               !GitHostPushHeadApplication.exists?(run_id: fresh.run_id) &&
                               !GitHostPushHeadApplicationReconciliation.exists?(fresh_audit_id: fresh.id) &&
                               fresh.provider_head_sha == row.observed_head_sha &&
                               fresh.binding_digest == row.binding_digest &&
                               fresh.ref == row.ref && fresh.checkpoint_sha == row.checkpoint_sha

          snapshot.except(:run_id).merge(ticket_id: ticket_id, application_id: application_id,
                                         fresh_audit_id: fresh.id)
        end
      end

      def reconcile_commit(data)
        raise Refused unless reconciliation_guards_installed? && data.is_a?(Hash) &&
                             data.keys.sort == RECONCILIATION_COMMIT_KEYS

        valid_identity = %w[application_id fresh_audit_id provider_uid provider_gid].all? do |key|
          data[key].instance_of?(Integer) && valid_id?(data[key])
        end
        raise Refused unless UUID4.match?(data['ticket_id'].to_s) &&
                             UUID4.match?(data['proof_run_id'].to_s) && valid_identity &&
                             [data['provider_uid'], data['provider_gid']].all? { |id| id < 2**31 } &&
                             %w[archive_sha256 observation_output_sha256 proof_fingerprint
                                proof_record_sha256].all? { |key| SHA256.match?(data[key].to_s) }

        application_id = data['application_id']
        ticket, ticket_sha256, ticket_expires = reconciliation_ticket(data['ticket_id'], application_id)
        observed = data['observed']
        raise Refused unless observed.is_a?(Hash) &&
                             observed.keys.sort == RECONCILIATION_OBSERVATION_KEYS &&
                             observed['source'] == 'provider_api' &&
                             observed['authoritative'] == false && observed['persisted'] == false &&
                             SHA1.match?(observed['provider_head_sha'].to_s) &&
                             REF.match?(observed['ref'].to_s) &&
                             observed['binding_semantic'].is_a?(Hash) &&
                             observed['mirror_semantic'].is_a?(Hash)

        observed_at = Time.iso8601(observed['checked_at']).utc
        raise Refused unless observed_at.iso8601 == observed['checked_at']

        row = GitHostPushHeadApplication.find_by(id: application_id)
        raise Refused unless row

        RepositoryLock.with_lock(row.repository_id, wait_timeout: 5) do
          Repository.transaction do
            row.reload.lock!
            now = db_utc_now
            raise Refused unless row.status == 'blocked' && row.processed_at.nil? &&
                                 row.run_id == ticket['run_id'] &&
                                 row.target_digest == ticket['target_digest'] &&
                                 row.last_error_code == ticket['last_error_code'] &&
                                 row.attempt_count == ticket['attempt_count'] &&
                                 ticket_expires > now &&
                                 !GitHostPushHeadApplicationReconciliation.exists?(ticket_id: ticket['ticket_id'])

            prior_window = reconciliation_window(row)
            raise Refused if row.last_error_code == 'reconciliation_expired' &&
                             prior_window != :expired

            original = checked_audit(row.run_id, row.git_host_connection_id, row.repository_id)
            fresh = checked_audit(ticket['fresh_audit_run_id'], row.git_host_connection_id,
                                  row.repository_id)
            raise Refused unless same_intent?(row, original, row_intent(row)) &&
                                 fresh.id == data['fresh_audit_id'] && fresh.id != original.id &&
                                 !GitHostPushHeadApplication.exists?(run_id: fresh.run_id) &&
                                 !GitHostPushHeadApplicationReconciliation.exists?(fresh_audit_id: fresh.id) &&
                                 fresh.provider == original.provider &&
                                 fresh.ref == row.ref && fresh.checkpoint_sha == row.checkpoint_sha &&
                                 fresh.provider_head_sha == row.observed_head_sha &&
                                 fresh.binding_digest == row.binding_digest &&
                                 fresh.deployment_id == row.policy_deployment_id &&
                                 fresh.policy_generation == row.policy_generation &&
                                 %w[binding_config_sha256 binding_file_identity_sha256
                                    mirror_config_sha256 mirror_file_identity_sha256].all? do |field|
                                   fresh.public_send(field) == original.public_send(field)
                                 end
            raise Refused unless fresh.checked_at && fresh.recorded_at &&
                                 fresh.checked_at <= now + 5.seconds &&
                                 fresh.checked_at >= now - 120.seconds &&
                                 fresh.recorded_at <= now + 5.seconds &&
                                 fresh.recorded_at >= now - 120.seconds &&
                                 observed_at <= now + 5.seconds &&
                                 observed_at >= now - 120.seconds &&
                                 observed_at >= fresh.checked_at

            repository = Repository.lock.find_by(id: row.repository_id)
            connection = GitHostConnection.lock.find_by(id: row.git_host_connection_id)
            rails_policy = GitHostPushHeadApplyPolicy.lock.find_by(
              git_host_connection_id: row.git_host_connection_id)
            operator = root_policy
            selected = operator[:bindings]&.find { |binding| binding['connection_id'] == row.git_host_connection_id }
            raise Refused unless current_binding?(row, repository, connection) &&
                                 rails_policy&.enabled? &&
                                 rails_policy.deployment_id == row.policy_deployment_id &&
                                 rails_policy.generation == row.policy_generation &&
                                 rails_policy.policy_sha256 == row.policy_sha256 &&
                                 operator[:connection_ids].include?(row.git_host_connection_id) &&
                                 operator[:deployment_id] == row.policy_deployment_id &&
                                 operator[:generation] == row.policy_generation &&
                                 operator[:sha256] == row.policy_sha256 &&
                                 operator[:provider_uid] == row.provider_uid &&
                                 data['provider_uid'] == row.provider_uid &&
                                 data['provider_gid'].positive? && selected &&
                                 selected['repository_id'] == row.repository_id &&
                                 selected['provider'] == connection.provider &&
                                 selected['ref'] == row.ref &&
                                 repository.git_host_checkpoint_ref == row.ref &&
                                 repository.git_host_checkpoint_sha == row.checkpoint_sha &&
                                 Changeset.exists?(repository_id: row.repository_id,
                                                   scmid: row.checkpoint_sha) &&
                                 !GitHostDelivery.where(git_host_connection_id: row.git_host_connection_id,
                                                        sync_status: %w[pending failed]).exists? &&
                                 !GitHostPushHeadApplication.where(git_host_connection_id: row.git_host_connection_id,
                                                                    status: %w[pending failed]).exists?

            binding = ChangeRequestReadbackBridge.sync_binding(connection.id, repository.id)
            raise Refused unless binding[:status] == 'ready' &&
                                 binding[:binding_sha256] == row.binding_digest &&
                                 binding[:work_present] == false &&
                                 binding[:checkpoint_ref] == row.ref &&
                                 binding[:checkpoint_sha] == row.checkpoint_sha &&
                                 observed['connection_id'].instance_of?(Integer) &&
                                 observed['connection_id'] == connection.id &&
                                 observed['repository_id'].instance_of?(Integer) &&
                                 observed['repository_id'] == repository.id &&
                                 observed['provider'] == connection.provider &&
                                 observed['ref'] == row.ref &&
                                 observed['provider_head_sha'] == row.observed_head_sha &&
                                 observed['provider_head_sha'] == fresh.provider_head_sha &&
                                 observed['binding_semantic'] == selected.slice(
                                   'connection_id', 'project_id', 'provider', 'provider_instance',
                                   'external_project_id', 'external_repository_id', 'repository_path') &&
                                 observed['mirror_semantic'] == selected.slice(
                                   'mirror', 'provider', 'remote', 'ref') &&
                                 observed['mirror_semantic']['mirror'] ==
                                   MirrorRegistry.new.validate_repository!(repository)

            %w[binding_config_sha256 binding_file_identity_sha256 mirror_config_sha256
               mirror_file_identity_sha256].each do |field|
              raise Refused unless observed["provider_#{field}"] == row.public_send("provider_#{field}")
            end
            %w[binding_config_sha256 mirror_config_sha256 binding_metadata_sha256
               mirror_metadata_sha256 token_metadata_sha256].each do |field|
              raise Refused unless observed["provider_#{field}"] == selected[field]
            end
            reconciliation_archive(data['archive_id'], data['archive_sha256'], ticket['ticket_id'],
                                   row.id, data['proof_run_id'], data['proof_fingerprint'],
                                   data['proof_record_sha256'], data['observation_output_sha256'],
                                   data['provider_uid'], data['provider_gid'], observed)
            verify_local_mirror!(MirrorRegistry.new.validate_repository!(repository), row)
            valid_until = [ticket_expires, fresh.checked_at + 120.seconds,
                           observed_at + 120.seconds].min
            raise Refused unless valid_until > now

            ledger = GitHostPushHeadApplicationReconciliation.create!(
              application_id: row.id, fresh_audit_id: fresh.id,
              ticket_id: ticket['ticket_id'], ticket_sha256: ticket_sha256,
              proof_run_id: data['proof_run_id'], proof_fingerprint: data['proof_fingerprint'],
              proof_record_sha256: data['proof_record_sha256'],
              archive_id: data['archive_id'], archive_sha256: data['archive_sha256'],
              observation_output_sha256: data['observation_output_sha256'],
              provider_observed_at: observed_at, observed_head_sha: observed['provider_head_sha'],
              provider_uid: data['provider_uid'], provider_gid: data['provider_gid'],
              binding_digest: row.binding_digest, reason_code: ticket['reason'],
              operator_id: ticket['operator_id'], prior_status: row.status,
              prior_error_code: row.last_error_code, prior_attempt_count: row.attempt_count,
              accepted_at: now, valid_until: valid_until,
              provider_binding_config_sha256: observed['provider_binding_config_sha256'],
              provider_binding_file_identity_sha256: observed['provider_binding_file_identity_sha256'],
              provider_mirror_config_sha256: observed['provider_mirror_config_sha256'],
              provider_mirror_file_identity_sha256: observed['provider_mirror_file_identity_sha256'],
              provider_binding_metadata_sha256: observed['provider_binding_metadata_sha256'],
              provider_mirror_metadata_sha256: observed['provider_mirror_metadata_sha256'],
              provider_token_metadata_sha256: observed['provider_token_metadata_sha256']
            )
            row.update!(status: 'pending', attempt_count: 0, last_error_code: nil)
            {status: 'reopened', application_id: row.id, reconciliation_id: ledger.id,
             valid_until: valid_until.utc.iso8601}
          end
        end
      rescue ActiveRecord::RecordNotUnique, ArgumentError, TypeError
        raise Refused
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

      def reconciliation_window(row)
        ledger = GitHostPushHeadApplicationReconciliation.where(application_id: row.id)
                                                          .order(id: :desc).first
        return :none unless ledger

        raise Refused unless reconciliation_guards_installed? &&
                             ledger.observed_head_sha == row.observed_head_sha &&
                             ledger.binding_digest == row.binding_digest &&
                             ledger.provider_uid == row.provider_uid

        reconciliation_archive(ledger.archive_id, ledger.archive_sha256, ledger.ticket_id,
                               row.id, ledger.proof_run_id, ledger.proof_fingerprint,
                               ledger.proof_record_sha256, ledger.observation_output_sha256,
                               ledger.provider_uid, ledger.provider_gid, nil)
        db_utc_now < ledger.valid_until ? :valid : :expired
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

            next block_application_target!(row, 'reconciliation_expired') if
              reconciliation_window(row) == :expired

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
            raise Refused unless reconciliation_window(row) != :expired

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
            raise Refused unless reconciliation_window(row) != :expired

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
              if reconciliation_window(row) == :expired
                return block_application_target!(row, 'reconciliation_expired')
              end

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
