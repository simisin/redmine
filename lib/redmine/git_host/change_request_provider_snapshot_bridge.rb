# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'digest'
require 'json'
require 'time'
require 'redmine/git_host/change_request_readback_bridge'
require 'redmine/git_host/db_identity'
require 'redmine/git_host/repository_lock'

module Redmine
  module GitHost
    module ChangeRequestProviderSnapshotBridge
      MAX_ID = (2**63) - 1
      MAX_ROWS = 10
      MAX_STORED = 100_000
      RUN_ID = /\A[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\z/
      SHA256 = /\A[0-9a-f]{64}\z/
      ROW = /\A([1-9][0-9]{0,18}):(open|closed|merged):([0-9]{8}T[0-9]{6}Z)\z/
      PATH_PART = /\A[A-Za-z0-9][A-Za-z0-9_.-]*\z/

      class Refused < StandardError; end

      module_function

      def valid_id?(value)
        value.is_a?(Integer) && value.positive? && value <= MAX_ID
      end

      def valid_cursor?(value)
        value.is_a?(Integer) && value >= 0 && value <= MAX_ID
      end

      def valid_run_id?(value)
        value.is_a?(String) && RUN_ID.match?(value)
      end

      def binding_values(metadata)
        keys = [
          :connection_id, :external_project_id, :external_repository_id, :project_id,
          :provider, :provider_instance, :repository_path
        ]
        raise Refused unless metadata.is_a?(Hash) && metadata.keys.sort == keys.sort

        connection_id = metadata.fetch(:connection_id)
        project_id = metadata.fetch(:project_id)
        provider = metadata.fetch(:provider)
        instance = metadata.fetch(:provider_instance)
        external_id = metadata.fetch(:external_repository_id)
        path = metadata.fetch(:repository_path)
        azure_project = metadata.fetch(:external_project_id)
        raise Refused unless valid_id?(connection_id) && valid_id?(project_id)
        raise Refused unless GitHostConnection::PROVIDERS.include?(provider)
        raise Refused unless instance.is_a?(String) && instance.bytesize.between?(1, 255) && instance.ascii_only?
        raise Refused unless external_id.is_a?(String) && external_id.bytesize.between?(1, 64) && external_id.ascii_only?
        raise Refused unless path.is_a?(String) && path.bytesize.between?(1, 255) && path.ascii_only?

        parts = path.split('/', -1)
        raise Refused unless parts.length.between?(2, 8) && parts.all? { |part| PATH_PART.match?(part) && !%w[. ..].include?(part) }

        guid = /\A[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\z/
        raise Refused unless provider == 'azure_devops' ? (azure_project.is_a?(String) && guid.match?(azure_project)) : azure_project.nil?

        [connection_id, project_id, provider, instance, external_id, path, azure_project]
      end

      def binding_sha256(metadata)
        Digest::SHA256.hexdigest(JSON.generate(binding_values(metadata)))
      end

      def page_sha256(metadata, run_id, after_number, has_more, rows)
        values = binding_values(metadata) + [
          run_id, after_number, has_more, binding_sha256(metadata),
          rows.map { |row| row.values_at(:number, :state, :fetched_at) }
        ]
        Digest::SHA256.hexdigest(JSON.generate(values))
      end

      def parse_rows(value)
        raise Refused unless value.is_a?(String) && value.bytesize <= 512
        return [] if value.empty?

        entries = value.split(',', -1)
        raise Refused unless entries.length <= MAX_ROWS

        previous = 0
        now = Time.now.utc
        entries.map do |entry|
          match = ROW.match(entry)
          raise Refused unless match

          number = match[1].to_i
          raise Refused unless valid_id?(number) && number > previous

          previous = number
          raw_time = match[3]
          parsed = Time.utc(
            raw_time[0, 4].to_i, raw_time[4, 2].to_i, raw_time[6, 2].to_i,
            raw_time[9, 2].to_i, raw_time[11, 2].to_i, raw_time[13, 2].to_i
          )
          raise Refused unless parsed.strftime('%Y%m%dT%H%M%SZ') == raw_time &&
                               parsed >= now - 300 && parsed <= now + 30

          {number: number, state: match[2], fetched_at: raw_time, time: parsed}
        end
      end

      def validate_input!(metadata, run_id, after_number, has_more, rows, binding_digest, page_digest)
        raise Refused unless valid_run_id?(run_id) && valid_cursor?(after_number) && [true, false].include?(has_more)
        raise Refused unless rows.is_a?(Array) && rows.length <= MAX_ROWS
        raise Refused if has_more && rows.length != MAX_ROWS
        raise Refused unless rows.all? { |row| row[:number] > after_number }
        raise Refused unless binding_digest.is_a?(String) && SHA256.match?(binding_digest) &&
                             page_digest.is_a?(String) && SHA256.match?(page_digest)
        raise Refused unless binding_sha256(metadata) == binding_digest &&
                             page_sha256(metadata, run_id, after_number, has_more, rows) == page_digest
      end

      def with_locked_binding(connection_id)
        raise Refused unless valid_id?(connection_id) && !Redmine::Platform.mswin?

        candidate = GitHostConnection.find_by(id: connection_id)
        repository_id = candidate&.repository_id
        raise Refused unless valid_id?(repository_id)

        RepositoryLock.with_lock(repository_id) do
          Repository.transaction do
            repository = Repository.lock.find_by(id: repository_id)
            connection = GitHostConnection.lock.find_by(id: connection_id)
            raise Refused unless repository.is_a?(Repository::Git) && connection&.repository_id == repository_id &&
                                 ChangeRequestReadbackBridge.bound?(connection)

            yield connection, repository
          end
        end
      end

      def metadata_matches?(connection, metadata)
        connection.id == metadata[:connection_id] &&
          connection.project_id == metadata[:project_id] &&
          connection.provider == metadata[:provider] &&
          connection.provider_instance == metadata[:provider_instance] &&
          connection.external_repository_id == metadata[:external_repository_id]
      end

      def receipt(run, replayed:)
        rows = run.snapshots.order(:number).map do |snapshot|
          {
            number: snapshot.number, provider_state: snapshot.provider_state,
            journal_status: snapshot.journal_status, journal_state: snapshot.journal_state,
            journal_event_at: snapshot.journal_event_at.utc.iso8601(6),
            comparison: snapshot.comparison
          }
        end
        {
          connection_id: run.git_host_connection_id, run_id: run.run_id,
          coverage: 'journal_known_page', after_number: run.after_number,
          has_more: run.has_more, next_after_number: run.has_more ? rows.last[:number] : nil,
          checked_at: run.recorded_at.utc.iso8601(6), count: rows.length,
          requests: rows,
          possible_missed_state_transition_numbers: rows.select { |row| row[:comparison] == 'different' }.pluck(:number),
          authoritative: false, persisted: true, replayed: replayed
        }
      end

      def lookup(metadata, run_id, binding_digest)
        raise Refused unless valid_run_id?(run_id) && binding_digest.is_a?(String) && SHA256.match?(binding_digest) &&
                             binding_sha256(metadata) == binding_digest

        with_locked_binding(metadata[:connection_id]) do |connection, repository|
          raise Refused unless metadata_matches?(connection, metadata)

          run = connection.provider_snapshot_runs.find_by(run_id: run_id)
          next {status: 'missing'} unless run
          raise Refused unless run.repository_id == repository.id && run.binding_sha256 == binding_digest

          {status: 'ready', binding_sha256: run.binding_sha256, receipt: receipt(run, replayed: true)}
        end
      end

      def persist(metadata, run_id, after_number, has_more, rows, binding_digest, page_digest)
        validate_input!(metadata, run_id, after_number, has_more, rows, binding_digest, page_digest)

        with_locked_binding(metadata[:connection_id]) do |connection, repository|
          raise Refused unless metadata_matches?(connection, metadata)

          existing = connection.provider_snapshot_runs.find_by(run_id: run_id)
          if existing
            saved = existing.snapshots.order(:number).map do |snapshot|
              [snapshot.number, snapshot.provider_state, snapshot.fetched_at.utc.strftime('%Y%m%dT%H%M%SZ')]
            end
            proposed = rows.map { |row| row.values_at(:number, :state, :fetched_at) }
            raise Refused unless existing.repository_id == repository.id &&
                                 existing.after_number == after_number && existing.has_more == has_more &&
                                 existing.binding_sha256 == binding_digest && existing.page_sha256 == page_digest &&
                                 existing.item_count == rows.length && saved == proposed

            next {status: 'ready', binding_sha256: binding_digest, receipt: receipt(existing, replayed: true)}
          end

          page = ChangeRequestReadbackBridge.known_page(connection.id, after_number)
          raise Refused unless page[:status] == 'ready' && page[:connection_id] == connection.id &&
                               page[:project_id] == connection.project_id && page[:provider] == connection.provider &&
                               page[:provider_instance] == connection.provider_instance &&
                               page[:external_repository_id] == connection.external_repository_id &&
                               page[:numbers] == rows.pluck(:number) && page[:has_more] == has_more
          raise Refused if connection.provider_snapshot_runs.count >= MAX_STORED ||
                           GitHostChangeRequestProviderSnapshot.joins(:provider_snapshot_run)
                             .where(git_host_change_request_provider_snapshot_runs: {git_host_connection_id: connection.id})
                             .count + rows.length > MAX_STORED

          run = connection.provider_snapshot_runs.create!(
            repository: repository, run_id: run_id, binding_sha256: binding_digest,
            db_identity_sha256: DbIdentity.sha256(connection),
            after_number: after_number, has_more: has_more, item_count: rows.length,
            page_sha256: page_digest, recorded_at: Time.current
          )
          page[:observations].zip(rows).each do |observation, row|
            raise Refused unless observation[:number] == row[:number] &&
                                 %w[observed conflict indeterminate].include?(observation[:status])

            state = observation[:state]
            comparison = if observation[:status] == 'observed'
                           state == row[:state] ? 'same' : 'different'
                         else
                           'indeterminate'
                         end
            run.snapshots.create!(
              git_host_connection_id: connection.id,
              number: row[:number], provider_state: row[:state], fetched_at: row[:time],
              journal_status: observation[:status], journal_state: state,
              journal_event_at: Time.iso8601(observation[:event_at]),
              comparison: comparison
            )
          end
          {status: 'ready', binding_sha256: binding_digest, receipt: receipt(run, replayed: false)}
        end
      end
    end
  end
end
