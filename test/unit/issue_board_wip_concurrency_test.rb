# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'timeout'
require_relative '../test_helper'

class IssueBoardWipConcurrencyTest < ActiveSupport::TestCase
  self.use_transactional_tests = false

  setup do
    IssueBoardLimit.where(:project_id => 1, :issue_status_id => 2).delete_all
  end

  teardown do
    IssueBoardLimit.where(:project_id => 1, :issue_status_id => 2).delete_all
  end

  def test_two_moves_compete_for_one_available_slot
    IssueBoardLimit.create!(:project_id => 1, :issue_status_id => 2, :maximum_issues => 2)
    ready = Queue.new
    start = Queue.new
    threads = [1, 3].map do |issue_id|
      Thread.new do
        ActiveRecord::Base.connection_pool.with_connection do
          User.current = User.find(1)
          issue = Issue.find(issue_id)
          issue.status_id = 2
          ready << true
          start.pop
          issue.save
        rescue ActiveRecord::StatementTimeout
          :database_busy
        ensure
          User.current = nil
        end
      end
    end

    outcomes = Timeout.timeout(20) do
      2.times { ready.pop }
      2.times { start << true }
      threads.map(&:value)
    end

    assert_equal 1, outcomes.count(true)
    if ActiveRecord::Base.connection.adapter_name == 'SQLite'
      assert_includes [false, :database_busy], outcomes.find {|outcome| outcome != true}
    else
      assert_equal 1, outcomes.count(false)
    end
    assert_equal 2, Issue.where(:project_id => 1, :status_id => 2).count
  ensure
    threads&.each { |thread| thread.kill if thread.alive? }
  end

  def test_new_limit_is_seen_after_waiting_for_the_project_lock
    worker = nil
    skip 'SQLite cannot wait on a row lock across writers' if ActiveRecord::Base.connection.adapter_name == 'SQLite'

    lock_attempts = Queue.new
    trace = TracePoint.new(:call) do |event|
      if event.method_id == :lock! && event.self.is_a?(Project) && Thread.current[:wip_lock_probe]
        lock_attempts << true
      end
    end
    trace.enable

    Project.find(1).with_lock do
      worker = Thread.new do
        ActiveRecord::Base.connection_pool.with_connection do
          Thread.current[:wip_lock_probe] = true
          User.current = User.find(1)
          issue = Issue.find(1)
          issue.status_id = 2
          Issue.transaction do
            IssueBoardLimit.where(:project_id => 1, :issue_status_id => 2).count
            issue.save
          end
        ensure
          User.current = nil
          Thread.current[:wip_lock_probe] = nil
        end
      end

      Timeout.timeout(10) { lock_attempts.pop }
      IssueBoardLimit.create!(:project_id => 1, :issue_status_id => 2, :maximum_issues => 1)
    end

    assert_equal false, Timeout.timeout(10) { worker.value }
    assert_equal 1, Issue.find(1).status_id
  ensure
    trace&.disable
    worker&.kill if worker&.alive?
  end

  def test_postgresql_repeatable_read_issue_change_fails_closed
    skip 'PostgreSQL isolation test' unless ActiveRecord::Base.connection.adapter_name == 'PostgreSQL'

    issue = Issue.find(1)
    Issue.transaction(:isolation => :repeatable_read) do
      IssueBoardLimit.where(:project_id => 1, :issue_status_id => 2).count
      issue.status_id = 2
      assert_not issue.save
      assert_includes issue.errors[:base], I18n.t(:error_kanban_wip_isolation_unsupported)
    end
    assert_equal 1, issue.reload.status_id
  end
end
