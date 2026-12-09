# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../test_helper'

class IssueBoardLimitsControllerTest < Redmine::ControllerTest
  setup do
    @request.session[:user_id] = 2
  end

  def test_edit_shows_status_forms_for_a_project_editor
    get :edit, :params => {:project_id => 1}

    assert_response :success
    assert_select 'form.issue-board-limit-form', IssueStatus.count
    assert_select 'input[name="maximum_issues"]', IssueStatus.count
  end

  def test_update_saves_a_project_scoped_limit
    IssueBoardLimit.create!(:project_id => 2, :issue_status_id => 1, :maximum_issues => 5)

    patch :update, :params => {:project_id => 1, :status_id => 1, :maximum_issues => '2'}

    assert_redirected_to project_issue_board_limits_path(Project.find(1))
    assert_equal 2, IssueBoardLimit.find_by!(project_id: 1, issue_status_id: 1).maximum_issues
    assert_equal 5, IssueBoardLimit.find_by!(project_id: 2, issue_status_id: 1).maximum_issues
  end

  def test_update_removes_a_limit_only_when_the_field_is_blank
    IssueBoardLimit.create!(:project_id => 1, :issue_status_id => 1, :maximum_issues => 2)
    IssueBoardLimit.create!(:project_id => 1, :issue_status_id => 2, :maximum_issues => 3)

    patch :update, :params => {:project_id => 1, :status_id => 1, :maximum_issues => ''}

    assert_redirected_to project_issue_board_limits_path(Project.find(1))
    assert_nil IssueBoardLimit.find_by(project_id: 1, issue_status_id: 1)
    assert_equal 3, IssueBoardLimit.find_by!(project_id: 1, issue_status_id: 2).maximum_issues
  end

  def test_update_rejects_invalid_values_without_changing_existing_limit
    IssueBoardLimit.create!(:project_id => 1, :issue_status_id => 1, :maximum_issues => 2)

    ['0', '-1', '1.5', '10001', 'bad'].each do |value|
      patch :update, :params => {:project_id => 1, :status_id => 1, :maximum_issues => value}

      assert_response :unprocessable_entity
      assert_select '[role="alert"]'
      assert_select 'input[aria-invalid="true"][aria-describedby="issue-board-limit-error"]', 1
      assert_equal 2, IssueBoardLimit.find_by!(project_id: 1, issue_status_id: 1).maximum_issues
    end
  end

  def test_update_rejects_missing_or_structured_values
    [{}, {:maximum_issues => {:value => '3'}}].each do |payload|
      patch :update, :params => {:project_id => 1, :status_id => 1}.merge(payload)

      assert_response :bad_request
      assert_equal 0, IssueBoardLimit.count
    end
  end

  def test_edit_requires_project_editor_permission
    Role.find(1).remove_permission!(:edit_project)

    get :edit, :params => {:project_id => 1}

    assert_response :forbidden
  end

  def test_update_requires_project_editor_permission
    Role.find(1).remove_permission!(:edit_project)

    patch :update, :params => {:project_id => 1, :status_id => 1, :maximum_issues => '2'}

    assert_response :forbidden
    assert_equal 0, IssueBoardLimit.count
  end

  def test_update_rejects_session_request_without_csrf_token
    previous = ActionController::Base.allow_forgery_protection
    ActionController::Base.allow_forgery_protection = true

    patch :update, :params => {:project_id => 1, :status_id => 1, :maximum_issues => '2'}

    assert_response :unprocessable_entity
    assert_equal 0, IssueBoardLimit.count
  ensure
    ActionController::Base.allow_forgery_protection = previous
  end

  def test_edit_requires_view_issues_permission
    Role.find(1).remove_permission!(:view_issues)

    get :edit, :params => {:project_id => 1}

    assert_response :forbidden
  end

  def test_edit_requires_issue_tracking_module
    Project.find(1).disable_module!(:issue_tracking)

    get :edit, :params => {:project_id => 1}

    assert_response :forbidden
  end

  def test_edit_denies_anonymous_users
    @request.session[:user_id] = nil

    get :edit, :params => {:project_id => 1}

    assert_response :redirect
  end

  def test_update_rejects_unknown_status
    patch :update, :params => {:project_id => 1, :status_id => 9999, :maximum_issues => '2'}

    assert_response :not_found
    assert_equal 0, IssueBoardLimit.count
  end

  def test_update_rejects_noncanonical_status_id
    patch :update, :params => {:project_id => 1, :status_id => '1x', :maximum_issues => '2'}

    assert_response :not_found
    assert_equal 0, IssueBoardLimit.count
  end

  def test_limit_routes
    assert_equal({:controller => 'issue_board_limits', :action => 'edit', :project_id => 'ecookbook'},
                 Rails.application.routes.recognize_path('/projects/ecookbook/issues/board/limits', :method => :get))
    assert_equal({:controller => 'issue_board_limits', :action => 'update', :project_id => 'ecookbook', :status_id => '1'},
                 Rails.application.routes.recognize_path('/projects/ecookbook/issues/board/limits/1', :method => :patch))
  end
end
