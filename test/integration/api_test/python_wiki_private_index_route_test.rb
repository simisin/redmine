# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'digest'
require 'open3'

class Redmine::ApiTest::PythonWikiPrivateIndexRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  OWNER_HEADER = 'X-Redmine-Python-Wiki-Private-Index-Preflight'
  OWNER_TOKEN = 'synthetic-wiki-private-index-owner-token-2026'
  PATH = '/projects/onlinestore/wiki/index.json'

  def setup
    super
    @saved_env = %w[REDMINE_PYTHON_FRONT_WIKI_PRIVATE_INDEX_OWNER REDMINE_PYTHON_FRONT_WIKI_PRIVATE_INDEX_OWNER_TOKEN TZ].index_with {|key| ENV[key]}
    ENV['REDMINE_PYTHON_FRONT_WIKI_PRIVATE_INDEX_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_WIKI_PRIVATE_INDEX_OWNER_TOKEN'] = OWNER_TOKEN
    ENV['TZ'] = 'UTC'
    Redmine::PluginLoader.stubs(:directories).returns([])
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    @saved_settings = Setting.where(name: %w[rest_api_enabled login_required]).map(&:attributes)
    Setting.where(name: %w[rest_api_enabled login_required]).delete_all
    Setting.insert_all!([{name: 'rest_api_enabled', value: '1'}, {name: 'login_required', value: '0'}])
    User.current = nil
    @admin_token = Token.create!(user: User.find(1), action: 'api')
    @admin_token.update_column(:updated_on, Time.current)
    get PATH, headers: {'X-Redmine-API-Key' => @admin_token.value}
    assert_response :ok
  end

  def teardown
    @admin_token&.destroy!
    Setting.where(name: %w[rest_api_enabled login_required]).delete_all
    Setting.insert_all!(@saved_settings) if @saved_settings.present?
    @saved_env&.each {|key, value| value.nil? ? ENV.delete(key) : ENV[key] = value}
    User.current = nil
    super
  end

  def owner_headers(token = @admin_token.value)
    {'X-Redmine-API-Key' => token, OWNER_HEADER => OWNER_TOKEN}
  end

  def assert_owned_parity(path = PATH)
    get path, headers: {'X-Redmine-API-Key' => @admin_token.value}
    assert_response :ok
    rails_body = response.body.b
    rails_headers = response.headers.slice('Content-Type', 'Content-Length', 'Cache-Control', 'ETag')
    get path, headers: owner_headers
    assert_response :no_content
    assert_equal 'approved', response.headers[OWNER_HEADER]
    assert_equal 'no-cache', response.headers['Cache-Control']
    ids = response.headers['X-Redmine-Python-Wiki-Private-Index-IDs']
    database = File.expand_path(ActiveRecord::Base.connection_db_config.database, Rails.root)
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_wiki_index_route import wiki_private_index_json
      ids = () if sys.argv[6] == '0' else tuple(int(value) for value in sys.argv[6].split(','))
      sys.stdout.buffer.write(wiki_private_index_json(Path(sys.argv[2]),
          project_identifier=sys.argv[9], expected_admin_id=int(sys.argv[3]),
          expected_project_id=int(sys.argv[4]), expected_wiki_id=int(sys.argv[5]),
          expected_ids=ids, expected_count=int(sys.argv[7]),
          expected_digest=sys.argv[8]))
    PYTHON
    rendered, errors, status = Open3.capture3(
      {'TZ' => 'UTC'}, '/usr/bin/python3', '-c', script,
      Rails.root.join('tools').to_s, database,
      response.headers['X-Redmine-Python-Wiki-Private-Index-Admin-ID'],
      response.headers['X-Redmine-Python-Wiki-Private-Index-Project-ID'],
      response.headers['X-Redmine-Python-Wiki-Private-Index-Wiki-ID'], ids,
      response.headers['X-Redmine-Python-Wiki-Private-Index-Count'],
      response.headers['X-Redmine-Python-Wiki-Private-Index-Digest'],
      path.split('/')[2]
    )
    assert status.success?, errors
    assert_equal rails_body, rendered.b
    assert_equal 'application/json; charset=utf-8', rails_headers['Content-Type']
    assert_equal 'max-age=0, private, must-revalidate', rails_headers['Cache-Control']
    assert_equal %(W/"#{Digest::SHA256.hexdigest(rails_body)[0, 32]}"), rails_headers['ETag']
    assert_equal rails_body.bytesize.to_s, rails_headers['Content-Length']
  end

  test 'private administrator index preserves Rails bytes and cache policy' do
    skip 'Python snapshot parity requires SQLite' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    assert_owned_parity
    with_settings(login_required: '1') { assert_owned_parity }
  end

  test 'empty and twenty five page indexes preserve order and Unicode' do
    skip 'Python snapshot parity requires SQLite' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    project = Project.find(3)
    old_parent_id = project.parent_id
    old_visibility = project.is_public
    wiki = nil
    begin
      project.update_columns(parent_id: nil, is_public: false)
      wiki = Wiki.create!(project: project, start_page: 'Start')
      path = '/projects/subproject1/wiki/index.json'
      assert_owned_parity(path)
      now = Time.utc(2020, 1, 1)
      rows = (100..124).map do |id|
        {id: id, wiki_id: wiki.id, title: id == 100 ? 'A & < 海 😀' : "Page #{id}",
         created_on: now, protected: false, parent_id: id == 101 ? 100 : nil}
      end
      WikiPage.insert_all!(rows)
      WikiContent.insert_all!(rows.map do |row|
        {id: row[:id], page_id: row[:id], version: 1, updated_on: now}
      end)
      assert_owned_parity(path)
      WikiPage.insert_all!([{id: 125, wiki_id: wiki.id, title: 'Extra', created_on: now}])
      WikiContent.insert_all!([{id: 125, page_id: 125, version: 1, updated_on: now}])
      get path, headers: owner_headers
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]
    ensure
      WikiContent.where(page_id: 100..125).delete_all
      WikiPage.where(id: 100..125).delete_all
      wiki&.destroy!
      project.update_columns(parent_id: old_parent_id, is_public: old_visibility)
    end
  end

  test 'authorization and unsupported requests retain Rails response' do
    get PATH, headers: owner_headers('invalid')
    assert_nil response.headers[OWNER_HEADER]
    get PATH, headers: owner_headers.merge('If-None-Match' => '"old"')
    assert_nil response.headers[OWNER_HEADER]
    get "#{PATH}?include=attachments", headers: owner_headers
    assert_nil response.headers[OWNER_HEADER]
    get PATH, headers: owner_headers.merge('Forwarded' => 'for=synthetic')
    assert_nil response.headers[OWNER_HEADER]
    Redmine::Plugin.stubs(:registered_plugins).returns({synthetic: Object.new})
    get PATH, headers: owner_headers
    assert_nil response.headers[OWNER_HEADER]
  end

  test 'private eligibility changes and non-admin key retain Rails response' do
    member = Token.create!(user: User.find(2), action: 'api')
    begin
      get PATH, headers: owner_headers(member.value)
      assert_nil response.headers[OWNER_HEADER]
    ensure
      member.destroy!
    end
    admin = User.find(1)
    begin
      admin.update_column(:admin, false)
      get PATH, headers: owner_headers
      assert_nil response.headers[OWNER_HEADER]
    ensure
      admin.update_column(:admin, true)
    end
    project = Project.find(2)
    begin
      project.update_column(:is_public, true)
      get PATH, headers: owner_headers
      assert_nil response.headers[OWNER_HEADER]
      project.update_column(:is_public, false)
      project.update_column(:status, Project::STATUS_ARCHIVED)
      get PATH, headers: owner_headers
      assert_nil response.headers[OWNER_HEADER]
    ensure
      project.update_columns(is_public: false, status: Project::STATUS_ACTIVE)
    end
  end

  test 'read-only schema inspection permits approved ownership' do
    skip 'Python ownership approval requires SQLite' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    observed = false
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next if observed || !payload[:sql].to_s.match?(/\ASELECT\b/i) || !payload[:sql].to_s.include?('users')

      observed = true
      ActiveRecord::Base.connection.execute("PRAGMA table_xinfo('users')")
    end
    begin
      get PATH, headers: owner_headers
      assert observed
      assert_response :no_content
      assert_equal 'approved', response.headers[OWNER_HEADER]
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  test 'first private visit retains the preference write before later ownership' do
    skip 'Python ownership approval requires SQLite' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    pref = User.find(1).pref
    pref[:recently_used_projects] = nil
    pref[:recently_used_project_ids] = ''
    pref[:bookmarked_project_ids] = nil
    pref.save!
    writes = []
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      writes << payload[:sql].to_s if payload[:sql].to_s.match?(/\A(?:UPDATE|INSERT|DELETE)\b/i)
    end
    begin
      get PATH, headers: owner_headers
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]
      assert writes.any? {|sql| sql.include?('user_preferences')}
      assert_equal '2', pref.reload[:recently_used_project_ids]
      assert_nil pref[:recently_used_projects]
      writes.clear
      get PATH, headers: owner_headers
      assert_response :no_content
      assert_equal 'approved', response.headers[OWNER_HEADER]
      assert_empty writes
      assert_equal '2', pref.reload[:recently_used_project_ids]
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  test 'changed recents and bookmarks retain Rails preference behavior' do
    pref = User.find(1).pref
    pref[:recently_used_project_ids] = '1,2'
    pref.save!
    get PATH, headers: owner_headers
    assert_response :ok
    assert_nil response.headers[OWNER_HEADER]
    assert_equal '2,1', pref.reload[:recently_used_project_ids]
    pref[:bookmarked_project_ids] = '2'
    pref.save!
    get PATH, headers: owner_headers
    assert_response :ok
    assert_nil response.headers[OWNER_HEADER]
    assert_equal '1', pref.reload[:recently_used_project_ids]
  end

  test 'malformed recents and explicit count follow bounded approval' do
    skip 'Python ownership approval requires SQLite' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    pref = User.find(1).pref
    ['2,2', '2,', '2' + ',1' * 300].each do |invalid|
      pref[:recently_used_project_ids] = invalid
      pref.save!
      get PATH, headers: owner_headers
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]
    end
    pref[:recently_used_project_ids] = '2'
    pref[:recently_used_projects] = 1
    pref.save!
    get PATH, headers: owner_headers
    assert_response :no_content
    assert_equal 'approved', response.headers[OWNER_HEADER]
  end

  test 'missing or dirty preference cannot approve ownership' do
    UserPreference.where(user_id: 1).delete_all
    User.current = nil
    get PATH, headers: owner_headers
    assert_response :ok
    assert_nil response.headers[OWNER_HEADER]
    assert_equal '2', User.find(1).pref[:recently_used_project_ids]
    User.current = nil
    UserPreference.any_instance.stubs(:changed?).returns(true)
    get PATH, headers: owner_headers
    assert_response :ok
    assert_nil response.headers[OWNER_HEADER]
  end

  test 'token use and authorization SQL writes prevent ownership' do
    skip 'Python ownership approval requires SQLite' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    fresh = Token.create!(user: User.find(1), action: 'api')
    begin
      fresh.update_column(:updated_on, nil)
      get PATH, headers: owner_headers(fresh.value)
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]
      get PATH, headers: owner_headers(fresh.value)
      assert_response :no_content
      triggered = false
      subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
        next if triggered || !payload[:sql].to_s.match?(/\ASELECT\b/i) || !payload[:sql].to_s.include?('users')

        triggered = true
        User.where(id: 1).update_all('updated_on = updated_on')
      end
      begin
        get PATH, headers: owner_headers(fresh.value)
        assert triggered
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
      ensure
        ActiveSupport::Notifications.unsubscribe(subscriber)
      end
    ensure
      fresh.destroy!
    end
  end
end
