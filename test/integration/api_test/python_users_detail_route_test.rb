# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'digest'
require 'open3'

class Redmine::ApiTest::PythonUsersDetailRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  OWNER_HEADER = 'X-Redmine-Python-Users-Detail-Preflight'
  OWNER_TOKEN = 'synthetic-users-detail-owner-token-for-tests'

  def setup
    super
    @saved_env = %w[REDMINE_PYTHON_FRONT_USERS_DETAIL_OWNER REDMINE_PYTHON_FRONT_USERS_DETAIL_OWNER_TOKEN TZ].index_with {|key| ENV[key]}
    ENV['REDMINE_PYTHON_FRONT_USERS_DETAIL_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_USERS_DETAIL_OWNER_TOKEN'] = OWNER_TOKEN
    ENV['TZ'] = 'UTC'
    Redmine::PluginLoader.stubs(:directories).returns([])
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    @saved_fields = UserCustomField.all.map(&:attributes)
    @saved_values = CustomValue.where(customized_type: 'Principal', customized_id: 2).map(&:attributes)
    UserCustomField.delete_all
    CustomValue.where(customized_type: 'Principal', customized_id: 2).delete_all
    User.current = nil
  end

  def teardown
    CustomValue.insert_all!(@saved_values) if @saved_values.present?
    CustomField.insert_all!(@saved_fields) if @saved_fields.present?
    @saved_env&.each {|key, value| value.nil? ? ENV.delete(key) : ENV[key] = value}
    User.current = nil
    super
  end

  def owner_headers
    {OWNER_HEADER => OWNER_TOKEN}
  end

  def python_body_from_approval
    database = File.expand_path(ActiveRecord::Base.connection_db_config.database, Rails.root)
    script = <<~PYTHON
      import sys
      sys.path.insert(0, sys.argv[1])
      from python_users_detail_route import users_detail_json
      from pathlib import Path
      sys.stdout.buffer.write(users_detail_json(Path(sys.argv[2]), 2,
          expected_anonymous_id=int(sys.argv[3]), expected_digest=sys.argv[4]))
    PYTHON
    rendered, errors, status = Open3.capture3(
      {'TZ' => 'UTC'}, '/usr/bin/python3', '-c', script,
      Rails.root.join('tools').to_s, database,
      response.headers['X-Redmine-Python-Users-Detail-Anonymous-ID'],
      response.headers['X-Redmine-Python-Users-Detail-Digest']
    )
    assert status.success?, errors
    rendered.b
  end

  test 'anonymous user detail approval and exact Python bytes' do
    with_settings(rest_api_enabled: '1', login_required: '0', gravatar_enabled: '0') do
      get '/users/2.json'
      assert_response :ok
      rails_body = response.body
      assert_equal 'application/json; charset=utf-8', response.headers['Content-Type']
      assert_equal 'max-age=0, private, must-revalidate', response.headers['Cache-Control']
      assert_equal %(W/"#{Digest::SHA256.hexdigest(rails_body)[0, 32]}"), response.headers['ETag']
      get '/users/2.json', headers: owner_headers
      if ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
        assert_response :no_content
        assert_equal 'approved', response.headers[OWNER_HEADER]
        assert_equal '2', response.headers['X-Redmine-Python-Users-Detail-User-ID']
        digest = response.headers['X-Redmine-Python-Users-Detail-Digest']
        assert_match(/\A[0-9a-f]{64}\z/, digest)
        assert_equal rails_body.b, python_body_from_approval

        user = User.find(2)
        original_firstname = user.firstname
        begin
          user.update_columns(firstname: 'A & < 海 😀')
          get '/users/2.json'
          unicode_rails_body = response.body.b
          assert_equal %(W/"#{Digest::SHA256.hexdigest(unicode_rails_body)[0, 32]}"), response.headers['ETag']
          get '/users/2.json', headers: owner_headers
          assert_response :no_content
          assert_equal unicode_rails_body, python_body_from_approval
        ensure
          user.update_columns(firstname: original_firstname)
        end
      else
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
        assert_equal rails_body, response.body
      end
    end
  end

  test 'credentials, unsupported requests and changed visibility fall back' do
    with_settings(rest_api_enabled: '1', login_required: '0', gravatar_enabled: '0') do
      get '/users/2.json', headers: owner_headers.merge(credentials('admin'))
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]
      get '/users/2.json', headers: owner_headers.merge('Cookie' => 'sid=synthetic')
      assert_nil response.headers[OWNER_HEADER]
      get '/users/2.json?include=memberships', headers: owner_headers
      assert_nil response.headers[OWNER_HEADER]
      get '/users/2.json', headers: owner_headers.merge('If-None-Match' => '"old"')
      assert_nil response.headers[OWNER_HEADER]
      get '/users/2.json', headers: owner_headers.merge('Range' => 'bytes=0-1')
      assert_nil response.headers[OWNER_HEADER]
      get '/users/999999.json', headers: owner_headers
      assert_response :not_found
      assert_nil response.headers[OWNER_HEADER]
      CustomField.insert_all!([@saved_fields.first])
      begin
        get '/users/2.json', headers: owner_headers
        assert_nil response.headers[OWNER_HEADER]
      ensure
        UserCustomField.delete_all
      end
      CustomValue.insert_all!([@saved_values.first])
      begin
        get '/users/2.json', headers: owner_headers
        assert_nil response.headers[OWNER_HEADER]
      ensure
        CustomValue.where(id: @saved_values.first['id']).delete_all
      end
      preference = UserPreference.find_by!(user_id: 2)
      preference_attributes = preference.attributes
      begin
        preference.delete
        get '/users/2.json', headers: owner_headers
        assert_nil response.headers[OWNER_HEADER]
      ensure
        UserPreference.insert_all!([preference_attributes])
      end
      role = Role.find_by!(builtin: Role::BUILTIN_ANONYMOUS)
      previous_visibility = role.users_visibility
      begin
        role.update_columns(users_visibility: 'members_of_visible_projects')
        get '/users/2.json', headers: owner_headers
        assert_nil response.headers[OWNER_HEADER]
      ensure
        role.update_columns(users_visibility: previous_visibility)
      end
    end
  end

  test 'a SQL write during the request prevents ownership' do
    with_settings(rest_api_enabled: '1', login_required: '0', gravatar_enabled: '0') do
      triggered = false
      subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
        sql = payload[:sql].to_s
        next if triggered || !sql.match?(/\ASELECT\b/i) || !sql.include?('users')

        triggered = true
        User.where(id: 1).update_all('updated_on = updated_on')
      end
      begin
        get '/users/2.json', headers: owner_headers
        assert triggered
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
      ensure
        ActiveSupport::Notifications.unsubscribe(subscriber)
      end
    end
  end

  test 'plugins and non SQLite adapters fall back' do
    with_settings(rest_api_enabled: '1', login_required: '0', gravatar_enabled: '0') do
      Redmine::PluginLoader.stubs(:directories).returns([Object.new])
      get '/users/2.json', headers: owner_headers
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]
      Redmine::PluginLoader.stubs(:directories).returns([])
      %w[PostgreSQL Mysql2 Trilogy].each do |adapter|
        ActiveRecord::Base.connection.stubs(:adapter_name).returns(adapter)
        get '/users/2.json', headers: owner_headers
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
      end
    end
  end
end
