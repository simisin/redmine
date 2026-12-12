# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'digest'
require 'open3'
require 'zlib'

class Redmine::ApiTest::PythonWikiRevisionRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  OWNER_HEADER = 'X-Redmine-Python-Wiki-Revision-Preflight'
  OWNER_TOKEN = 'synthetic-wiki-revision-owner-token-2026'
  PATH = '/projects/ecookbook/wiki/CookBook_documentation/2.json'

  def setup
    super
    @saved_env = %w[REDMINE_PYTHON_FRONT_WIKI_REVISION_OWNER REDMINE_PYTHON_FRONT_WIKI_REVISION_OWNER_TOKEN TZ].index_with {|key| ENV[key]}
    ENV['REDMINE_PYTHON_FRONT_WIKI_REVISION_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_WIKI_REVISION_OWNER_TOKEN'] = OWNER_TOKEN
    ENV['TZ'] = 'UTC'
    Redmine::PluginLoader.stubs(:directories).returns([])
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    @saved_settings = Setting.where(name: %w[rest_api_enabled login_required user_format]).map(&:attributes)
    Setting.where(name: %w[rest_api_enabled login_required user_format]).delete_all
    Setting.insert_all!([{name: 'rest_api_enabled', value: '1'}, {name: 'login_required', value: '0'}])
    User.current = nil
  end

  def teardown
    Setting.where(name: %w[rest_api_enabled login_required user_format]).delete_all
    Setting.insert_all!(@saved_settings) if @saved_settings.present?
    @saved_env&.each {|key, value| value.nil? ? ENV.delete(key) : ENV[key] = value}
    User.current = nil
    super
  end

  def owner_headers
    {OWNER_HEADER => OWNER_TOKEN}
  end

  def assert_owned_parity(path)
    get path
    assert_response :ok
    rails_body = response.body.b
    rails_headers = response.headers.slice('Content-Type', 'Content-Length', 'Cache-Control', 'ETag')
    get path, headers: owner_headers
    assert_response :no_content
    assert_equal 'approved', response.headers[OWNER_HEADER]
    assert_equal 'no-cache', response.headers['Cache-Control']
    database = File.expand_path(ActiveRecord::Base.connection_db_config.database, Rails.root)
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_wiki_revision_route import wiki_revision_json
      sys.stdout.buffer.write(wiki_revision_json(Path(sys.argv[2]),
          project_identifier=sys.argv[3], page_title=sys.argv[4], version=int(sys.argv[5]),
          expected_project_id=int(sys.argv[6]), expected_wiki_id=int(sys.argv[7]),
          expected_page_id=int(sys.argv[8]), expected_content_id=int(sys.argv[9]),
          expected_row_id=int(sys.argv[10]), expected_version=int(sys.argv[11]),
          expected_author_id=int(sys.argv[12]), expected_digest=sys.argv[13]))
    PYTHON
    rendered, errors, status = Open3.capture3(
      {'TZ' => 'UTC'}, '/usr/bin/python3', '-c', script,
      Rails.root.join('tools').to_s, database,
      path.split('/')[2], path.split('/')[4], path.split('/')[5].delete_suffix('.json'),
      response.headers['X-Redmine-Python-Wiki-Revision-Project-ID'],
      response.headers['X-Redmine-Python-Wiki-Revision-Wiki-ID'],
      response.headers['X-Redmine-Python-Wiki-Revision-Page-ID'],
      response.headers['X-Redmine-Python-Wiki-Revision-Content-ID'],
      response.headers['X-Redmine-Python-Wiki-Revision-Row-ID'],
      response.headers['X-Redmine-Python-Wiki-Revision-Version'],
      response.headers['X-Redmine-Python-Wiki-Revision-Author-ID'],
      response.headers['X-Redmine-Python-Wiki-Revision-Digest']
    )
    assert status.success?, errors
    assert_equal rails_body, rendered.b
    assert_equal 'application/json; charset=utf-8', rails_headers['Content-Type']
    assert_equal 'max-age=0, private, must-revalidate', rails_headers['Cache-Control']
    assert_equal %(W/"#{Digest::SHA256.hexdigest(rails_body)[0, 32]}"), rails_headers['ETag']
    assert_equal rails_body.bytesize.to_s, rails_headers['Content-Length']
  end

  test 'prior revision has exact Python response bytes and headers' do
    skip 'Python snapshot parity requires SQLite' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    assert_owned_parity(PATH)
  end

  test 'nil author Unicode text and empty datetimes preserve bytes' do
    skip 'Python snapshot parity requires SQLite' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    revision = WikiContentVersion.find(2)
    page = WikiPage.find(1)
    original_revision = revision.attributes.slice('data', 'compression', 'comments', 'author_id', 'updated_on')
    original_page_date = page.created_on
    begin
      revision.update_columns(data: 'A & < 海 😀', compression: '', comments: 'Comment > & 海', author_id: nil)
      ActiveRecord::Base.connection.execute("UPDATE wiki_pages SET created_on = '' WHERE id = 1")
      ActiveRecord::Base.connection.execute("UPDATE wiki_content_versions SET updated_on = '' WHERE id = 2")
      assert_owned_parity(PATH)
    ensure
      revision.update_columns(original_revision)
      page.update_column(:created_on, original_page_date)
    end
  end

  test 'bounded revision data and compressed revisions retain Rails fallback' do
    skip 'Python snapshot parity requires SQLite' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    revision = WikiContentVersion.find(2)
    original = revision.attributes.slice('data', 'compression')
    begin
      revision.update_columns(data: 'A' * 16_384, compression: '')
      assert_owned_parity(PATH)
      revision.update_column(:data, 'A' * 16_385)
      get PATH, headers: owner_headers
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]

      revision.update_columns(data: Zlib::Deflate.deflate('Compressed data'), compression: 'gzip')
      get PATH, headers: owner_headers
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]
    ensure
      revision.update_columns(original)
    end
  end

  test 'unsupported request forms and current version stay on Rails' do
    get PATH, headers: owner_headers.merge(credentials('admin'))
    assert_nil response.headers[OWNER_HEADER]
    get "#{PATH}?include=attachments", headers: owner_headers
    assert_nil response.headers[OWNER_HEADER]
    get PATH, headers: owner_headers.merge('If-None-Match' => '"old"')
    assert_nil response.headers[OWNER_HEADER]
    get PATH, headers: owner_headers.merge('Range' => 'bytes=0-1')
    assert_nil response.headers[OWNER_HEADER]
    %w[Forwarded X-Forwarded-User X-Auth-Request-User X-Redmine-Nometa].each do |name|
      get PATH, headers: owner_headers.merge(name => 'synthetic-user')
      assert_nil response.headers[OWNER_HEADER]
    end
    %w[02 3].each do |version|
      get "/projects/ecookbook/wiki/CookBook_documentation/#{version}.json", headers: owner_headers
      assert_nil response.headers[OWNER_HEADER]
    end
    get '/projects/ecookbook/wiki/CookBook%5Fdocumentation/2.json', headers: owner_headers
    assert_nil response.headers[OWNER_HEADER]
    get '/projects/ecookbook/wiki/CookBook_documentation/history', headers: owner_headers
    assert_nil response.headers[OWNER_HEADER]
  end

  test 'permission plugin and hook conditions stay on Rails' do
    role = Role.anonymous
    original_permissions = role.permissions.dup
    begin
      role.remove_permission!(:view_wiki_edits)
      get PATH, headers: owner_headers
      assert_nil response.headers[OWNER_HEADER]
    ensure
      role.update_column(:permissions, original_permissions)
    end

    Redmine::Plugin.stubs(:registered_plugins).returns({synthetic: Object.new})
    get PATH, headers: owner_headers
    assert_nil response.headers[OWNER_HEADER]
    Redmine::Plugin.stubs(:registered_plugins).returns({})

    calls = 0
    listener = Object.new
    listener.define_singleton_method(:controller_wiki_show_before_render) {|_context| calls += 1}
    Redmine::Hook.stubs(:hook_listeners).with(:controller_wiki_show_before_render).returns([listener])
    get PATH, headers: owner_headers
    assert_response :ok
    assert_nil response.headers[OWNER_HEADER]
    assert_equal 1, calls
    Redmine::Hook.unstub(:hook_listeners)
  end

  test 'SQL write during request processing prevents ownership' do
    triggered = false
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      sql = payload[:sql].to_s
      next if triggered || !sql.match?(/\ASELECT\b/i) || !sql.include?('users')

      triggered = true
      User.where(id: 1).update_all('updated_on = updated_on')
    end
    begin
      get PATH, headers: owner_headers
      assert triggered
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  test 'schema inspection during request processing permits ownership' do
    skip 'Python snapshot parity requires SQLite' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    triggered = false
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next if triggered || !payload[:sql].to_s.match?(/\ASELECT\b/i) || !payload[:sql].include?('users')

      triggered = true
      ActiveRecord::Base.connection.execute("PRAGMA table_xinfo('users')")
    end
    begin
      get PATH, headers: owner_headers
      assert triggered
      assert_response :no_content
      assert_equal 'approved', response.headers[OWNER_HEADER]
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end
end
