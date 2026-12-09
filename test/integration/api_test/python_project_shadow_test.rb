# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require_relative '../../support/python_shadow_snapshot'

class Redmine::ApiTest::PythonProjectShadowTest < Redmine::ApiTest::Base
  include PythonShadowSnapshot

  test 'public project projection matches the Rails API' do
    get '/projects/1.json'
    assert_response :success
    assert_python_shadow_matches(1, script_name: 'compare_project_shadow.py', id_option: '--project-id', snapshot_format: :row)
  end

  test 'authorized private project projection matches the Rails API' do
    get '/projects/2.json', :headers => credentials('admin')
    assert_response :success
    assert_python_shadow_matches(2, script_name: 'compare_project_shadow.py', id_option: '--project-id')
  end

  test 'anonymous private project is denied before shadow comparison' do
    get '/projects/2.json'
    assert_response :unauthorized
  end
end
