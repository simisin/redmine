# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'digest'
require 'open3'

class Redmine::ApiTest::PythonWikiIndexRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false
  OWNER_HEADER = 'X-Redmine-Python-Wiki-Index-Preflight'
  OWNER_TOKEN = 'synthetic-wiki-index-owner-token-2026'
  PATH = '/projects/ecookbook/wiki/index.json'

  def setup
    super
    @saved_env = %w[REDMINE_PYTHON_FRONT_WIKI_INDEX_OWNER REDMINE_PYTHON_FRONT_WIKI_INDEX_OWNER_TOKEN TZ].index_with {|key| ENV[key]}
    ENV['REDMINE_PYTHON_FRONT_WIKI_INDEX_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_WIKI_INDEX_OWNER_TOKEN'] = OWNER_TOKEN
    ENV['TZ'] = 'UTC'
    Redmine::PluginLoader.stubs(:directories).returns([])
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    @saved_settings = Setting.where(name: %w[rest_api_enabled login_required]).map(&:attributes)
    Setting.where(name: %w[rest_api_enabled login_required]).delete_all
    Setting.insert_all!([{name: 'rest_api_enabled', value: '1'}, {name: 'login_required', value: '0'}])
    User.current = nil
  end

  def teardown
    @saved_env&.each {|key, value| value.nil? ? ENV.delete(key) : ENV[key] = value}
    Setting.where(name: %w[rest_api_enabled login_required]).delete_all
    Setting.insert_all!(@saved_settings) if @saved_settings.present?
    User.current = nil
    super
  end

  def owner_headers
    {OWNER_HEADER => OWNER_TOKEN}
  end

  def assert_owned_parity(path)
    with_settings(rest_api_enabled: '1', login_required: '0') do
      get path
      assert_response :ok
      rails_body = response.body.b
      rails_headers = response.headers.slice('Content-Type', 'Content-Length', 'Cache-Control', 'ETag')
      get path, headers: owner_headers
      assert_response :no_content
      assert_equal 'approved', response.headers[OWNER_HEADER]
      assert_equal 'no-cache', response.headers['Cache-Control']
      ids = response.headers['X-Redmine-Python-Wiki-Index-IDs']
      database = File.expand_path(ActiveRecord::Base.connection_db_config.database, Rails.root)
      script = <<~PYTHON
        import sys
        from pathlib import Path
        sys.path.insert(0, sys.argv[1])
        from python_wiki_index_route import wiki_index_json
        ids = () if sys.argv[5] == '0' else tuple(int(value) for value in sys.argv[5].split(','))
        sys.stdout.buffer.write(wiki_index_json(Path(sys.argv[2]),
            project_identifier=sys.argv[8], expected_project_id=int(sys.argv[3]),
            expected_wiki_id=int(sys.argv[4]), expected_ids=ids,
            expected_count=int(sys.argv[6]), expected_digest=sys.argv[7]))
      PYTHON
      rendered, errors, status = Open3.capture3(
        {'TZ' => 'UTC'}, '/usr/bin/python3', '-c', script,
        Rails.root.join('tools').to_s, database,
        response.headers['X-Redmine-Python-Wiki-Index-Project-ID'],
        response.headers['X-Redmine-Python-Wiki-Index-Wiki-ID'], ids,
        response.headers['X-Redmine-Python-Wiki-Index-Count'],
        response.headers['X-Redmine-Python-Wiki-Index-Digest'],
        path.split('/')[2]
      )
      assert status.success?, errors
      assert_equal rails_body, rendered.b
      assert_equal 'application/json; charset=utf-8', rails_headers['Content-Type']
      assert_equal 'max-age=0, private, must-revalidate', rails_headers['Cache-Control']
      assert_equal %(W/"#{Digest::SHA256.hexdigest(rails_body)[0, 32]}"), rails_headers['ETag']
      assert_equal rails_body.bytesize.to_s, rails_headers['Content-Length']
    end
  end

  test 'approved wiki index has exact Python response bytes' do
    skip 'Python snapshot parity requires SQLite' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    assert_owned_parity(PATH)
  end

  test 'zero one and twenty five page indexes preserve order and Unicode' do
    skip 'Python snapshot parity requires SQLite' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    project = Project.find(3)
    old_parent_id = project.parent_id
    wiki = nil
    begin
      project.update_column(:parent_id, nil)
      wiki = Wiki.create!(project: project, start_page: 'Start')
      path = '/projects/subproject1/wiki/index.json'
      assert_owned_parity(path)
      now = Time.utc(2020, 1, 1)
      rows = (100..124).map do |id|
        {id: id, wiki_id: wiki.id, title: id == 100 ? 'A & < 海 😀' : "Page #{id}",
         created_on: now, protected: false,
         parent_id: id == 101 ? 100 : nil}
      end
      WikiPage.insert_all!(rows.first(1))
      WikiContent.insert_all!([{id: 100, page_id: 100, version: 1, updated_on: now}])
      assert_owned_parity(path)
      ActiveRecord::Base.connection.execute("UPDATE wiki_pages SET created_on = '' WHERE id = 100")
      ActiveRecord::Base.connection.execute("UPDATE wiki_contents SET updated_on = '' WHERE page_id = 100")
      assert_owned_parity(path)
      ActiveRecord::Base.connection.execute("UPDATE wiki_pages SET created_on = '2020-01-01 00:00:00' WHERE id = 100")
      ActiveRecord::Base.connection.execute("UPDATE wiki_contents SET updated_on = '2020-01-01 00:00:00' WHERE page_id = 100")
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

  test 'credentials request variants and private project retain Rails response' do
    with_settings(rest_api_enabled: '1', login_required: '0') do
      get PATH, headers: owner_headers.merge(credentials('admin'))
      assert_nil response.headers[OWNER_HEADER]
      get "#{PATH}?include=attachments", headers: owner_headers
      assert_nil response.headers[OWNER_HEADER]
      get PATH, headers: owner_headers.merge('If-None-Match' => '"old"')
      assert_nil response.headers[OWNER_HEADER]
      get PATH, headers: owner_headers.merge('Range' => 'bytes=0-1')
      assert_nil response.headers[OWNER_HEADER]
      %w[Forwarded X-Forwarded-User X-Auth-Request-User].each do |name|
        get PATH, headers: owner_headers.merge(name => 'synthetic-user')
        assert_nil response.headers[OWNER_HEADER]
      end
      project = Project.find(1)
      begin
        project.update_column(:is_public, false)
        get PATH, headers: owner_headers
        assert_nil response.headers[OWNER_HEADER]
      ensure
        project.update_column(:is_public, true)
      end
    end
  end

  test 'plugin and page set over the bound limit retain Rails response' do
    with_settings(rest_api_enabled: '1', login_required: '0') do
      Redmine::Plugin.stubs(:registered_plugins).returns({synthetic: Object.new})
      get PATH, headers: owner_headers
      assert_nil response.headers[OWNER_HEADER]
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      now = Time.utc(2020, 1, 1)
      begin
        WikiPage.insert_all!((100..117).map do |id|
          {id: id, wiki_id: 1, title: "Page #{id}", created_on: now, protected: false}
        end)
        WikiContent.insert_all!((100..117).map do |id|
          {id: id, page_id: id, version: 1, updated_on: now}
        end)
        get PATH, headers: owner_headers
        assert_nil response.headers[OWNER_HEADER]
      ensure
        WikiContent.where(page_id: 100..117).delete_all
        WikiPage.where(id: 100..117).delete_all
      end
    end
  end

  test 'a SQL write during authorization prevents ownership' do
    with_settings(rest_api_enabled: '1', login_required: '0') do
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
end
