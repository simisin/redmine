# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../test_helper'

class ProjectBacklogsControllerTest < Redmine::ControllerTest
  def test_show_groups_only_project_issues_and_sprints
    sprint = ProjectSprint.create!(:project_id => 1, :name => 'Sprint A',
                                   :starts_on => Date.current, :ends_on => Date.current + 14)
    IssueSprintAssignment.create!(:issue_id => 1, :project_sprint => sprint)
    other_sprint = ProjectSprint.create!(:project_id => 2, :name => 'Other sprint',
                                         :starts_on => Date.current, :ends_on => Date.current + 14)
    IssueSprintAssignment.create!(:issue_id => 4, :project_sprint => other_sprint)

    get :show, :params => {:project_id => 1}

    assert_response :success
    assert_select "section[aria-labelledby=\"scrum-sprint-#{sprint.id}\"] a[href=\"/issues/1\"]", 1
    assert_select '.scrum-backlog-issues a[href="/issues/4"]', 0
    assert_select '#scrum-backlog-unassigned', 1
    assert_select "#scrum-sprint-#{other_sprint.id}", 0
  end

  def test_show_excludes_private_issues_from_sprint_counts
    sprint = ProjectSprint.create!(:project_id => 1, :name => 'Sprint A',
                                   :starts_on => Date.current, :ends_on => Date.current + 14)
    IssueSprintAssignment.create!(:issue_id => 1, :project_sprint => sprint)
    Issue.where(:id => 1).update_all(:is_private => true)

    get :show, :params => {:project_id => 1}

    assert_response :success
    assert_select "#scrum-sprint-#{sprint.id} .scrum-backlog-count", :text => '0'
    assert_select '.scrum-backlog-issues a[href="/issues/1"]', 0
  end

  def test_show_excludes_closed_unassigned_issues
    get :show, :params => {:project_id => 1}

    assert_response :success
    assert_select '.scrum-backlog-issues a[href="/issues/8"]', 0
    assert_select '.scrum-backlog-issues a[href="/issues/11"]', 0
    assert_select '.scrum-backlog-issues a[href="/issues/1"]', 1
  end

  def test_show_keeps_closed_assigned_issues_read_only
    sprint = ProjectSprint.create!(:project_id => 1, :name => 'Sprint A',
                                   :starts_on => Date.current, :ends_on => Date.current + 14)
    IssueSprintAssignment.create!(:issue_id => 8, :project_sprint => sprint)
    @request.session[:user_id] = 2

    get :show, :params => {:project_id => 1}

    assert_response :success
    assert_select "section[aria-labelledby=\"scrum-sprint-#{sprint.id}\"] a[href=\"/issues/8\"]", 1
    assert_select 'form[action="/projects/ecookbook/issues/8/sprint"]', 0
  end

  def test_show_freezes_open_issues_assigned_to_closed_sprints
    closed_sprint = ProjectSprint.create!(:project_id => 1, :name => 'Closed sprint',
                                          :starts_on => Date.current, :ends_on => Date.current + 14,
                                          :state => 'closed')
    IssueSprintAssignment.create!(:issue_id => 1, :project_sprint => closed_sprint)
    @request.session[:user_id] = 2

    get :show, :params => {:project_id => 1}

    assert_response :success
    assert_select "section[aria-labelledby=\"scrum-sprint-#{closed_sprint.id}\"] a[href=\"/issues/1\"]", 1
    assert_select 'form[action="/projects/ecookbook/issues/1/sprint"]', 0
    assert_select "option[value=\"#{closed_sprint.id}\"]", 0
    assert_select "section[aria-labelledby=\"scrum-sprint-#{closed_sprint.id}\"] .scrum-backlog-state",
                  :text => /Closed/
  end

  def test_show_hides_lifecycle_actions_from_noneditors
    sprint = ProjectSprint.create!(:project_id => 1, :name => 'Sprint A',
                                   :starts_on => Date.current, :ends_on => Date.current + 14)

    get :show, :params => {:project_id => 1}

    assert_response :success
    assert_select "section[aria-labelledby=\"scrum-sprint-#{sprint.id}\"] .scrum-sprint-actions", 0
  end

  def test_show_names_each_sprint_action_without_changing_lifecycle_forms
    @request.session[:user_id] = 2
    sprints = %w(planned active closed).map do |state|
      ProjectSprint.create!(:project_id => 1, :name => "#{state.capitalize} sprint",
                            :starts_on => Date.current, :ends_on => Date.current + 14,
                            :state => state)
    end

    get :show, :params => {:project_id => 1}

    assert_response :success
    sprints.each do |sprint|
      name_id = "scrum-sprint-name-#{sprint.id}"
      history_id = "scrum-sprint-history-#{sprint.id}"
      assert_select "section[aria-labelledby=\"scrum-sprint-#{sprint.id}\"]" do
        assert_select "h3 span##{name_id}.scrum-sprint-name", :text => sprint.name
        assert_select "a##{history_id}[aria-labelledby=\"#{history_id} #{name_id}\"]",
                      :text => I18n.t(:label_scrum_history)

        unless sprint.state == 'closed'
          edit_id = "scrum-sprint-edit-#{sprint.id}"
          assert_select "a##{edit_id}[aria-labelledby=\"#{edit_id} #{name_id}\"]",
                        :text => I18n.t(:button_edit)
        end

        action = {'planned' => 'start', 'active' => 'close', 'closed' => 'reopen'}.fetch(sprint.state)
        action_id = "scrum-sprint-#{action}-#{sprint.id}"
        assert_select "form[action=\"/projects/ecookbook/issues/sprints/#{sprint.id}/#{action}\"][method=post]" do
          assert_select 'input[name=_method][value=patch]'
          assert_select "input##{action_id}[type=submit][aria-labelledby=\"#{action_id} #{name_id}\"][value=\"#{I18n.t(:"label_scrum_#{action}")}\"]"
        end
      end
    end
  end

  def test_show_only_offers_assignment_forms_to_issue_editors
    get :show, :params => {:project_id => 1}
    assert_select 'form.scrum-backlog-assignment-form', 0

    @request.session[:user_id] = 2
    get :show, :params => {:project_id => 1}
    assert_select 'form.scrum-backlog-assignment-form', :minimum => 1
  end

  def test_show_reports_issues_outside_the_displayed_sample
    sprint = ProjectSprint.create!(:project_id => 1, :name => 'Sprint A',
                                   :starts_on => Date.current, :ends_on => Date.current + 14)
    IssueSprintAssignment.create!(:issue_id => 1, :project_sprint => sprint)
    issue_attributes = Issue.find(1).attributes.except('id')
    rows = Array.new(ProjectBacklogsController::ISSUE_LIMIT + 1) do |index|
      issue_attributes.merge('subject' => "Extra backlog issue #{index}")
    end
    Issue.insert_all!(rows)

    get :show, :params => {:project_id => 1}

    assert_response :success
    assert_select '.scrum-backlog-issue', ProjectBacklogsController::ISSUE_LIMIT
    assert_select '.scrum-backlog-limit', :text => /Showing 100 of \d+ backlog and sprint issues/
    assert_select "#scrum-sprint-#{sprint.id} .scrum-backlog-count", :text => '1'
    assert_select "section[aria-labelledby=\"scrum-sprint-#{sprint.id}\"] .scrum-backlog-empty",
                  :text => /outside the displayed sample/
  end

  def test_show_escapes_sprint_name
    sprint = ProjectSprint.create!(:project_id => 1, :name => 'Sprint A',
                                   :starts_on => Date.current, :ends_on => Date.current + 14)
    sprint.update_column(:name, '<script>alert(1)</script>')

    get :show, :params => {:project_id => 1}

    assert_response :success
    assert_select '.scrum-backlog-groups script', 0
    assert_includes response.body, '&lt;script&gt;alert(1)&lt;/script&gt;'
  end

  def test_show_requires_view_issues_and_enabled_module
    Role.anonymous.remove_permission!(:view_issues)
    get :show, :params => {:project_id => 1}
    assert_response :redirect

    Role.anonymous.add_permission!(:view_issues)
    Project.find(1).disable_module!(:issue_tracking)
    get :show, :params => {:project_id => 1}
    assert_response :forbidden
  end

  def test_show_denies_anonymous_access_to_private_project
    get :show, :params => {:project_id => 5}

    assert_response :redirect
  end

  def test_backlog_route
    assert_routing '/projects/ecookbook/issues/backlog',
                   :controller => 'project_backlogs', :action => 'show', :project_id => 'ecookbook'
  end
end
