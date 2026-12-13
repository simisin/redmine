# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'digest'
require 'open3'
require 'pathname'

class Redmine::ApiTest::PythonIssueIndexShadowTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false
  CERTIFY_TOKEN = 'synthetic-issue-index-certification-token'
  CERTIFY_HEADER = 'X-Redmine-Python-Issue-Index-Preflight'

  def setup
    super
    @saved_tz = ENV['TZ']
    @saved_certify = ENV['REDMINE_PYTHON_FRONT_ISSUE_INDEX_CERTIFY']
    @saved_token = ENV['REDMINE_PYTHON_FRONT_ISSUE_INDEX_CERTIFY_TOKEN']
    ENV['TZ'] = 'UTC'
    ENV['REDMINE_PYTHON_FRONT_ISSUE_INDEX_CERTIFY'] = '1'
    ENV['REDMINE_PYTHON_FRONT_ISSUE_INDEX_CERTIFY_TOKEN'] = CERTIFY_TOKEN
    User.current = nil
    Redmine::PluginLoader.stubs(:directories).returns([])
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    # Other test classes register synthetic listeners while the suite loads.
    builtin_listeners = [Redmine::Hook::ViewListener.instance,
                         Redmine::PluginCompatibility::MegaCalendarIssueGuard::HeadHook.instance]
    Redmine::Hook.stubs(:listeners).returns(builtin_listeners)
  end

  def teardown
    @saved_tz.nil? ? ENV.delete('TZ') : ENV['TZ'] = @saved_tz
    @saved_certify.nil? ? ENV.delete('REDMINE_PYTHON_FRONT_ISSUE_INDEX_CERTIFY') : ENV['REDMINE_PYTHON_FRONT_ISSUE_INDEX_CERTIFY'] = @saved_certify
    @saved_token.nil? ? ENV.delete('REDMINE_PYTHON_FRONT_ISSUE_INDEX_CERTIFY_TOKEN') : ENV['REDMINE_PYTHON_FRONT_ISSUE_INDEX_CERTIFY_TOKEN'] = @saved_token
    User.current = nil
    super
  end

  test 'canonical anonymous empty page matches Python shadow bytes' do
    require_sqlite_shadow
    with_shadow_settings do
      Issue.delete_all
      get '/issues.json'
      assert_response :ok
      assert_equal [], response.parsed_body.fetch('issues')
      assert_equal 0, response.parsed_body.fetch('total_count')
      assert_shadow_matches(response.body)
    end
  end

  test 'canonical anonymous public root issues match Python shadow bytes and refuse drift' do
    require_sqlite_shadow
    with_shadow_settings do
      Issue.where.not(id: [7, 8]).delete_all
      issue = Issue.find(8)
      issue.update_columns(status_id: 1, closed_on: nil, subject: 'Sea & <tag> 日本語',
                           description: nil, estimated_hours: nil)
      TimeEntry.where(issue_id: [7, 8]).delete_all
      IssueRelation.where(issue_from_id: [7, 8]).or(
        IssueRelation.where(issue_to_id: [7, 8])
      ).delete_all
      Attachment.where(container_type: 'Issue', container_id: [7, 8]).delete_all
      CustomValue.where(customized_type: 'Issue', customized_id: [7, 8]).delete_all

      get '/issues.json'
      assert_response :ok
      assert_equal [8, 7], response.parsed_body.fetch('issues').map {|record| record.fetch('id')}
      assert_equal 2, response.parsed_body.fetch('total_count')
      rails_body = response.body.b
      assert_shadow_matches(rails_body)

      issue.update_column(:subject, 'Changed after Rails response')
      rendered, errors, status = shadow_process(rails_body)
      assert_not status.success?
      assert_empty rendered
      assert_includes errors, 'Python index differs from Rails'
    end
  end

  test 'empty anonymous default page obtains a bound 204 certification' do
    require_sqlite_shadow
    with_shadow_settings do
      Issue.delete_all
      get '/issues.json'
      assert_response :ok
      rails_body = response.body.b
      assert_equal 'max-age=0, private, must-revalidate', response.headers['Cache-Control']
      assert_equal %(W/"#{Digest::SHA256.hexdigest(rails_body)[0, 32]}"), response.headers['ETag']
      assert_nil response.headers['Set-Cookie']
      get '/issues.json', headers: {CERTIFY_HEADER => CERTIFY_TOKEN}
      assert_response :no_content
      assert_equal 'approved', response.headers[CERTIFY_HEADER]
      assert_equal '0', response.headers['X-Redmine-Python-Issue-Index-Count']
      assert_equal '', response.headers['X-Redmine-Python-Issue-Index-IDs']
      assert_equal 'no-cache', response.headers['Cache-Control']
      assert_nil response.headers['ETag']
      assert_nil response.headers['Set-Cookie']
      assert_equal rails_body, certified_body
    end
  end

  test 'two selected issues obtain typed certification and reject changed values or selection' do
    require_sqlite_shadow
    with_shadow_settings do
      Issue.where.not(id: [7, 8]).delete_all
      issue = Issue.find(8)
      issue.update_columns(status_id: 1, closed_on: nil, subject: 'Sea & <tag> 日本語',
                           description: nil, estimated_hours: nil)
      TimeEntry.where(issue_id: [7, 8]).delete_all
      IssueRelation.where(issue_from_id: [7, 8]).or(
        IssueRelation.where(issue_to_id: [7, 8])
      ).delete_all
      Attachment.where(container_type: 'Issue', container_id: [7, 8]).delete_all
      CustomValue.where(customized_type: 'Issue', customized_id: [7, 8]).delete_all

      get '/issues.json'
      assert_response :ok
      rails_body = response.body.b
      assert_equal 'max-age=0, private, must-revalidate', response.headers['Cache-Control']
      assert_equal %(W/"#{Digest::SHA256.hexdigest(rails_body)[0, 32]}"), response.headers['ETag']
      assert_nil response.headers['Set-Cookie']
      get '/issues.json', headers: {CERTIFY_HEADER => CERTIFY_TOKEN}
      assert_response :no_content
      assert_equal 'approved', response.headers[CERTIFY_HEADER]
      approval = %w[
        X-Redmine-Python-Issue-Index-IDs X-Redmine-Python-Issue-Index-Count
        X-Redmine-Python-Issue-Index-Anonymous-ID X-Redmine-Python-Issue-Index-Role-ID
        X-Redmine-Python-Issue-Index-Digest
      ].index_with {|name| response.headers[name]}
      assert_equal '8,7', approval['X-Redmine-Python-Issue-Index-IDs']
      assert_equal '2', approval['X-Redmine-Python-Issue-Index-Count']
      assert_equal rails_body, certified_body(approval)

      rendered, errors, status = certification_process(
        approval.merge('X-Redmine-Python-Issue-Index-Count' => '3')
      )
      assert_not status.success?
      assert_empty rendered
      assert_includes errors, 'Issue index approval is invalid'

      role = Role.anonymous
      saved_permissions = role.permissions.dup
      begin
        role.remove_permission!(:view_issues)
        rendered, errors, status = certification_process(approval)
        assert_not status.success?
        assert_empty rendered
        assert_includes errors, 'Issue index approval changed'
      ensure
        role.update!(permissions: saved_permissions)
      end

      issue.update_column(:subject, 'Changed after certification')
      rendered, errors, status = certification_process(approval)
      assert_not status.success?
      assert_empty rendered
      assert_includes errors, 'Issue index approval changed'
      issue.update_column(:subject, 'Sea & <tag> 日本語')
      Issue.find(7).update_column(:status_id, 5)
      rendered, errors, status = certification_process(approval)
      assert_not status.success?
      assert_empty rendered
      assert_includes errors, 'Approved issue selection changed'
    end
  end

  test 'filtered, authenticated, private, and plugin requests stay on Rails' do
    require_sqlite_shadow
    with_shadow_settings do
      get '/issues.json?limit=1', headers: {CERTIFY_HEADER => CERTIFY_TOKEN}
      assert_response :ok
      assert_nil response.headers[CERTIFY_HEADER]

      get '/issues.json', headers: {CERTIFY_HEADER => CERTIFY_TOKEN, 'Range' => 'bytes=0-10'}
      assert_response :ok
      assert_nil response.headers[CERTIFY_HEADER]

      get '/issues.json', headers: {CERTIFY_HEADER => CERTIFY_TOKEN, 'Cookie' => 'session=synthetic'}
      assert_response :ok
      assert_nil response.headers[CERTIFY_HEADER]

      get '/issues.json', headers: {CERTIFY_HEADER => CERTIFY_TOKEN, 'X-Redmine-API-Key' => 'synthetic'}
      assert_not_equal 'approved', response.headers[CERTIFY_HEADER]

      Issue.find(8).update_column(:is_private, true)
      assert_fallback_parity({CERTIFY_HEADER => CERTIFY_TOKEN}, same_selects: false)
      Issue.find(8).update_column(:is_private, false)

      Redmine::Plugin.stubs(:registered_plugins).returns({synthetic: Object.new})
      assert_fallback_parity({CERTIFY_HEADER => CERTIFY_TOKEN})
    end
  end

  test 'the front forwarded envelope can certify but extra forwarded headers stay on Rails' do
    require_sqlite_shadow
    with_shadow_settings do
      Issue.delete_all
      headers = {
        CERTIFY_HEADER => CERTIFY_TOKEN,
        'Host' => 'redmine.example.test:39473',
        'X-Forwarded-For' => '203.0.113.9',
        'X-Forwarded-Host' => 'redmine.example.test:39473',
        'X-Forwarded-Port' => '39473',
        'X-Forwarded-Proto' => 'https'
      }
      get '/issues.json', headers: headers
      assert_response :no_content
      assert_equal 'approved', response.headers[CERTIFY_HEADER]

      get '/issues.json', headers: headers.merge('X-Forwarded-Prefix' => '/synthetic')
      assert_response :ok
      assert_nil response.headers[CERTIFY_HEADER]

      get '/issues.json', headers: headers.merge('Authorization' => 'Bearer synthetic')
      assert_not_equal 'approved', response.headers[CERTIFY_HEADER]
    end
  end

  test 'an additional hook listener prevents certification' do
    require_sqlite_shadow
    with_shadow_settings do
      listeners = Redmine::Hook.listeners
      Redmine::Hook.stubs(:listeners).returns(listeners + [Object.new])
      assert_fallback_parity({CERTIFY_HEADER => CERTIFY_TOKEN})
    end
  end

  test 'invalid token and failed preflight preserve the Rails response' do
    require_sqlite_shadow
    with_shadow_settings do
      assert_fallback_parity({CERTIFY_HEADER => 'invalid-token'})

      IssuesController.any_instance.stubs(:python_issue_index_preflight?).returns(false)
      assert_fallback_parity({CERTIFY_HEADER => CERTIFY_TOKEN})
    end
  end

  test 'non SQLite adapters keep the marked issue index on Rails' do
    skip 'SQLite certification is tested separately' if ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    with_settings(rest_api_enabled: '1', login_required: '0', user_format: 'firstname_lastname') do
      get '/issues.json'
      assert_response :ok
      get '/issues.json'
      assert_response :ok
      expected = response_fingerprint

      get '/issues.json', headers: {CERTIFY_HEADER => CERTIFY_TOKEN}
      assert_response :ok
      assert_equal expected, response_fingerprint
      assert_nil response.headers[CERTIFY_HEADER]
    end
  end

  private

  def require_sqlite_shadow
    skip 'The issue index shadow uses SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
  end

  def with_shadow_settings(&)
    role = Role.anonymous
    saved_permissions = role.permissions.dup
    role.remove_permission!(:view_time_entries)
    IssueCustomField.delete_all
    with_settings(rest_api_enabled: '1', login_required: '0', user_format: 'firstname_lastname', &)
  ensure
    role&.update!(permissions: saved_permissions) if saved_permissions
  end

  def shadow_process(body)
    database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
    database = Rails.root.join(database) unless database.absolute?
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_issue_index_shadow import issue_index_shadow_json
      sys.stdout.buffer.write(issue_index_shadow_json(Path(sys.argv[2]), sys.stdin.buffer.read()))
    PYTHON
    Open3.capture3(
      {'TZ' => 'UTC', 'PYTHONUTF8' => '1', 'PYTHONDONTWRITEBYTECODE' => '1'},
      '/usr/bin/python3', '-I', '-S', '-c', script,
      Rails.root.join('tools').to_s, database.to_s,
      stdin_data: body.dup.force_encoding(Encoding::UTF_8)
    )
  end

  def assert_shadow_matches(body)
    rendered, errors, status = shadow_process(body)
    assert status.success?, errors
    assert_equal body.b, rendered.b
  end

  def certification_process(approval)
    database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
    database = Rails.root.join(database) unless database.absolute?
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_issue_index_shadow import issue_index_certified_json
      ids = tuple(int(value) for value in sys.argv[3].split(',') if value)
      sys.stdout.buffer.write(issue_index_certified_json(
          Path(sys.argv[2]), ids, int(sys.argv[4]), int(sys.argv[5]),
          int(sys.argv[6]), sys.argv[7]
      ))
    PYTHON
    Open3.capture3(
      {'TZ' => 'UTC', 'PYTHONUTF8' => '1', 'PYTHONDONTWRITEBYTECODE' => '1'},
      '/usr/bin/python3', '-I', '-S', '-c', script,
      Rails.root.join('tools').to_s, database.to_s,
      approval.fetch('X-Redmine-Python-Issue-Index-IDs'),
      approval.fetch('X-Redmine-Python-Issue-Index-Count'),
      approval.fetch('X-Redmine-Python-Issue-Index-Anonymous-ID'),
      approval.fetch('X-Redmine-Python-Issue-Index-Role-ID'),
      approval.fetch('X-Redmine-Python-Issue-Index-Digest')
    )
  end

  def certified_body(approval = response.headers)
    rendered, errors, status = certification_process(approval)
    assert status.success?, errors
    rendered.b
  end

  def issue_select_count
    count = 0
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      sql = payload[:sql].to_s
      count += 1 if /\ASELECT\b/i.match?(sql.lstrip) &&
                    /\bFROM\s+["`]?issues["`]?\b/i.match?(sql)
    end
    yield
    count
  ensure
    ActiveSupport::Notifications.unsubscribe(subscriber) if subscriber
  end

  def response_fingerprint
    [response.status, response.body.b,
     %w[Content-Type ETag Cache-Control Set-Cookie].index_with {|name| response.headers[name]}]
  end

  def assert_fallback_parity(headers, same_selects: true)
    plain_selects = issue_select_count {get '/issues.json'}
    assert_response :ok
    expected = response_fingerprint
    marked_selects = issue_select_count {get '/issues.json', headers: headers}
    assert_equal expected, response_fingerprint
    assert_equal plain_selects, marked_selects if same_selects
    assert_operator plain_selects, :>, 0
    assert_not_equal 'approved', response.headers[CERTIFY_HEADER]
  end
end
