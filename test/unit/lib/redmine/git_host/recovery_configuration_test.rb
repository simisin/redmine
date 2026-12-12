# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../../../test_helper'
require 'redmine/git_host/recovery_configuration'

class Redmine::GitHost::RecoveryConfigurationTest < ActiveSupport::TestCase
  setup do
    @owner = Process.euid + 1
    @root = stat(directory: true, uid: 0)
    @admin = stat(directory: true, uid: @owner)
    @verifier = stat(uid: @owner)
    @launch = stat(uid: @owner, mode: 0o100640)
    File.stubs(:lstat).with('/etc').returns(@root)
    File.stubs(:lstat).with('/etc/redmine').returns(@root)
    File.stubs(:lstat).with('/etc/redmine/git-host-recovery').returns(@admin)
    File.stubs(:lstat).with(Redmine::GitHost::RecoveryConfiguration::PATH).returns(@verifier)
    File.stubs(:lstat).with(Redmine::GitHost::RecoveryConfiguration::LAUNCH_PATH).returns(@launch)
  end

  def test_boolean_launch_version_is_rejected
    opened = mock('launch file')
    opened.stubs(:stat).returns(@launch)
    opened.stubs(:read).with(4097).returns('{"env":{},"version":true}')
    File.stubs(:open).with(Redmine::GitHost::RecoveryConfiguration::LAUNCH_PATH,
                           File::RDONLY | File::NOFOLLOW).yields(opened).returns('{"env":{},"version":true}')
    assert_raises(Redmine::GitHost::RecoveryConfiguration::Invalid) do
      Redmine::GitHost::RecoveryConfiguration.read_launch!
    end
  end

  def test_untrusted_ancestor_or_admin_file_owner_is_rejected
    @root.stubs(:uid).returns(@owner)
    assert_raises(Redmine::GitHost::RecoveryConfiguration::Invalid) do
      Redmine::GitHost::RecoveryConfiguration.read_launch!
    end
    @root.stubs(:uid).returns(0)
    @verifier.stubs(:uid).returns(@owner + 1)
    assert_raises(Redmine::GitHost::RecoveryConfiguration::Invalid) do
      Redmine::GitHost::RecoveryConfiguration.read_launch!
    end
    @verifier.stubs(:uid).returns(@owner)
    @launch.stubs(:uid).returns(@owner + 1)
    assert_raises(Redmine::GitHost::RecoveryConfiguration::Invalid) do
      Redmine::GitHost::RecoveryConfiguration.read_launch!
    end
    @launch.stubs(:uid).returns(@owner)
    @launch.stubs(:mode).returns(0o100644)
    assert_raises(Redmine::GitHost::RecoveryConfiguration::Invalid) do
      Redmine::GitHost::RecoveryConfiguration.read_launch!
    end
    @launch.stubs(:mode).returns(0o100640)
    @launch.stubs(:gid).returns(Process.egid + 1)
    assert_raises(Redmine::GitHost::RecoveryConfiguration::Invalid) do
      Redmine::GitHost::RecoveryConfiguration.read_launch!
    end
    @launch.stubs(:gid).returns(Process.egid)
    @admin.stubs(:uid).returns(Process.euid)
    assert_raises(Redmine::GitHost::RecoveryConfiguration::Invalid) do
      Redmine::GitHost::RecoveryConfiguration.read_launch!
    end
  end

  private

  def stat(uid:, directory: false, mode: nil)
    value = mock('file stat')
    value.stubs(:directory?).returns(directory)
    value.stubs(:file?).returns(!directory)
    value.stubs(:symlink?).returns(false)
    value.stubs(:uid).returns(uid)
    value.stubs(:mode).returns(mode || (directory ? 0o40755 : 0o100644))
    value.stubs(:gid).returns(Process.egid)
    value.stubs(:nlink).returns(1)
    value.stubs(:size).returns(27)
    value.stubs(:dev).returns(1)
    value.stubs(:ino).returns(1)
    value
  end
end
