# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class IndexGitHostIssueLinkHistory < ActiveRecord::Migration[8.0]
  SNAPSHOTS = :git_host_change_request_provider_snapshots
  RUNS = :git_host_change_request_provider_snapshot_runs
  EVENTS = :git_host_change_request_events
  DELIVERIES = :git_host_deliveries
  SNAPSHOT_INDEX = 'index_git_host_provider_snapshots_for_issue_links'
  EVENT_INDEX = 'index_git_host_change_request_signals_for_issue_links'

  def up
    reject_orphans!

    add_column SNAPSHOTS, :git_host_connection_id, :integer
    add_column EVENTS, :latest_signal_at, :datetime
    backfill!
    reject_missing!

    add_index SNAPSHOTS,
              [:git_host_connection_id, :number, :fetched_at, :provider_snapshot_run_id],
              name: SNAPSHOT_INDEX
    add_index EVENTS, [:git_host_connection_id, :number, :latest_signal_at],
              name: EVENT_INDEX
    add_foreign_key SNAPSHOTS, :git_host_connections, on_delete: :cascade
  end

  def down
    remove_foreign_key SNAPSHOTS, :git_host_connections
    remove_index EVENTS, name: EVENT_INDEX
    remove_index SNAPSHOTS, name: SNAPSHOT_INDEX
    remove_column EVENTS, :latest_signal_at
    remove_column SNAPSHOTS, :git_host_connection_id
  end

  private

  def reject_orphans!
    missing_runs = select_value(<<~SQL).to_i
      SELECT COUNT(*) FROM #{SNAPSHOTS} snapshots
      LEFT JOIN #{RUNS} runs ON runs.id = snapshots.provider_snapshot_run_id
      WHERE runs.id IS NULL OR runs.git_host_connection_id IS NULL
    SQL
    missing_deliveries = select_value(<<~SQL).to_i
      SELECT COUNT(*) FROM #{EVENTS} events
      LEFT JOIN #{DELIVERIES} deliveries ON deliveries.id = events.git_host_delivery_id
      WHERE deliveries.id IS NULL OR deliveries.received_at IS NULL OR events.event_at IS NULL
    SQL
    raise 'Git host history contains orphaned snapshot or event rows' if missing_runs.positive? || missing_deliveries.positive?
  end

  def backfill!
    execute <<~SQL
      UPDATE #{SNAPSHOTS}
      SET git_host_connection_id = (
        SELECT runs.git_host_connection_id FROM #{RUNS} runs
        WHERE runs.id = #{SNAPSHOTS}.provider_snapshot_run_id
      )
      WHERE git_host_connection_id IS NULL
    SQL
    execute <<~SQL
      UPDATE #{EVENTS}
      SET latest_signal_at = CASE
        WHEN event_at > (
          SELECT deliveries.received_at FROM #{DELIVERIES} deliveries
          WHERE deliveries.id = #{EVENTS}.git_host_delivery_id
        ) THEN event_at
        ELSE (
          SELECT deliveries.received_at FROM #{DELIVERIES} deliveries
          WHERE deliveries.id = #{EVENTS}.git_host_delivery_id
        )
      END
      WHERE latest_signal_at IS NULL
    SQL
  end

  def reject_missing!
    unknown_snapshots = select_value("SELECT COUNT(*) FROM #{SNAPSHOTS} WHERE git_host_connection_id IS NULL").to_i
    unknown_events = select_value("SELECT COUNT(*) FROM #{EVENTS} WHERE latest_signal_at IS NULL").to_i
    raise 'Git host history backfill is incomplete' if unknown_snapshots.positive? || unknown_events.positive?
  end
end
