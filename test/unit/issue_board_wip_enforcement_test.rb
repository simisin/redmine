# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../test_helper'

class IssueBoardWipEnforcementTest < ActiveSupport::TestCase
  setup do
    User.current = User.find(1)
  end

  teardown do
    User.current = nil
  end

  def test_blocks_creating_an_issue_in_a_full_status
    IssueBoardLimit.create!(:project_id => 1, :issue_status_id => 1, :maximum_issues => 1)
    count = Issue.where(:project_id => 1, :status_id => 1).count
    issue = new_issue(:status_id => 1)

    assert_not issue.save
    assert_includes issue.errors[:status], I18n.t(:error_kanban_wip_limit_reached)
    assert_equal count, Issue.where(:project_id => 1, :status_id => 1).count
  end

  def test_bang_save_reports_a_full_status_as_a_validation_failure
    IssueBoardLimit.create!(:project_id => 1, :issue_status_id => 1, :maximum_issues => 1)
    issue = new_issue(:status_id => 1)

    error = assert_raises(ActiveRecord::RecordInvalid) { issue.save! }
    assert_equal issue, error.record
    assert_includes issue.errors[:status], I18n.t(:error_kanban_wip_limit_reached)
  end

  def test_blocks_a_move_into_a_full_status_without_creating_a_journal
    IssueBoardLimit.create!(:project_id => 1, :issue_status_id => 2, :maximum_issues => 1)
    issue = Issue.find(1)
    journals = issue.journals.count
    issue.init_journal(User.current)
    issue.status_id = 2

    assert_not issue.save
    assert_equal 1, issue.reload.status_id
    assert_equal journals, issue.journals.count
  end

  def test_allows_a_move_when_capacity_remains
    IssueBoardLimit.create!(:project_id => 1, :issue_status_id => 2, :maximum_issues => 2)
    issue = Issue.find(1)
    issue.init_journal(User.current)
    issue.status_id = 2

    assert issue.save, issue.errors.full_messages.join(', ')
    assert_equal 2, issue.reload.status_id
    assert_equal 2, Issue.where(:project_id => 1, :status_id => 2).count
  end

  def test_allows_unrelated_edits_when_the_status_is_already_over_limit
    IssueBoardLimit.create!(:project_id => 1, :issue_status_id => 1, :maximum_issues => 1)
    issue = Issue.find(1)
    issue.subject = 'Updated while over limit'

    assert issue.save, issue.errors.full_messages.join(', ')
    assert_equal 'Updated while over limit', issue.reload.subject
  end

  def test_counts_private_issues_without_disclosing_the_count_in_the_error
    Issue.where(:id => 2).update_all(:is_private => true)
    IssueBoardLimit.create!(:project_id => 1, :issue_status_id => 2, :maximum_issues => 1)
    issue = Issue.find(1)
    issue.status_id = 2

    assert_not issue.save
    assert_includes issue.errors.full_messages.join(' '), I18n.t(:error_kanban_wip_limit_reached)
    assert_not_includes issue.errors.full_messages.join(' '), '1 / 1'
  end

  def test_limit_removal_allows_the_move
    limit = IssueBoardLimit.create!(:project_id => 1, :issue_status_id => 2, :maximum_issues => 1)
    limit.destroy!
    issue = Issue.find(1)
    issue.status_id = 2

    assert issue.save, issue.errors.full_messages.join(', ')
    assert_equal 2, issue.reload.status_id
  end

  def test_another_project_limit_does_not_block_the_move
    IssueBoardLimit.create!(:project_id => 2, :issue_status_id => 2, :maximum_issues => 1)
    issue = Issue.find(1)
    issue.status_id = 2

    assert issue.save, issue.errors.full_messages.join(', ')
    assert_equal 2, issue.reload.status_id
  end

  def test_blocks_a_project_move_into_a_full_status_without_changing_status
    IssueBoardLimit.create!(:project_id => 2, :issue_status_id => 1, :maximum_issues => 1)
    issue = Issue.find(1)
    issue.project = Project.find(2)

    assert_not issue.save
    assert_equal 1, issue.reload.project_id
    assert_equal 1, issue.status_id
  end

  def test_duplicate_closing_rolls_back_when_nested_saves_fill_the_last_slot
    project = Project.find(1)
    issue = Issue.generate!(:project => project)
    duplicate = Issue.generate!(:project => project)
    IssueRelation.create!(:issue_from => duplicate, :issue_to => issue,
                          :relation_type => IssueRelation::TYPE_DUPLICATES)
    closed = IssueStatus.where(:is_closed => true).first
    occupied = Issue.where(:project_id => project.id, :status_id => closed.id).count
    IssueBoardLimit.create!(:project_id => project.id, :issue_status_id => closed.id,
                            :maximum_issues => occupied + 1)
    original_status = issue.status_id
    journals = Journal.count

    with_settings :close_duplicate_issues => '1' do
      Issue.transaction do
        issue.init_journal(User.current)
        issue.status = closed
        assert_not issue.save
      end
    end

    assert_equal original_status, issue.reload.status_id
    assert_equal original_status, duplicate.reload.status_id
    assert_equal occupied, Issue.where(:project_id => project.id, :status_id => closed.id).count
    assert_equal journals, Journal.count
  end

  def test_workflow_permission_still_rejects_an_unauthorized_status
    IssueBoardLimit.create!(:project_id => 1, :issue_status_id => 2, :maximum_issues => 2)
    Role.find(1).remove_permission!(:edit_issues)
    issue = Issue.find(1)
    issue.safe_attributes = {'status_id' => '2'}, User.find(2)

    assert_equal 1, issue.status_id
  end

  private

  def new_issue(status_id:)
    Issue.new(:project_id => 1, :tracker_id => 1, :status_id => status_id,
              :subject => 'Capacity test', :author_id => 2)
  end
end
