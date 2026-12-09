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

require_relative '../../../../test_helper'

class Redmine::Utils::ShellTest < ActiveSupport::TestCase
  def test_windows_shell_quote_keeps_embedded_quote_inside_argument
    Redmine::Platform.stubs(:mswin?).returns(true)
    quoted = Redmine::Utils::Shell.shell_quote('HEAD:path" & echo REDMINE_MARK & echo "')

    assert_equal '"HEAD:path"" & echo REDMINE_MARK & echo """', quoted
  end

  def test_windows_shell_quote_preserves_ordinary_metacharacters
    Redmine::Platform.stubs(:mswin?).returns(true)
    assert_equal '"HEAD:path & name"', Redmine::Utils::Shell.shell_quote('HEAD:path & name')
  end

  def test_unix_shell_quote_preserves_single_quotes
    Redmine::Platform.stubs(:mswin?).returns(false)
    assert_equal %q{'path'"'"'name'}, Redmine::Utils::Shell.shell_quote("path'name")
  end
end
