# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../application_system_test_case'

class ProjectBacklogsSystemTest < ApplicationSystemTestCase
  setup do
    @first_sprint = ProjectSprint.create!(:project_id => 1, :name => 'Sprint A',
                                          :starts_on => Date.current, :ends_on => Date.current + 14)
    @second_sprint = ProjectSprint.create!(:project_id => 1, :name => 'Sprint B',
                                           :starts_on => Date.current, :ends_on => Date.current + 14)
  end

  test 'sprint actions name their target and support keyboard navigation' do
    log_user('jsmith', 'jsmith')
    visit '/projects/ecookbook/issues/backlog'

    first_history = find("#scrum-sprint-history-#{@first_sprint.id}")
    second_history = find("#scrum-sprint-history-#{@second_sprint.id}")
    first_edit = find("#scrum-sprint-edit-#{@first_sprint.id}")
    second_edit = find("#scrum-sprint-edit-#{@second_sprint.id}")
    first_start = find("#scrum-sprint-start-#{@first_sprint.id}")
    second_start = find("#scrum-sprint-start-#{@second_sprint.id}")

    assert_equal 'Sprint history Sprint A', first_history.native.accessible_name
    assert_equal 'Sprint history Sprint B', second_history.native.accessible_name
    assert_equal 'Edit Sprint A', first_edit.native.accessible_name
    assert_equal 'Edit Sprint B', second_edit.native.accessible_name
    assert_equal 'Start sprint Sprint A', first_start.native.accessible_name
    assert_equal 'Start sprint Sprint B', second_start.native.accessible_name
    assert_equal 'link', first_history.native.aria_role
    assert_equal 'button', first_start.native.aria_role

    first_history.execute_script('this.focus()')
    first_history.send_keys(:tab)
    assert first_edit.evaluate_script('this === document.activeElement')
    assert_equal 'solid', first_edit.evaluate_script('getComputedStyle(this).outlineStyle')
    first_edit.send_keys(:tab)
    assert first_start.evaluate_script('this === document.activeElement')
    assert_equal 'solid', first_start.evaluate_script('getComputedStyle(this).outlineStyle')

    second_history.send_keys(:enter)
    assert_current_path "/projects/ecookbook/issues/sprints/#{@second_sprint.id}"
  end

  test 'sprint action controls remain inside a narrow viewport' do
    @second_sprint.update!(:name => "Sprint #{'X' * 85}")
    log_user('jsmith', 'jsmith')
    visit '/projects/ecookbook/issues/backlog'
    page.current_window.resize_to(375, 800)

    all('.scrum-sprint-actions a, .scrum-sprint-actions input[type="submit"]').each do |action|
      assert action.evaluate_script('this.getBoundingClientRect().width > 0')
      assert action.evaluate_script('this.getBoundingClientRect().left >= 0')
      assert action.evaluate_script('this.getBoundingClientRect().right <= window.innerWidth')
    end
  ensure
    page.current_window.resize_to(1024, 900)
  end

  test 'noneditors do not see sprint lifecycle actions' do
    visit '/projects/ecookbook/issues/backlog'

    assert_selector '.scrum-backlog-section', :minimum => 2
    assert_no_selector '.scrum-sprint-actions'
  end
end
