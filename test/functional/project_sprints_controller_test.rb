# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../test_helper'

class ProjectSprintsControllerTest < Redmine::ControllerTest
  setup do
    @request.session[:user_id] = 2
  end

  def test_new_shows_sprint_form_to_project_editor
    get :new, :params => {:project_id => 1}

    assert_response :success
    assert_select 'form.scrum-sprint-form[action="/projects/ecookbook/issues/sprints"]', 1
    assert_select 'input[name="project_sprint[name]"]', 1
  end

  def test_create_uses_route_project_and_validates_dates
    post :create, :params => {:project_id => 1,
                              :project_sprint => {:project_id => 2, :name => 'Sprint A',
                                                  :starts_on => Date.current.to_s,
                                                  :ends_on => (Date.current + 14).to_s}}

    assert_redirected_to project_scrum_backlog_path(Project.find(1))
    sprint = ProjectSprint.find_by!(:name => 'Sprint A')
    assert_equal 1, sprint.project_id
    assert_equal Date.current + 14, sprint.ends_on
    assert_equal 'planned', sprint.state
    event = ProjectSprintEvent.find_by!(:project_sprint_id => sprint.id)
    assert_equal 'created', event.event_type
    assert_equal User.find(2).login, event.actor_login
    assert_equal [nil, 'Sprint A'], event.recorded_changes['name']
  end

  def test_create_rejects_duplicate_name_and_reversed_dates
    ProjectSprint.create!(:project_id => 1, :name => 'Sprint A',
                          :starts_on => Date.current, :ends_on => Date.current + 14)

    post :create, :params => {:project_id => 1,
                              :project_sprint => {:name => 'Sprint A',
                                                  :starts_on => Date.current.to_s,
                                                  :ends_on => (Date.current + 14).to_s}}
    assert_response :unprocessable_entity
    assert_equal 1, ProjectSprint.count

    post :create, :params => {:project_id => 1,
                              :project_sprint => {:name => 'Sprint B',
                                                  :starts_on => (Date.current + 14).to_s,
                                                  :ends_on => Date.current.to_s}}
    assert_response :unprocessable_entity
    assert_equal 1, ProjectSprint.count
  end

  def test_create_rejects_missing_or_structured_payload
    [{}, {:project_sprint => 'invalid'}].each do |payload|
      post :create, :params => {:project_id => 1}.merge(payload)

      assert_response :bad_request
      assert_equal 0, ProjectSprint.count
    end
  end

  def test_new_requires_edit_project_and_view_issues
    Role.find(1).remove_permission!(:edit_project)
    get :new, :params => {:project_id => 1}
    assert_response :forbidden

    Role.find(1).add_permission!(:edit_project)
    Role.find(1).remove_permission!(:view_issues)
    get :new, :params => {:project_id => 1}
    assert_response :forbidden
  end

  def test_new_requires_issue_tracking_module
    Project.find(1).disable_module!(:issue_tracking)

    get :new, :params => {:project_id => 1}

    assert_response :forbidden
  end

  def test_anonymous_cannot_create_sprint
    @request.session[:user_id] = nil

    post :create, :params => {:project_id => 1,
                              :project_sprint => {:name => 'Sprint A',
                                                  :starts_on => Date.current.to_s,
                                                  :ends_on => (Date.current + 14).to_s}}

    assert_response :redirect
    assert_equal 0, ProjectSprint.count
  end

  def test_create_rejects_session_request_without_csrf_token
    previous = ActionController::Base.allow_forgery_protection
    ActionController::Base.allow_forgery_protection = true

    post :create, :params => {:project_id => 1,
                              :project_sprint => {:name => 'Sprint A',
                                                  :starts_on => Date.current.to_s,
                                                  :ends_on => (Date.current + 14).to_s}}

    assert_response :unprocessable_entity
    assert_equal 0, ProjectSprint.count
  ensure
    ActionController::Base.allow_forgery_protection = previous
  end

  def test_start_close_and_reopen_create_ordered_audit_events
    sprint = create_sprint

    patch :start, :params => {:project_id => 1, :id => sprint.id}
    assert_redirected_to project_sprint_path(Project.find(1), sprint)
    assert_equal 'active', sprint.reload.state

    patch :close, :params => {:project_id => 1, :id => sprint.id}
    assert_redirected_to project_sprint_path(Project.find(1), sprint)
    assert_equal 'closed', sprint.reload.state

    patch :reopen, :params => {:project_id => 1, :id => sprint.id}
    assert_redirected_to project_sprint_path(Project.find(1), sprint)
    assert_equal 'active', sprint.reload.state

    events = ProjectSprintEvent.where(:project_sprint_id => sprint.id).order(:id).to_a
    assert_equal %w(started closed reopened), events.map(&:event_type)
    assert_equal [['planned', 'active'], ['active', 'closed'], ['closed', 'active']],
                 events.map {|event| event.recorded_changes['state']}
    assert events.all? {|event| event.actor_id == 2}
  end

  def test_invalid_transition_returns_conflict_without_audit_event
    sprint = create_sprint

    patch :close, :params => {:project_id => 1, :id => sprint.id}
    assert_response :conflict
    assert_equal 'planned', sprint.reload.state
    assert_equal 0, ProjectSprintEvent.count

    patch :start, :params => {:project_id => 1, :id => sprint.id}
    patch :start, :params => {:project_id => 1, :id => sprint.id}
    assert_response :conflict
    assert_equal 1, ProjectSprintEvent.count
  end

  def test_update_edits_metadata_and_rejects_client_project_and_state
    sprint = create_sprint

    patch :update, :params => {:project_id => 1, :id => sprint.id,
                               :project_sprint => {:project_id => 2, :state => 'closed',
                                                   :name => 'Renamed sprint',
                                                   :starts_on => sprint.starts_on.to_s,
                                                   :ends_on => sprint.ends_on.to_s}}

    assert_redirected_to project_sprint_path(Project.find(1), sprint)
    assert_equal 'Renamed sprint', sprint.reload.name
    assert_equal 1, sprint.project_id
    assert_equal 'planned', sprint.state
    event = ProjectSprintEvent.find_by!(:project_sprint_id => sprint.id)
    assert_equal 'edited', event.event_type
    assert_equal({'name' => ['Sprint A', 'Renamed sprint']}, event.recorded_changes)
  end

  def test_update_rejects_invalid_metadata_without_audit_event
    sprint = create_sprint

    patch :update, :params => {:project_id => 1, :id => sprint.id,
                               :project_sprint => {:name => 'Changed',
                                                   :starts_on => (Date.current + 14).to_s,
                                                   :ends_on => Date.current.to_s}}

    assert_response :unprocessable_entity
    assert_equal 'Sprint A', sprint.reload.name
    assert_equal 0, ProjectSprintEvent.count
  end

  def test_update_rejects_case_insensitive_name_duplicate
    create_sprint
    other = ProjectSprint.create!(:project_id => 1, :name => 'Another sprint',
                                  :starts_on => Date.current, :ends_on => Date.current + 14)

    patch :update, :params => {:project_id => 1, :id => other.id,
                               :project_sprint => {:name => 'sprint a'}}

    assert_response :unprocessable_entity
    assert_equal 'Another sprint', other.reload.name
    assert_equal 0, ProjectSprintEvent.count
  end

  def test_active_sprint_can_be_edited
    sprint = create_sprint
    sprint.update!(:state => 'active')

    patch :update, :params => {:project_id => 1, :id => sprint.id,
                               :project_sprint => {:name => 'Active sprint'}}

    assert_redirected_to project_sprint_path(Project.find(1), sprint)
    assert_equal 'Active sprint', sprint.reload.name
    assert_equal 'edited', ProjectSprintEvent.find_by!(project_sprint_id: sprint.id).event_type
  end

  def test_closed_sprint_cannot_be_edited
    sprint = create_sprint
    sprint.update!(:state => 'closed')

    get :edit, :params => {:project_id => 1, :id => sprint.id}
    assert_response :forbidden

    patch :update, :params => {:project_id => 1, :id => sprint.id,
                               :project_sprint => {:name => 'Changed'}}
    assert_response :forbidden
    assert_equal 'Sprint A', sprint.reload.name
    assert_equal 0, ProjectSprintEvent.count
  end

  def test_lifecycle_and_history_require_editor_permission
    sprint = create_sprint
    Role.find(1).remove_permission!(:edit_project)

    get :show, :params => {:project_id => 1, :id => sprint.id}
    assert_response :forbidden
    get :edit, :params => {:project_id => 1, :id => sprint.id}
    assert_response :forbidden
    patch :update, :params => {:project_id => 1, :id => sprint.id,
                               :project_sprint => {:name => 'Changed'}}
    assert_response :forbidden
    [:start, :close, :reopen].each do |action|
      patch action, :params => {:project_id => 1, :id => sprint.id}
      assert_response :forbidden
    end
    assert_equal 0, ProjectSprintEvent.count
  end

  def test_lifecycle_requires_issue_view_permission
    sprint = create_sprint
    Role.find(1).remove_permission!(:view_issues)

    get :show, :params => {:project_id => 1, :id => sprint.id}
    assert_response :forbidden
    patch :start, :params => {:project_id => 1, :id => sprint.id}
    assert_response :forbidden
    assert_equal 'planned', sprint.reload.state
  end

  def test_lifecycle_requires_issue_tracking_module
    sprint = create_sprint
    Project.find(1).disable_module!(:issue_tracking)

    get :show, :params => {:project_id => 1, :id => sprint.id}
    assert_response :forbidden
    patch :start, :params => {:project_id => 1, :id => sprint.id}
    assert_response :forbidden
    assert_equal 'planned', sprint.reload.state
  end

  def test_lifecycle_rejects_other_project_and_noncanonical_ids
    other = ProjectSprint.create!(:project_id => 2, :name => 'Other sprint',
                                  :starts_on => Date.current, :ends_on => Date.current + 14)

    get :show, :params => {:project_id => 1, :id => other.id}
    assert_response :not_found
    patch :start, :params => {:project_id => 1, :id => other.id}
    assert_response :not_found
    patch :start, :params => {:project_id => 1, :id => '1x'}
    assert_response :not_found
    assert_equal 'planned', other.reload.state
  end

  def test_update_and_transition_recheck_project_after_lock
    sprint = create_sprint
    ProjectSprint.any_instance.stubs(:project_id).returns(2)

    patch :update, :params => {:project_id => 1, :id => sprint.id,
                               :project_sprint => {:name => 'Changed'}}
    assert_response :not_found
    patch :start, :params => {:project_id => 1, :id => sprint.id}
    assert_response :not_found
    assert_equal 'Sprint A', ProjectSprint.find(sprint.id).name
    assert_equal 0, ProjectSprintEvent.count
  end

  def test_start_rolls_back_when_audit_insert_fails
    sprint = create_sprint
    ProjectSprintEvent.any_instance.stubs(:save!).raises(RuntimeError, 'Audit unavailable')

    assert_raises(RuntimeError) do
      patch :start, :params => {:project_id => 1, :id => sprint.id}
    end

    assert_equal 'planned', sprint.reload.state
    assert_equal 0, ProjectSprintEvent.count
  end

  def test_create_rolls_back_when_audit_insert_fails
    ProjectSprintEvent.any_instance.stubs(:save!).raises(RuntimeError, 'Audit unavailable')

    assert_raises(RuntimeError) do
      post :create, :params => {:project_id => 1,
                                :project_sprint => {:name => 'Sprint A',
                                                    :starts_on => Date.current.to_s,
                                                    :ends_on => (Date.current + 14).to_s}}
    end

    assert_equal 0, ProjectSprint.count
    assert_equal 0, ProjectSprintEvent.count
  end

  def test_history_escapes_recorded_values_and_omits_private_issue_content
    sprint = create_sprint
    Issue.where(:id => 1).update_all(:subject => 'Hidden issue title', :is_private => true)
    ProjectSprintEvent.create!(:project_sprint => sprint, :actor_id => 2,
                               :actor_login => '<script>alert(1)</script>',
                               :event_type => 'edited',
                               :changes_json => JSON.generate({'name' => ['Old', '<script>alert(2)</script>']}))

    get :show, :params => {:project_id => 1, :id => sprint.id}

    assert_response :success
    assert_select '.scrum-sprint-history script', 0
    assert_includes response.body, '&lt;script&gt;alert(1)&lt;/script&gt;'
    assert_includes response.body, '&lt;script&gt;alert(2)&lt;/script&gt;'
    assert_not_includes response.body, 'Hidden issue title'
  end

  def test_start_rejects_session_request_without_csrf_token
    sprint = create_sprint
    previous = ActionController::Base.allow_forgery_protection
    ActionController::Base.allow_forgery_protection = true

    patch :start, :params => {:project_id => 1, :id => sprint.id}

    assert_response :unprocessable_entity
    assert_equal 'planned', sprint.reload.state
    assert_equal 0, ProjectSprintEvent.count
  ensure
    ActionController::Base.allow_forgery_protection = previous
  end

  def test_lifecycle_routes_require_write_methods
    assert_equal({:controller => 'project_sprints', :action => 'start',
                  :project_id => 'ecookbook', :id => '1'},
                 Rails.application.routes.recognize_path(
                   '/projects/ecookbook/issues/sprints/1/start', :method => :patch))
    assert_raises(ActionController::RoutingError) do
      Rails.application.routes.recognize_path('/projects/ecookbook/issues/sprints/1/start', :method => :get)
    end
  end

  private

  def create_sprint
    ProjectSprint.create!(:project_id => 1, :name => 'Sprint A',
                          :starts_on => Date.current, :ends_on => Date.current + 14)
  end
end
