# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../../../test_helper'
require 'securerandom'
require 'timeout'
require 'redmine/git_host/issue_link_service'
require 'redmine/git_host/repository_lock'

class Redmine::GitHost::IssueLinkNowaitRaceTest < ActiveSupport::TestCase
  self.use_transactional_tests = false

  setup do
    skip 'Row NOWAIT is unavailable on this adapter' unless
      ActiveRecord::Base.connection.adapter_name.match?(/mysql|postgres|trilogy/i)

    User.current = nil
    @project = Project.find('ecookbook')
    @issue = Issue.find(1)
    @actor = User.find_by_login('jsmith')
    @repository = Repository::Git.create!(
      project: @project, identifier: "issue-link-nowait-#{SecureRandom.hex(4)}", url: '/tmp/issue-link-nowait.git'
    )
    @connection = GitHostConnection.new(
      project: @project, repository: @repository, provider: 'github', provider_instance: 'github.com',
      external_repository_id: '55120', sync_enabled: true
    )
    @connection.secret = 'synthetic-test-only-secret'
    Redmine::GitHost::RepositoryLock.with_lock(@repository.id) { @connection.save! }
  end

  teardown do
    @connection&.destroy! if @connection&.persisted?
    @repository&.destroy! if @repository&.persisted?
  end

  def test_other_repository_issue_row_lock_returns_temporary_unavailability
    entered = Queue.new
    release = Queue.new
    issue_id = @issue.id
    holder = Thread.new do
      ActiveRecord::Base.connection_pool.with_connection do
        Issue.transaction do
          Issue.lock('FOR UPDATE').find(issue_id)
          entered << true
          release.pop
        end
      end
    end
    Timeout.timeout(10) { entered.pop }

    error = assert_raises(Redmine::GitHost::IssueLinkService::Refused) do
      Timeout.timeout(10) do
        Redmine::GitHost::IssueLinkService.command(
          project_id: @project.id, issue_id: @issue.id, actor_id: @actor.id,
          attributes: {
            'connection_id' => @connection.id, 'number' => 7, 'active' => false,
            'expected_version' => 0, 'command_id' => SecureRandom.uuid
          }
        )
      end
    end
    assert_equal :service_unavailable, error.status
    assert_equal 'temporarily_unavailable', error.code
    assert_equal 0, GitHostChangeRequestIssueLink.where(git_host_connection_id: @connection.id).count
    assert_equal 0, GitHostChangeRequestIssueLinkCommand.where(git_host_connection_id: @connection.id).count
  ensure
    release << true if holder&.alive?
    Timeout.timeout(10) { holder&.value }
  end
end
