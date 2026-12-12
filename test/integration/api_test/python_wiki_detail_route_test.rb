# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'digest'
require 'open3'

class Redmine::ApiTest::PythonWikiDetailRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  OWNER_HEADER = 'X-Redmine-Python-Wiki-Detail-Preflight'
  OWNER_TOKEN = 'synthetic-wiki-detail-owner-token-2026'
  PATH = '/projects/ecookbook/wiki/CookBook_documentation.json'

  def setup
    super
    @saved_env = %w[REDMINE_PYTHON_FRONT_WIKI_DETAIL_OWNER REDMINE_PYTHON_FRONT_WIKI_DETAIL_OWNER_TOKEN TZ].index_with {|key| ENV[key]}
    ENV['REDMINE_PYTHON_FRONT_WIKI_DETAIL_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_WIKI_DETAIL_OWNER_TOKEN'] = OWNER_TOKEN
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
      from python_wiki_detail_route import wiki_detail_json
      sys.stdout.buffer.write(wiki_detail_json(Path(sys.argv[2]),
          project_identifier=sys.argv[3], page_title=sys.argv[4],
          expected_project_id=int(sys.argv[5]), expected_wiki_id=int(sys.argv[6]),
          expected_page_id=int(sys.argv[7]), expected_content_id=int(sys.argv[8]),
          expected_author_id=int(sys.argv[9]), expected_digest=sys.argv[10]))
    PYTHON
    rendered, errors, status = Open3.capture3(
      {'TZ' => 'UTC'}, '/usr/bin/python3', '-c', script,
      Rails.root.join('tools').to_s, database,
      path.split('/')[2], path.split('/')[4].delete_suffix('.json'),
      response.headers['X-Redmine-Python-Wiki-Detail-Project-ID'],
      response.headers['X-Redmine-Python-Wiki-Detail-Wiki-ID'],
      response.headers['X-Redmine-Python-Wiki-Detail-Page-ID'],
      response.headers['X-Redmine-Python-Wiki-Detail-Content-ID'],
      response.headers['X-Redmine-Python-Wiki-Detail-Author-ID'],
      response.headers['X-Redmine-Python-Wiki-Detail-Digest']
    )
    assert status.success?, errors
    assert_equal rails_body, rendered.b
    assert_equal 'application/json; charset=utf-8', rails_headers['Content-Type']
    assert_equal 'max-age=0, private, must-revalidate', rails_headers['Cache-Control']
    assert_equal %(W/"#{Digest::SHA256.hexdigest(rails_body)[0, 32]}"), rails_headers['ETag']
    assert_equal rails_body.bytesize.to_s, rails_headers['Content-Length']
  end

  test 'current page has exact Python bytes and headers' do
    skip 'Python snapshot parity requires SQLite' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    assert_owned_parity(PATH)
    assert_owned_parity('/projects/ecookbook/wiki/Page_with_an_inline_image.json')
  end

  test 'author omission Unicode content and nil datetimes preserve bytes' do
    skip 'Python snapshot parity requires SQLite' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    page = WikiPage.find(2)
    content = WikiContent.find_by!(page_id: page.id)
    original_page_date = page.created_on
    original_content = content.attributes.slice('text', 'comments', 'author_id', 'updated_on')
    begin
      content.update_columns(text: 'A & < 海 😀', comments: 'Comment > & 海', author_id: nil)
      ActiveRecord::Base.connection.execute("UPDATE wiki_pages SET created_on = '' WHERE id = 2")
      ActiveRecord::Base.connection.execute("UPDATE wiki_contents SET updated_on = '' WHERE page_id = 2")
      assert_owned_parity('/projects/ecookbook/wiki/Another_page.json')
    ensure
      content.update_columns(original_content)
      page.update_column(:created_on, original_page_date)
    end
  end

  test 'bounded content accepts the cap and rejects a larger body' do
    skip 'Python snapshot parity requires SQLite' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    content = WikiContent.find_by!(page_id: 2)
    original_text = content.text
    begin
      content.update_column(:text, 'A' * 16_384)
      assert_owned_parity('/projects/ecookbook/wiki/Another_page.json')
      content.update_column(:text, 'A' * 16_385)
      get '/projects/ecookbook/wiki/Another_page.json', headers: owner_headers
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]
    ensure
      content.update_column(:text, original_text)
    end
  end

  test 'credentials aliases versions and request variants stay on Rails' do
    get PATH, headers: owner_headers.merge(credentials('admin'))
    assert_nil response.headers[OWNER_HEADER]
    get "#{PATH}?include=attachments", headers: owner_headers
    assert_nil response.headers[OWNER_HEADER]
    get "#{PATH}?version=2", headers: owner_headers
    assert_nil response.headers[OWNER_HEADER]
    get PATH, headers: owner_headers.merge('If-None-Match' => '"old"')
    assert_nil response.headers[OWNER_HEADER]
    get PATH, headers: owner_headers.merge('Range' => 'bytes=0-1')
    assert_nil response.headers[OWNER_HEADER]
    %w[Forwarded X-Forwarded-User X-Auth-Request-User X-Redmine-Nometa].each do |name|
      get PATH, headers: owner_headers.merge(name => 'synthetic-user')
      assert_nil response.headers[OWNER_HEADER]
    end
    %w[Cookbook_documentation cookbook_documentation].each do |title|
      get "/projects/ecookbook/wiki/#{title}.json", headers: owner_headers
      assert_nil response.headers[OWNER_HEADER]
    end
    get '/projects/ecookbook/wiki/CookBook%5Fdocumentation.json', headers: owner_headers
    assert_nil response.headers[OWNER_HEADER]
    get '/projects/ecookbook/wiki/CookBook_documentation/2.json', headers: owner_headers
    assert_nil response.headers[OWNER_HEADER]
  end

  test 'unavailable and nonpublic projects stay on Rails' do
    get '/projects/missing-project/wiki/CookBook_documentation.json', headers: owner_headers
    assert_response :not_found
    assert_nil response.headers[OWNER_HEADER]

    project = Project.find_by!(identifier: 'ecookbook')
    original = project.attributes.slice('is_public', 'status', 'parent_id')
    begin
      project.update_column(:is_public, false)
      get PATH, headers: owner_headers
      assert_nil response.headers[OWNER_HEADER]

      project.update_columns(is_public: true, status: Project::STATUS_ARCHIVED)
      get PATH, headers: owner_headers
      assert_nil response.headers[OWNER_HEADER]

      project.update_columns(status: Project::STATUS_ACTIVE, parent_id: 2)
      get PATH, headers: owner_headers
      assert_nil response.headers[OWNER_HEADER]
    ensure
      project.update_columns(original)
    end
  end

  test 'plugin hook and changed user format stay on Rails' do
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

    begin
      Setting.insert_all!([{name: 'user_format', value: 'lastname_firstname'}])
      get PATH, headers: owner_headers
      assert_nil response.headers[OWNER_HEADER]
    ensure
      Setting.where(name: 'user_format').delete_all
    end
  end

  test 'a SQL write during request processing prevents ownership' do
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
end
