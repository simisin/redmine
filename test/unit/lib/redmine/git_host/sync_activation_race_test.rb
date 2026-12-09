# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../../../test_helper'
require 'timeout'

class Redmine::GitHost::SyncActivationRaceTest < ActiveSupport::TestCase
  self.use_transactional_tests = false

  setup do
    skip 'Git host sync is Linux-only' if Redmine::Platform.mswin?

    User.current = nil
    @project = Project.find(1)
    @repository = Repository::Git.create!(
      project: @project, identifier: "sync-race-#{SecureRandom.hex(4)}", url: '/tmp/sync-race.git'
    )
  end

  teardown do
    @issue&.destroy! if @issue&.persisted?
    if @repository&.persisted?
      GitHostConnection.where(repository_id: @repository.id).delete_all
      @repository.destroy!
    end
  end

  def test_direct_creation_during_activation_lock_remains_reference_only
    @issue = Issue.generate!(project: @project, status_id: 1)
    with_commit_actions do
      baseline_time = TimeEntry.count
      baseline_journals = Journal.count
      activation, activated, release = activate_and_hold

      begin
        wait_for(activated)
        assert @repository.reload.git_host_reference_only?

        creation = Thread.new do
          ActiveRecord::Base.connection_pool.with_connection do
            Changeset.create!(
              repository_id: @repository.id, revision: 'a' * 40, scmid: 'a' * 40,
              committed_on: Time.current, comments: "Fixes ##{@issue.id} @2h"
            ).id
          end
        end
        changeset_id = Timeout.timeout(10) { creation.value }

        assert_includes Changeset.find(changeset_id).issue_ids, @issue.id
        assert_equal 1, @issue.reload.status_id
        assert_equal baseline_time, TimeEntry.count
        assert_equal baseline_journals, Journal.count
      ensure
        release << true
        Timeout.timeout(10) { activation.value }
        Timeout.timeout(10) { creation.value } if creation
      end
    end
  end

  def test_fetch_and_explicit_rescan_wait_for_activation_lock
    @issue = Issue.generate!(project: @project, status_id: 1)
    changeset = Changeset.create!(
      repository: @repository, revision: 'b' * 40, scmid: 'b' * 40,
      committed_on: Time.current, comments: ''
    )
    changeset.update_column(:comments, "Fixes ##{@issue.id} @2h")
    @repository.update_columns(
      git_host_checkpoint_ref: 'refs/heads/main', git_host_checkpoint_sha: 'b' * 40
    )

    with_commit_actions do
      baseline_time = TimeEntry.count
      activation, activated, release = activate_and_hold
      workers = []
      started = Queue.new
      completed = Queue.new

      begin
        wait_for(activated)
        workers << Thread.new do
          ActiveRecord::Base.connection_pool.with_connection do
            repository = Repository::Git.find(@repository.id)
            repository.define_singleton_method(:fetch_changesets_unlocked) do |**_options|
              raise 'Fetch ran without the repository lock' unless Redmine::GitHost::RepositoryLock.held?(id)

              true
            end
            started << :fetch
            repository.fetch_changesets
            completed << :fetch
          end
        end
        workers << Thread.new do
          ActiveRecord::Base.connection_pool.with_connection do
            repository = Repository::Git.find(@repository.id)
            started << :rescan
            repository.scan_changesets_for_issue_ids
            completed << :rescan
          end
        end

        2.times { wait_for(started) }
        assert_raises(ThreadError) { completed.pop(true) }
      ensure
        release << true
        Timeout.timeout(10) { activation.value }
        workers.each { |worker| Timeout.timeout(10) { worker.value } }
      end

      assert_equal [:fetch, :rescan], [wait_for(completed), wait_for(completed)].sort
      assert_includes changeset.reload.issue_ids, @issue.id
      assert_equal 1, @issue.reload.status_id
      assert_equal baseline_time, TimeEntry.count
    end
  end

  private

  def activate_and_hold
    activated = Queue.new
    release = Queue.new
    repository_id = @repository.id
    project_id = @project.id
    thread = Thread.new do
      ActiveRecord::Base.connection_pool.with_connection do
        connection = GitHostConnection.new(
          project_id: project_id, provider: 'github', repository_id: repository_id,
          external_repository_id: '12345', provider_instance: 'github.com', sync_enabled: true
        )
        connection.secret = 'synthetic-secret-value'
        Redmine::GitHost::RepositoryLock.with_lock(repository_id) do
          connection.save!
          activated << connection.id
          release.pop
        end
      end
    end
    [thread, activated, release]
  end

  def wait_for(queue)
    Timeout.timeout(10) { queue.pop }
  end

  def with_commit_actions(&)
    with_settings(
      commit_ref_keywords: 'refs',
      commit_update_keywords: [{'keywords' => 'fixes', 'status_id' => '5'}],
      commit_logtime_enabled: '1',
      commit_logtime_activity_id: '9',
      &
    )
  end
end
