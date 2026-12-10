# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../../../test_helper'
require 'tmpdir'
require 'timeout'

class Redmine::GitHost::RepositoryLockTest < ActiveSupport::TestCase
  def test_creates_owner_only_lock_and_allows_reentrant_calls
    with_lock_directory do |directory|
      Redmine::GitHost::RepositoryLock.with_lock(123) do
        assert Redmine::GitHost::RepositoryLock.held?(123)
        assert_equal :nested, Redmine::GitHost::RepositoryLock.with_lock(123) { :nested }
      end

      assert_not Redmine::GitHost::RepositoryLock.held?(123)
      assert_equal 0o700, File.stat(directory).mode & 0o777
      assert_equal 0o600, File.stat(File.join(directory, 'repo-123.lock')).mode & 0o777
    end
  end

  def test_rejects_symlink_and_insecure_file_mode
    with_lock_directory do |directory|
      Dir.mkdir(directory, 0o700)
      target = File.join(File.dirname(directory), 'target')
      File.write(target, '')
      path = File.join(directory, 'repo-123.lock')
      File.symlink(target, path)
      assert_raises(Redmine::GitHost::RepositoryLock::UnsafeLock) do
        Redmine::GitHost::RepositoryLock.with_lock(123) { flunk 'unsafe lock acquired' }
      end

      File.unlink(path)
      File.write(path, 'x')
      File.chmod(0o644, path)
      assert_raises(Redmine::GitHost::RepositoryLock::UnsafeLock) do
        Redmine::GitHost::RepositoryLock.with_lock(123) { flunk 'unsafe lock acquired' }
      end
    end
  end

  def test_serializes_threads_for_the_same_repository
    with_lock_directory do
      entered = Queue.new
      release = Queue.new
      acquired = Queue.new
      first = Thread.new do
        Redmine::GitHost::RepositoryLock.with_lock(123) do
          entered << true
          release.pop
        end
      end
      entered.pop
      second = Thread.new do
        Redmine::GitHost::RepositoryLock.with_lock(123) { acquired << true }
      end
      assert_raises(ThreadError) { acquired.pop(true) }
      release << true
      Timeout.timeout(3) { first.value; second.value }
      assert acquired.pop
    ensure
      release << true if first&.alive?
      first&.join
      second&.join
    end
  end

  def test_bounded_lock_refuses_contention_without_waiting_for_release
    with_lock_directory do
      entered = Queue.new
      release = Queue.new
      first = Thread.new do
        Redmine::GitHost::RepositoryLock.with_lock(123) do
          entered << true
          release.pop
        end
      end
      entered.pop
      started = Process.clock_gettime(Process::CLOCK_MONOTONIC)
      assert_raises(Redmine::GitHost::RepositoryLock::UnsafeLock) do
        Redmine::GitHost::RepositoryLock.with_lock(123, wait_timeout: 0.05) { flunk 'lock acquired' }
      end
      assert_operator Process.clock_gettime(Process::CLOCK_MONOTONIC) - started, :<, 0.5
      release << true
      first.join
    ensure
      release << true if first&.alive?
      first&.join
    end
  end

  private

  def with_lock_directory
    Dir.mktmpdir('redmine-git-lock-') do |parent|
      directory = File.join(parent, 'locks')
      previous = ENV['REDMINE_GIT_SYNC_REPOSITORY_LOCK_DIR']
      ENV['REDMINE_GIT_SYNC_REPOSITORY_LOCK_DIR'] = directory
      yield(directory)
    ensure
      ENV['REDMINE_GIT_SYNC_REPOSITORY_LOCK_DIR'] = previous
    end
  end
end
