# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../test_helper'

class IssueBoardsControllerTest < Redmine::ControllerTest
  def test_show_groups_only_issues_from_the_project
    get :show, :params => {:project_id => 1}

    assert_response :success
    assert_select '.issue-board-column h3', IssueStatus.count
    assert_select '.issue-board-card a[href="/issues/1"]', 1
    assert_select '.issue-board-card a[href="/issues/4"]', 0
    assert_select '.issue-board-card a[href="/issues/5"]', 0
  end

  def test_show_excludes_private_issues_for_anonymous_users
    Issue.where(:id => 1).update_all(:is_private => true)

    get :show, :params => {:project_id => 1}

    assert_response :success
    assert_select '.issue-board-card a[href="/issues/1"]', 0
  end

  def test_show_uses_only_visible_issues_for_wip_count
    IssueBoardLimit.create!(:project_id => 1, :issue_status_id => 1, :maximum_issues => 2)
    Issue.where(:id => 1).update_all(:is_private => true)

    get :show, :params => {:project_id => 1}

    assert_response :success
    assert_select '#issue-board-status-1 .issue-board-count', :text => '2 / 2'
    assert_select '.issue-board-column--over-limit', 0
  end

  def test_show_warns_when_visible_issues_exceed_wip_limit
    IssueBoardLimit.create!(:project_id => 1, :issue_status_id => 1, :maximum_issues => 1)

    get :show, :params => {:project_id => 1}

    assert_response :success
    assert_select '#issue-board-status-1 .issue-board-count', :text => '3 / 1'
    assert_select '.issue-board-column--over-limit', 1
    assert_select '.issue-board-wip-warning', 1
  end

  def test_show_links_limits_only_for_project_editors
    get :show, :params => {:project_id => 1}
    assert_select 'a[href="/projects/ecookbook/issues/board/limits"]', 0

    @request.session[:user_id] = 2
    get :show, :params => {:project_id => 1}
    assert_select 'a[href="/projects/ecookbook/issues/board/limits"]', 1
  end

  def test_show_requires_view_issues_permission
    Role.anonymous.remove_permission!(:view_issues)

    get :show, :params => {:project_id => 1}

    assert_response :redirect
    assert_redirected_to '/login?back_url=http%3A%2F%2Ftest.host%2Fprojects%2F1%2Fissues%2Fboard'
  end

  def test_show_denies_anonymous_access_to_a_private_project
    get :show, :params => {:project_id => 5}

    assert_response :redirect
  end

  def test_show_requires_issue_tracking_module
    Project.find(1).disable_module!(:issue_tracking)

    get :show, :params => {:project_id => 1}

    assert_response :forbidden
  end

  def test_show_escapes_issue_subject_and_status_name
    Issue.where(:id => 1).update_all(:subject => '<script>alert(1)</script>')
    IssueStatus.where(:id => 1).update_all(:name => '<script>alert(2)</script>')

    get :show, :params => {:project_id => 1}

    assert_response :success
    assert_select '.issue-board script', 0
    assert_includes response.body, '&lt;script&gt;alert(1)&lt;/script&gt;'
    assert_includes response.body, '&lt;script&gt;alert(2)&lt;/script&gt;'
  end

  def test_show_caps_cards_and_reports_visible_total
    issue = Issue.find(1)
    rows = Array.new(IssueBoardsController::ISSUE_LIMIT + 1) do |index|
      issue.attributes.except('id').merge('subject' => "Extra board issue #{index}")
    end
    Issue.insert_all!(rows)
    IssueBoardLimit.create!(:project_id => 1, :issue_status_id => 1, :maximum_issues => 1)

    get :show, :params => {:project_id => 1}

    assert_response :success
    assert_select '.issue-board-card', IssueBoardsController::ISSUE_LIMIT
    assert_select '.issue-board-card a[href="/issues/1"]', 0
    assert_select '.issue-board-limit', :text => /Showing 100 of \d+ visible issues/
    assert_select '#issue-board-status-1 .issue-board-count', :text => /\A10\d \/ 1\z/
    assert_select '.issue-board-column .issue-board-sample-notice', :minimum => 1
  end

  def test_show_filters_cards_to_a_project_sprint
    sprint = ProjectSprint.create!(:project_id => 1, :name => 'Sprint A',
                                   :starts_on => Date.current, :ends_on => Date.current + 14)
    IssueSprintAssignment.create!(:issue_id => 1, :project_sprint => sprint)

    get :show, :params => {:project_id => 1, :sprint => sprint.id.to_s}

    assert_response :success
    assert_select 'form.issue-board-filter[method=get] select[name=sprint]' do
      assert_select "option[value=\"#{sprint.id}\"][selected=selected]", :text => 'Sprint A'
    end
    assert_select '.issue-board-card a[href="/issues/1"]', 1
    assert_select '.issue-board-card', 1
    assert_select '#issue-board-status-1 .issue-board-count', :text => '1'
  end

  def test_show_filters_unassigned_issues
    sprint = ProjectSprint.create!(:project_id => 1, :name => 'Sprint A',
                                   :starts_on => Date.current, :ends_on => Date.current + 14)
    IssueSprintAssignment.create!(:issue_id => 1, :project_sprint => sprint)

    get :show, :params => {:project_id => 1, :sprint => 'unassigned'}

    assert_response :success
    assert_select 'option[value=unassigned][selected=selected]', 1
    assert_select '.issue-board-card a[href="/issues/1"]', 0
    assert_select '.issue-board-card a[href="/issues/2"]', 1
  end

  def test_filtered_board_keeps_project_wip_count_and_visibility_scope
    sprint = ProjectSprint.create!(:project_id => 1, :name => 'Sprint A',
                                   :starts_on => Date.current, :ends_on => Date.current + 14)
    IssueSprintAssignment.create!(:issue_id => 1, :project_sprint => sprint)
    IssueBoardLimit.create!(:project_id => 1, :issue_status_id => 1, :maximum_issues => 1)

    get :show, :params => {:project_id => 1, :sprint => sprint.id.to_s}

    assert_response :success
    assert_select '#issue-board-status-1 .issue-board-count', :text => '1'
    assert_select '#issue-board-status-1 .issue-board-wip-count', :text => 'Visible project issues: 3 / WIP limit 1'
    assert_select '.issue-board-column--over-limit', 1

    Issue.where(:id => 1).update_all(:is_private => true)
    get :show, :params => {:project_id => 1, :sprint => sprint.id.to_s}

    assert_response :success
    assert_select '.issue-board-card', 0
    assert_select '#issue-board-status-1 .issue-board-count', :text => '0'
    assert_select '#issue-board-status-1 .issue-board-wip-count', :text => 'Visible project issues: 2 / WIP limit 1'
  end

  def test_show_rejects_foreign_or_invalid_sprint_selector
    other_sprint = ProjectSprint.create!(:project_id => 2, :name => 'Other sprint',
                                         :starts_on => Date.current, :ends_on => Date.current + 14)

    [other_sprint.id.to_s, '0', '1 OR 1=1', ['1'], {'id' => '1'}].each do |selector|
      get :show, :params => {:project_id => 1, :sprint => selector}
      assert_response :not_found
    end
  end

  def test_show_escapes_sprint_names_in_filter
    sprint = ProjectSprint.create!(:project_id => 1, :name => 'Sprint A',
                                   :starts_on => Date.current, :ends_on => Date.current + 14)
    sprint.update_column(:name, '<script>alert(1)</script>')

    get :show, :params => {:project_id => 1}

    assert_response :success
    assert_select 'form.issue-board-filter script', 0
    assert_includes response.body, '&lt;script&gt;alert(1)&lt;/script&gt;'
  end

  def test_project_board_route
    assert_routing '/projects/ecookbook/issues/board',
                   :controller => 'issue_boards', :action => 'show', :project_id => 'ecookbook'
  end
end
