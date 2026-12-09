# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require_relative '../../support/python_shadow_snapshot'

class Redmine::ApiTest::PythonIssueShadowTest < Redmine::ApiTest::Base
  include PythonShadowSnapshot

  test 'public issue projection matches the Rails API' do
    Issue.where(:id => 1).update_all(
      :start_date => Date.new(2026, 12, 1),
      :due_date => Date.new(2026, 12, 9),
      :estimated_hours => 2.5,
      :done_ratio => 35,
      :assigned_to_id => nil
    )

    get '/issues/1.json'
    assert_response :success
    assert_python_shadow_matches(1, script_name: 'compare_issue_shadow.py', id_option: '--issue-id', snapshot_format: :row)
  end

  test 'authorized private issue projection matches the Rails API' do
    Issue.where(:id => 1).update_all(:is_private => true)

    get '/issues/1.json', :headers => credentials('admin')
    assert_response :success
    assert_python_shadow_matches(1, script_name: 'compare_issue_shadow.py', id_option: '--issue-id')
  end

  test 'anonymous private issue is denied before Python comparison' do
    Issue.where(:id => 1).update_all(:is_private => true)

    get '/issues/1.json'
    assert_response :unauthorized
  end

  test 'missing view issues permission denies the issue before Python comparison' do
    Role.anonymous.remove_permission!(:view_issues)

    get '/issues/1.json'
    assert_response :unauthorized
  end
end
