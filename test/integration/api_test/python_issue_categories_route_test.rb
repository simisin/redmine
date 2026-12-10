# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'
require 'pathname'

class Redmine::ApiTest::PythonIssueCategoriesRouteTest < Redmine::ApiTest::Base
  # The separate SQLite reader needs committed test fixtures.
  self.use_transactional_tests = false
  OWNER_HEADER = 'X-Redmine-Python-Issue-Categories-Preflight'
  OWNER_TOKEN = 'synthetic-issue-categories-token-for-tests-only'

  def setup
    Setting.stubs(:rest_api_enabled=)
    Setting.stubs(:rest_api_enabled?).returns(true)
    super
    Setting.stubs(:login_required?).returns(false)
  end

  test 'authorized project categories match independent Python bytes' do
    require_sqlite_candidate
    get '/projects/2/issue_categories.json', :headers => credentials('jsmith')
    assert_response :success
    assert_equal ['Printing', 'Stock management'], response.parsed_body.fetch('issue_categories').map {|row| row.fetch('name')}
    assert_python_issue_categories_match(2)
  end

  test 'API key categories match independent Python bytes' do
    require_sqlite_candidate
    token = Token.create!(:user => User.find(2), :action => 'api')
    get '/projects/2/issue_categories.json', :headers => {'X-Redmine-API-Key' => token.value}
    assert_response :success
    assert_python_issue_categories_match(2)
  ensure
    token&.destroy
  end

  test 'empty category collection matches independent Python bytes' do
    require_sqlite_candidate
    get '/projects/3/issue_categories.json', :headers => credentials('admin')
    assert_response :success
    assert_equal [], response.parsed_body.fetch('issue_categories')
    assert_python_issue_categories_match(3)
  end

  test 'Unicode and HTML-sensitive names match independent Python bytes' do
    require_sqlite_candidate
    category = IssueCategory.find(3)
    project = Project.find(2)
    original_category_name = category.name
    original_project_name = project.name
    category.update_columns(:name => '日本語 "A" & <B> \u2028 \u2029')
    project.update_columns(:name => '名称 & <Store>')

    get '/projects/2/issue_categories.json', :headers => credentials('jsmith')
    assert_response :success
    assert_python_issue_categories_match(2)
  ensure
    category&.update_columns(:name => original_category_name) if original_category_name
    project&.update_columns(:name => original_project_name) if original_project_name
  end

  test 'Rails denies private project and required-login anonymous requests' do
    get '/projects/2/issue_categories.json'
    assert_response :unauthorized

    Setting.stubs(:login_required?).returns(true)
    get '/projects/1/issue_categories.json'
    assert_response :unauthorized
    get '/projects/2/issue_categories.json', :headers => {'X-Redmine-API-Key' => 'invalid'}
    assert_response :unauthorized
  end

  test 'Rails denies a nonmember without category permissions' do
    get '/projects/2/issue_categories.json', :headers => credentials('someone', 'foo')
    assert_response :forbidden
  end

  test 'view issues permission alone authorizes the owner preflight' do
    require_sqlite_candidate
    with_single_permission(:view_issues) do
      with_owner_token do
        Redmine::Plugin.stubs(:registered_plugins).returns({})
        Redmine::PluginLoader.stubs(:directories).returns([])
        get '/projects/2/issue_categories.json', :headers => credentials('someone', 'foo').merge(OWNER_HEADER => OWNER_TOKEN)
        assert_response :no_content
        assert_equal 'approved', response.headers[OWNER_HEADER]
      end
    end
  end

  test 'manage categories permission alone authorizes the owner preflight' do
    require_sqlite_candidate
    with_single_permission(:manage_categories) do
      with_owner_token do
        Redmine::Plugin.stubs(:registered_plugins).returns({})
        Redmine::PluginLoader.stubs(:directories).returns([])
        get '/projects/2/issue_categories.json', :headers => credentials('someone', 'foo').merge(OWNER_HEADER => OWNER_TOKEN)
        assert_response :no_content
        assert_equal 'approved', response.headers[OWNER_HEADER]
      end
    end
  end

  test 'preflight follows Rails authorization and binds exact project ID' do
    with_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([])
      get '/projects/2/issue_categories.json', :headers => credentials('jsmith').merge(OWNER_HEADER => OWNER_TOKEN)
      assert_response :no_content
      assert_equal 'approved', response.headers[OWNER_HEADER]
      assert_empty response.body

      get '/projects/2/issue_categories.json', :headers => credentials('someone', 'foo').merge(OWNER_HEADER => OWNER_TOKEN)
      assert_response :forbidden

      wrong_project = Project.find(1)
      Project.stubs(:find).returns(wrong_project)
      get '/projects/2/issue_categories.json', :headers => credentials('jsmith').merge(OWNER_HEADER => OWNER_TOKEN)
      assert_response :success
      assert_nil response.headers[OWNER_HEADER]
    end
  end

  test 'noncanonical and incompatible requests keep the Rails response' do
    with_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([])
      base_headers = credentials('jsmith').merge(OWNER_HEADER => OWNER_TOKEN)
      get '/projects/02/issue_categories.json', :headers => base_headers
      assert_response :success
      get '/projects/2/issue_categories.json?unused=1', :headers => base_headers
      assert_response :success
      get '/projects/2/issue_categories.json', :headers => base_headers.merge('X-Redmine-Nometa' => '1')
      assert_response :success
      assert_nil response.parsed_body['total_count']
      get '/projects/2/issue_categories.xml', :headers => base_headers
      assert_response :success
      assert_equal 'application/xml', response.media_type
      get '/projects/2/issue_categories', :headers => base_headers
      assert_response :redirect
    end
  end

  test 'invalid token and plugin presence preserve Rails JSON' do
    with_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([])
      get '/projects/2/issue_categories.json', :headers => credentials('jsmith').merge(OWNER_HEADER => 'invalid')
      assert_response :success

      Redmine::Plugin.stubs(:registered_plugins).returns({:synthetic => Object.new})
      get '/projects/2/issue_categories.json', :headers => credentials('jsmith').merge(OWNER_HEADER => OWNER_TOKEN)
      assert_response :success

      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns(['synthetic'])
      get '/projects/2/issue_categories.json', :headers => credentials('jsmith').merge(OWNER_HEADER => OWNER_TOKEN)
      assert_response :success
    end
  end

  test 'assigned categories remain on Rails' do
    get '/projects/1/issue_categories.json', :headers => credentials('jsmith')
    assert_response :success
    assert response.parsed_body.fetch('issue_categories').any? {|row| row.key?('assigned_to')}
  end

  private

  def require_sqlite_candidate
    skip 'The Python issue categories owner supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
  end

  def with_owner_token
    previous = ENV['REDMINE_PYTHON_FRONT_ISSUE_CATEGORIES_OWNER_TOKEN']
    ENV['REDMINE_PYTHON_FRONT_ISSUE_CATEGORIES_OWNER_TOKEN'] = OWNER_TOKEN
    yield
  ensure
    ENV['REDMINE_PYTHON_FRONT_ISSUE_CATEGORIES_OWNER_TOKEN'] = previous
  end

  def with_single_permission(permission)
    role = Role.generate!(:permissions => [permission])
    member = Member.create!(:user => User.find(7), :project => Project.find(2), :role_ids => [role.id])
    yield
  ensure
    member&.destroy
    role&.destroy
  end

  def assert_python_issue_categories_match(project_id)
    database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
    database = Rails.root.join(database) unless database.absolute?
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_issue_categories_route import issue_categories_json
      sys.stdout.buffer.write(issue_categories_json(Path(sys.argv[2]), int(sys.argv[3])))
    PYTHON
    environment = {
      'PATH' => ENV.fetch('PATH', '/usr/bin:/bin'),
      'PYTHONUTF8' => '1',
      'PYTHONDONTWRITEBYTECODE' => '1'
    }
    candidate, _error, status = Open3.capture3(
      environment, 'python3', '-c', script, Rails.root.join('tools').to_s,
      database.to_s, project_id.to_s, :chdir => Rails.root.to_s,
      :unsetenv_others => true
    )
    assert status.success?, "Python issue category renderer failed (exit #{status.exitstatus})"
    assert_equal response.body, candidate, 'Python issue category JSON differs from Rails bytes'
  end
end
