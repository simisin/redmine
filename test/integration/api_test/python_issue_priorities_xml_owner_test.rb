# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'

class Redmine::ApiTest::PythonIssuePrioritiesXmlOwnerTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false
  OWNER_HEADER = 'X-Redmine-Python-Issue-Priorities-Xml-Preflight'
  OWNER_TOKEN = 'synthetic-priorities-xml-token-only'
  PUBLIC_HOST = 'www.example.com'

  def setup
    super
    @saved_env = %w[
      REDMINE_PYTHON_FRONT_ISSUE_PRIORITIES_XML_OWNER
      REDMINE_PYTHON_FRONT_ISSUE_PRIORITIES_XML_OWNER_TOKEN
      REDMINE_PYTHON_FRONT_ISSUE_PRIORITIES_XML_PUBLIC_HOST TZ
    ].index_with {|name| ENV[name]}
    ENV['REDMINE_PYTHON_FRONT_ISSUE_PRIORITIES_XML_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_ISSUE_PRIORITIES_XML_OWNER_TOKEN'] = OWNER_TOKEN
    ENV['REDMINE_PYTHON_FRONT_ISSUE_PRIORITIES_XML_PUBLIC_HOST'] = PUBLIC_HOST
    ENV['TZ'] = 'UTC'
    @previous_login_required = Setting.login_required
    @previous_rest_api_enabled = Setting.rest_api_enabled
    Setting.login_required = '0'
    Setting.rest_api_enabled = '1'
    User.anonymous
    IssuePriority.shared.sorted.to_a
    User.current = nil
  end

  def teardown
    Setting.login_required = @previous_login_required
    Setting.rest_api_enabled = @previous_rest_api_enabled
    @saved_env&.each {|key, value| value.nil? ? ENV.delete(key) : ENV[key] = value}
    User.current = nil
    super
  end

  test 'approved XML matches ordinary Rails bytes and carries no client side effect' do
    require_sqlite_candidate
    get '/enumerations/issue_priorities.xml', :headers => front_headers
    assert_response :success
    native = response.body.b
    assert_equal 'application/xml; charset=utf-8', response.headers['Content-Type']

    2.times {get '/enumerations/issue_priorities.xml', :headers => marked_headers}
    assert_response :no_content
    assert_equal 'approved', response.headers[OWNER_HEADER]
    assert_equal 'private, no-store', response.headers['Cache-Control']
    assert_nil response.headers['Set-Cookie']
    assert_empty response.body
    assert_equal IssuePriority.shared.count.to_s,
                 response.headers['X-Redmine-Python-Issue-Priorities-Xml-Count']
    assert_equal native, python_body_from_approval
  end

  test 'credentials, query, custom fields and required login retain Rails response' do
    require_sqlite_candidate
    get '/enumerations/issue_priorities.xml', :headers => marked_headers.merge('Cookie' => 'synthetic=x')
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
    get '/enumerations/issue_priorities.xml?unused=1', :headers => marked_headers
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
    field = IssuePriorityCustomField.generate!(:field_format => 'string')
    get '/enumerations/issue_priorities.xml', :headers => marked_headers
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
    field.destroy
    field = nil
    Setting.login_required = '1'
    get '/enumerations/issue_priorities.xml', :headers => marked_headers
    assert_response :unauthorized
  ensure
    field&.destroy
  end

  test 'marked Rack request leaves SQLite and session unchanged' do
    require_sqlite_candidate
    database = ActiveRecord::Base.connection_db_config.database
    observer = SQLite3::Database.new(database)
    before = observer.get_first_value('PRAGMA data_version')
    get '/enumerations/issue_priorities.xml', :headers => marked_headers
    assert_response :no_content
    assert_equal before, observer.get_first_value('PRAGMA data_version')
    assert_nil response.headers['Set-Cookie']
    assert_nil response.headers['Location']
    assert_empty response.body
  ensure
    observer&.close
  end

  private

  def front_headers
    {
      'Host' => PUBLIC_HOST,
      'Accept-Encoding' => 'identity',
      'X-Forwarded-Proto' => 'https',
      'X-Forwarded-Host' => PUBLIC_HOST,
      'X-Forwarded-Port' => '443',
      'X-Forwarded-For' => '127.0.0.1'
    }
  end

  def marked_headers
    front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
  end

  def python_body_from_approval
    database = File.expand_path(ActiveRecord::Base.connection_db_config.database, Rails.root)
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_issue_priorities_xml_route import issue_priorities_xml
      sys.stdout.buffer.write(issue_priorities_xml(
          Path(sys.argv[2]), expected_anonymous_id=int(sys.argv[3]),
          expected_count=int(sys.argv[4]), expected_digest=sys.argv[5]))
    PYTHON
    rendered, errors, status = Open3.capture3(
      {'TZ' => 'UTC', 'PYTHONDONTWRITEBYTECODE' => '1'}, '/usr/bin/python3', '-I', '-S', '-c', script,
      Rails.root.join('tools').to_s, database,
      response.headers['X-Redmine-Python-Issue-Priorities-Xml-Anonymous-ID'],
      response.headers['X-Redmine-Python-Issue-Priorities-Xml-Count'],
      response.headers['X-Redmine-Python-Issue-Priorities-Xml-Digest']
    )
    assert status.success?, errors
    rendered.b
  end

  def require_sqlite_candidate
    skip 'The issue priority XML owner supports SQLite only' unless
      ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
  end
end
