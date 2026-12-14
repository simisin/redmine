# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'

class Redmine::ApiTest::PythonQueriesXmlOwnerTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  OWNER_HEADER = 'X-Redmine-Python-Queries-Xml-Preflight'
  OWNER_TOKEN = 'synthetic-queries-xml-token-with-no-production-use'
  PUBLIC_HOST = 'www.example.com'

  def setup
    super
    @saved_env = %w[
      REDMINE_PYTHON_FRONT_QUERIES_XML_OWNER
      REDMINE_PYTHON_FRONT_QUERIES_XML_OWNER_TOKEN
      REDMINE_PYTHON_FRONT_QUERIES_XML_PUBLIC_HOST TZ
    ].index_with {|name| ENV[name]}
    ENV['REDMINE_PYTHON_FRONT_QUERIES_XML_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_QUERIES_XML_OWNER_TOKEN'] = OWNER_TOKEN
    ENV['REDMINE_PYTHON_FRONT_QUERIES_XML_PUBLIC_HOST'] = PUBLIC_HOST
    ENV['TZ'] = 'UTC'
    @previous_login_required = Setting.login_required
    @previous_rest_api_enabled = Setting.rest_api_enabled
    Setting.login_required = '0'
    Setting.rest_api_enabled = '1'
    User.anonymous
    Query.unscoped.where(:type => 'IssueQuery').where.not(:id => 4).delete_all
    User.current = nil
  end

  def teardown
    Setting.login_required = @previous_login_required if @previous_login_required
    Setting.rest_api_enabled = @previous_rest_api_enabled if @previous_rest_api_enabled
    @saved_env&.each {|key, value| value.nil? ? ENV.delete(key) : ENV[key] = value}
    User.current = nil
    super
  end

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

  def approval
    get '/queries.xml', :headers => front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
    assert_response :no_content
    assert_equal 'approved', response.headers[OWNER_HEADER]
    assert_equal 'private, no-store', response.headers['Cache-Control']
    assert_empty response.body
  end

  def python_body_from_approval
    database = File.expand_path(ActiveRecord::Base.connection_db_config.database, Rails.root)
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_queries_xml_route import queries_xml
      sys.stdout.buffer.write(queries_xml(
          Path(sys.argv[2]), expected_anonymous_id=int(sys.argv[3]),
          expected_count=int(sys.argv[4]), expected_digest=sys.argv[5]))
    PYTHON
    rendered, errors, status = Open3.capture3(
      {'TZ' => 'UTC', 'PYTHONDONTWRITEBYTECODE' => '1'}, '/usr/bin/python3', '-I', '-S', '-c', script,
      Rails.root.join('tools').to_s, database,
      response.headers['X-Redmine-Python-Queries-Xml-Anonymous-Id'],
      response.headers['X-Redmine-Python-Queries-Xml-Count'],
      response.headers['X-Redmine-Python-Queries-Xml-Digest']
    )
    assert status.success?, errors
    rendered.b
  end

  test 'public query list matches Rails XML bytes and headers' do
    require_sqlite
    get '/queries.xml', :headers => front_headers
    assert_response :success
    ordinary = response.body.b
    assert_equal 'application/xml; charset=utf-8', response.headers['Content-Type']
    assert_equal 'max-age=0, private, must-revalidate', response.headers['Cache-Control']
    assert_equal %(W/"#{Digest::SHA256.hexdigest(ordinary)[0, 32]}"), response.headers['ETag']
    approval
    assert_equal ordinary, python_body_from_approval
  end

  test 'empty and escaped Unicode query lists match Rails XML' do
    require_sqlite
    query = Query.find(4)
    query.update_columns(:name => '日本語 & <Query> "quoted" Ω 😀')
    get '/queries.xml', :headers => front_headers
    ordinary = response.body.b
    assert_includes ordinary, '日本語 &amp; &lt;Query&gt; "quoted" Ω 😀'.b
    approval
    assert_equal ordinary, python_body_from_approval

    Query.unscoped.where(:type => 'IssueQuery').delete_all
    get '/queries.xml', :headers => front_headers
    ordinary = response.body.b
    assert_equal '<?xml version="1.0" encoding="UTF-8"?>' \
                 '<queries total_count="0" offset="0" limit="25" type="array"></queries>'.b,
                 ordinary
    approval
    assert_equal ordinary, python_body_from_approval
  end

  test 'plugin credentials and C1 text retain ordinary Rails response' do
    require_sqlite
    marked = front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
    [
      {'Accept-Encoding' => 'gzip'},
      {'X-Redmine-API-Key' => 'invalid'},
      {'If-None-Match' => '"stale"'}
    ].each do |changes|
      get '/queries.xml', :headers => marked.merge(changes)
      assert_nil response.headers[OWNER_HEADER]
    end
    Redmine::Plugin.stubs(:registered_plugins).returns({synthetic: Object.new})
    get '/queries.xml', :headers => marked
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
    Redmine::Plugin.stubs(:registered_plugins).returns({})

    Query.find(4).update_columns(:name => "legacy \u0080")
    get '/queries.xml', :headers => marked
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
  end

  test 'twenty-five rows approve and twenty-six fall back' do
    require_sqlite
    Query.unscoped.where(:type => 'IssueQuery').delete_all
    ids = (0...26).map {|index| 100_000 + index}
    attrs = ids.first(25).each_with_index.map do |id, index|
      {:id => id, :type => 'IssueQuery', :name => format('Q%02d', index),
       :visibility => Query::VISIBILITY_PUBLIC, :user_id => 1}
    end
    Query.unscoped.insert_all!(attrs)
    approval
    assert_equal '25', response.headers['X-Redmine-Python-Queries-Xml-Count']
    assert_equal 25, python_body_from_approval.scan('<query>').size

    Query.unscoped.insert_all!([{:id => ids.last, :type => 'IssueQuery', :name => 'Q25',
                                 :visibility => Query::VISIBILITY_PUBLIC, :user_id => 1}])
    get '/queries.xml', :headers => front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
  end

  test 'selection and ACL runtime overrides reject XML approval' do
    require_sqlite
    Query.stubs(:get_subclass).returns(IssueQuery)
    get '/queries.xml', :headers => front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
  end

  test 'anonymous builtin group membership preserves native selection and falls back for project queries' do
    require_sqlite
    Member.create!(:project_id => 1, :principal => Group.anonymous, :role_ids => [1])
    approval
    Query.unscoped.insert_all!([{
                                 :id => 100_100, :type => 'IssueQuery', :name => 'Project query',
      :visibility => Query::VISIBILITY_PUBLIC, :user_id => 1, :project_id => 1
                               }])
    get '/queries.xml', :headers => front_headers
    native_status = response.status
    native_body = response.body.b
    assert_includes native_body, '<id>100100</id>'
    get '/queries.xml', :headers => front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
    assert_equal native_status, response.status
    assert_equal native_body, response.body.b
    assert_nil response.headers[OWNER_HEADER]
  end

  test 'inflector override disables the XML owner guard' do
    require_sqlite
    controller = guard_controller
    guard = Redmine::QueriesIndexXmlOwnerGuard
    assert guard.current?(controller)
    String.any_instance.stubs(:classify).returns('IssueQuery')
    assert_not guard.current?(controller)
  end

  test 'anonymous ACL override disables the XML owner guard' do
    require_sqlite
    controller = guard_controller
    guard = Redmine::QueriesIndexXmlOwnerGuard
    assert guard.current?(controller)
    Role.any_instance.stubs(:allowed_to?).returns(true)
    assert_not guard.current?(controller)
  end

  test 'visible scope override disables the XML owner guard' do
    require_sqlite
    controller = guard_controller
    guard = Redmine::QueriesIndexXmlOwnerGuard
    assert guard.current?(controller)
    IssueQuery.stubs(:visible).returns(IssueQuery.all)
    assert_not guard.current?(controller)
  end

  test 'anonymous group loader override disables the XML owner guard' do
    require_sqlite
    controller = guard_controller
    guard = Redmine::QueriesIndexXmlOwnerGuard
    assert guard.current?(controller)
    GroupAnonymous.stubs(:load_instance).returns(Group.anonymous)
    assert_not guard.current?(controller)
  end

  test 'API meta override disables the XML owner guard' do
    require_sqlite
    controller = guard_controller
    guard = Redmine::QueriesIndexXmlOwnerGuard
    assert guard.current?(controller)
    original = ApplicationHelper.instance_method(:api_meta)
    ApplicationHelper.define_method(:api_meta) {|_options| nil}
    assert_not guard.current?(controller)
  ensure
    ApplicationHelper.define_method(:api_meta, original) if original
  end

  test 'non SQLite adapter name disables XML approval' do
    require_sqlite
    get '/queries.xml', :headers => front_headers
    native_status = response.status
    native_body = response.body.b
    ActiveRecord::Base.connection.stubs(:adapter_name).returns('PostgreSQL')
    get '/queries.xml', :headers => front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
    assert_equal native_status, response.status
    assert_equal native_body, response.body.b
    assert_nil response.headers[OWNER_HEADER]
  end

  test 'non SQLite adapter retains native status body and stable headers for a marked request' do
    skip 'SQLite is covered by the owner parity cases' if ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    get '/queries.xml', :headers => front_headers
    native_status = response.status
    native_body = response.body.b
    stable_headers = %w[Content-Type Content-Length Cache-Control ETag X-Frame-Options
                        X-Content-Type-Options Content-Security-Policy Referrer-Policy].
                     index_with {|name| response.headers[name]}
    get '/queries.xml', :headers => front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
    assert_equal native_status, response.status
    assert_equal native_body, response.body.b
    stable_headers.each do |name, value|
      value.nil? ? assert_nil(response.headers[name], name) : assert_equal(value, response.headers[name], name)
    end
    assert_nil response.headers[OWNER_HEADER]
    assert_nil response.headers['X-Redmine-Python-Queries-Xml-Digest']
  end

  private

  def guard_controller
    controller = QueriesController.new
    controller.request = ActionDispatch::TestRequest.create
    controller.response = ActionDispatch::TestResponse.new
    controller
  end

  def require_sqlite
    skip 'The query XML owner supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
  end
end
