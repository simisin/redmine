# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'digest'
require 'json'
require 'time'
require 'redmine/git_host/change_request_discovery_snapshot_bridge'
require 'redmine/git_host/change_request_observation'

module Redmine
  module GitHost
    module ChangeRequestDiscoveredStateBridge
      SOURCE = ChangeRequestDiscoverySnapshotBridge
      STATES = GitHostChangeRequestDiscoveredStateObservation::STATES
      MAX_STORED = 100_000
      SOURCE_MAX_AGE = 600

      class Refused < StandardError; end

      module_function

      def valid_request?(source_run_id, run_id, number, binding_digest)
        SOURCE.valid_run_id?(source_run_id) && SOURCE.valid_run_id?(run_id) &&
          source_run_id != run_id && SOURCE::SHA256.match?(binding_digest.to_s) &&
          ChangeRequestReadbackBridge.valid_id?(number)
      end

      def provider_input_sha256(metadata, source_run_id, run_id, number, state, fetched_at)
        values = SOURCE.binding_values(metadata) + [source_run_id, run_id, number, state, fetched_at]
        Digest::SHA256.hexdigest(JSON.generate(values))
      end

      def result_sha256(input_digest, journal_status, journal_state, journal_event_at, comparison, recorded_at)
        values = [input_digest, journal_status, journal_state, journal_event_at, comparison, recorded_at]
        Digest::SHA256.hexdigest(JSON.generate(values))
      end

      def source_run!(metadata, connection, repository, source_run_id, number, binding_digest)
        raise Refused unless SOURCE.metadata_matches?(connection, metadata)

        source = GitHostChangeRequestDiscoveryRun.find_by(
          git_host_connection_id: connection.id, run_id: source_run_id
        )
        raise Refused unless source

        SOURCE.checked_existing(source, metadata, connection, repository, source.requested_state, binding_digest)
        raise Refused unless source.items.where(number: number).count == 1

        source
      end

      def fresh_source!(source)
        now = Time.now.utc
        raise Refused unless source.provider_checked_at.between?(now - SOURCE_MAX_AGE, now + 30)
      end

      def receipt(row, replayed:)
        {
          connection_id: row.git_host_connection_id, discovery_run_id: row.discovery_run.run_id,
          run_id: row.run_id, number: row.number,
          source: 'provider_api', coverage: 'one_discovered_request',
          provider_state: row.provider_state, provider_fetched_at: row.provider_fetched_at.utc.iso8601,
          journal_status: row.journal_status, journal_state: row.journal_state,
          journal_event_at: row.journal_event_at&.utc&.iso8601(6), comparison: row.comparison,
          checked_at: row.recorded_at.utc.iso8601(6),
          provider_input_sha256: row.provider_input_sha256, result_sha256: row.result_sha256,
          authoritative: false, persisted: true, replayed: replayed
        }
      end

      def checked_existing(row, source, metadata, connection, repository, number, binding_digest)
        raise Refused unless row.repository_id == repository.id && row.discovery_run_id == source.id &&
                             row.number == number && row.operator_binding_sha256 == binding_digest &&
                             row.db_identity_sha256 == DbIdentity.sha256(connection) &&
                             STATES.include?(row.provider_state) &&
                             GitHostChangeRequestDiscoveredStateObservation::JOURNAL_STATUSES.include?(row.journal_status) &&
                             GitHostChangeRequestDiscoveredStateObservation::COMPARISONS.include?(row.comparison) &&
                             row.valid?

        input = provider_input_sha256(metadata, source.run_id, row.run_id, number,
                                     row.provider_state, row.provider_fetched_at.utc.iso8601)
        result = result_sha256(input, row.journal_status, row.journal_state,
                               row.journal_event_at&.utc&.iso8601(6), row.comparison,
                               row.recorded_at.utc.iso8601(6))
        raise Refused unless row.provider_input_sha256 == input && row.result_sha256 == result
      end

      def lookup(metadata, source_run_id, run_id, number, binding_digest)
        raise Refused unless valid_request?(source_run_id, run_id, number, binding_digest) &&
                             SOURCE.binding_sha256(metadata) == binding_digest

        SOURCE.with_locked_binding(metadata[:connection_id]) do |connection, repository|
          source = source_run!(metadata, connection, repository, source_run_id, number, binding_digest)
          row = GitHostChangeRequestDiscoveredStateObservation.find_by(
            git_host_connection_id: connection.id, run_id: run_id
          )
          if row
            checked_existing(row, source, metadata, connection, repository, number, binding_digest)
            next {status: 'ready', binding_sha256: binding_digest, receipt: receipt(row, replayed: true)}
          end

          fresh_source!(source)
          {status: 'eligible', binding_sha256: binding_digest}
        end
      end

      def journal_fields(connection, number, state)
        observation = ChangeRequestObservation.resolve(connection, number)
        return ['missing', nil, nil, 'missing_from_journal'] unless observation

        status = observation[:status]
        raise Refused unless %w[observed conflict indeterminate].include?(status)

        journal_state = status == 'observed' ? observation[:state] : nil
        comparison = if status == 'observed'
                       journal_state == state ? 'same' : 'different'
                     else
                       'indeterminate'
                     end
        [status, journal_state, Time.iso8601(observation.fetch(:event_at)), comparison]
      end

      def persist(metadata, source_run_id, run_id, number, state, fetched_at, binding_digest, input_digest)
        raise Refused unless valid_request?(source_run_id, run_id, number, binding_digest) &&
                             STATES.include?(state) && SOURCE::SHA256.match?(input_digest.to_s) &&
                             SOURCE.binding_sha256(metadata) == binding_digest &&
                             provider_input_sha256(metadata, source_run_id, run_id, number, state, fetched_at) == input_digest

        fetched_time = SOURCE.checked_time(fetched_at)
        SOURCE.with_locked_binding(metadata[:connection_id]) do |connection, repository|
          source = source_run!(metadata, connection, repository, source_run_id, number, binding_digest)
          existing = GitHostChangeRequestDiscoveredStateObservation.find_by(
            git_host_connection_id: connection.id, run_id: run_id
          )
          if existing
            checked_existing(existing, source, metadata, connection, repository, number, binding_digest)
            raise Refused unless existing.provider_input_sha256 == input_digest

            next {status: 'ready', binding_sha256: binding_digest, receipt: receipt(existing, replayed: true)}
          end

          fresh_source!(source)
          raise Refused if GitHostChangeRequestDiscoveredStateObservation.where(git_host_connection_id: connection.id)
                                                                    .count >= MAX_STORED

          journal_status, journal_state, journal_event_at, comparison = journal_fields(connection, number, state)
          recorded_at = Time.current.utc
          digest = result_sha256(input_digest, journal_status, journal_state,
                                 journal_event_at&.utc&.iso8601(6), comparison, recorded_at.iso8601(6))
          row = GitHostChangeRequestDiscoveredStateObservation.create!(
            git_host_connection: connection, repository: repository, discovery_run: source,
            run_id: run_id, number: number, provider_state: state, provider_fetched_at: fetched_time,
            journal_status: journal_status, journal_state: journal_state, journal_event_at: journal_event_at,
            comparison: comparison, operator_binding_sha256: binding_digest,
            db_identity_sha256: DbIdentity.sha256(connection), provider_input_sha256: input_digest,
            result_sha256: digest, recorded_at: recorded_at
          )
          {status: 'ready', binding_sha256: binding_digest, receipt: receipt(row, replayed: false)}
        end
      end
    end
  end
end
