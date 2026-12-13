# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'digest'
require 'open3'

class Redmine::ApiTest::PythonMyAccountRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  OWNER_HEADER = 'X-Redmine-Python-My-Account-Preflight'
  OWNER_TOKEN = 'synthetic-my-account-owner-token-for-tests'

  def setup
    super
    @saved_env = %w[REDMINE_PYTHON_FRONT_MY_ACCOUNT_OWNER REDMINE_PYTHON_FRONT_MY_ACCOUNT_OWNER_TOKEN TZ].index_with {|key| ENV[key]}
    ENV['REDMINE_PYTHON_FRONT_MY_ACCOUNT_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_MY_ACCOUNT_OWNER_TOKEN'] = OWNER_TOKEN
    ENV['TZ'] = 'UTC'
    Redmine::PluginLoader.stubs(:directories).returns([])
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    @saved_fields = UserCustomField.all.map(&:attributes)
    @saved_values = CustomValue.where(customized_type: 'Principal', customized_id: 2).map(&:attributes)
    @oauth_application_ids = []
    @oauth_access_token_ids = []
    @created_api_token_ids = []
    UserCustomField.delete_all
    CustomValue.where(customized_type: 'Principal', customized_id: 2).delete_all
    User.current = nil
  end

  def teardown
    Doorkeeper::AccessToken.where(id: @oauth_access_token_ids).delete_all
    Doorkeeper::Application.where(id: @oauth_application_ids).delete_all
    Token.where(id: @created_api_token_ids).delete_all
    CustomValue.insert_all!(@saved_values) if @saved_values.present?
    CustomField.insert_all!(@saved_fields) if @saved_fields.present?
    @saved_env&.each {|key, value| value.nil? ? ENV.delete(key) : ENV[key] = value}
    User.current = nil
    super
  end

  def oauth_headers
    application = Doorkeeper::Application.create!(
      name: 'Python Account Test', redirect_uri: 'http://localhost/callback',
      scopes: 'view_issues'
    )
    @oauth_application_ids << application.id
    token = Doorkeeper::AccessToken.create!(
      application_id: application.id, resource_owner_id: 2,
      scopes: 'view_issues', expires_in: 7200
    )
    @oauth_access_token_ids << token.id
    {'Authorization' => "Bearer #{token.plaintext_token}"}
  end

  def api_key_for_test_user
    user = User.find(2)
    previous_token = user.api_token
    user.api_key
  ensure
    created_token = user&.api_token
    if previous_token.nil? && created_token&.persisted?
      @created_api_token_ids << created_token.id
    end
  end

  def python_body_from_approval
    database = File.expand_path(ActiveRecord::Base.connection_db_config.database, Rails.root)
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_my_account_route import my_account_json
      sys.stdout.buffer.write(my_account_json(
          Path(sys.argv[2]), expected_user_id=int(sys.argv[3]),
          expected_digest=sys.argv[4]))
    PYTHON
    rendered, errors, status = Open3.capture3(
      {'TZ' => 'UTC'}, '/usr/bin/python3', '-c', script,
      Rails.root.join('tools').to_s, database,
      response.headers['X-Redmine-Python-My-Account-User-ID'],
      response.headers['X-Redmine-Python-My-Account-Digest']
    )
    assert status.success?, errors
    rendered.b
  end

  def with_changed_source_digest(relative_path)
    original = Digest::SHA256.method(:file)
    changed = Struct.new(:hexdigest).new('0' * 64)
    target = Rails.root.join(relative_path).to_s
    Digest::SHA256.define_singleton_method(:file) do |path|
      path.to_s == target ? changed : original.call(path)
    end
    yield
  ensure
    Digest::SHA256.define_singleton_method(:file, original) if original
  end

  test 'OAuth account approval matches exact Rails JSON without API key' do
    with_settings(rest_api_enabled: '1') do
      headers = oauth_headers
      get '/my/account.json', headers: headers
      assert_response :ok
      rails_body = response.body.b
      assert_equal 'application/json; charset=utf-8', response.headers['Content-Type']
      assert_equal 'max-age=0, private, must-revalidate', response.headers['Cache-Control']
      assert_equal %(W/"#{Digest::SHA256.hexdigest(rails_body)[0, 32]}"), response.headers['ETag']
      assert_not_includes rails_body, 'api_key'

      reset!
      get '/my/account.json', headers: headers.merge(OWNER_HEADER => OWNER_TOKEN)
      if ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
        assert_response :no_content
        assert_equal 'private, no-store', response.headers['Cache-Control']
        assert_equal 'approved', response.headers[OWNER_HEADER]
        assert_equal '2', response.headers['X-Redmine-Python-My-Account-User-ID']
        assert_equal rails_body, python_body_from_approval

        user = User.find(2)
        original_firstname = user.firstname
        original_last_login = user.last_login_on
        begin
          user.update_columns(firstname: 'A & < 海 😀', last_login_on: nil)
          reset!
          get '/my/account.json', headers: headers
          unicode_rails_body = response.body.b
          assert_response :ok
          assert_includes unicode_rails_body, '\\u0026'
          get '/my/account.json', headers: headers.merge(OWNER_HEADER => OWNER_TOKEN)
          assert_response :no_content
          assert_equal unicode_rails_body, python_body_from_approval
        ensure
          user.update_columns(firstname: original_firstname, last_login_on: original_last_login)
        end
      else
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
        assert_equal rails_body, response.body.b
      end
    end
  end

  test 'API key, unsupported requests and plugins stay on Rails' do
    with_settings(rest_api_enabled: '1') do
      headers = oauth_headers
      key = api_key_for_test_user
      get '/my/account.json', headers: {'X-Redmine-API-Key' => key, OWNER_HEADER => OWNER_TOKEN}
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]
      assert_equal key, ActiveSupport::JSON.decode(response.body).dig('user', 'api_key')

      get '/my/account.json?include=memberships', headers: headers.merge(OWNER_HEADER => OWNER_TOKEN)
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]
      get '/my/account.json', headers: headers.merge(OWNER_HEADER => OWNER_TOKEN, 'If-None-Match' => '"old"')
      assert_nil response.headers[OWNER_HEADER]
      Redmine::Plugin.stubs(:registered_plugins).returns({synthetic: Object.new})
      get '/my/account.json', headers: headers.merge(OWNER_HEADER => OWNER_TOKEN)
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]
    end
  end

  test 'changed controller source refuses approval' do
    with_settings(rest_api_enabled: '1') do
      headers = oauth_headers.merge(OWNER_HEADER => OWNER_TOKEN)
      with_changed_source_digest('app/controllers/my_controller.rb') do
        get '/my/account.json', headers: headers
      end
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]
    end
  end

  test 'changed custom values helper source refuses approval' do
    with_settings(rest_api_enabled: '1') do
      headers = oauth_headers.merge(OWNER_HEADER => OWNER_TOKEN)
      with_changed_source_digest('app/helpers/custom_fields_helper.rb') do
        get '/my/account.json', headers: headers
      end
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]
    end
  end

  test 'added request callback refuses approval and executes once' do
    callback = nil
    with_settings(rest_api_enabled: '1') do
      headers = oauth_headers.merge(OWNER_HEADER => OWNER_TOKEN)
      calls = 0
      callback = proc {calls += 1}
      MyController.set_callback(:process_action, :before, callback)
      get '/my/account.json', headers: headers
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]
      assert_equal 1, calls
    end
  ensure
    MyController.skip_callback(:process_action, :before, callback) if callback
  end
end
