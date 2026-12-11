# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'
require 'pathname'

class Redmine::ApiTest::PythonProjectRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false
  OWNER_HEADER = 'X-Redmine-Python-Project-Preflight'
  OWNER_TOKEN = 'synthetic-project-owner-token-for-tests-only'

  def setup
    Setting.stubs(:rest_api_enabled=)
    Setting.stubs(:rest_api_enabled?).returns(true)
    super
    skip 'The Python project route supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    Setting.stubs(:login_required?).returns(false)
  end

  test 'private project remains denied by Rails before Python promotion' do
    get '/projects/2.json'
    assert_response :unauthorized
  end

  test 'project scalar JSON bytes match the Python read-only response' do
    get '/projects/2.json', :headers => credentials('admin')
    assert_response :success

    database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
    database = Rails.root.join(database) unless database.absolute?
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_project_route import project_json_with_oracle
      sys.stdout.buffer.write(
        project_json_with_oracle(Path(sys.argv[2]), int(sys.argv[3]), sys.stdin.buffer.read())
      )
    PYTHON
    candidate, error, status = Open3.capture3(
      'python3', '-c', script, Rails.root.join('tools').to_s,
      database.to_s, '2', :stdin_data => response.body
    )

    assert status.success?, "Python project response failed: #{error}"
    assert_equal response.body, candidate
  end

  test 'public project owner bytes match real Rails for Unicode HTML nulls and timestamps' do
    require_sqlite_candidate
    with_no_project_custom_fields do
      project = Project.find(1)
      previous = project.attributes.slice('name', 'description', 'homepage', 'created_on', 'updated_on')
      begin
        with_owner_utc do
          get '/projects/1.json'
          assert_response :success
          assert_python_owned_matches(1)
        end
        project.update_columns(
          :name => "日本語 & <Project> \u2028 \u2029",
          :description => "Description & <body> \u2028 \u2029",
          :homepage => nil,
          :created_on => Time.utc(2026, 12, 10, 0, 0, 0),
          :updated_on => Time.utc(2026, 12, 10, 0, 1, 0)
        )
        with_owner_utc do
          get '/projects/1.json'
          assert_response :success
          assert_includes response.body, '\u2028'
          assert_includes response.body, '\u2029'
          assert_nil response.parsed_body.fetch('project').fetch('homepage')
          assert_python_owned_matches(1)
        end
      ensure
        project.update_columns(previous)
      end
    end
  end

  test 'preflight requires the authorized canonical project and Rails permission' do
    require_sqlite_candidate
    with_no_project_custom_fields do
      with_owner_utc do
        with_owner_token do
          with_empty_plugins do
            get '/projects/1.json', :headers => {OWNER_HEADER => OWNER_TOKEN}
            assert_response :no_content
            assert_equal 'approved', response.headers[OWNER_HEADER]
            assert_empty response.body

            token = Token.create!(:user => User.find(1), :action => 'api')
            begin
              get '/projects/1.json', :headers => {'X-Redmine-API-Key' => token.value, OWNER_HEADER => OWNER_TOKEN}
              assert_response :no_content
              assert_equal 'approved', response.headers[OWNER_HEADER]

              get '/projects/2.json', :headers => {OWNER_HEADER => OWNER_TOKEN}
              assert_response :unauthorized
              assert_nil response.headers[OWNER_HEADER]

              get '/projects/2.json', :headers => credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
              assert_response :success
              assert_nil response.headers[OWNER_HEADER]

              post '/login', :params => {:username => 'admin', :password => 'admin'}
              assert_response :redirect
              get '/projects/1.json', :headers => {OWNER_HEADER => OWNER_TOKEN}
              assert_response :no_content
              assert_equal 'approved', response.headers[OWNER_HEADER]

              other_project = Project.find(1)
              Project.stubs(:find).returns(other_project)
              get '/projects/3.json', :headers => credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
              assert_response :success
              assert_nil response.headers[OWNER_HEADER]
            ensure
              token.destroy
            end
          end
        end
      end
    end
  end

  test 'owner exclusions leave Rails JSON unchanged' do
    require_sqlite_candidate
    with_owner_utc do
      with_owner_token do
        with_empty_plugins do
          headers = credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
          get '/projects/1.json', :headers => headers
          assert_response :success
          assert_nil response.headers[OWNER_HEADER]

          with_no_project_custom_fields do
            get '/projects/01.json', :headers => headers
            assert_response :success
            assert_nil response.headers[OWNER_HEADER]
            get '/projects/1.json?include=trackers', :headers => headers
            assert_response :success
            assert_nil response.headers[OWNER_HEADER]
            get '/projects/1.json', :headers => headers.merge('X-Redmine-Nometa' => '1')
            assert_response :success
            assert_nil response.headers[OWNER_HEADER]
            ['Range', 'If-None-Match'].each do |name|
              get '/projects/1.json', :headers => headers.merge(name => 'bytes=0-1')
              assert_not_equal 204, response.status
              assert_nil response.headers[OWNER_HEADER]
            end
            get '/projects/1.json', :headers => headers.merge(OWNER_HEADER => 'invalid')
            assert_response :success
            assert_nil response.headers[OWNER_HEADER]

            project = Project.find(1)
            previous_assignee = project.default_assigned_to_id
            begin
              project.update_column(:default_assigned_to_id, User.find(1).id)
              get '/projects/1.json', :headers => headers
              assert_response :success
              assert_nil response.headers[OWNER_HEADER]
            ensure
              project.update_column(:default_assigned_to_id, previous_assignee)
            end

            begin
              ENV['TZ'] = 'JST-9'
              get '/projects/1.json', :headers => headers
              assert_response :success
              assert_nil response.headers[OWNER_HEADER]
            ensure
              ENV['TZ'] = 'UTC'
            end

            Redmine::Plugin.stubs(:registered_plugins).returns({:synthetic => Object.new})
            get '/projects/1.json', :headers => headers
            assert_response :success
            assert_nil response.headers[OWNER_HEADER]

            Redmine::Plugin.stubs(:registered_plugins).returns({})
            Redmine::PluginLoader.stubs(:directories).returns(['synthetic'])
            get '/projects/1.json', :headers => headers
            assert_response :success
            assert_nil response.headers[OWNER_HEADER]
          end
        end
      end
    end
  end

  private

  def require_sqlite_candidate
    skip 'The Python project owner supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
  end

  def with_no_project_custom_fields
    field_ids = CustomField.where(:type => 'ProjectCustomField').pluck(:id)
    CustomField.where(:id => field_ids).update_all(:type => 'DisabledProjectCustomField')
    yield
  ensure
    CustomField.where(:id => field_ids).update_all(:type => 'ProjectCustomField') if field_ids
  end

  def with_owner_utc
    previous = ENV['TZ']
    ENV['TZ'] = 'UTC'
    yield
  ensure
    ENV['TZ'] = previous
  end

  def with_owner_token
    previous = ENV['REDMINE_PYTHON_FRONT_PROJECT_OWNER_TOKEN']
    ENV['REDMINE_PYTHON_FRONT_PROJECT_OWNER_TOKEN'] = OWNER_TOKEN
    yield
  ensure
    ENV['REDMINE_PYTHON_FRONT_PROJECT_OWNER_TOKEN'] = previous
  end

  def with_empty_plugins
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    Redmine::PluginLoader.stubs(:directories).returns([])
    yield
  end

  def assert_python_owned_matches(project_id)
    database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
    database = Rails.root.join(database) unless database.absolute?
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_project_route import project_owned_json
      sys.stdout.buffer.write(project_owned_json(Path(sys.argv[2]), int(sys.argv[3])))
    PYTHON
    environment = {
      'PATH' => ENV.fetch('PATH', '/usr/bin:/bin'),
      'PYTHONUTF8' => '1',
      'PYTHONDONTWRITEBYTECODE' => '1',
      'TZ' => 'UTC'
    }
    candidate, _error, status = Open3.capture3(
      environment, 'python3', '-c', script, Rails.root.join('tools').to_s,
      database.to_s, project_id.to_s, :chdir => Rails.root.to_s,
      :unsetenv_others => true
    )
    assert status.success?, "Python project owner failed (exit #{status.exitstatus})"
    assert_equal response.body, candidate, 'Python project JSON differs from Rails bytes'
  end
end
