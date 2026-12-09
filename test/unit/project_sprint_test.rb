# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../test_helper'

class ProjectSprintTest < ActiveSupport::TestCase
  def test_requires_ordered_dates_and_project_scoped_name
    sprint = ProjectSprint.new(:project_id => 1, :name => '  Iteration A  ',
                               :starts_on => Date.current, :ends_on => Date.current + 14)
    assert sprint.save
    assert_equal 'Iteration A', sprint.reload.name

    duplicate = ProjectSprint.new(:project_id => 1, :name => 'Iteration A',
                                  :starts_on => Date.current, :ends_on => Date.current + 7)
    assert_not duplicate.valid?

    different_case = ProjectSprint.new(:project_id => 1, :name => 'iteration a',
                                       :starts_on => Date.current, :ends_on => Date.current + 7)
    assert_not different_case.valid?

    other_project = ProjectSprint.new(:project_id => 2, :name => 'Iteration A',
                                      :starts_on => Date.current, :ends_on => Date.current + 7)
    assert other_project.valid?

    reversed = ProjectSprint.new(:project_id => 1, :name => 'Iteration B',
                                 :starts_on => Date.current + 14, :ends_on => Date.current)
    assert_not reversed.valid?
  end

  def test_rejects_missing_dates_and_long_name
    sprint = ProjectSprint.new(:project_id => 1, :name => 'A' * 101)

    assert_not sprint.valid?
    assert sprint.errors[:name].any?
    assert sprint.errors[:starts_on].any?
    assert sprint.errors[:ends_on].any?
  end
end
