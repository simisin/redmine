# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../application_system_test_case'

class IssueBoardsSystemTest < ApplicationSystemTestCase
  setup do
    log_user('jsmith', 'jsmith')
    @sprint = ProjectSprint.create!(:project_id => 1, :name => 'Sprint A',
                                    :starts_on => Date.current, :ends_on => Date.current + 14)
    IssueSprintAssignment.create!(:issue_id => 1, :project_sprint => @sprint)
  end

  test 'selecting a sprint updates the board without changing issue assignments' do
    visit '/projects/ecookbook/issues/board'
    assert_selector '.issue-board-card a[href="/issues/1"]'
    assert_selector '.issue-board-card a[href="/issues/2"]'

    select 'Sprint A', :from => 'Sprint'
    click_button 'Apply'
    assert_current_path "/projects/ecookbook/issues/board?sprint=#{@sprint.id}"
    assert_selector '.issue-board-card a[href="/issues/1"]'
    assert_no_selector '.issue-board-card a[href="/issues/2"]'

    select 'No sprint', :from => 'Sprint'
    click_button 'Apply'
    assert_current_path '/projects/ecookbook/issues/board?sprint=unassigned'
    assert_no_selector '.issue-board-card a[href="/issues/1"]'
    assert_selector '.issue-board-card a[href="/issues/2"]'
    assert_equal @sprint.id, IssueSprintAssignment.find_by!(issue_id: 1).project_sprint_id
  end
end
