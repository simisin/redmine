# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../../../test_helper'
require 'digest'
require 'rake'
require 'securerandom'
require 'redmine/git_host/db_identity'
require 'redmine/git_host/repository_lock'

class Redmine::GitHost::IssueLinkHistoryRepairTest < ActiveSupport::TestCase
  def test_operator_task_requires_flag_and_repairs_only_unknown_history
    project = Project.find('ecookbook')
    repository = Repository::Git.create!(project: project, identifier: 'history-repair', url: '/tmp/history-repair.git')
    connection = GitHostConnection.new(
      project: project, repository: repository, provider: 'github',
      provider_instance: 'github.com', external_repository_id: '55120', sync_enabled: true
    )
    connection.secret = 'synthetic-test-only-secret'
    Redmine::GitHost::RepositoryLock.with_lock(repository.id) { connection.save! }

    delivery_id = SecureRandom.uuid
    digest = Digest::SHA256.hexdigest(delivery_id)
    delivery = connection.deliveries.create!(
      delivery_id: delivery_id, body_sha256: digest, replay_key: "id:#{digest}", received_at: Time.current
    )
    event = connection.change_request_events.create!(
      git_host_delivery: delivery, number: 7, title: 'Synthetic request', state: 'open',
      action: 'opened', url: 'https://example.test/request/7', event_at: 1.minute.ago
    )
    run = connection.provider_snapshot_runs.create!(
      repository: repository, run_id: SecureRandom.uuid, binding_sha256: 'a' * 64,
      page_sha256: 'b' * 64, db_identity_sha256: Redmine::GitHost::DbIdentity.sha256(connection),
      after_number: 0, has_more: false, item_count: 1, recorded_at: Time.current
    )
    snapshot = run.snapshots.create!(
      git_host_connection_id: connection.id, number: 7, provider_state: 'open',
      fetched_at: Time.current, journal_status: 'observed', journal_state: 'open',
      comparison: 'same'
    )
    assert_equal delivery.received_at, event.latest_signal_at
    event.update_columns(latest_signal_at: nil)
    snapshot.update_columns(git_host_connection_id: nil)

    Rails.application.load_tasks unless Rake::Task.task_defined?('redmine:git_host:backfill_issue_link_history')
    task = Rake::Task['redmine:git_host:backfill_issue_link_history']
    previous = ENV.delete('REDMINE_GIT_HOST_HISTORY_REPAIR')
    assert_raises(RuntimeError) { task.invoke }
    task.reenable
    ENV['REDMINE_GIT_HOST_HISTORY_REPAIR'] = '1'
    output, = capture_io { task.invoke }
    assert_match(/1 snapshots, 1 events/, output)
    assert_equal connection.id, snapshot.reload.git_host_connection_id
    assert_equal delivery.received_at, event.reload.latest_signal_at
    task.reenable
    output, = capture_io { task.invoke }
    assert_match(/0 snapshots, 0 events/, output)
  ensure
    ENV['REDMINE_GIT_HOST_HISTORY_REPAIR'] = previous if previous
    ENV.delete('REDMINE_GIT_HOST_HISTORY_REPAIR') unless previous
    task&.reenable
  end

  def test_operator_move_repair_requires_flag_and_preserves_command_history
    project = Project.find('ecookbook')
    destination = Project.find('onlinestore')
    issue = Issue.find(1)
    actor = User.find_by_login('jsmith')
    repository = Repository::Git.create!(
      project: project, identifier: 'moved-link-repair', url: '/tmp/moved-link-repair.git'
    )
    connection = GitHostConnection.new(
      project: project, repository: repository, provider: 'github',
      provider_instance: 'github.com', external_repository_id: '55120', sync_enabled: true
    )
    connection.secret = 'synthetic-test-only-secret'
    Redmine::GitHost::RepositoryLock.with_lock(repository.id) { connection.save! }
    link = GitHostChangeRequestIssueLink.create!(
      project: project, git_host_connection: connection, issue: issue, number: 7,
      active: true, version: 1, db_identity_sha256: Redmine::GitHost::DbIdentity.sha256(connection),
      last_actor_id: actor.id
    )
    link.commands.create!(
      project: project, git_host_connection: connection, command_id: SecureRandom.uuid,
      actor_id: actor.id, payload_sha256: 'c' * 64, result_active: true,
      result_version: 1, recorded_at: Time.current
    )
    issue.update_columns(project_id: destination.id)

    Rails.application.load_tasks unless Rake::Task.task_defined?('redmine:git_host:repair_moved_issue_links')
    task = Rake::Task['redmine:git_host:repair_moved_issue_links']
    previous = ENV.delete('REDMINE_GIT_HOST_MOVE_REPAIR')
    assert_raises(RuntimeError) { task.invoke }
    assert_equal true, link.reload.active?
    task.reenable
    ENV['REDMINE_GIT_HOST_MOVE_REPAIR'] = '1'
    output, = capture_io { task.invoke }
    assert_match(/invalidated: 1/, output)
    assert_equal false, link.reload.active?
    assert_equal 1, link.last_move_version
    assert_equal 1, link.commands.count
    task.reenable
    output, = capture_io { task.invoke }
    assert_match(/invalidated: 0/, output)
    assert_equal 1, link.commands.count
  ensure
    ENV['REDMINE_GIT_HOST_MOVE_REPAIR'] = previous if previous
    ENV.delete('REDMINE_GIT_HOST_MOVE_REPAIR') unless previous
    task&.reenable
  end
end
