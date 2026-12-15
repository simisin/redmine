# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'

class Redmine::ApiTest::PythonVersionDetailXmlRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  OWNER_HEADER = 'X-Redmine-Python-Version-Detail-Xml-Preflight'
  OWNER_TOKEN = 'synthetic-version-detail-xml-token-2026'
  PUBLIC_HOST = 'redmine.example.test'
  EXPECTED_HOOK_CLASSES = [Redmine::Hook::ViewListener,
                           Redmine::PluginCompatibility::MegaCalendarIssueGuard::HeadHook].freeze

  def setup
    super
    keys = %w[REDMINE_PYTHON_FRONT_VERSION_DETAIL_XML_OWNER
              REDMINE_PYTHON_FRONT_VERSION_DETAIL_XML_OWNER_TOKEN
              REDMINE_PYTHON_FRONT_VERSION_DETAIL_XML_PUBLIC_HOST TZ]
    @saved_env = keys.index_with {|key| ENV[key]}
    ENV['REDMINE_PYTHON_FRONT_VERSION_DETAIL_XML_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_VERSION_DETAIL_XML_OWNER_TOKEN'] = OWNER_TOKEN
    ENV['REDMINE_PYTHON_FRONT_VERSION_DETAIL_XML_PUBLIC_HOST'] = PUBLIC_HOST
    ENV['TZ'] = 'UTC'
    User.current = nil
    Redmine::PluginLoader.stubs(:directories).returns([])
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    @hook_classes = Redmine::Hook.listeners.map(&:class)
    Redmine::Hook.clear_listeners
    EXPECTED_HOOK_CLASSES.each {|klass| Redmine::Hook.add_listener(klass)}
    @admin = User.find(1)
    @api_key = SecureRandom.hex(20)
    @token_id = Token.maximum(:id).to_i + 1_000_000
    Token.insert_all!([{
                        id: @token_id, user_id: @admin.id, action: 'api',
                        value: @api_key, created_on: Time.now.utc, updated_on: Time.now.utc
                      }])
    @project = Project.create!(:name => 'Version & <XML> 海',
                               :identifier => "version-xml-#{SecureRandom.hex(4)}",
                               :is_public => true, :status => Project::STATUS_ACTIVE)
    @project.enabled_module_names = %w[issue_tracking time_tracking]
    @project.save!
    @version = Version.create!(:project => @project, :name => 'Release & <海>',
                               :description => nil, :status => 'open',
                               :sharing => 'none', :effective_date => nil,
                               :wiki_page_title => 'Roadmap')
    @version.update_columns(:created_on => Time.utc(2020, 1, 2, 3, 4, 5),
                            :updated_on => Time.utc(2021, 2, 3, 4, 5, 6))
  end

  def teardown
    @version&.destroy!
    @project&.destroy!
    Token.where(:id => @token_id).delete_all if @token_id
    Redmine::Hook.clear_listeners
    @hook_classes&.each {|klass| Redmine::Hook.add_listener(klass)}
    @saved_env&.each {|key, value| value.nil? ? ENV.delete(key) : ENV[key] = value}
    User.current = nil
    super
  end

  def route
    "/versions/#{@version.id}.xml"
  end

  def rack_request(path = route, marked: true, extra_headers: {})
    User.current = nil
    env = Rack::MockRequest.env_for("https://#{PUBLIC_HOST}#{path}", :method => 'GET')
    env.delete('HTTP_COOKIE')
    headers = {
      'Accept-Encoding' => 'identity', 'Host' => PUBLIC_HOST,
      'X-Redmine-API-Key' => @api_key,
      'X-Forwarded-For' => '127.0.0.1', 'X-Forwarded-Host' => PUBLIC_HOST,
      'X-Forwarded-Port' => '443', 'X-Forwarded-Proto' => 'https'
    }
    headers[OWNER_HEADER] = OWNER_TOKEN if marked
    headers.merge!(extra_headers)
    headers.each do |name, value|
      env["HTTP_#{name.upcase.tr('-', '_')}"] = value unless name == 'Host'
    end
    env['HTTP_HOST'] = headers['Host']
    status, response_headers, chunks = Rails.application.call(env)
    body = +''
    chunks.each {|chunk| body << chunk}
    chunks.close if chunks.respond_to?(:close)
    [status, response_headers, body.b]
  end

  def header(headers, name)
    headers.find {|key, _value| key.casecmp?(name)}&.last
  end

  def python_body_from_approval(headers)
    database = File.expand_path(ActiveRecord::Base.connection_db_config.database, Rails.root)
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_version_detail_xml_route import version_detail_xml
      sys.stdout.buffer.write(version_detail_xml(
          Path(sys.argv[2]), version_id=int(sys.argv[3]),
          project_id=int(sys.argv[4]), admin_id=int(sys.argv[5]),
          expected_digest=sys.argv[6]))
    PYTHON
    rendered, errors, status = Open3.capture3(
      {'TZ' => 'UTC'}, '/usr/bin/python3', '-I', '-S', '-c', script,
      Rails.root.join('tools').to_s, database,
      header(headers, 'X-Redmine-Python-Version-Detail-Xml-Version-ID'),
      header(headers, 'X-Redmine-Python-Version-Detail-Xml-Project-ID'),
      header(headers, 'X-Redmine-Python-Version-Detail-Xml-Admin-ID'),
      header(headers, 'X-Redmine-Python-Version-Detail-Xml-Digest')
    )
    assert status.success?, errors
    rendered.b
  end

  def assert_owned_parity
    native_status, _native_headers, native = rack_request(marked: false)
    assert_equal 200, native_status
    status, headers, body = rack_request
    assert_equal 204, status
    assert_equal 'approved', header(headers, OWNER_HEADER)
    assert_equal 'private, no-store', header(headers, 'Cache-Control')
    assert_empty body
    assert_equal native, python_body_from_approval(headers)
  end

  test 'Version detail XML matches native bytes for bounded scalar data' do
    skip 'The Version detail XML owner supports SQLite only' unless
      ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    with_settings(:rest_api_enabled => '1') do
      assert_owned_parity
      @version.update_columns(:name => "Release 日本語 & <v>",
                              :description => "Description & <item>\nsecond line",
                              :effective_date => Date.new(2026, 12, 31),
                              :wiki_page_title => nil)
      assert_owned_parity
    end
  end

  test 'plugin credentials unsupported data and writes stay on Rails' do
    with_settings(:rest_api_enabled => '1') do
      [{'Authorization' => 'Basic synthetic'},
       {'Authorization' => 'Bearer synthetic'},
       {'Proxy-Authorization' => 'Basic synthetic'},
       {'X-Redmine-Switch-User' => 'admin'},
       {'X-Auth-Request-User' => 'admin'},
       {'X-API-Key' => 'synthetic'},
       {'Accept-Encoding' => 'gzip'},
       {'Accept-Encoding' => 'Identity'},
       {'X-Redmine-API-Key' => 'A' * 40},
       {'X-Redmine-API-Key' => 'a' * 39},
       {'X-Redmine-Nometa' => ''},
       {'Cookie' => ''},
       {'If-None-Match' => '"synthetic"'}].each do |extra|
        _status, headers, = rack_request(route, extra_headers: extra)
        assert_nil header(headers, OWNER_HEADER)
      end
      _status, headers, = rack_request("#{route}?key=synthetic")
      assert_nil header(headers, OWNER_HEADER)
      Redmine::PluginLoader.stubs(:directories).returns(['synthetic-plugin'])
      _status, headers, = rack_request
      assert_nil header(headers, OWNER_HEADER)
      Redmine::PluginLoader.stubs(:directories).returns([])
      Token.where(:id => @token_id).update_all(:updated_on => nil)
      _status, headers, = rack_request
      assert_nil header(headers, OWNER_HEADER)
    end
  end

  test 'non SQLite and related work keep Rails' do
    with_settings(:rest_api_enabled => '1') do
      %w[PostgreSQL Mysql2 Trilogy].each do |adapter|
        ActiveRecord::Base.connection.stubs(:adapter_name).returns(adapter)
        status, headers, = rack_request
        assert_equal 200, status
        assert_nil header(headers, OWNER_HEADER)
      end
      ActiveRecord::Base.connection.unstub(:adapter_name)
      issue = Issue.create!(:project => @project, :tracker => Tracker.first,
                            :subject => 'Version owner boundary', :author => @admin,
                            :status => IssueStatus.first, :fixed_version => @version)
      begin
        status, headers, = rack_request
        assert_equal 200, status
        assert_nil header(headers, OWNER_HEADER)
      ensure
        Issue.where(:id => issue.id).delete_all
      end
      VersionCustomField.stubs(:exists?).returns(true)
      status, headers, = rack_request
      assert_equal 200, status
      assert_nil header(headers, OWNER_HEADER)
    end
  end

  test 'source guard drift keeps native Rails response' do
    with_settings(:rest_api_enabled => '1') do
      Digest::SHA256.stubs(:file).returns(Struct.new(:hexdigest).new('0' * 64))
      status, headers, = rack_request
      assert_equal 200, status
      assert_nil header(headers, OWNER_HEADER)
    end
  end
end
