# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'

class Redmine::ApiTest::PythonWikiIndexXmlRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  OWNER_HEADER = 'X-Redmine-Python-Wiki-Index-Xml-Preflight'
  OWNER_TOKEN = 'synthetic-wiki-index-xml-token-2026'
  PUBLIC_HOST = 'redmine.example.test'
  PATH = '/projects/ecookbook/wiki/index.xml'

  def setup
    super
    keys = %w[REDMINE_PYTHON_FRONT_WIKI_INDEX_XML_OWNER
              REDMINE_PYTHON_FRONT_WIKI_INDEX_XML_OWNER_TOKEN
              REDMINE_PYTHON_FRONT_WIKI_INDEX_XML_PUBLIC_HOST TZ]
    @saved_env = keys.index_with {|key| ENV[key]}
    ENV['REDMINE_PYTHON_FRONT_WIKI_INDEX_XML_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_WIKI_INDEX_XML_OWNER_TOKEN'] = OWNER_TOKEN
    ENV['REDMINE_PYTHON_FRONT_WIKI_INDEX_XML_PUBLIC_HOST'] = PUBLIC_HOST
    ENV['TZ'] = 'UTC'
    User.current = nil
    Redmine::PluginLoader.stubs(:directories).returns([])
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    Redmine::Hook.stubs(:listeners).returns([])
    @saved_settings = Setting.where(name: %w[rest_api_enabled login_required]).map(&:attributes)
    Setting.where(name: %w[rest_api_enabled login_required]).delete_all
    Setting.insert_all!([{name: 'rest_api_enabled', value: '1'}, {name: 'login_required', value: '0'}])
  end

  def teardown
    @saved_env&.each {|key, value| value.nil? ? ENV.delete(key) : ENV[key] = value}
    Setting.where(name: %w[rest_api_enabled login_required]).delete_all
    Setting.insert_all!(@saved_settings) if @saved_settings.present?
    User.current = nil
    super
  end

  def rack_request(path = PATH, marked: true, extra_headers: {})
    User.current = nil
    env = Rack::MockRequest.env_for("https://#{PUBLIC_HOST}#{path}", :method => 'GET')
    env.delete('HTTP_COOKIE')
    headers = {
      'Accept-Encoding' => 'identity', 'Host' => PUBLIC_HOST,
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

  def python_body_from_approval(headers, path)
    database = File.expand_path(ActiveRecord::Base.connection_db_config.database, Rails.root)
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_wiki_index_xml_route import wiki_index_xml
      ids = () if sys.argv[5] == '0' else tuple(int(value) for value in sys.argv[5].split(','))
      sys.stdout.buffer.write(wiki_index_xml(
          Path(sys.argv[2]), project_identifier=sys.argv[8],
          expected_project_id=int(sys.argv[3]), expected_wiki_id=int(sys.argv[4]),
          expected_ids=ids, expected_count=int(sys.argv[6]),
          expected_digest=sys.argv[7]))
    PYTHON
    rendered, errors, status = Open3.capture3(
      {'TZ' => 'UTC'}, '/usr/bin/python3', '-I', '-S', '-c', script,
      Rails.root.join('tools').to_s, database,
      header(headers, 'X-Redmine-Python-Wiki-Index-Xml-Project-ID'),
      header(headers, 'X-Redmine-Python-Wiki-Index-Xml-Wiki-ID'),
      header(headers, 'X-Redmine-Python-Wiki-Index-Xml-IDs'),
      header(headers, 'X-Redmine-Python-Wiki-Index-Xml-Count'),
      header(headers, 'X-Redmine-Python-Wiki-Index-Xml-Digest'),
      path.split('/')[2]
    )
    assert status.success?, errors
    rendered.b
  end

  def assert_owned_parity(path = PATH)
    native_status, _native_headers, native = rack_request(path, marked: false)
    assert_equal 200, native_status
    status, headers, body = rack_request(path)
    assert_equal 204, status
    assert_equal 'approved', header(headers, OWNER_HEADER)
    assert_equal 'private, no-store', header(headers, 'Cache-Control')
    assert_empty body
    assert_equal native, python_body_from_approval(headers, path)
  end

  test 'zero one and twenty five pages match native XML bytes' do
    skip 'The Wiki XML owner supports SQLite only' unless
      ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    with_settings(rest_api_enabled: '1', login_required: '0') do
      project = Project.find(3)
      old_parent_id = project.parent_id
      wiki = nil
      begin
        project.update_column(:parent_id, nil)
        wiki = Wiki.create!(project: project, start_page: 'Start')
        path = '/projects/subproject1/wiki/index.xml'
        assert_owned_parity(path)
        now = Time.utc(2020, 1, 1)
        rows = (100..124).map do |id|
          {id: id, wiki_id: wiki.id,
           title: id == 100 ? "A & < 海 😀 \"line\nmore\rend" : "Page #{id}",
           created_on: now, protected: false, parent_id: id == 101 ? 100 : nil}
        end
        WikiPage.insert_all!(rows.first(1))
        WikiContent.insert_all!([{id: 100, page_id: 100, version: 1, updated_on: now}])
        assert_owned_parity(path)
        WikiPage.insert_all!(rows.drop(1))
        WikiContent.insert_all!(rows.drop(1).map do |row|
          {id: row[:id], page_id: row[:id], version: 1, updated_on: now}
        end)
        assert_owned_parity(path)
      ensure
        WikiContent.where(page_id: 100..124).delete_all
        WikiPage.where(id: 100..124).delete_all
        wiki&.destroy!
        project.update_column(:parent_id, old_parent_id)
      end
    end
  end

  test 'credentials plugin and unsupported requests retain Rails' do
    with_settings(rest_api_enabled: '1', login_required: '0') do
      [{'Authorization' => 'Basic synthetic'}, {'X-Redmine-API-Key' => 'synthetic'},
       {'If-None-Match' => '"synthetic"'}, {'Range' => 'bytes=0-1'}].each do |extra|
        _status, headers, = rack_request(PATH, extra_headers: extra)
        assert_nil header(headers, OWNER_HEADER)
      end
      Redmine::Plugin.stubs(:registered_plugins).returns({synthetic: Object.new})
      _status, headers, = rack_request
      assert_nil header(headers, OWNER_HEADER)
    end
  end

  test 'private project role denial and over-limit page sets retain Rails' do
    with_settings(rest_api_enabled: '1', login_required: '0') do
      project = Project.find(1)
      role = Role.anonymous
      old_permissions = role.permissions_before_type_cast
      begin
        project.update_column(:is_public, false)
        _status, headers, = rack_request
        assert_nil header(headers, OWNER_HEADER)
        project.update_column(:is_public, true)

        role.remove_permission!(:view_wiki_pages)
        _status, headers, = rack_request
        assert_nil header(headers, OWNER_HEADER)
        role.update_column(:permissions, old_permissions)

        now = Time.utc(2020, 1, 1)
        WikiPage.insert_all!((100..117).map do |id|
          {id: id, wiki_id: 1, title: "Page #{id}", created_on: now, protected: false}
        end)
        WikiContent.insert_all!((100..117).map do |id|
          {id: id, page_id: id, version: 1, updated_on: now}
        end)
        _status, headers, = rack_request
        assert_nil header(headers, OWNER_HEADER)
      ensure
        WikiContent.where(page_id: 100..117).delete_all
        WikiPage.where(id: 100..117).delete_all
        role.update_column(:permissions, old_permissions)
        project.update_column(:is_public, true)
      end
    end
  end

  test 'invalid XML control character withholds private approval' do
    with_settings(rest_api_enabled: '1', login_required: '0') do
      page = WikiPage.where(wiki_id: 1).first
      original = page.title
      begin
        page.update_column(:title, "Bad\u0001title")
        _status, headers, = rack_request
        assert_nil header(headers, OWNER_HEADER)
      ensure
        page.update_column(:title, original)
      end
    end
  end
end
