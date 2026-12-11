# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'digest'
require 'json'
require 'time'
require 'redmine/git_host/change_request_provider_snapshot_bridge'
require 'redmine/git_host/db_identity'
require 'redmine/git_host/repository_lock'

module Redmine
  module GitHost
    module ChangeRequestDiscoverySnapshotBridge
      MAX_ROWS = 10
      MAX_STORED = 100_000
      MAX_ID = ChangeRequestReadbackBridge::MAX_ID
      RUN_ID = ChangeRequestProviderSnapshotBridge::RUN_ID
      SHA256 = ChangeRequestProviderSnapshotBridge::SHA256
      ROW = /\A([0-9]):([1-9][0-9]{0,18}):([01])\z/
      TIME = /\A[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\z/
      STATES = GitHostChangeRequestDiscoveryRun::STATES

      class Refused < StandardError; end

      module_function

      def valid_run_id?(value)
        value.is_a?(String) && RUN_ID.match?(value)
      end

      def binding_values(metadata)
        raise Refused unless metadata.is_a?(Hash) && metadata.key?(:token_file) &&
                             metadata.keys.length == 8

        token_file = metadata[:token_file]
        raise Refused unless token_file.is_a?(String) && token_file.ascii_only? &&
                             token_file.bytesize.between?(1, 4096) && token_file.start_with?('/') &&
                             !token_file.split('/').include?('..')

        ChangeRequestProviderSnapshotBridge.binding_values(metadata.except(:token_file)) + [token_file]
      end

      def binding_sha256(metadata)
        Digest::SHA256.hexdigest(JSON.generate(binding_values(metadata)))
      end

      def coverage(state)
        state == 'open' ? 'first_page_only' : 'first_provider_filter_page_only'
      end

      def result_sha256(metadata, run_id, state, listed_count, checked_at, rows)
        values = binding_values(metadata) + [
          run_id, state, coverage(state), listed_count, listed_count == MAX_ROWS,
          checked_at, rows.map { |row| row.values_at(:ordinal, :number, :present) }
        ]
        Digest::SHA256.hexdigest(JSON.generate(values))
      end

      def parse_rows(value)
        raise Refused unless value.is_a?(String) && value.bytesize <= 512
        return [] if value.empty?

        entries = value.split(',', -1)
        raise Refused if entries.length > MAX_ROWS

        previous_ordinal = -1
        numbers = []
        entries.map do |entry|
          match = ROW.match(entry)
          raise Refused unless match

          ordinal = match[1].to_i
          number = match[2].to_i
          raise Refused unless ordinal > previous_ordinal && number <= MAX_ID && !numbers.include?(number)

          previous_ordinal = ordinal
          numbers << number
          {ordinal: ordinal, number: number, present: match[3] == '1'}
        end
      end

      def checked_time(value)
        raise Refused unless value.is_a?(String) && TIME.match?(value)

        parsed = Time.iso8601(value)
        raise Refused unless parsed.utc.iso8601 == value && parsed.between?(Time.now.utc - 300, Time.now.utc + 30)

        parsed
      rescue ArgumentError
        raise Refused
      end

      def validate_input!(metadata, run_id, state, listed_count, checked_at, rows, binding_digest, result_digest)
        raise Refused unless valid_run_id?(run_id) && STATES.include?(state) &&
                             listed_count.is_a?(Integer) && listed_count.between?(0, MAX_ROWS) &&
                             rows.is_a?(Array) && rows.length <= listed_count &&
                             rows.all? { |row| row[:ordinal] < listed_count }
        raise Refused if state == 'open' && rows.length != listed_count
        raise Refused unless binding_digest.is_a?(String) && SHA256.match?(binding_digest) &&
                             result_digest.is_a?(String) && SHA256.match?(result_digest) &&
                             binding_sha256(metadata) == binding_digest &&
                             result_sha256(metadata, run_id, state, listed_count, checked_at, rows) == result_digest

        checked_time(checked_at)
      end

      def with_database_timeout
        db = ActiveRecord::Base.connection
        adapter = db.adapter_name.downcase
        if adapter.include?('sqlite')
          old_busy = db.select_value('PRAGMA busy_timeout').to_i
          db.execute('PRAGMA busy_timeout = 250')
        elsif adapter.match?(/mysql|trilogy/)
          old_row = db.select_value('SELECT @@SESSION.innodb_lock_wait_timeout').to_i
          old_meta = db.select_value('SELECT @@SESSION.lock_wait_timeout').to_i
          db.execute('SET SESSION innodb_lock_wait_timeout = 1')
          db.execute('SET SESSION lock_wait_timeout = 1')
        end
        yield db, adapter
      ensure
        if db && adapter&.include?('sqlite') && old_busy
          db.execute("PRAGMA busy_timeout = #{old_busy}")
        elsif db && adapter&.match?(/mysql|trilogy/)
          db.execute("SET SESSION innodb_lock_wait_timeout = #{old_row}") if old_row
          db.execute("SET SESSION lock_wait_timeout = #{old_meta}") if old_meta
        end
      end

      def with_locked_binding(connection_id)
        raise Refused unless ChangeRequestReadbackBridge.valid_id?(connection_id) && !Redmine::Platform.mswin?

        candidate = GitHostConnection.find_by(id: connection_id)
        repository_id = candidate&.repository_id
        raise Refused unless ChangeRequestReadbackBridge.valid_id?(repository_id)

        RepositoryLock.with_lock(repository_id, wait_timeout: 0.5) do
          with_database_timeout do |db, adapter|
            Repository.transaction do
              if adapter.include?('postgres')
                db.execute("SET LOCAL lock_timeout = '500ms'")
                db.execute("SET LOCAL statement_timeout = '2s'")
              end
              repository = Repository.lock.find_by(id: repository_id)
              connection = GitHostConnection.lock.find_by(id: connection_id)
              raise Refused unless repository.is_a?(Repository::Git) && connection&.repository_id == repository_id &&
                                   ChangeRequestReadbackBridge.bound?(connection)

              yield connection, repository
            end
          end
        end
      end

      def metadata_matches?(connection, metadata)
        connection.id == metadata[:connection_id] && connection.project_id == metadata[:project_id] &&
          connection.provider == metadata[:provider] && connection.provider_instance == metadata[:provider_instance] &&
          connection.external_repository_id == metadata[:external_repository_id]
      end

      def receipt(run, replayed:)
        rows = run.items.order(:ordinal).map do |item|
          {ordinal: item.ordinal, number: item.number, journal_event_present: item.journal_event_present}
        end
        {
          connection_id: run.git_host_connection_id, run_id: run.run_id,
          requested_state: run.requested_state, coverage: run.coverage,
          provider_checked_at: run.provider_checked_at.utc.iso8601,
          checked_at: run.recorded_at.utc.iso8601(6),
          provider_page_listed_count: run.provider_page_listed_count,
          provider_page_full: run.provider_page_full, count: rows.length,
          requests: rows,
          possible_missing_event_numbers: rows.reject { |row| row[:journal_event_present] }.pluck(:number),
          authoritative: false, persisted: true, replayed: replayed
        }
      end

      def checked_existing(run, metadata, connection, repository, state, binding_digest)
        raise Refused unless run.repository_id == repository.id && run.requested_state == state &&
                             run.coverage == coverage(state) && run.operator_binding_sha256 == binding_digest &&
                             run.db_identity_sha256 == DbIdentity.sha256(connection) &&
                             run.item_count == run.items.count &&
                             run.provider_page_full == (run.provider_page_listed_count == MAX_ROWS)

        rows = run.items.order(:ordinal).map do |item|
          {ordinal: item.ordinal, number: item.number, present: item.journal_event_present}
        end
        raise Refused unless rows.length <= run.provider_page_listed_count &&
                             rows.each_cons(2).all? { |left, right| left[:ordinal] < right[:ordinal] } &&
                             rows.all? { |row| row[:ordinal] < run.provider_page_listed_count } &&
                             result_sha256(metadata, run.run_id, state, run.provider_page_listed_count,
                                           run.provider_checked_at.utc.iso8601, rows) == run.result_sha256
      end

      def lookup(metadata, run_id, state, binding_digest)
        raise Refused unless valid_run_id?(run_id) && STATES.include?(state) &&
                             binding_digest.is_a?(String) && SHA256.match?(binding_digest) &&
                             binding_sha256(metadata) == binding_digest

        with_locked_binding(metadata[:connection_id]) do |connection, repository|
          raise Refused unless metadata_matches?(connection, metadata)

          run = GitHostChangeRequestDiscoveryRun.find_by(git_host_connection_id: connection.id, run_id: run_id)
          next {status: 'missing'} unless run

          checked_existing(run, metadata, connection, repository, state, binding_digest)
          {status: 'ready', binding_sha256: binding_digest, receipt: receipt(run, replayed: true)}
        end
      end

      def persist(metadata, run_id, state, listed_count, checked_at, rows, binding_digest, result_digest)
        parsed_time = validate_input!(metadata, run_id, state, listed_count, checked_at, rows,
                                      binding_digest, result_digest)
        with_locked_binding(metadata[:connection_id]) do |connection, repository|
          raise Refused unless metadata_matches?(connection, metadata)

          existing = GitHostChangeRequestDiscoveryRun.find_by(git_host_connection_id: connection.id, run_id: run_id)
          if existing
            checked_existing(existing, metadata, connection, repository, state, binding_digest)
            raise Refused unless existing.result_sha256 == result_digest

            next {status: 'ready', binding_sha256: binding_digest, receipt: receipt(existing, replayed: true)}
          end

          observation = ChangeRequestReadbackBridge.observed_numbers(connection.id, rows.pluck(:number))
          raise Refused unless observation[:status] == 'ready' && metadata_matches?(connection, observation) &&
                               observation[:observed_numbers].sort == rows.select { |row| row[:present] }.pluck(:number).sort
          raise Refused if GitHostChangeRequestDiscoveryRun.where(git_host_connection_id: connection.id).count >= MAX_STORED ||
                           GitHostChangeRequestDiscoveryItem.joins(:discovery_run)
                             .where(git_host_change_request_discovery_runs: {git_host_connection_id: connection.id})
                             .count + rows.length > MAX_STORED

          run = GitHostChangeRequestDiscoveryRun.create!(
            git_host_connection: connection, repository: repository, run_id: run_id,
            requested_state: state, coverage: coverage(state),
            operator_binding_sha256: binding_digest, db_identity_sha256: DbIdentity.sha256(connection),
            provider_checked_at: parsed_time, recorded_at: Time.current,
            item_count: rows.length, provider_page_listed_count: listed_count,
            provider_page_full: listed_count == MAX_ROWS, result_sha256: result_digest
          )
          rows.each do |row|
            run.items.create!(ordinal: row[:ordinal], number: row[:number], journal_event_present: row[:present])
          end
          {status: 'ready', binding_sha256: binding_digest, receipt: receipt(run, replayed: false)}
        end
      end
    end
  end
end
