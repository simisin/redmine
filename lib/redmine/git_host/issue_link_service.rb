# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'digest'
require 'json'
require 'redmine/git_host/change_request_readback_bridge'
require 'redmine/git_host/db_identity'
require 'redmine/git_host/repository_lock'

module Redmine
  module GitHost
    module IssueLinkService
      MAX_ID = (2**63) - 1
      MAX_LINKS = 20
      MAX_COMMANDS = 100_000
      FRESH_SECONDS = 600
      FUTURE_SKEW_SECONDS = 30
      FILE_LOCK_SECONDS = 0.5

      class Refused < StandardError
        attr_reader :status, :code

        def initialize(status, code)
          @status = status
          @code = code
          super(code)
        end
      end

      module_function

      def command(project_id:, issue_id:, actor_id:, attributes:)
        validate_command!(project_id, issue_id, actor_id, attributes)
        connection_id = attributes.fetch('connection_id')
        candidate = GitHostConnection.find_by(id: connection_id)
        repository_id = candidate&.repository_id
        refuse!(:not_found, 'not_found') unless valid_id?(repository_id) &&
                                               candidate.project_id == project_id &&
                                               candidate.repository&.project_id == project_id

        RepositoryLock.with_lock(repository_id, wait_timeout: FILE_LOCK_SECONDS) do
          with_sqlite_timeout(1000) do
            Repository.transaction do
              repository = locked(Repository).find_by(id: repository_id)
              connection = locked(GitHostConnection).find_by(id: connection_id)
              issue = locked(Issue).find_by(id: issue_id)
              project = Project.find_by(id: project_id)
              actor = User.find_by(id: actor_id)
              visible_issue!(project, issue, actor)
              refuse!(:not_found, 'not_found') unless repository.is_a?(Repository::Git) &&
                                                       connection&.project_id == project.id &&
                                                       connection.repository_id == repository.id &&
                                                       repository.project_id == project.id
              authorize!(project, issue, actor, write: true)

              link = locked(GitHostChangeRequestIssueLink).find_by(
                git_host_connection_id: connection_id, number: attributes['number'], issue_id: issue.id
              )
              refuse!(:conflict, 'refresh_required') if link && link.project_id != project.id
              key = attributes.fetch('command_id')
              digest = command_digest(project.id, issue.id, actor.id, attributes)
              recorded = locked(GitHostChangeRequestIssueLinkCommand).find_by(project_id: project.id, command_id: key)
              current_digest = db_digest(connection)
              if recorded
                refuse!(:conflict, 'command_conflict') unless recorded.actor_id == actor.id &&
                                                               recorded.git_host_connection_id == connection.id &&
                                                               recorded.payload_sha256 == digest &&
                                                               link && recorded.git_host_change_request_issue_link_id == link.id
                refuse!(:conflict, 'refresh_required') if recorded.result_active &&
                                                         recorded.result_version <= link.last_move_version
                refuse!(:conflict, 'refresh_required') if recorded.result_active &&
                                                         (!connection.active? || current_digest != link.db_identity_sha256)
                next receipt(recorded.result_active, recorded.result_version, replayed: true)
              end

              refuse!(:conflict, 'capacity_reached') if connection.issue_link_commands.count >= MAX_COMMANDS
              current_version = link&.version || 0
              refuse!(:conflict, 'version_conflict') unless attributes['expected_version'] == current_version
              requested_active = attributes.fetch('active')
              if requested_active
                refuse!(:conflict, 'refresh_required') unless current_digest &&
                                                          ChangeRequestReadbackBridge.bound?(connection)
                refuse!(:conflict, 'refresh_required') if link&.active? &&
                                                         link.db_identity_sha256 != current_digest
                unless link&.active?
                  refuse!(:conflict, 'capacity_reached') if !link &&
                                                             GitHostChangeRequestIssueLink.where(issue_id: issue.id, project_id: project.id).count >= MAX_LINKS
                  eligible_snapshot!(connection, attributes['number'], current_digest)
                  next_version = current_version + 1
                  refuse!(:conflict, 'version_conflict') if next_version > MAX_ID
                  if link
                    link.update!(active: true, version: next_version,
                                 db_identity_sha256: current_digest, last_actor_id: actor.id)
                  else
                    link = GitHostChangeRequestIssueLink.create!(
                      project: project, git_host_connection: connection, issue: issue,
                      number: attributes['number'], active: true, version: next_version,
                      db_identity_sha256: current_digest, last_actor_id: actor.id
                    )
                  end
                end
              else
                refuse!(:conflict, 'missing_link') unless link
                if link.active?
                  next_version = current_version + 1
                  refuse!(:conflict, 'version_conflict') if next_version > MAX_ID
                  link.update!(active: false, version: next_version, last_actor_id: actor.id)
                end
              end

              GitHostChangeRequestIssueLinkCommand.create!(
                project: project, git_host_connection: connection,
                git_host_change_request_issue_link: link, command_id: key,
                actor_id: actor.id, payload_sha256: digest,
                result_active: requested_active, result_version: link.version,
                recorded_at: Time.current
              )
              receipt(requested_active, link.version, replayed: false)
            end
          end
        end
      rescue RepositoryLock::UnsafeLock, ActiveRecord::LockWaitTimeout, ActiveRecord::Deadlocked
        refuse!(:service_unavailable, 'temporarily_unavailable')
      rescue ActiveRecord::RecordNotUnique, ActiveRecord::RecordInvalid
        refuse!(:conflict, 'refresh_required')
      rescue ActiveRecord::StatementInvalid => e
        raise unless busy_database_error?(e)

        refuse!(:service_unavailable, 'temporarily_unavailable')
      end

      def list(project_id:, issue_id:, actor_id:)
        result = with_sqlite_timeout(250) do
          ActiveRecord::Base.transaction do
            project = Project.find_by(id: project_id)
            issue = Issue.find_by(id: issue_id)
            actor = User.find_by(id: actor_id)
            authorize!(project, issue, actor, write: false)
            correction = actor.allowed_to?(:manage_issue_relations, project)
            links = GitHostChangeRequestIssueLink.where(issue_id: issue.id, project_id: project.id)
              .order(:git_host_connection_id, :number, :id).limit(MAX_LINKS + 1).to_a
            refuse!(:conflict, 'refresh_required') if links.length > MAX_LINKS

            rows = links.map do |link|
              connection = GitHostConnection.includes(:repository, :project).find_by(id: link.git_host_connection_id)
              refuse!(:conflict, 'refresh_required') unless connection && link.project_id == project.id &&
                                                             connection.project_id == project.id

              digest = db_digest(connection)
              bound = ChangeRequestReadbackBridge.bound?(connection)
              visible = link.active? && bound && digest == link.db_identity_sha256
              unknown_snapshot = snapshot_unknown?(link.number) if visible
              payload = if visible
                          active_payload(link, connection, digest)
                        elsif correction
                          correction_payload(link, connection)
                        end
              {
                link_id: link.id, version: link.version, active: link.active,
                connection_id: connection.id, repository_id: connection.repository_id,
                number: link.number, digest: digest, bound: bound,
                projected: visible, unknown_snapshot: unknown_snapshot, payload: payload
              }
            end
            {rows: rows, payload: rows.filter_map { |row| row[:payload] }, correction: correction}
          end
        end

        project = Project.find_by(id: project_id)
        issue = Issue.find_by(id: issue_id)
        actor = User.find_by(id: actor_id)
        authorize!(project, issue, actor, write: false)
        correction = actor.allowed_to?(:manage_issue_relations, project)
        refuse!(:conflict, 'refresh_required') unless correction == result[:correction]
        result[:rows].each do |row|
          link = GitHostChangeRequestIssueLink.find_by(id: row[:link_id])
          connection = GitHostConnection.includes(:repository, :project).find_by(id: row[:connection_id])
          refuse!(:conflict, 'refresh_required') unless link && connection &&
                                                         link.issue_id == issue.id && link.project_id == project.id &&
                                                         link.version == row[:version] && link.active == row[:active] &&
                                                         connection.project_id == project.id &&
                                                         connection.repository_id == row[:repository_id] &&
                                                         db_digest(connection) == row[:digest] &&
                                                         ChangeRequestReadbackBridge.bound?(connection) == row[:bound]
          refuse!(:conflict, 'refresh_required') if row[:projected] &&
                                                   snapshot_unknown?(row[:number]) != row[:unknown_snapshot]
        end
        {links: result[:payload], authoritative: false}
      rescue ActiveRecord::StatementInvalid => e
        raise unless busy_database_error?(e)

        refuse!(:service_unavailable, 'temporarily_unavailable')
      end

      def valid_id?(value)
        value.is_a?(Integer) && value.positive? && value <= MAX_ID
      end

      def validate_command!(project_id, issue_id, actor_id, attributes)
        refuse!(:bad_request, 'invalid_request') unless [project_id, issue_id, actor_id].all? { |value| valid_id?(value) } &&
                                                    attributes.is_a?(Hash) &&
                                                    attributes.keys.sort == %w[active command_id connection_id expected_version number]
        refuse!(:bad_request, 'invalid_request') unless valid_id?(attributes['connection_id']) &&
                                                    valid_id?(attributes['number']) &&
                                                    attributes['expected_version'].is_a?(Integer) &&
                                                    attributes['expected_version'].between?(0, MAX_ID) &&
                                                    [true, false].include?(attributes['active']) &&
                                                    attributes['command_id'].is_a?(String) &&
                                                    GitHostChangeRequestIssueLinkCommand::UUID_V4.match?(attributes['command_id'])
      end

      def authorize!(project, issue, actor, write:)
        visible_issue!(project, issue, actor)
        refuse!(:forbidden, 'forbidden') unless actor.allowed_to?(:view_changesets, project)
        refuse!(:forbidden, 'forbidden') if write && !actor.allowed_to?(:manage_issue_relations, project)
      end

      def visible_issue!(project, issue, actor)
        refuse!(:not_found, 'not_found') unless project&.active? &&
                                               project.module_enabled?('issue_tracking') &&
                                               project.module_enabled?('repository') &&
                                               issue&.project_id == project.id && actor&.active? &&
                                               issue.visible?(actor)
      end

      def locked(model)
        if ActiveRecord::Base.connection.adapter_name.match?(/mysql|postgres|trilogy/i)
          model.lock('FOR UPDATE NOWAIT')
        else
          model.lock
        end
      end

      def db_digest(connection)
        DbIdentity.sha256(connection)
      rescue DbIdentity::InvalidIdentity
        nil
      end

      def eligible_snapshot!(connection, number, digest)
        events = GitHostChangeRequestEvent.where(git_host_connection_id: connection.id, number: number)
        refuse!(:conflict, 'snapshot_required') unless events.exists?

        snapshot = latest_snapshot(connection.id, number)
        run = snapshot&.provider_snapshot_run
        now = Time.current
        refuse!(:conflict, 'snapshot_required') unless run && run.repository_id == connection.repository_id &&
                                                         run.db_identity_sha256 == digest &&
                                                         snapshot.journal_status == 'observed' &&
                                                         snapshot.fetched_at.between?(now - FRESH_SECONDS, now + FUTURE_SKEW_SECONDS)
        refuse!(:conflict, 'snapshot_required') if later_event?(events, snapshot.fetched_at)

        snapshot
      end

      def latest_snapshot(connection_id, number)
        return if snapshot_unknown?(number)

        snapshot = GitHostChangeRequestProviderSnapshot
          .where(git_host_connection_id: connection_id, number: number)
          .order(fetched_at: :desc, provider_snapshot_run_id: :desc).first
        return unless snapshot && snapshot.provider_snapshot_run.git_host_connection_id == connection_id

        snapshot
      end

      def later_event?(events, fetched_at)
        events.where(latest_signal_at: nil).exists? ||
          events.where('latest_signal_at > ?', fetched_at).exists?
      end

      def snapshot_unknown?(number)
        GitHostChangeRequestProviderSnapshot.where(git_host_connection_id: nil, number: number).exists?
      end

      def active_payload(link, connection, digest)
        payload = {
          connection_id: connection.id, provider: connection.provider, number: link.number,
          active: true, version: link.version, last_provider_state: nil,
          fetched_at: nil, comparison: nil, observation_status: 'unavailable', authoritative: false
        }
        snapshot = latest_snapshot(connection.id, link.number)
        return payload unless snapshot && snapshot.provider_snapshot_run.db_identity_sha256 == digest &&
                              snapshot.provider_snapshot_run.repository_id == connection.repository_id

        payload[:last_provider_state] = snapshot.provider_state
        payload[:fetched_at] = snapshot.fetched_at.utc.iso8601(6)
        payload[:comparison] = snapshot.comparison
        events = GitHostChangeRequestEvent.where(git_host_connection_id: connection.id, number: link.number)
        now = Time.current
        payload[:observation_status] = if snapshot.journal_status != 'observed'
                                         'indeterminate'
                                       elsif later_event?(events, snapshot.fetched_at) || snapshot.comparison == 'different'
                                         'needs_refresh'
                                       elsif !snapshot.fetched_at.between?(now - FRESH_SECONDS, now + FUTURE_SKEW_SECONDS)
                                         'stale'
                                       else
                                         'recent'
                                       end
        payload
      end

      def correction_payload(link, connection)
        {
          connection_id: connection.id, number: link.number,
          active: link.active, version: link.version, correction_required: true, authoritative: false
        }
      end

      def command_digest(project_id, issue_id, actor_id, attributes)
        values = [
          project_id, issue_id, actor_id, attributes['connection_id'], attributes['number'],
          attributes['active'], attributes['expected_version'], attributes['command_id']
        ]
        Digest::SHA256.hexdigest(JSON.generate(['redmine-git-host-issue-link-command-v1', values]))
      end

      def receipt(active, version, replayed:)
        {active: active, version: version, replayed: replayed, authoritative: false}
      end

      def with_sqlite_timeout(milliseconds)
        connection = ActiveRecord::Base.connection
        return yield unless connection.adapter_name.match?(/sqlite/i)

        previous = connection.select_value('PRAGMA busy_timeout').to_i
        connection.execute("PRAGMA busy_timeout = #{milliseconds}")
        yield
      ensure
        connection&.execute("PRAGMA busy_timeout = #{previous}") if previous
      end

      def busy_database_error?(error)
        cause = error.cause
        return false unless cause
        return true if cause.class.name.match?(/BusyException|LockNotAvailable|LockWaitTimeout|Deadlock/i)
        return false unless cause.class.name.start_with?('Trilogy::', 'Mysql2::')

        (cause.respond_to?(:error_code) && cause.error_code == 3572) ||
          (cause.respond_to?(:errno) && cause.errno == 3572)
      end

      def refuse!(status, code)
        raise Refused.new(status, code)
      end
    end
  end
end
