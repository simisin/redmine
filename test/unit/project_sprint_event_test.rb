# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../test_helper'

class ProjectSprintEventTest < ActiveSupport::TestCase
  def test_audit_snapshot_and_changed_fields
    sprint = ProjectSprint.create!(:project_id => 1, :name => 'Sprint A',
                                   :starts_on => Date.current, :ends_on => Date.current + 14)
    before = sprint.audit_snapshot
    sprint.update!(:name => 'Sprint B')

    event = sprint.record_event!('edited', User.find(2), before)

    assert_equal({'name' => ['Sprint A', 'Sprint B']}, event.recorded_changes)
    assert_equal User.find(2).login, event.actor_login
  end

  def test_persisted_event_is_read_only
    sprint = ProjectSprint.create!(:project_id => 1, :name => 'Sprint A',
                                   :starts_on => Date.current, :ends_on => Date.current + 14)
    event = sprint.record_event!('created', User.find(2), {})

    assert_raises(ActiveRecord::ReadOnlyRecord) {event.update!(:event_type => 'edited')}
    assert_raises(ActiveRecord::ReadOnlyRecord) {event.destroy!}
    assert_equal 'created', event.reload.event_type
    assert_not sprint.destroy
    assert ProjectSprint.exists?(sprint.id)
  end

  def test_rejects_unknown_event_type
    sprint = ProjectSprint.create!(:project_id => 1, :name => 'Sprint A',
                                   :starts_on => Date.current, :ends_on => Date.current + 14)
    event = ProjectSprintEvent.new(:project_sprint => sprint, :actor_id => 2,
                                   :actor_login => 'jsmith', :event_type => 'unknown',
                                   :changes_json => '{}')

    assert_not event.valid?
  end
end
