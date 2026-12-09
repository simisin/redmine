# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../test_helper'

class IssueSprintAssignmentsControllerTest < Redmine::ControllerTest
  setup do
    @request.session[:user_id] = 2
    @sprint = ProjectSprint.create!(:project_id => 1, :name => 'Sprint A',
                                    :starts_on => Date.current, :ends_on => Date.current + 14)
  end

  def test_update_assigns_and_unassigns_an_editable_issue
    patch :update, :params => {:project_id => 1, :issue_id => 1, :project_sprint_id => @sprint.id.to_s}

    assert_redirected_to project_scrum_backlog_path(Project.find(1))
    assert_equal @sprint.id, IssueSprintAssignment.find_by!(issue_id: 1).project_sprint_id

    patch :update, :params => {:project_id => 1, :issue_id => 1, :project_sprint_id => ''}

    assert_redirected_to project_scrum_backlog_path(Project.find(1))
    assert_nil IssueSprintAssignment.find_by(:issue_id => 1)
  end

  def test_update_moves_an_issue_between_sprints_without_duplicate_rows
    other_sprint = ProjectSprint.create!(:project_id => 1, :name => 'Sprint B',
                                         :starts_on => Date.current + 14, :ends_on => Date.current + 28)
    IssueSprintAssignment.create!(:issue_id => 1, :project_sprint => @sprint)

    patch :update, :params => {:project_id => 1, :issue_id => 1, :project_sprint_id => other_sprint.id.to_s}

    assert_redirected_to project_scrum_backlog_path(Project.find(1))
    assert_equal 1, IssueSprintAssignment.where(:issue_id => 1).count
    assert_equal other_sprint.id, IssueSprintAssignment.find_by!(issue_id: 1).project_sprint_id
  end

  def test_update_rejects_sprint_from_another_project
    other_sprint = ProjectSprint.create!(:project_id => 2, :name => 'Other sprint',
                                         :starts_on => Date.current, :ends_on => Date.current + 14)

    patch :update, :params => {:project_id => 1, :issue_id => 1, :project_sprint_id => other_sprint.id.to_s}

    assert_response :not_found
    assert_equal 0, IssueSprintAssignment.count
  end

  def test_update_rejects_issue_from_another_project
    patch :update, :params => {:project_id => 1, :issue_id => 4, :project_sprint_id => @sprint.id.to_s}

    assert_response :not_found
    assert_equal 0, IssueSprintAssignment.count
  end

  def test_update_rejects_private_issue_not_visible_to_editor
    Issue.where(:id => 1).update_all(:is_private => true)
    @request.session[:user_id] = 3

    patch :update, :params => {:project_id => 1, :issue_id => 1, :project_sprint_id => @sprint.id.to_s}

    assert_response :not_found
    assert_equal 0, IssueSprintAssignment.count
  end

  def test_update_rejects_closed_issue
    patch :update, :params => {:project_id => 1, :issue_id => 8, :project_sprint_id => @sprint.id.to_s}

    assert_response :forbidden
    assert_equal 0, IssueSprintAssignment.count
  end

  def test_update_rejects_closed_target_sprint
    @sprint.update!(:state => 'closed')

    patch :update, :params => {:project_id => 1, :issue_id => 1, :project_sprint_id => @sprint.id.to_s}

    assert_response :forbidden
    assert_equal 0, IssueSprintAssignment.count
  end

  def test_update_does_not_remove_issue_from_closed_sprint
    IssueSprintAssignment.create!(:issue_id => 1, :project_sprint => @sprint)
    @sprint.update!(:state => 'closed')

    patch :update, :params => {:project_id => 1, :issue_id => 1, :project_sprint_id => ''}

    assert_response :forbidden
    assert_equal @sprint.id, IssueSprintAssignment.find_by!(issue_id: 1).project_sprint_id
  end

  def test_update_rechecks_sprint_state_after_locking
    ProjectSprint.any_instance.stubs(:state).returns('closed')

    patch :update, :params => {:project_id => 1, :issue_id => 1, :project_sprint_id => @sprint.id.to_s}

    assert_response :forbidden
    assert_equal 0, IssueSprintAssignment.count
  end

  def test_update_rechecks_issue_visibility_after_lock
    Issue.any_instance.stubs(:visible?).returns(false)

    patch :update, :params => {:project_id => 1, :issue_id => 1, :project_sprint_id => @sprint.id.to_s}

    assert_response :not_found
    assert_equal 0, IssueSprintAssignment.count
  end

  def test_update_rechecks_project_after_lock
    Issue.any_instance.stubs(:project_id).returns(2)

    patch :update, :params => {:project_id => 1, :issue_id => 1, :project_sprint_id => @sprint.id.to_s}

    assert_response :not_found
    assert_equal 0, IssueSprintAssignment.count
  end

  def test_update_rechecks_closed_status_after_lock
    Issue.any_instance.stubs(:closed?).returns(false, true)

    patch :update, :params => {:project_id => 1, :issue_id => 1, :project_sprint_id => @sprint.id.to_s}

    assert_response :forbidden
    assert_equal 0, IssueSprintAssignment.count
  end

  def test_update_rechecks_edit_permission_before_unassigning
    IssueSprintAssignment.create!(:issue_id => 1, :project_sprint => @sprint)
    Issue.any_instance.stubs(:attributes_editable?).returns(true, false)

    patch :update, :params => {:project_id => 1, :issue_id => 1, :project_sprint_id => ''}

    assert_response :forbidden
    assert_equal @sprint.id, IssueSprintAssignment.find_by!(issue_id: 1).project_sprint_id
  end

  def test_update_rejects_session_request_without_csrf_token
    previous = ActionController::Base.allow_forgery_protection
    ActionController::Base.allow_forgery_protection = true

    patch :update, :params => {:project_id => 1, :issue_id => 1, :project_sprint_id => @sprint.id.to_s}

    assert_response :unprocessable_entity
    assert_equal 0, IssueSprintAssignment.count
  ensure
    ActionController::Base.allow_forgery_protection = previous
  end

  def test_json_request_cannot_reuse_the_browser_session
    patch :update, :params => {:project_id => 1, :issue_id => 1,
                               :project_sprint_id => @sprint.id.to_s, :format => :json}

    assert_response :forbidden
    assert_equal 0, IssueSprintAssignment.count
  end

  def test_update_requires_issue_attribute_edit_permission
    Role.find(1).remove_permission!(:edit_issues)

    patch :update, :params => {:project_id => 1, :issue_id => 1, :project_sprint_id => @sprint.id.to_s}

    assert_response :forbidden
    assert_equal 0, IssueSprintAssignment.count
  end

  def test_update_honors_edit_own_issues_only_for_the_author
    role = Role.find(1)
    role.remove_permission!(:edit_issues)
    role.add_permission!(:edit_own_issues)

    patch :update, :params => {:project_id => 1, :issue_id => 1, :project_sprint_id => @sprint.id.to_s}
    assert_redirected_to project_scrum_backlog_path(Project.find(1))

    IssueSprintAssignment.where(:issue_id => 1).delete_all
    Issue.where(:id => 1).update_all(:author_id => 3)
    patch :update, :params => {:project_id => 1, :issue_id => 1, :project_sprint_id => @sprint.id.to_s}
    assert_response :forbidden
    assert_equal 0, IssueSprintAssignment.count
  end

  def test_update_honors_tracker_specific_edit_permission
    role = Role.find(1)
    role.set_permission_trackers(:edit_issues, [2])
    role.save!

    patch :update, :params => {:project_id => 1, :issue_id => 1, :project_sprint_id => @sprint.id.to_s}

    assert_response :forbidden
    assert_equal 0, IssueSprintAssignment.count
  end

  def test_update_rejects_malformed_ids_and_payloads
    [{:issue_id => '1x', :project_sprint_id => @sprint.id.to_s, :response => :not_found},
     {:issue_id => 1, :project_sprint_id => '1x', :response => :bad_request},
     {:issue_id => 1, :project_sprint_id => {:id => @sprint.id}, :response => :bad_request},
     {:issue_id => 1, :response => :bad_request}].each do |params|
      expected = params.delete(:response)
      patch :update, :params => {:project_id => 1}.merge(params)
      assert_response expected
      assert_equal 0, IssueSprintAssignment.count
    end
  end

  def test_assignment_route
    assert_equal({:controller => 'issue_sprint_assignments', :action => 'update',
                  :project_id => 'ecookbook', :issue_id => '1'},
                 Rails.application.routes.recognize_path('/projects/ecookbook/issues/1/sprint', :method => :patch))
  end
end
