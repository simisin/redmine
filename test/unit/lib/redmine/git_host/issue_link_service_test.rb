# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../../../test_helper'
require 'digest'
require 'securerandom'
require 'redmine/git_host/issue_link_service'

class Redmine::GitHost::IssueLinkServiceTest < ActiveSupport::TestCase
  setup do
    @project = Project.find('ecookbook')
    @issue = Issue.find(1)
    @actor = User.find_by_login('jsmith')
    @service = Redmine::GitHost::IssueLinkService
  end

  def test_four_providers_link_and_project_last_observation_without_mutating_issue
    original_issue = @issue.attributes
    original_journals = @issue.journals.count

    %w[github gitlab bitbucket azure_devops].each_with_index do |provider, index|
      connection = sync_connection(provider, index)
      signed_event(connection, 7)
      snapshot(connection, 7, 'open')

      created = command(connection, 7, true, 0)
      assert_equal({active: true, version: 1, replayed: false, authoritative: false}, created)
      rows = @service.list(project_id: @project.id, issue_id: @issue.id, actor_id: @actor.id)[:links]
      row = rows.find { |item| item[:connection_id] == connection.id }
      assert_equal provider, row[:provider]
      assert_equal 'open', row[:last_provider_state]
      assert_equal 'recent', row[:observation_status]
      assert_equal false, row[:authoritative]
    end

    assert_equal original_issue, @issue.reload.attributes
    assert_equal original_journals, @issue.journals.count
  end

  def test_replay_returns_original_receipt_after_later_unlink_without_reactivation
    connection = sync_connection('github', 1)
    signed_event(connection, 7)
    snapshot(connection, 7, 'open')
    first_id = SecureRandom.uuid
    initial = command(connection, 7, true, 0, command_id: first_id)
    removed = command(connection, 7, false, 1)
    replayed = command(connection, 7, true, 0, command_id: first_id)

    assert_equal true, initial[:active]
    assert_equal({active: false, version: 2, replayed: false, authoritative: false}, removed)
    assert_equal({active: true, version: 1, replayed: true, authoritative: false}, replayed)
    assert_equal false, GitHostChangeRequestIssueLink.find_by!(git_host_connection_id: connection.id).active?
    assert_equal 2, GitHostChangeRequestIssueLinkCommand.count
    assert_refused(:conflict, 'command_conflict') do
      command(connection, 7, false, 0, command_id: first_id)
    end
    assert_refused(:conflict, 'version_conflict') do
      command(connection, 7, true, 1)
    end
  end

  def test_project_moves_invalidate_both_project_links_and_old_active_replays
    source = @project
    destination = Project.find('onlinestore')
    source_connection = sync_connection('github', 20)
    signed_event(source_connection, 7)
    snapshot(source_connection, 7, 'open')
    original_key = SecureRandom.uuid
    assert_equal 1, command(source_connection, 7, true, 0, command_id: original_key)[:version]
    source_link = GitHostChangeRequestIssueLink.find_by!(git_host_connection_id: source_connection.id)

    @issue.project = destination
    assert @issue.save!
    assert_equal false, source_link.reload.active?
    assert_equal 1, source_link.last_move_version
    assert_equal 1, source_link.commands.count
    assert_refused(:not_found, 'not_found') do
      @service.list(project_id: source.id, issue_id: @issue.id, actor_id: @actor.id)
    end

    @project = destination
    @actor = User.find(1)
    assert_equal [], @service.list(project_id: destination.id, issue_id: @issue.id, actor_id: @actor.id)[:links]
    destination_connection = sync_connection('github', 21)
    signed_event(destination_connection, 8)
    snapshot(destination_connection, 8, 'open')
    destination_key = SecureRandom.uuid
    assert_equal 1, command(destination_connection, 8, true, 0, command_id: destination_key)[:version]
    destination_link = GitHostChangeRequestIssueLink.find_by!(git_host_connection_id: destination_connection.id)
    assert_equal [destination_connection.id], @service.list(
      project_id: destination.id, issue_id: @issue.id, actor_id: @actor.id
    )[:links].map { |row| row.fetch(:connection_id) }

    @issue.project = source
    assert @issue.save!
    assert_equal false, destination_link.reload.active?
    assert_equal 1, destination_link.last_move_version
    @project = source
    @actor = User.find_by_login('jsmith')
    assert_equal true, @service.list(project_id: source.id, issue_id: @issue.id, actor_id: @actor.id)[:links].sole[:correction_required]
    assert_refused(:conflict, 'refresh_required') do
      command(source_connection, 7, true, 0, command_id: original_key)
    end

    assert_equal 2, command(source_connection, 7, true, 1)[:version]
    @issue.project = destination
    assert @issue.save!
    assert_equal false, source_link.reload.active?
    assert_equal 2, source_link.last_move_version
    @project = destination
    @actor = User.find(1)
    assert_equal true, @service.list(project_id: destination.id, issue_id: @issue.id, actor_id: @actor.id)[:links].sole[:correction_required]
    assert_refused(:conflict, 'refresh_required') do
      command(destination_connection, 8, true, 0, command_id: destination_key)
    end
    assert_equal 2, source_link.commands.count
    assert_equal 1, destination_link.commands.count
  end

  def test_old_project_links_do_not_consume_destination_capacity
    source = @project
    source_connection = sync_connection('github', 22)
    (1..20).each { |number| raw_link(source_connection, number) }

    destination = Project.find('onlinestore')
    @issue.project = destination
    assert @issue.save!
    assert_equal 20, GitHostChangeRequestIssueLink.where(issue_id: @issue.id, project_id: source.id).count
    assert_equal 0, GitHostChangeRequestIssueLink.where(issue_id: @issue.id, project_id: destination.id).count

    @project = destination
    @actor = User.find(1)
    destination_connection = sync_connection('github', 23)
    signed_event(destination_connection, 7)
    snapshot(destination_connection, 7, 'open')
    assert_equal 1, command(destination_connection, 7, true, 0)[:version]
    (100..118).each { |number| raw_link(destination_connection, number) }
    assert_equal 20, @service.list(project_id: destination.id, issue_id: @issue.id, actor_id: @actor.id)[:links].length
    assert_refused(:conflict, 'capacity_reached') { command(destination_connection, 200, true, 0) }

    @issue.project = source
    assert @issue.save!
    @project = source
    assert_equal 20, @service.list(project_id: source.id, issue_id: @issue.id, actor_id: @actor.id)[:links].length
  end

  def test_parent_move_invalidates_child_links_and_transaction_rollback_restores_them
    child = Issue.create!(
      project: @project, tracker: Tracker.find(2), status: @issue.status,
      subject: 'Linked child to move', author: @actor,
      priority: @issue.priority, parent_issue_id: @issue.id
    )
    @issue.reload
    connection = sync_connection('github', 24)
    parent_link = raw_link(connection, 7)
    child_link = raw_link(connection, 8, issue: child)
    destination = Project.find('onlinestore')

    Issue.transaction do
      @issue.project = destination
      assert @issue.save!
      assert_equal destination.id, child.reload.project_id
      assert_equal false, parent_link.reload.active?
      assert_equal false, child_link.reload.active?
      assert_equal 1, parent_link.last_move_version
      assert_equal 1, child_link.last_move_version
      raise ActiveRecord::Rollback
    end

    assert_equal @project.id, @issue.reload.project_id
    assert_equal @project.id, child.reload.project_id
    assert_equal true, parent_link.reload.active?
    assert_equal true, child_link.reload.active?
    assert_equal 0, parent_link.last_move_version
    assert_equal 0, child_link.last_move_version

    destination.trackers = [@issue.tracker]
    @issue.project = destination
    assert_not @issue.save
    assert_equal @project.id, @issue.reload.project_id
    assert_equal @project.id, child.reload.project_id
    assert_equal true, parent_link.reload.active?
    assert_equal true, child_link.reload.active?
    assert_equal 0, parent_link.last_move_version
    assert_equal 0, child_link.last_move_version
  end

  def test_initial_link_requires_recent_observed_snapshot_without_later_signed_event
    connection = sync_connection('github', 2)
    signed_event(connection, 7)
    assert_refused(:conflict, 'snapshot_required') { command(connection, 7, true, 0) }
    old = snapshot(connection, 7, 'open', fetched_at: 11.minutes.ago)
    assert_refused(:conflict, 'snapshot_required') { command(connection, 7, true, 0) }
    old.update!(fetched_at: Time.current)
    signed_event(connection, 7, delivery_id: 'later', when_at: 1.minute.from_now)
    assert_refused(:conflict, 'snapshot_required') { command(connection, 7, true, 0) }
    assert_equal 0, GitHostChangeRequestIssueLink.count
    assert_equal 0, GitHostChangeRequestIssueLinkCommand.count
  end

  def test_legacy_or_rebound_snapshot_cannot_activate_and_manager_can_correct_old_link
    connection = sync_connection('github', 3)
    signed_event(connection, 7)
    old = snapshot(connection, 7, 'open')
    old.provider_snapshot_run.update_columns(db_identity_sha256: nil)
    assert_refused(:conflict, 'snapshot_required') { command(connection, 7, true, 0) }
    old.provider_snapshot_run.update_columns(db_identity_sha256: Redmine::GitHost::DbIdentity.sha256(connection))
    command(connection, 7, true, 0)

    connection.update_columns(provider: 'gitlab', provider_instance: 'gitlab.example.test', external_repository_id: '67890')
    correction = @service.list(project_id: @project.id, issue_id: @issue.id, actor_id: @actor.id)[:links].sole
    assert_equal true, correction[:correction_required]
    assert_not correction.key?(:last_provider_state)
    assert_not correction.key?(:provider)
    assert_refused(:conflict, 'refresh_required') { command(connection, 7, true, 1) }
    assert_equal false, command(connection, 7, false, 1)[:active]
  end

  def test_missing_link_and_permission_denial_make_no_write
    connection = sync_connection('github', 4)
    assert_refused(:conflict, 'missing_link') { command(connection, 7, false, 0) }
    other_issue = Issue.find(6)
    assert_refused(:not_found, 'not_found') do
      @service.command(project_id: @project.id, issue_id: other_issue.id, actor_id: @actor.id,
                       attributes: attributes(connection, 7, true, 0))
    end
    assert_equal 0, GitHostChangeRequestIssueLink.count
  end

  def test_private_and_tracker_hidden_issues_are_not_linkable_or_readable
    connection = sync_connection('github', 11)
    reader = User.find_by_login('dlopper')
    @issue.update_columns(is_private: true)
    assert_not @issue.reload.visible?(reader)
    assert_refused(:not_found, 'not_found') do
      @service.list(project_id: @project.id, issue_id: @issue.id, actor_id: reader.id)
    end
    assert_refused(:not_found, 'not_found') do
      @service.command(project_id: @project.id, issue_id: @issue.id, actor_id: reader.id,
                       attributes: attributes(connection, 7, true, 0))
    end

    @issue.update_columns(is_private: false)
    role = Role.find(1)
    role.set_permission_trackers(:view_issues, [2])
    role.save!
    assert_not @issue.reload.visible?(@actor)
    assert_refused(:not_found, 'not_found') do
      @service.list(project_id: @project.id, issue_id: @issue.id, actor_id: @actor.id)
    end
    assert_refused(:not_found, 'not_found') { command(connection, 7, true, 0) }
    assert_equal 0, GitHostChangeRequestIssueLink.count
  end

  def test_cross_project_connection_is_hidden_and_makes_no_write
    connection = sync_connection('github', 12)
    other_project = Project.find('onlinestore')
    connection.update_columns(project_id: other_project.id)
    Redmine::GitHost::RepositoryLock.expects(:with_lock).never
    assert_refused(:not_found, 'not_found') { command(connection, 7, true, 0) }
    assert_equal 0, GitHostChangeRequestIssueLink.count
    assert_equal 0, GitHostChangeRequestIssueLinkCommand.count
  end

  def test_cross_project_repository_is_rejected_before_locking
    connection = sync_connection('github', 17)
    connection.repository.update_columns(project_id: Project.find('onlinestore').id)
    Redmine::GitHost::RepositoryLock.expects(:with_lock).never
    assert_refused(:not_found, 'not_found') { command(connection, 7, true, 0) }
    assert_equal 0, GitHostChangeRequestIssueLinkCommand.count
  end

  def test_noop_records_a_command_without_changing_link_version
    connection = sync_connection('github', 13)
    signed_event(connection, 7)
    snapshot(connection, 7, 'open')
    assert_equal 1, command(connection, 7, true, 0)[:version]
    assert_equal({active: true, version: 1, replayed: false, authoritative: false}, command(connection, 7, true, 1))
    assert_equal 2, GitHostChangeRequestIssueLinkCommand.count
    assert_equal 1, GitHostChangeRequestIssueLink.find_by!(git_host_connection_id: connection.id).version
  end

  def test_capacity_refuses_new_commands_but_keeps_exact_replay_available
    connection = sync_connection('github', 14)
    signed_event(connection, 7)
    snapshot(connection, 7, 'open')
    key = SecureRandom.uuid
    assert_equal 1, command(connection, 7, true, 0, command_id: key)[:version]
    original_cap = @service::MAX_COMMANDS
    @service.send(:remove_const, :MAX_COMMANDS)
    @service.const_set(:MAX_COMMANDS, 1)
    assert_refused(:conflict, 'capacity_reached') { command(connection, 7, false, 1) }
    assert_equal true, command(connection, 7, true, 0, command_id: key)[:replayed]
    assert_equal 1, GitHostChangeRequestIssueLinkCommand.count
  ensure
    if original_cap
      @service.send(:remove_const, :MAX_COMMANDS)
      @service.const_set(:MAX_COMMANDS, original_cap)
    end
  end

  def test_inactive_connection_and_relation_permission_hide_correction_from_ordinary_reader
    connection = sync_connection('github', 5)
    signed_event(connection, 7)
    snapshot(connection, 7, 'open')
    activation_id = SecureRandom.uuid
    command(connection, 7, true, 0, command_id: activation_id)
    Role.find_by!(name: 'Developer').remove_permission!(:manage_issue_relations)
    reader = User.find_by_login('dlopper')
    assert_equal true, reader.allowed_to?(:view_changesets, @project)
    assert_equal false, reader.allowed_to?(:manage_issue_relations, @project)

    connection.update_columns(active: false)
    ordinary = @service.list(project_id: @project.id, issue_id: @issue.id, actor_id: reader.id)
    assert_equal [], ordinary[:links]
    correction = @service.list(project_id: @project.id, issue_id: @issue.id, actor_id: @actor.id)[:links].sole
    assert_equal true, correction[:correction_required]
    assert_not correction.key?(:last_provider_state)
    assert_refused(:forbidden, 'forbidden') do
      @service.command(project_id: @project.id, issue_id: @issue.id, actor_id: reader.id,
                       attributes: attributes(connection, 7, false, 1))
    end
    assert_refused(:conflict, 'refresh_required') do
      command(connection, 7, true, 0, command_id: activation_id)
    end
    assert_equal false, command(connection, 7, false, 1)[:active]
  end

  def test_link_capacity_counts_tombstones_and_refuses_the_twenty_first_row
    connection = sync_connection('github', 6)
    digest = Redmine::GitHost::DbIdentity.sha256(connection)
    20.times do |index|
      GitHostChangeRequestIssueLink.create!(
        project: @project, issue: @issue, git_host_connection: connection,
        number: index + 1, active: false, version: 1,
        db_identity_sha256: digest, last_actor_id: @actor.id
      )
    end
    assert_equal 20, @service.list(project_id: @project.id, issue_id: @issue.id, actor_id: @actor.id)[:links].size
    assert_refused(:conflict, 'capacity_reached') { command(connection, 21, true, 0) }
    assert_equal 20, GitHostChangeRequestIssueLink.count
    assert_equal 0, GitHostChangeRequestIssueLinkCommand.count
  end

  def test_projection_marks_different_stale_and_later_event_without_claiming_current_state
    connection = sync_connection('github', 7)
    signed_event(connection, 7)
    observation = snapshot(connection, 7, 'closed')
    command(connection, 7, true, 0)
    assert_equal 'needs_refresh', projection(connection)[:observation_status]
    assert_equal 'closed', projection(connection)[:last_provider_state]

    observation.update!(provider_state: 'open', comparison: 'same', fetched_at: 11.minutes.ago)
    connection.change_request_events.update_all(event_at: 12.minutes.ago, latest_signal_at: 12.minutes.ago)
    connection.deliveries.update_all(received_at: 12.minutes.ago)
    assert_equal 'stale', projection(connection)[:observation_status]
    observation.update!(fetched_at: Time.current)
    signed_event(connection, 7, delivery_id: 'delayed', when_at: 1.minute.from_now)
    assert_equal 'needs_refresh', projection(connection)[:observation_status]
    observation.update!(journal_status: 'conflict', journal_state: nil, comparison: 'indeterminate')
    assert_equal 'indeterminate', projection(connection)[:observation_status]
  end

  def test_later_old_writer_null_snapshot_blocks_an_older_indexed_state
    connection = sync_connection('github', 18)
    signed_event(connection, 7)
    snapshot(connection, 7, 'open')
    command(connection, 7, true, 0)
    assert_equal 'recent', projection(connection)[:observation_status]

    later = snapshot(connection, 7, 'closed', fetched_at: 1.second.from_now)
    later.provider_snapshot_run.update_columns(db_identity_sha256: nil)
    later.update_columns(git_host_connection_id: nil)
    row = projection(connection)
    assert_nil row[:last_provider_state]
    assert_equal 'unavailable', row[:observation_status]
    command(connection, 7, false, 1)
    assert_refused(:conflict, 'snapshot_required') { command(connection, 7, true, 2) }

    later.update_columns(git_host_connection_id: connection.id)
    assert_refused(:conflict, 'snapshot_required') { command(connection, 7, true, 2) }
  end

  def test_null_snapshot_cutover_barrier_is_global_to_the_number
    first = sync_connection('github', 19)
    second = sync_connection('gitlab', 20)
    [first, second].each do |connection|
      signed_event(connection, 7)
      snapshot(connection, 7, 'open')
      command(connection, 7, true, 0)
    end
    assert_equal 'recent', projection(first)[:observation_status]
    unknown = snapshot(second, 7, 'closed', fetched_at: 1.second.from_now)
    unknown.update_columns(git_host_connection_id: nil)

    assert_equal 'unavailable', projection(first)[:observation_status]
    assert_equal 'unavailable', projection(second)[:observation_status]
    unknown.update_columns(git_host_connection_id: second.id)
    assert_equal 'recent', projection(first)[:observation_status]
    assert_equal 'needs_refresh', projection(second)[:observation_status]
  end

  def test_null_event_signal_blocks_activation_and_requires_refresh
    connection = sync_connection('github', 21)
    event = signed_event(connection, 7)
    snapshot(connection, 7, 'open')
    command(connection, 7, true, 0)
    event.update_columns(latest_signal_at: nil)
    assert_equal 'needs_refresh', projection(connection)[:observation_status]
    command(connection, 7, false, 1)
    assert_refused(:conflict, 'snapshot_required') { command(connection, 7, true, 2) }
  end

  def test_latest_snapshot_is_isolated_by_connection_for_the_same_number
    first = sync_connection('github', 22)
    second = sync_connection('gitlab', 23)
    signed_event(first, 7)
    signed_event(second, 7)
    snapshot(first, 7, 'open')
    snapshot(second, 7, 'merged', fetched_at: 1.second.from_now)
    command(first, 7, true, 0)
    command(second, 7, true, 0)

    assert_equal 'open', projection(first)[:last_provider_state]
    assert_equal 'merged', projection(second)[:last_provider_state]
  end

  def test_get_does_not_wait_for_repository_file_lock_and_rejects_mid_read_link_change
    connection = sync_connection('github', 8)
    signed_event(connection, 7)
    snapshot(connection, 7, 'open')
    command(connection, 7, true, 0)
    digest = Redmine::GitHost::DbIdentity.sha256(connection)
    (8..26).each do |number|
      GitHostChangeRequestIssueLink.create!(
        project: @project, issue: @issue, git_host_connection: connection,
        number: number, active: false, version: 1,
        db_identity_sha256: digest, last_actor_id: @actor.id
      )
    end
    entered = Queue.new
    release = Queue.new
    holder = Thread.new do
      Redmine::GitHost::RepositoryLock.with_lock(connection.repository_id) do
        entered << true
        release.pop
      end
    end
    entered.pop
    started = Process.clock_gettime(Process::CLOCK_MONOTONIC)
    assert_equal 20, @service.list(project_id: @project.id, issue_id: @issue.id, actor_id: @actor.id)[:links].size
    assert_operator Process.clock_gettime(Process::CLOCK_MONOTONIC) - started, :<, 2.0
    release << true
    holder.join

    link = GitHostChangeRequestIssueLink.find_by!(git_host_connection_id: connection.id)
    target = @service.singleton_class
    original = target.instance_method(:authorize!)
    calls = 0
    target.send(:define_method, :authorize!) do |*args, **kwargs|
      calls += 1
      link.update_columns(version: 2) if calls == 2
      original.bind_call(self, *args, **kwargs)
    end
    assert_refused(:conflict, 'refresh_required') do
      @service.list(project_id: @project.id, issue_id: @issue.id, actor_id: @actor.id)
    end
  ensure
    release << true if holder&.alive?
    holder&.join
    target&.send(:define_method, :authorize!, original) if original
  end

  def test_invalid_command_types_and_ids_fail_before_any_write
    connection = sync_connection('github', 9)
    valid = attributes(connection, 7, true, 0)
    [
      valid.merge('connection_id' => '1'),
      valid.merge('number' => 0),
      valid.merge('number' => 2**63),
      valid.merge('active' => 'true'),
      valid.merge('expected_version' => 1.0),
      valid.merge('command_id' => 12345678),
      valid.merge('command_id' => valid['command_id'].upcase),
      valid.merge('extra' => 'value')
    ].each do |invalid|
      assert_refused(:bad_request, 'invalid_request') do
        @service.command(project_id: @project.id, issue_id: @issue.id, actor_id: @actor.id, attributes: invalid)
      end
    end
    assert_equal 0, GitHostChangeRequestIssueLink.count
  end

  def test_get_rechecks_project_visibility_after_the_read_transaction
    connection = sync_connection('github', 10)
    signed_event(connection, 7)
    snapshot(connection, 7, 'open')
    command(connection, 7, true, 0)
    target = @service.singleton_class
    original = target.instance_method(:authorize!)
    calls = 0
    target.send(:define_method, :authorize!) do |*args, **kwargs|
      calls += 1
      EnabledModule.where(project_id: args.first.id, name: 'issue_tracking').delete_all if calls == 2
      original.bind_call(self, *args, **kwargs)
    end
    assert_refused(:not_found, 'not_found') do
      @service.list(project_id: @project.id, issue_id: @issue.id, actor_id: @actor.id)
    end
  ensure
    target&.send(:define_method, :authorize!, original) if original
  end

  def test_get_rechecks_connection_identity_after_the_read_transaction
    connection = sync_connection('github', 15)
    signed_event(connection, 7)
    snapshot(connection, 7, 'open')
    command(connection, 7, true, 0)
    target = @service.singleton_class
    original = target.instance_method(:authorize!)
    calls = 0
    target.send(:define_method, :authorize!) do |*args, **kwargs|
      calls += 1
      connection.update_columns(external_repository_id: 'different-repository') if calls == 2
      original.bind_call(self, *args, **kwargs)
    end
    assert_refused(:conflict, 'refresh_required') do
      @service.list(project_id: @project.id, issue_id: @issue.id, actor_id: @actor.id)
    end
  ensure
    target&.send(:define_method, :authorize!, original) if original
  end

  def test_get_rechecks_old_writer_cutover_barrier_before_render
    connection = sync_connection('github', 24)
    signed_event(connection, 7)
    current = snapshot(connection, 7, 'open')
    command(connection, 7, true, 0)
    target = @service.singleton_class
    original = target.instance_method(:authorize!)
    calls = 0
    target.send(:define_method, :authorize!) do |*args, **kwargs|
      calls += 1
      current.update_columns(git_host_connection_id: nil) if calls == 2
      original.bind_call(self, *args, **kwargs)
    end
    assert_refused(:conflict, 'refresh_required') do
      @service.list(project_id: @project.id, issue_id: @issue.id, actor_id: @actor.id)
    end
  ensure
    target&.send(:define_method, :authorize!, original) if original
  end

  def test_post_returns_unavailable_before_db_write_when_repository_lock_is_contended
    connection = sync_connection('github', 16)
    entered = Queue.new
    release = Queue.new
    holder = Thread.new do
      Redmine::GitHost::RepositoryLock.with_lock(connection.repository_id) do
        entered << true
        release.pop
      end
    end
    entered.pop
    started = Process.clock_gettime(Process::CLOCK_MONOTONIC)
    assert_refused(:service_unavailable, 'temporarily_unavailable') { command(connection, 7, true, 0) }
    assert_operator Process.clock_gettime(Process::CLOCK_MONOTONIC) - started, :<, 2.0
    assert_equal 0, GitHostChangeRequestIssueLink.count
    assert_equal 0, GitHostChangeRequestIssueLinkCommand.count
  ensure
    release << true if holder&.alive?
    holder&.join
  end

  def test_supported_server_adapters_use_nonblocking_row_locks
    adapter = ActiveRecord::Base.connection.adapter_name
    sql = @service.locked(Repository).to_sql
    if adapter.match?(/mysql|postgres|trilogy/i)
      assert_match(/FOR UPDATE NOWAIT\z/, sql)
    else
      assert_no_match(/FOR UPDATE NOWAIT\z/, sql)
    end
  end

  private

  def command(connection, number, active, version, command_id: SecureRandom.uuid)
    @service.command(
      project_id: @project.id, issue_id: @issue.id, actor_id: @actor.id,
      attributes: attributes(connection, number, active, version, command_id: command_id)
    )
  end

  def attributes(connection, number, active, version, command_id: SecureRandom.uuid)
    {
      'connection_id' => connection.id, 'number' => number, 'active' => active,
      'expected_version' => version, 'command_id' => command_id
    }
  end

  def assert_refused(status, code, &)
    error = assert_raises(@service::Refused, &)
    assert_equal status, error.status
    assert_equal code, error.code
  end

  def projection(connection)
    @service.list(project_id: @project.id, issue_id: @issue.id, actor_id: @actor.id)[:links]
      .find { |link| link[:connection_id] == connection.id }
  end

  def raw_link(connection, number, issue: @issue)
    GitHostChangeRequestIssueLink.create!(
      project: connection.project, git_host_connection: connection, issue: issue,
      number: number, active: true, version: 1, last_move_version: 0,
      db_identity_sha256: Redmine::GitHost::DbIdentity.sha256(connection), last_actor_id: @actor.id
    )
  end

  def sync_connection(provider, index)
    repository = Repository::Git.create!(
      project: @project, identifier: "links-#{provider}-#{index}", url: "/tmp/links-#{provider}-#{index}.git"
    )
    instance, external_id, secret = case provider
                                    when 'github'
                                      ['github.com', '12345', 'synthetic-secret-value']
                                    when 'gitlab'
                                      ['gitlab.example.test', '12345', 'whsec_' + Base64.strict_encode64('synthetic-gitlab-key')]
                                    when 'bitbucket'
                                      ['bitbucket.org', '{12345678-1234-4234-8234-123456789abc}', 'synthetic-secret-value']
                                    when 'azure_devops'
                                      ['dev.azure.com/example', '12345678-1234-4234-8234-123456789abc', 'username:synthetic-password']
                                    end
    connection = GitHostConnection.new(
      project: @project, provider: provider, repository: repository,
      provider_instance: instance, external_repository_id: external_id, sync_enabled: true
    )
    connection.secret = secret
    Redmine::GitHost::RepositoryLock.with_lock(repository.id) { connection.save! }
    connection
  end

  def signed_event(connection, number, delivery_id: SecureRandom.uuid, when_at: 2.seconds.ago)
    digest = Digest::SHA256.hexdigest(delivery_id)
    delivery = connection.deliveries.create!(
      delivery_id: delivery_id, body_sha256: digest, replay_key: "id:#{digest}", received_at: when_at
    )
    connection.change_request_events.create!(
      git_host_delivery: delivery, number: number, title: 'Synthetic request', state: 'open',
      action: 'opened', url: 'https://example.test/request/7', event_at: when_at
    )
  end

  def snapshot(connection, number, state, fetched_at: Time.current)
    run = connection.provider_snapshot_runs.create!(
      repository: connection.repository, run_id: SecureRandom.uuid,
      binding_sha256: 'a' * 64, page_sha256: 'b' * 64,
      db_identity_sha256: Redmine::GitHost::DbIdentity.sha256(connection),
      after_number: 0, has_more: false, item_count: 1, recorded_at: Time.current
    )
    run.snapshots.create!(
      git_host_connection_id: connection.id,
      number: number, provider_state: state, fetched_at: fetched_at,
      journal_status: 'observed', journal_state: 'open', journal_event_at: 2.seconds.ago,
      comparison: state == 'open' ? 'same' : 'different'
    )
  end
end
