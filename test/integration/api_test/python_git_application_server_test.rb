# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'
require 'tmpdir'
require 'redmine/git_host/db_identity'

# Run alone against a fresh disposable database. The migration forbids deleting the proof ledger.
class PythonGitApplicationServerTest < ActiveSupport::TestCase
  self.use_transactional_tests = false

  def test_approval_reopening_and_import
    skip 'Requires an isolated application database' unless ENV['REDMINE_SERVER_TEST_APPROVAL_READER']

    @config = ActiveRecord::Base.connection_db_config
    assert Rails.env.test?
    assert_match(/_application_test\z/, @config.database)
    assert_includes %w[postgresql mysql2 trilogy], @config.adapter
    assert_empty GitHostPushHeadApplication.all
    project = Project.find('ecookbook')
    @repo = Repository::Git.create!(:project => project, :identifier => 'application-git', :url => '/tmp/fixture.git')
    @connection = GitHostConnection.new(
      :project => project, :repository => @repo, :provider => 'github', :provider_instance => 'github.com',
      :external_repository_id => '345', :sync_enabled => true
    )
    @connection.secret = SecureRandom.hex(20)
    Redmine::GitHost::RepositoryLock.with_lock(@repo.id) {@connection.save!}

    Dir.mktmpdir do |directory|
      @directory = directory
      data = invoke('prepare')
      @repo.update_columns(:url => data['mirror'], :git_host_checkpoint_ref => 'refs/heads/main',
                           :git_host_checkpoint_sha => data['base'])
      Changeset.generate!(:repository => @repo, :revision => data['base'], :scmid => data['base'])
      GitHostPushHeadApplyPolicy.create!(
        :git_host_connection => @connection, :enabled => true, :generation => 7,
        :deployment_id => data['deployment'], :policy_sha256 => data['digest']
      )
      audit(data, 'run')
      result = invoke('queue')
      assert_equal 1, result['observations']
      assert_equal result['queued'], result['replay']
      assert_equal %w[pending pending blocked], result['states']
      app = GitHostPushHeadApplication.sole
      assert_predicate app, :valid?
      assert_equal 'blocked', app.status
      assert_equal data['base'], @repo.reload.git_host_checkpoint_sha
      assert_equal app.receipt.stringify_keys.merge('status' => 'pending'), result['queued']

      fresh = audit(data, 'fresh')
      scheduled = ENV['REDMINE_SERVER_TEST_SCHEDULE'] == '1'
      action = scheduled ? 'schedule' : 'reopen'
      result = invoke(action, :application_id => app.id, :target_digest => app.target_digest)
      if scheduled
        run = result.fetch('scheduled')
        assert_equal 'fetch_failed', run['lost']
        assert_equal 'binding_mismatch', run['config']
        assert_equal 1, run.dig('changed', 'errors')
        assert_equal ['pending', 2], run['state']
        assert_equal data['base'], run['checkpoint']
        assert_equal [true, false, false, false], run['updates']
        assert_equal 1, run['transfers']
        assert_equal 1, run.dig('empty', 'empty')
      end
      assert_equal 1, result['observations']
      assert_equal 'reopened', result.dig('reopened', 'status')
      assert_equal 'already_recorded', result.dig('replay', 'status')
      ledger = GitHostPushHeadApplicationReconciliation.sole
      assert_predicate ledger, :valid?
      assert_equal fresh.id, ledger.fresh_audit_id
      assert_equal 3, ledger.prior_attempt_count
      assert_equal 1, result.dig('failed', 'retrying')
      assert_equal 1, result['count']
      assert_equal 1, result.dig('completed', 'completed')
      assert_equal 'completed', app.reload.status
      assert_equal app.receipt.stringify_keys, result['receipt']
      assert_equal data['head'], @repo.reload.git_host_checkpoint_sha
      assert_equal 4, @repo.changesets.count
      assert_equal 2, @repo.changesets.find_by!(:scmid => data['head']).parents.count
    end
  end

  private

  def audit(data, key)
    now = Time.current.utc.change(:usec => 0)
    GitHostPushHeadAuditRun.create!(
      :git_host_connection => @connection, :repository => @repo, :provider => 'github', :ref => 'refs/heads/main',
      :run_id => data[key], :request_fingerprint => SecureRandom.hex(32), :deployment_id => data['deployment'],
      :policy_generation => 7, :binding_digest => Redmine::GitHost::DbIdentity.sha256(@connection),
      :checkpoint_sha => data['base'], :provider_head_sha => data['head'], :classification => 'head_diverged_at_read',
      :binding_config_sha256 => 'b' * 64, :mirror_config_sha256 => 'd' * 64,
      :binding_file_identity_sha256 => 'c' * 64, :mirror_file_identity_sha256 => 'e' * 64,
      :checked_at => now, :recorded_at => now, :config_checked_at => now, :authoritative => false, :work_present => false
    )
  end

  def invoke(action, ticket = nil)
    postgres = @config.adapter == 'postgresql'
    env = {
      'REDMINE_GIT_APPROVAL_DB_ENGINE' => postgres ? 'postgresql' : 'mysql',
      'REDMINE_GIT_APPROVAL_DB_SOCKET' => @config.configuration_hash.fetch(postgres ? :host : :socket),
      'REDMINE_GIT_APPROVAL_DB_NAME' => @config.database,
      'REDMINE_GIT_APPROVAL_DB_USER' => ENV.fetch('REDMINE_SERVER_TEST_APPROVAL_READER'),
      'REDMINE_GIT_APPROVAL_DB_WRITER' => ENV.fetch('REDMINE_SERVER_TEST_APPROVAL_WRITER'),
      'REDMINE_GIT_SYNC_NATIVE_DB_USER' => ENV.fetch('REDMINE_SERVER_TEST_IMPORT_READER'),
      'REDMINE_GIT_SYNC_NATIVE_DB_WRITER' => ENV.fetch('REDMINE_SERVER_TEST_IMPORT_WRITER')
    }
    output, error, status = Open3.capture3(
      env, ENV.fetch('REDMINE_SERVER_TEST_PYTHON'), '-I', '-S', '-B',
      Rails.root.join('python_tests/git_application_server.py').to_s,
      :stdin_data => JSON.generate([@directory, @connection.id, @repo.id, @repo.project_id, action, ticket])
    )
    assert status.success?, error
    JSON.parse(output)
  end
end
