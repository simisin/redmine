# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'builder'
require 'open3'

class Redmine::ApiTest::PythonIssueStatusXmlRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  OWNER_HEADER = 'X-Redmine-Python-Issue-Status-Xml-Preflight'
  OWNER_TOKEN = 'synthetic-issue-status-xml-token-12345'
  PUBLIC_HOST = 'www.example.com'

  def setup
    super
    @saved_env = %w[
      REDMINE_PYTHON_FRONT_ISSUE_STATUS_XML_OWNER
      REDMINE_PYTHON_FRONT_ISSUE_STATUS_XML_OWNER_TOKEN
      REDMINE_PYTHON_FRONT_ISSUE_STATUS_XML_PUBLIC_HOST TZ
    ].index_with {|name| ENV[name]}
    ENV['REDMINE_PYTHON_FRONT_ISSUE_STATUS_XML_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_ISSUE_STATUS_XML_OWNER_TOKEN'] = OWNER_TOKEN
    ENV['REDMINE_PYTHON_FRONT_ISSUE_STATUS_XML_PUBLIC_HOST'] = PUBLIC_HOST
    ENV['TZ'] = 'UTC'
    @previous_login_required = Setting.login_required
    @previous_rest_api_enabled = Setting.rest_api_enabled
    Setting.login_required = '0'
    Setting.rest_api_enabled = '1'
    Redmine::PluginLoader.stubs(:directories).returns([])
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    User.anonymous
    IssueStatus.sorted.to_a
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
      'X-Forwarded-Proto' => 'https',
      'X-Forwarded-Host' => PUBLIC_HOST,
      'X-Forwarded-Port' => '443',
      'X-Forwarded-For' => '127.0.0.1'
    }
  end

  def approved_response
    2.times do
      get '/issue_statuses.xml', headers: front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
    end
    assert_response :no_content
    assert_equal 'approved', response.headers[OWNER_HEADER]
    assert_empty response.body
  end

  def python_body_from_approval
    database = File.expand_path(ActiveRecord::Base.connection_db_config.database, Rails.root)
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_issue_status_xml_route import issue_status_xml
      sys.stdout.buffer.write(issue_status_xml(
          Path(sys.argv[2]), expected_anonymous_id=int(sys.argv[3]),
          expected_digest=sys.argv[4]))
    PYTHON
    rendered, errors, status = Open3.capture3(
      {'TZ' => 'UTC'}, '/usr/bin/python3', '-c', script,
      Rails.root.join('tools').to_s, database,
      response.headers['X-Redmine-Python-Issue-Status-Xml-Anonymous-ID'],
      response.headers['X-Redmine-Python-Issue-Status-Xml-Digest']
    )
    assert status.success?, errors
    rendered.b
  end

  test 'an additional listener keeps issue status XML on Rails' do
    require_sqlite
    approved_response
    Redmine::Hook.stubs(:listeners).returns([Object.new])
    get '/issue_statuses.xml', headers: front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
    assert_includes response.body, '<issue_statuses'
  end

  test 'approved anonymous XML matches exact Rails bytes and headers' do
    require_sqlite
    get '/issue_statuses.xml', headers: front_headers
    assert_response :success
    ordinary_body = response.body.b
    assert_equal 'application/xml; charset=utf-8', response.headers['Content-Type']
    assert_equal 'max-age=0, private, must-revalidate', response.headers['Cache-Control']
    assert_equal %(W/"#{Digest::SHA256.hexdigest(ordinary_body)[0, 32]}"), response.headers['ETag']
    assert_includes ordinary_body, '<description/>'.b

    approved_response
    assert_equal ordinary_body, python_body_from_approval
  end

  test 'Unicode and XML metacharacters retain exact Builder bytes' do
    require_sqlite
    status = IssueStatus.find(1)
    original = [status.name, status.description]
    status.update_columns(name: '日本語 & <Ready> "', description: "A & <B> > '\n")
    get '/issue_statuses.xml', headers: front_headers
    assert_response :success
    ordinary_body = response.body.b
    assert_includes ordinary_body, '日本語 &amp; &lt;Ready&gt; "'.b
    approved_response
    assert_equal ordinary_body, python_body_from_approval
  ensure
    status&.update_columns(name: original[0], description: original[1]) if original
  end

  test 'empty description retains Builder open and close tags' do
    require_sqlite
    status = IssueStatus.find(1)
    original = status.description
    status.update_columns(description: '')
    get '/issue_statuses.xml', headers: front_headers
    assert_response :success
    ordinary_body = response.body.b
    assert_includes ordinary_body, '<description></description>'.b
    approved_response
    assert_equal ordinary_body, python_body_from_approval
  ensure
    status&.update_columns(description: original) if status
  end

  test 'C1 text uses ordinary Builder replacement and refuses approval' do
    require_sqlite
    status = IssueStatus.find(1)
    original = status.description
    status.update_columns(description: "legacy \u0080")
    get '/issue_statuses.xml', headers: front_headers
    assert_response :success
    assert_includes response.body, '<description>legacy €</description>'
    get '/issue_statuses.xml', headers: front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
  ensure
    status&.update_columns(description: original) if status
  end

  test 'credentials query plugin and changed source keep ordinary Rails' do
    require_sqlite
    base = front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
    get '/issue_statuses.xml?unused=1', headers: base
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
    get '/issue_statuses.xml', headers: base.merge('Authorization' => 'Basic c3ludGhldGljOnRlc3Q=')
    assert_not_equal 204, response.status
    Redmine::Plugin.stubs(:registered_plugins).returns({synthetic: Object.new})
    get '/issue_statuses.xml', headers: base
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    original = Digest::SHA256.method(:file)
    changed = Struct.new(:hexdigest).new('0' * 64)
    target = Rails.root.join('app/controllers/issue_statuses_controller.rb').to_s
    Digest::SHA256.define_singleton_method(:file) do |path|
      path.to_s == target ? changed : original.call(path)
    end
    get '/issue_statuses.xml', headers: base
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
  ensure
    Digest::SHA256.define_singleton_method(:file, original) if original
  end

  test 'login-required anonymous request is denied before approval' do
    Setting.login_required = '1'
    get '/issue_statuses.xml', headers: front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
    assert_response :unauthorized
  end

  test 'changed XML serializer source refuses approval' do
    require_sqlite
    original = Digest::SHA256.method(:file)
    changed = Struct.new(:hexdigest).new('0' * 64)
    target = Rails.root.join('lib/redmine/views/builders/xml.rb').to_s
    Digest::SHA256.define_singleton_method(:file) do |path|
      path.to_s == target ? changed : original.call(path)
    end
    get '/issue_statuses.xml', headers: front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
  ensure
    Digest::SHA256.define_singleton_method(:file, original) if original
  end

  test 'changed Builder XChar source refuses approval' do
    require_sqlite
    original = Digest::SHA256.method(:file)
    changed = Struct.new(:hexdigest).new('0' * 64)
    target = File.join(Gem.loaded_specs['builder'].full_gem_path, 'lib/builder/xchar.rb')
    Digest::SHA256.define_singleton_method(:file) do |path|
      path.to_s == target ? changed : original.call(path)
    end
    get '/issue_statuses.xml', headers: front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
  ensure
    Digest::SHA256.define_singleton_method(:file, original) if original
  end

  test 'runtime Builder escaping or attributes drift refuses approval' do
    require_sqlite
    base = front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
    Builder::XmlBase.any_instance.stubs(:_escape).returns('changed')
    get '/issue_statuses.xml', headers: base
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
    Builder::XmlBase.any_instance.unstub(:_escape)

    Builder::XmlMarkup.any_instance.stubs(:_insert_attributes).returns(nil)
    get '/issue_statuses.xml', headers: base
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
  end

  test 'added callback refuses approval and executes once' do
    calls = 0
    callback = proc {calls += 1}
    IssueStatusesController.set_callback(:process_action, :before, callback)
    get '/issue_statuses.xml', headers: front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
    assert_equal 1, calls
  ensure
    IssueStatusesController.skip_callback(:process_action, :before, callback) if callback
  end

  test 'forwarding ambiguity and conditional request refuse approval' do
    base = front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
    get '/issue_statuses.xml', headers: base.merge('X-Forwarded-User' => 'forged')
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
    get '/issue_statuses.xml', headers: base.merge('X-Forwarded-Proto' => 'http')
    assert_response :success
    assert_nil response.headers[OWNER_HEADER]
    get '/issue_statuses.xml', headers: base.merge('If-None-Match' => '"old"')
    assert_not_equal 204, response.status
  end

  private

  def require_sqlite
    skip 'XML owner supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
  end
end
