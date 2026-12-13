# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'digest'
require 'open3'
require 'pathname'

class Redmine::ApiTest::PythonProjectIssueIndexOwnerTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false
  CERTIFY_TOKEN = 'synthetic-project-issue-index-certify-token'
  CERTIFY_HEADER = 'X-Redmine-Python-Project-Issue-Index-Preflight'

  def setup
    super
    @saved_tz = ENV['TZ']
    @saved_certify = ENV['REDMINE_PYTHON_FRONT_PROJECT_ISSUE_INDEX_CERTIFY']
    @saved_token = ENV['REDMINE_PYTHON_FRONT_PROJECT_ISSUE_INDEX_CERTIFY_TOKEN']
    ENV['TZ'] = 'UTC'
    ENV['REDMINE_PYTHON_FRONT_PROJECT_ISSUE_INDEX_CERTIFY'] = '1'
    ENV['REDMINE_PYTHON_FRONT_PROJECT_ISSUE_INDEX_CERTIFY_TOKEN'] = CERTIFY_TOKEN
    User.current = nil
    Redmine::PluginLoader.stubs(:directories).returns([])
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    listeners = [Redmine::Hook::ViewListener.instance,
                 Redmine::PluginCompatibility::MegaCalendarIssueGuard::HeadHook.instance]
    Redmine::Hook.stubs(:listeners).returns(listeners)
  end

  def teardown
    @saved_tz.nil? ? ENV.delete('TZ') : ENV['TZ'] = @saved_tz
    if @saved_certify.nil?
      ENV.delete('REDMINE_PYTHON_FRONT_PROJECT_ISSUE_INDEX_CERTIFY')
    else
      ENV['REDMINE_PYTHON_FRONT_PROJECT_ISSUE_INDEX_CERTIFY'] = @saved_certify
    end
    if @saved_token.nil?
      ENV.delete('REDMINE_PYTHON_FRONT_PROJECT_ISSUE_INDEX_CERTIFY_TOKEN')
    else
      ENV['REDMINE_PYTHON_FRONT_PROJECT_ISSUE_INDEX_CERTIFY_TOKEN'] = @saved_token
    end
    User.current = nil
    super
  end

  test 'empty public project gets a bound project issue approval' do
    skip 'The project issue owner uses SQLite only' unless sqlite?

    with_owner_settings do
      Project.find(2).update_column(:is_public, true)
      Issue.delete_all
      get '/projects/onlinestore/issues.json'
      assert_response :ok
      rails_body = response.body.b
      assert_equal 'max-age=0, private, must-revalidate', response.headers['Cache-Control']
      assert_equal %(W/"#{Digest::SHA256.hexdigest(rails_body)[0, 32]}"), response.headers['ETag']
      get '/projects/onlinestore/issues.json', headers: {CERTIFY_HEADER => CERTIFY_TOKEN}
      assert_response :no_content
      assert_equal 'approved', response.headers[CERTIFY_HEADER]
      assert_equal '2', response.headers['X-Redmine-Python-Project-Issue-Index-Project-ID']
      assert_equal 'onlinestore', response.headers['X-Redmine-Python-Project-Issue-Index-Project-Identifier']
      assert_equal '', response.headers['X-Redmine-Python-Project-Issue-Index-IDs']
      assert_equal '0', response.headers['X-Redmine-Python-Project-Issue-Index-Count']
      assert_nil response.headers['Set-Cookie']
      assert_equal rails_body, certified_body
    end
  end

  test 'simple project issues match Rails bytes and reject changed data' do
    skip 'The project issue owner uses SQLite only' unless sqlite?

    with_owner_settings do
      prepare_public_project
      prepare_simple_issues
      get '/projects/onlinestore/issues.json'
      assert_response :ok
      rails_body = response.body.b
      assert_equal [8, 7], response.parsed_body.fetch('issues').map {|row| row.fetch('id')}

      get '/projects/onlinestore/issues.json', headers: {CERTIFY_HEADER => CERTIFY_TOKEN}
      assert_response :no_content
      assert_equal '8,7', response.headers['X-Redmine-Python-Project-Issue-Index-IDs']
      approval = %w[
        X-Redmine-Python-Project-Issue-Index-Project-Identifier
        X-Redmine-Python-Project-Issue-Index-Project-ID
        X-Redmine-Python-Project-Issue-Index-IDs
        X-Redmine-Python-Project-Issue-Index-Count
        X-Redmine-Python-Project-Issue-Index-Anonymous-ID
        X-Redmine-Python-Project-Issue-Index-Role-ID
        X-Redmine-Python-Project-Issue-Index-Digest
      ].index_with {|name| response.headers[name]}
      assert_equal rails_body, certified_body(approval)

      Issue.find(8).update_column(:subject, 'Changed after approval')
      _, errors, status = certification_process(approval)
      assert_not status.success?
      assert_includes errors, 'Project issue approval changed'
    end
  end

  test 'filtered, private, child-project, and plugin requests remain on Rails' do
    skip 'The project issue owner uses SQLite only' unless sqlite?

    with_owner_settings do
      prepare_public_project
      Issue.delete_all
      get '/projects/onlinestore/issues.json?limit=1', headers: {CERTIFY_HEADER => CERTIFY_TOKEN}
      assert_response :ok
      assert_nil response.headers[CERTIFY_HEADER]

      Project.find(2).update_column(:is_public, false)
      get '/projects/onlinestore/issues.json', headers: {CERTIFY_HEADER => CERTIFY_TOKEN}
      assert_not_equal 'approved', response.headers[CERTIFY_HEADER]
      Project.find(2).update_column(:is_public, true)

      Project.find(3).update_column(:parent_id, 2)
      get '/projects/onlinestore/issues.json', headers: {CERTIFY_HEADER => CERTIFY_TOKEN}
      assert_response :ok
      assert_nil response.headers[CERTIFY_HEADER]
      Project.find(3).update_column(:parent_id, 1)

      Redmine::Plugin.stubs(:registered_plugins).returns({synthetic: Object.new})
      get '/projects/onlinestore/issues.json', headers: {CERTIFY_HEADER => CERTIFY_TOKEN}
      assert_response :ok
      assert_nil response.headers[CERTIFY_HEADER]
    end
  end

  test 'twenty six project issues remain on Rails' do
    skip 'The project issue owner uses SQLite only' unless sqlite?

    with_owner_settings do
      prepare_public_project
      Issue.delete_all
      26.times do |index|
        Issue.generate!(project_id: 2, subject: "Bounded project issue #{index}")
      end
      get '/projects/onlinestore/issues.json', headers: {CERTIFY_HEADER => CERTIFY_TOKEN}
      assert_response :ok
      assert_equal 26, response.parsed_body.fetch('total_count')
      assert_nil response.headers[CERTIFY_HEADER]
    end
  end

  test 'twenty five simple project issues match Rails bytes' do
    skip 'The project issue owner uses SQLite only' unless sqlite?

    with_owner_settings do
      prepare_public_project
      Issue.delete_all
      25.times do |index|
        Issue.generate!(project_id: 2, subject: "Bounded project issue #{index}")
      end
      get '/projects/onlinestore/issues.json'
      assert_response :ok
      rails_body = response.body.b
      assert_equal 25, response.parsed_body.fetch('total_count')
      get '/projects/onlinestore/issues.json', headers: {CERTIFY_HEADER => CERTIFY_TOKEN}
      assert_response :no_content
      assert_equal '25', response.headers['X-Redmine-Python-Project-Issue-Index-Count']
      assert_equal rails_body, certified_body
    end
  end

  test 'non SQLite adapters keep the marked project issue index on Rails' do
    skip 'SQLite certification is tested separately' if sqlite?

    with_settings(rest_api_enabled: '1', login_required: '0',
                  user_format: 'firstname_lastname') do
      prepare_public_project
      get '/projects/onlinestore/issues.json'
      assert_response :ok
      plain = [response.status, response.body.b,
               %w[Content-Type ETag Cache-Control Set-Cookie].index_with do |name|
                 response.headers[name]
               end]
      get '/projects/onlinestore/issues.json', headers: {CERTIFY_HEADER => CERTIFY_TOKEN}
      assert_equal plain, [response.status, response.body.b,
                           %w[Content-Type ETag Cache-Control Set-Cookie].index_with do |name|
                             response.headers[name]
                           end]
      assert_nil response.headers[CERTIFY_HEADER]
    end
  end

  private

  def with_owner_settings(&)
    role = Role.anonymous
    saved_permissions = role.permissions.dup
    role.remove_permission!(:view_time_entries)
    IssueCustomField.delete_all
    with_settings(rest_api_enabled: '1', login_required: '0',
                  user_format: 'firstname_lastname', &)
  ensure
    role&.update!(permissions: saved_permissions) if saved_permissions
  end

  def prepare_public_project
    Project.find(2).update_column(:is_public, true)
  end

  def prepare_simple_issues
    Issue.where.not(id: [7, 8]).delete_all
    Issue.where(id: [7, 8]).update_all(project_id: 2)
    Issue.find(8).update_columns(status_id: 1, closed_on: nil,
                                 subject: 'Sea & <tag> 日本語', description: nil,
                                 estimated_hours: nil)
    TimeEntry.where(issue_id: [7, 8]).delete_all
    IssueRelation.where(issue_from_id: [7, 8]).or(
      IssueRelation.where(issue_to_id: [7, 8])
    ).delete_all
    Attachment.where(container_type: 'Issue', container_id: [7, 8]).delete_all
    CustomValue.where(customized_type: 'Issue', customized_id: [7, 8]).delete_all
  end

  def certified_body(headers = response.headers)
    rendered, errors, status = certification_process(headers)
    assert status.success?, errors
    rendered.b
  end

  def certification_process(headers)
    database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
    database = Rails.root.join(database) unless database.absolute?
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_project_issue_index_owner import project_issue_index_certified_json
      ids = tuple(int(value) for value in sys.argv[5].split(',') if value)
      sys.stdout.buffer.write(project_issue_index_certified_json(
          Path(sys.argv[2]), sys.argv[3], expected_project_id=int(sys.argv[4]),
          expected_ids=ids, expected_count=int(sys.argv[6]),
          expected_anonymous_id=int(sys.argv[7]), expected_role_id=int(sys.argv[8]),
          expected_digest=sys.argv[9],
      ))
    PYTHON
    Open3.capture3(
      {'TZ' => 'UTC', 'PYTHONUTF8' => '1', 'PYTHONDONTWRITEBYTECODE' => '1'},
      '/usr/bin/python3', '-I', '-S', '-c', script,
      Rails.root.join('tools').to_s, database.to_s,
      headers.fetch('X-Redmine-Python-Project-Issue-Index-Project-Identifier'),
      headers.fetch('X-Redmine-Python-Project-Issue-Index-Project-ID'),
      headers.fetch('X-Redmine-Python-Project-Issue-Index-IDs'),
      headers.fetch('X-Redmine-Python-Project-Issue-Index-Count'),
      headers.fetch('X-Redmine-Python-Project-Issue-Index-Anonymous-ID'),
      headers.fetch('X-Redmine-Python-Project-Issue-Index-Role-ID'),
      headers.fetch('X-Redmine-Python-Project-Issue-Index-Digest')
    )
  end
end
