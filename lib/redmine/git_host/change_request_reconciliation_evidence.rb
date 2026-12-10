# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'time'
require 'redmine/git_host/change_request_observation'
require 'redmine/git_host/change_request_readback_bridge'
require 'redmine/git_host/db_identity'
require 'redmine/git_host/issue_link_service'

module Redmine
  module GitHost
    module ChangeRequestReconciliationEvidence
      MAX_ID = (2**63) - 1
      PROVIDER_STATES = GitHostChangeRequestProviderSnapshot::STATES.freeze

      class Refused < StandardError
        attr_reader :status

        def initialize(status)
          @status = status
          super(status.to_s)
        end
      end

      module_function

      def read(project_id:, connection_id:, number:, actor_id:)
        refuse!(:not_found) unless [project_id, connection_id, number, actor_id].all? { |value| valid_id?(value) }

        checked_now = Time.current
        first = ActiveRecord::Base.transaction do
          with_read_timeout { collect(project_id, connection_id, number, actor_id, checked_now) }
        end
        second = begin
          ActiveRecord::Base.transaction do
            with_read_timeout { collect(project_id, connection_id, number, actor_id, checked_now) }
          end
        rescue Refused
          refuse!(:conflict)
        end
        refuse!(:conflict) unless first == second

        first.fetch(:payload)
      rescue ActiveRecord::LockWaitTimeout, ActiveRecord::Deadlocked, ActiveRecord::StatementTimeout
        refuse!(:service_unavailable)
      rescue ActiveRecord::StatementInvalid => e
        raise unless IssueLinkService.busy_database_error?(e) || query_timeout?(e)

        refuse!(:service_unavailable)
      end

      def valid_id?(value)
        value.is_a?(Integer) && value.positive? && value <= MAX_ID
      end

      def collect(project_id, connection_id, number, actor_id, checked_now)
        project = Project.find_by(id: project_id)
        actor = User.find_by(id: actor_id)
        refuse!(:not_found) unless project&.active? && project.module_enabled?('repository')
        refuse!(:forbidden) unless actor&.active? && actor.allowed_to?(:manage_repository, project)

        connection = GitHostConnection.includes(:project, :repository).find_by(id: connection_id)
        refuse!(:not_found) unless connection&.project_id == project.id && ChangeRequestReadbackBridge.bound?(connection)
        digest = DbIdentity.sha256(connection)

        observation = ChangeRequestObservation.resolve(connection, number)
        refuse!(:not_found) unless observation

        events = connection.change_request_events.where(number: number)
        latest = events.order(event_at: :desc, id: :desc).first
        refuse!(:conflict) unless latest && latest.event_at.utc.iso8601(6) == observation_time(observation)

        peers = events.where(event_at: latest.event_at).order(:id)
                      .limit(ChangeRequestObservation::MAX_EQUAL_TIMESTAMP_EVENTS + 1)
                      .pluck(:id, :state, :title, :url)
        refuse!(:conflict) unless journal_matches?(observation, latest, peers)

        unknown_snapshot = IssueLinkService.snapshot_unknown?(number)
        null_signal = events.where(latest_signal_at: nil).exists?
        latest_signal = events.maximum(:latest_signal_at)
        snapshot = IssueLinkService.latest_snapshot(connection.id, number) unless unknown_snapshot
        unidentified_snapshot = !unknown_snapshot && snapshot.nil? &&
                                GitHostChangeRequestProviderSnapshot.where(
                                  git_host_connection_id: connection.id, number: number
                                ).exists?
        run = snapshot&.provider_snapshot_run
        snapshot_values = snapshot_values(snapshot)
        run_values = run_values(run)

        payload = base_payload(number, observation)
        if unknown_snapshot || null_signal || observation[:status] != 'observed'
          payload[:evidence_status] = observation[:status] == 'observed' ? 'unavailable' : 'indeterminate'
        elsif snapshot.nil?
          payload[:evidence_status] = unidentified_snapshot ? 'unavailable' : 'not_polled'
        elsif !valid_snapshot?(snapshot, run, connection, digest, number)
          payload[:evidence_status] = 'unavailable'
        elsif snapshot_journal_tuple(snapshot) != observation_tuple(observation)
          refuse!(:conflict)
        else
          payload[:checked_at] = run.recorded_at.utc.iso8601(6)
          payload[:evidence_status] = if latest_signal > snapshot.fetched_at
                                        'needs_refresh'
                                      elsif !snapshot.fetched_at.between?(
                                        checked_now - IssueLinkService::FRESH_SECONDS,
                                        checked_now + IssueLinkService::FUTURE_SKEW_SECONDS
                                      )
                                        'stale'
                                      elsif snapshot.comparison == 'different'
                                        'possible_missed_transition'
                                      elsif snapshot.comparison == 'same'
                                        'observed_match'
                                      else
                                        'indeterminate'
                                      end
          if %w[possible_missed_transition observed_match indeterminate].include?(payload[:evidence_status])
            payload[:provider_state] = snapshot.provider_state
            payload[:provider_fetched_at] = snapshot.fetched_at.utc.iso8601(6)
            payload[:comparison] = snapshot.comparison
          end
        end

        {
          fingerprint: [
            project.id, project.active?, project.module_enabled?('repository'),
            actor.id, actor.active?, actor.allowed_to?(:manage_repository, project),
            connection.id, connection.project_id, connection.repository_id,
            connection.active?, connection.sync_enabled?, digest,
            latest.id, latest.event_at, latest.latest_signal_at, peers,
            observation_tuple(observation), unknown_snapshot, unidentified_snapshot, null_signal, latest_signal,
            snapshot_values, run_values
          ],
          payload: payload
        }
      rescue DbIdentity::InvalidIdentity
        refuse!(:not_found)
      end

      def journal_matches?(observation, latest, peers)
        return false if peers.empty?

        status = if peers.length > ChangeRequestObservation::MAX_EQUAL_TIMESTAMP_EVENTS
                   'indeterminate'
                 elsif peers.any? { |_, state, title, url| [state, title, url] != [latest.state, latest.title, latest.url] }
                   'conflict'
                 else
                   'observed'
                 end
        observation[:status] == status && (status != 'observed' || observation[:state] == latest.state)
      end

      def observation_tuple(observation)
        [observation[:status], observation[:status] == 'observed' ? observation[:state] : nil,
         observation_time(observation)]
      end

      def observation_time(observation)
        Time.iso8601(observation[:event_at]).utc.iso8601(6)
      rescue ArgumentError, TypeError
        nil
      end

      def snapshot_journal_tuple(snapshot)
        [snapshot.journal_status, snapshot.journal_state, snapshot.journal_event_at&.utc&.iso8601(6)]
      end

      def valid_snapshot?(snapshot, run, connection, digest, number)
        return false unless run && run.db_identity_sha256 == digest &&
                            run.repository_id == connection.repository_id &&
                            run.git_host_connection_id == connection.id &&
                            snapshot.git_host_connection_id == connection.id && snapshot.number == number &&
                            run.recorded_at && snapshot.fetched_at && snapshot.journal_event_at &&
                            PROVIDER_STATES.include?(snapshot.provider_state) &&
                            run.db_identity_sha256.match?(/\A[0-9a-f]{64}\z/) &&
                            run.binding_sha256.to_s.match?(/\A[0-9a-f]{64}\z/)

        expected = if snapshot.journal_status == 'observed' && PROVIDER_STATES.include?(snapshot.journal_state)
                     snapshot.provider_state == snapshot.journal_state ? 'same' : 'different'
                   elsif %w[conflict indeterminate].include?(snapshot.journal_status) && snapshot.journal_state.nil?
                     'indeterminate'
                   end
        expected == snapshot.comparison
      end

      def snapshot_values(snapshot)
        return unless snapshot

        snapshot.attributes.values_at(
          'id', 'git_host_connection_id', 'number', 'provider_snapshot_run_id', 'provider_state',
          'journal_status', 'journal_state', 'journal_event_at', 'comparison', 'fetched_at'
        )
      end

      def run_values(run)
        return unless run

        run.attributes.values_at(
          'id', 'git_host_connection_id', 'repository_id', 'db_identity_sha256',
          'binding_sha256', 'recorded_at'
        )
      end

      def base_payload(number, observation)
        {
          version: 1, number: number, journal_status: observation[:status],
          journal_state: observation[:status] == 'observed' ? observation[:state] : nil,
          journal_event_at: observation[:event_at], provider_state: nil,
          provider_fetched_at: nil, comparison: nil, evidence_status: nil,
          checked_at: nil, binding_scope: 'historical_db_identity_only',
          operator_config_verified: false, authoritative: false
        }
      end

      def with_read_timeout
        connection = ActiveRecord::Base.connection
        adapter = connection.adapter_name.downcase
        if adapter.include?('sqlite')
          previous = connection.select_value('PRAGMA busy_timeout').to_i
          connection.execute('PRAGMA busy_timeout = 250')
        elsif adapter.match?(/mysql|trilogy/)
          previous = connection.select_value('SELECT @@SESSION.max_execution_time').to_i
          previous_lock = connection.select_value('SELECT @@SESSION.lock_wait_timeout').to_i
          connection.execute('SET SESSION max_execution_time = 250')
          connection.execute('SET SESSION lock_wait_timeout = 1')
        elsif adapter.include?('postgres')
          connection.execute('SET LOCAL statement_timeout = 250')
        end
        yield
      ensure
        if previous && adapter&.include?('sqlite')
          connection.execute("PRAGMA busy_timeout = #{previous}")
        elsif previous && adapter&.match?(/mysql|trilogy/)
          connection.execute("SET SESSION max_execution_time = #{previous}")
          connection.execute("SET SESSION lock_wait_timeout = #{previous_lock}") if previous_lock
        end
      end

      def query_timeout?(error)
        cause = error.cause
        cause && (cause.class.name.match?(/QueryCanceled|StatementTimeout/i) ||
          (cause.respond_to?(:error_code) && cause.error_code == 3024) ||
          (cause.respond_to?(:errno) && cause.errno == 3024))
      end

      def refuse!(status)
        raise Refused.new(status)
      end
    end
  end
end
