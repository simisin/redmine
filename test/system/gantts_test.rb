# frozen_string_literal: true

require_relative '../application_system_test_case'

class GanttsTest < ApplicationSystemTestCase
  setup do
    log_user('jsmith', 'jsmith')
  end

  test 'chart can be focused and scrolled with the keyboard' do
    visit '/projects/ecookbook/issues/gantt?zoom=4'

    area = find('#gantt_area[role="region"][tabindex="0"]')
    assert_operator area.evaluate_script('this.scrollWidth'), :>, area.evaluate_script('this.clientWidth')

    area.execute_script('this.focus()')
    assert area.evaluate_script('this === document.activeElement')
    area.send_keys(:right)
    Timeout.timeout(Capybara.default_max_wait_time) do
      sleep 0.05 until area.evaluate_script('this.scrollLeft') > 0
    end
    assert_operator area.evaluate_script('this.scrollLeft'), :>, 0
  end

  test 'query sections can be operated with the keyboard' do
    visit_gantt

    filters = find('#filters > legend > button.gantt-query-toggle')
    options = find('#options > legend > button.gantt-query-toggle')

    assert_equal 'button', filters.native.aria_role
    assert_equal I18n.t(:label_filter_plural), filters.native.accessible_name
    assert_equal 'button', options.native.aria_role
    assert_equal I18n.t(:label_options), options.native.accessible_name
    assert_equal 'true', filters[:'aria-expanded']
    assert_equal 'false', options[:'aria-expanded']
    assert_selector '#gantt-filters-content', visible: true
    assert_selector '#gantt-options-content', visible: false

    filters.execute_script('this.focus()')
    assert filters.evaluate_script('this === document.activeElement')
    assert_equal 'solid', filters.evaluate_script('getComputedStyle(this).outlineStyle')
    filters.send_keys(:enter)
    assert_equal 'false', filters[:'aria-expanded']
    assert_selector '#gantt-filters-content', visible: false

    filters.send_keys(:space)
    assert_equal 'true', filters[:'aria-expanded']
    assert_selector '#gantt-filters-content', visible: true

    filters.send_keys(:enter)
    filters.send_keys(:tab)
    assert options.evaluate_script('this === document.activeElement')
    options.send_keys(:enter)
    assert_equal 'true', options[:'aria-expanded']
    assert_selector '#gantt-options-content', visible: true
    options.send_keys(:space)
    assert_equal 'false', options[:'aria-expanded']
    assert_selector '#gantt-options-content', visible: false
  end

  test 'query section controls remain visible on a narrow viewport' do
    visit_gantt
    page.current_window.resize_to(375, 800)

    ['filters', 'options'].each do |id|
      button = find("##{id} > legend > button.gantt-query-toggle")
      assert button.evaluate_script('this.getBoundingClientRect().width > 0')
      assert button.evaluate_script('this.getBoundingClientRect().right <= window.innerWidth')
      assert button.evaluate_script('this.getBoundingClientRect().left >= 0')
    end
  ensure
    page.current_window.resize_to(1024, 900)
  end

  test 'columns display toggle shows status priority assignee updated' do
    visit_gantt
    expand_options

    assert_no_selector 'td#status'
    assert_no_selector 'td#priority'
    assert_no_selector 'td#assigned_to'
    assert_no_selector 'td#updated_on'

    find('#draw_selected_columns').check

    assert_selector 'div.gantt_subjects_container.draw_selected_columns'
    assert_selector 'td#status'
    assert_selector 'td#priority'
    assert_selector 'td#assigned_to'
    assert_selector 'td#updated_on'
  end

  test 'related issues toggle displays and hides relation arrows' do
    visit_gantt
    expand_options

    assert_selector '#gantt_draw_area path', minimum: 1

    find('#draw_relations').uncheck

    assert_no_selector '#gantt_draw_area path'

    find('#draw_relations').check

    assert_selector '#gantt_draw_area path', minimum: 1
  end

  test 'progress line toggle draws zigzag line' do
    visit_gantt
    expand_options

    find('#draw_relations').uncheck
    assert_no_selector '#gantt_draw_area path'

    find('#draw_progress_line').check

    assert_selector '#gantt_draw_area path', minimum: 1
  end

  test 'selected columns can be resized by dragging' do
    visit_gantt
    expand_options

    find('#draw_selected_columns').check

    width_before = column_width('status')
    drag_column_resizer('status', 80)
    width_after = column_width('status')

    assert width_after > width_before
  end

  test 'resized selected column width persists across reload' do
    visit_gantt
    page.execute_script("localStorage.removeItem('redmine-gantt-column-width:status')")
    page.refresh
    expand_options
    find('#draw_selected_columns').check

    width_before = column_width('status')
    drag_column_resizer('status', 80)
    width_after = column_width('status')
    assert_operator width_after, :>, width_before

    visit_gantt
    expand_options
    find('#draw_selected_columns').check
    assert_in_delta width_after, column_width('status'), 2

    page.execute_script("localStorage.setItem('redmine-gantt-column-width:status', '999999')")
    visit_gantt
    expand_options
    find('#draw_selected_columns').check
    assert_in_delta width_before, column_width('status'), 2
  ensure
    page.execute_script("localStorage.removeItem('redmine-gantt-column-width:status')")
  end

  test 'double clicking the resize handle fits a long visible subject' do
    Issue.find(1).update!(:subject => 'Long visible Gantt subject ' * 8)
    visit_gantt
    page.execute_script("localStorage.removeItem('redmine-gantt-column-width:subjects')")
    page.refresh

    width_before = page.evaluate_script("document.querySelector('td.gantt_subjects_column').offsetWidth")
    find('td.gantt_subjects_column .ui-resizable-e').double_click
    width_after = page.evaluate_script("document.querySelector('td.gantt_subjects_column').offsetWidth")

    assert_operator width_after, :>, width_before
    assert_operator width_after, :<=, 2002
    assert page.evaluate_script("document.querySelector('#issue-1').scrollWidth <= document.querySelector('#issue-1').clientWidth + 1")

    visit_gantt
    assert_in_delta width_after, page.evaluate_script("document.querySelector('td.gantt_subjects_column').offsetWidth"), 2
  ensure
    page.execute_script("localStorage.removeItem('redmine-gantt-column-width:subjects')")
  end

  test 'context menu and tooltip interactions' do
    visit_gantt

    issue1_subject_row = find('#issue-1')
    issue1_task_bar = find('div.tooltip[data-collapse-expand="issue-1"]')

    # Tooltip for issue task bar
    issue1_task_bar.hover

    within issue1_task_bar do
      assert_selector 'span.tip', text: issue1_subject_row.first('a.issue').text
    end

    # Context menu for issue subject
    issue1_subject_row.right_click

    assert_selector '#context-menu'
    assert_selector '#context-menu a.icon-edit'

    # Click outside the context menu to close it
    issue1_subject_row.click
    assert_no_selector '#context-menu'

    # Context menu for issue task bar
    issue1_task_bar.right_click

    assert_selector '#context-menu'
    assert_selector '#context-menu a.icon-edit'
  end

  private

  def visit_gantt
    visit '/projects/ecookbook/issues/gantt'
  end

  def expand_options
    button = find('fieldset#options legend > button.gantt-query-toggle')
    button.click if button[:'aria-expanded'] == 'false'
  end

  def column_width(id)
    page.evaluate_script("document.querySelector('td##{id}').offsetWidth")
  end

  def drag_column_resizer(column_id, distance)
    handle = find("td##{column_id} .ui-resizable-e")
    page.driver.browser.action.click_and_hold(handle.native).move_by(distance, 0).release.perform
  end
end
