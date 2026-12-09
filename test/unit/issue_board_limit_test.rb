# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../test_helper'

class IssueBoardLimitTest < ActiveSupport::TestCase
  def test_requires_a_positive_bounded_integer
    limit = IssueBoardLimit.new(:project_id => 1, :issue_status_id => 1)

    [nil, 0, -1, 10_001, 1.5].each do |value|
      limit.maximum_issues = value
      assert_not limit.valid?, "#{value.inspect} must not be accepted"
    end

    limit.maximum_issues = 10_000
    assert limit.valid?
  end

  def test_one_limit_per_project_and_status
    IssueBoardLimit.create!(:project_id => 1, :issue_status_id => 1, :maximum_issues => 2)

    duplicate = IssueBoardLimit.new(:project_id => 1, :issue_status_id => 1, :maximum_issues => 3)
    assert_not duplicate.valid?

    separate_project = IssueBoardLimit.new(:project_id => 2, :issue_status_id => 1, :maximum_issues => 3)
    assert separate_project.valid?
  end
end
