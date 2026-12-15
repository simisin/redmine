# frozen_string_literal: true

# Redmine - project management software
# Copyright (C) 2006-  Jean-Philippe Lang
#
# This program is free software; you can redistribute it and/or
# modify it under the terms of the GNU General Public License
# as published by the Free Software Foundation; either version 2
# of the License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program; if not, write to the Free Software
# Foundation, Inc., 51 Franklin Street, Fifth Floor, Boston, MA  02110-1301, USA.

require_relative '../../../../../test_helper'
require 'tmpdir'

class AbstractAdapterTest < ActiveSupport::TestCase
  def test_shellout_array_preserves_literal_arguments
    argument = 'HEAD:path" & echo marker %R% | < > ^'
    output = Redmine::Scm::Adapters::AbstractAdapter.shellout(
      [RbConfig.ruby, '-e', 'STDOUT.write(ARGV.fetch(0))', argument]
    ) {|io| io.read}

    assert_equal argument, output
  end

  def test_shellout_array_redacts_credentials
    command = ['svn', '--username', 'example-user', '--password', 'example-secret', '--password=inline-secret']
    log_line = Redmine::Scm::Adapters::AbstractAdapter.send(:strip_credential, command)

    assert_not_includes log_line, 'example-user'
    assert_not_includes log_line, 'example-secret'
    assert_not_includes log_line, 'inline-secret'
  end

  def test_shellout_array_appends_stderr_log
    Dir.mktmpdir('redmine-scm-shellout-') do |dir|
      path = File.join(dir, 'stderr.log')
      File.write(path, 'before')
      logger = mock
      logger.stubs(:debug?).returns(true)
      logger.stubs(:debug)
      Redmine::Scm::Adapters::AbstractAdapter.stubs(:logger).returns(logger)
      Redmine::Scm::Adapters::AbstractAdapter.stubs(:stderr_log_file).returns(path)

      output = Bundler.with_unbundled_env do
        Redmine::Scm::Adapters::AbstractAdapter.shellout(
          [RbConfig.ruby, '-e', 'STDERR.write("after"); STDOUT.write("ok")']
        ) {|io| io.read}
      end

      assert_equal 'ok', output
      assert_equal 'beforeafter', File.read(path)
    end
  end
end
