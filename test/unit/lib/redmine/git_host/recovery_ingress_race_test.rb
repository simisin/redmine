# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../../../test_helper'
require 'timeout'
require 'redmine/git_host/ingress'

class Redmine::GitHost::RecoveryIngressRaceTest < ActiveSupport::TestCase
  self.use_transactional_tests = false

  setup do
    project = Project.find(1)
    @repository = Repository::Git.create!(
      project: project, identifier: "recovery-race-#{SecureRandom.hex(4)}", url: '/tmp/recovery-race.git'
    )
    @connection = GitHostConnection.new(
      project: project, repository: @repository, provider: 'github', provider_instance: 'github.com',
      external_repository_id: '12345', sync_enabled: true
    )
    @connection.secret = 'synthetic-secret-value'
    Redmine::GitHost::RepositoryLock.with_lock(@repository.id) { @connection.save! }
  end

  teardown do
    @connection&.deliveries&.delete_all
    @connection&.delete if @connection&.persisted?
    @repository&.destroy! if @repository&.persisted?
  end

  def test_signed_delivery_is_serialized_by_connection_row_lock
    entered = Queue.new
    release = Queue.new
    holder = Thread.new do
      ActiveRecord::Base.connection_pool.with_connection do
        GitHostConnection.transaction do
          locked = GitHostConnection.lock.find(@connection.id)
          locked.update_column(:active, true)
          entered << true
          release.pop
        end
      end
    end
    Timeout.timeout(10) { entered.pop }

    attempted = Queue.new
    receiver = Thread.new do
      ActiveRecord::Base.connection_pool.with_connection do
        connection = GitHostConnection.find(@connection.id)
        attempted << true
        Redmine::GitHost::Ingress.new.send(
          :record_delivery, connection, 'synthetic-race-delivery', 'a' * 64,
          'body:' + 'a' * 64,
          {sync_status: 'pending', ref: 'refs/heads/main', after_sha: 'b' * 40}, nil
        )
      end
    rescue ActiveRecord::StatementInvalid => e
      e
    end
    Timeout.timeout(10) { attempted.pop }
    sleep 0.05
    assert receiver.alive? unless ActiveRecord::Base.connection.adapter_name == 'SQLite'
    release << true
    Timeout.timeout(10) { holder.value }
    result = Timeout.timeout(10) { receiver.value }
    if result.is_a?(Array)
      assert_equal 202, result.first
      assert_equal 1, @connection.deliveries.where(delivery_id: 'synthetic-race-delivery', sync_status: 'pending').count
    else
      assert_kind_of ActiveRecord::StatementInvalid, result
      assert_equal 0, @connection.deliveries.where(delivery_id: 'synthetic-race-delivery').count
    end
  ensure
    release << true if release && holder&.alive?
    holder&.join(1)
    receiver&.join(1)
  end
end
