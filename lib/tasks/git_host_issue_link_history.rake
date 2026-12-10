# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

namespace :redmine do
  namespace :git_host do
    desc 'Backfill Git host Issue-link history after all older writers have stopped'
    task backfill_issue_link_history: :environment do
      raise 'Set REDMINE_GIT_HOST_HISTORY_REPAIR=1 after stopping older writers' unless
        ENV['REDMINE_GIT_HOST_HISTORY_REPAIR'] == '1'

      connection = ActiveRecord::Base.connection
      snapshots = 'git_host_change_request_provider_snapshots'
      runs = 'git_host_change_request_provider_snapshot_runs'
      events = 'git_host_change_request_events'
      deliveries = 'git_host_deliveries'
      missing_snapshot_count = nil
      missing_event_count = nil

      ActiveRecord::Base.transaction do
        missing_runs = connection.select_value(<<~SQL).to_i
          SELECT COUNT(*) FROM #{snapshots} snapshots
          LEFT JOIN #{runs} runs ON runs.id = snapshots.provider_snapshot_run_id
          WHERE runs.id IS NULL OR runs.git_host_connection_id IS NULL
        SQL
        missing_deliveries = connection.select_value(<<~SQL).to_i
          SELECT COUNT(*) FROM #{events} events
          LEFT JOIN #{deliveries} deliveries ON deliveries.id = events.git_host_delivery_id
          WHERE deliveries.id IS NULL OR deliveries.received_at IS NULL OR events.event_at IS NULL
        SQL
        raise 'Git host history contains orphaned rows' if missing_runs.positive? || missing_deliveries.positive?

        missing_snapshot_count = connection.select_value(
          "SELECT COUNT(*) FROM #{snapshots} WHERE git_host_connection_id IS NULL"
        ).to_i
        missing_event_count = connection.select_value(
          "SELECT COUNT(*) FROM #{events} WHERE latest_signal_at IS NULL"
        ).to_i
        connection.execute(<<~SQL)
          UPDATE #{snapshots}
          SET git_host_connection_id = (
            SELECT runs.git_host_connection_id FROM #{runs} runs
            WHERE runs.id = #{snapshots}.provider_snapshot_run_id
          )
          WHERE git_host_connection_id IS NULL
        SQL
        connection.execute(<<~SQL)
          UPDATE #{events}
          SET latest_signal_at = CASE
            WHEN event_at > (
              SELECT deliveries.received_at FROM #{deliveries} deliveries
              WHERE deliveries.id = #{events}.git_host_delivery_id
            ) THEN event_at
            ELSE (
              SELECT deliveries.received_at FROM #{deliveries} deliveries
              WHERE deliveries.id = #{events}.git_host_delivery_id
            )
          END
          WHERE latest_signal_at IS NULL
        SQL
        remaining_snapshots = connection.select_value(
          "SELECT COUNT(*) FROM #{snapshots} WHERE git_host_connection_id IS NULL"
        ).to_i
        remaining_events = connection.select_value(
          "SELECT COUNT(*) FROM #{events} WHERE latest_signal_at IS NULL"
        ).to_i
        raise 'Git host history backfill is incomplete' if remaining_snapshots.positive? || remaining_events.positive?
      end

      puts "Git host history repaired: #{missing_snapshot_count} snapshots, #{missing_event_count} events"
    end

    desc 'Invalidate Git host Issue links left in another project by callback-bypassing moves'
    task repair_moved_issue_links: :environment do
      raise 'Set REDMINE_GIT_HOST_MOVE_REPAIR=1 after stopping callback-bypassing writers' unless
        ENV['REDMINE_GIT_HOST_MOVE_REPAIR'] == '1'

      repaired = 0
      GitHostChangeRequestIssueLink.joins(:issue)
        .where('git_host_change_request_issue_links.project_id <> issues.project_id')
        .find_each(batch_size: 100) do |link|
          next if !link.active? && link.last_move_version == link.version

          raise 'Git host Issue link repair lost a row' unless link.update_columns(
            active: false, last_move_version: link.version, updated_at: Time.current
          )

          repaired += 1
        end

      puts "Git host moved Issue links invalidated: #{repaired}"
    end
  end
end
