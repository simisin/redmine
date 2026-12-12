# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'digest'
require 'open3'

class Redmine::ApiTest::PythonUsersIndexRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  OWNER_HEADER = 'X-Redmine-Python-Users-Index-Preflight'
  OWNER_TOKEN = 'synthetic-users-index-owner-token-for-tests'
  PATH = '/users.json'

  def setup
    super
    @saved_env = %w[REDMINE_PYTHON_FRONT_USERS_INDEX_OWNER REDMINE_PYTHON_FRONT_USERS_INDEX_OWNER_TOKEN TZ].index_with {|key| ENV[key]}
    ENV['REDMINE_PYTHON_FRONT_USERS_INDEX_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_USERS_INDEX_OWNER_TOKEN'] = OWNER_TOKEN
    ENV['TZ'] = 'UTC'
    Redmine::PluginLoader.stubs(:directories).returns([])
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    User.current = nil
  end

  def teardown
    @saved_env&.each {|key, value| value.nil? ? ENV.delete(key) : ENV[key] = value}
    User.current = nil
    super
  end

  def require_sqlite_candidate
    skip 'SQLite ownership approval is tested separately' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
  end

  def with_candidate_data(user_count, &)
    saved_fields = UserCustomField.all.map(&:attributes)
    UserCustomField.delete_all
    original_active_ids = User.where(type: 'User', status: Principal::STATUS_ACTIVE).pluck(:id)
    admin_id = User.where(type: 'User', admin: true, status: Principal::STATUS_ACTIVE).minimum(:id)
    synthetic_ids = []
    if user_count < original_active_ids.length
      User.where(id: original_active_ids - [admin_id]).update_all(status: Principal::STATUS_LOCKED)
    elsif user_count > original_active_ids.length
      source_user = User.find(original_active_ids.detect {|id| id != admin_id})
      source_email = source_user.email_address
      (user_count - original_active_ids.length).times do |index|
        login = "python_users_index_#{index}"
        attrs = source_user.attributes.except('id').merge(
          'login' => login, 'firstname' => 'Synthetic', 'lastname' => "User #{index}",
          'admin' => false, 'status' => Principal::STATUS_ACTIVE
        )
        User.insert_all!([attrs])
        user_id = User.find_by!(login: login).id
        synthetic_ids << user_id
        email = source_email.attributes.except('id').merge(
          'user_id' => user_id, 'address' => "python-users-index-#{index}@example.test",
          'is_default' => true
        )
        EmailAddress.insert_all!([email])
      end
    end
    with_settings(rest_api_enabled: '1', gravatar_enabled: '0', &)
  ensure
    EmailAddress.where(user_id: synthetic_ids).delete_all if synthetic_ids
    User.where(id: synthetic_ids).delete_all if synthetic_ids
    User.where(id: original_active_ids).update_all(status: Principal::STATUS_ACTIVE) if original_active_ids
    CustomField.insert_all!(saved_fields) if saved_fields.present?
  end

  def with_admin_token
    token = Token.create!(user: User.find(1), action: 'api')
    token.update_column(:updated_on, Time.current)
    yield token
  ensure
    token&.destroy!
  end

  def owner_headers(token)
    {'X-Redmine-API-Key' => token.value, OWNER_HEADER => OWNER_TOKEN}
  end

  def python_process_from_approval(approval=response.headers)
    database = File.expand_path(ActiveRecord::Base.connection_db_config.database, Rails.root)
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_users_index_route import users_index_json
      ids = tuple(int(value) for value in sys.argv[4].split(','))
      sys.stdout.buffer.write(users_index_json(
          Path(sys.argv[2]), int(sys.argv[3]), ids,
          int(sys.argv[5]), int(sys.argv[6]), int(sys.argv[7]), sys.argv[8]
      ))
    PYTHON
    rendered, errors, status = Open3.capture3(
      {'TZ' => 'UTC'}, '/usr/bin/python3', '-c', script,
      Rails.root.join('tools').to_s, database,
      approval['X-Redmine-Python-Users-Index-Admin-ID'],
      approval['X-Redmine-Python-Users-Index-IDs'],
      approval['X-Redmine-Python-Users-Index-Count'],
      approval['X-Redmine-Python-Users-Index-Offset'],
      approval['X-Redmine-Python-Users-Index-Limit'],
      approval['X-Redmine-Python-Users-Index-Digest']
    )
    [rendered.b, errors, status]
  end

  def python_body_from_approval
    rendered, errors, status = python_process_from_approval
    assert status.success?, errors
    rendered
  end

  def assert_owned_parity(token, expected_count)
    get PATH, headers: {'X-Redmine-API-Key' => token.value}
    assert_response :ok
    rails_body = response.body.b
    assert_equal expected_count, response.parsed_body.fetch('total_count')
    assert_equal 'max-age=0, private, must-revalidate', response.headers['Cache-Control']
    assert_equal %(W/"#{Digest::SHA256.hexdigest(rails_body)[0, 32]}"), response.headers['ETag']

    get PATH, headers: owner_headers(token)
    assert_response :no_content
    assert_equal 'approved', response.headers[OWNER_HEADER]
    assert_equal expected_count.to_s, response.headers['X-Redmine-Python-Users-Index-Count']
    assert_equal '0', response.headers['X-Redmine-Python-Users-Index-Offset']
    assert_equal '25', response.headers['X-Redmine-Python-Users-Index-Limit']
    assert_equal 'no-cache', response.headers['Cache-Control']
    assert_nil response.headers['ETag']
    assert_equal rails_body, python_body_from_approval
  end

  test 'single active administrator has exact Python JSON' do
    require_sqlite_candidate
    with_candidate_data(1) do
      with_admin_token {|token| assert_owned_parity(token, 1)}
    end
  end

  test 'twenty five active users have exact Python JSON' do
    require_sqlite_candidate
    with_candidate_data(25) do
      with_admin_token {|token| assert_owned_parity(token, 25)}
    end
  end

  test 'changed JSON escaping settings keep actual Rails user bytes' do
    require_sqlite_candidate
    with_candidate_data(1) do
      with_admin_token do |token|
        admin = User.find(1)
        firstname = admin.firstname
        begin
          admin.update_column(:firstname, "A & <tag> \u2028")
          {'escape_html_entities_in_json' => '& <tag>',
           'escape_js_separators_in_json' => "\u2028"}.each do |setting, unescaped|
            original = ActiveSupport.public_send(setting)
            begin
              ActiveSupport.public_send("#{setting}=", false)
              get PATH, headers: owner_headers(token)
              assert_response :ok
              assert_nil response.headers[OWNER_HEADER]
              assert_includes response.body, unescaped
            ensure
              ActiveSupport.public_send("#{setting}=", original)
            end
          end
        ensure
          admin.update_column(:firstname, firstname)
        end
      end
    end
  end

  test 'synthetic JSON encoder keeps users index on Rails' do
    require_sqlite_candidate
    with_candidate_data(1) do
      with_admin_token do |token|
        original = ActiveSupport.json_encoder
        synthetic = Class.new do
          def initialize(options = nil)
            @options = options
          end

          def encode(value)
            if value.is_a?(Hash) && (value.key?('users') || value.key?(:users))
              '{"changed":"synthetic"}'
            else
              ActiveSupport::JSON::Encoding::JSONGemCoderEncoder.new.encode(value)
            end
          end
        end
        begin
          ActiveSupport.json_encoder = synthetic
          get PATH, headers: owner_headers(token)
          assert_response :ok
          assert_nil response.headers[OWNER_HEADER]
          assert_equal '{"changed":"synthetic"}', response.body
        ensure
          ActiveSupport.json_encoder = original
        end
      end
    end
  end

  test 'changed include helper retains rendered authentication source' do
    require_sqlite_candidate
    with_candidate_data(1) do
      with_admin_token do |token|
        admin = User.find(1)
        old_source = admin.auth_source_id
        helper = ApplicationHelper
        original = helper.instance_method(:include_in_api_response?)
        begin
          admin.update_column(:auth_source_id, AuthSource.first.id)
          helper.define_method(:include_in_api_response?) do |name|
            name == 'auth_source' || original.bind_call(self, name)
          end
          get PATH, headers: owner_headers(token)
          assert_response :ok
          assert_nil response.headers[OWNER_HEADER]
          assert_equal AuthSource.first.id,
                       response.parsed_body.fetch('users').first.fetch('auth_source').fetch('id')
        ensure
          helper.define_method(:include_in_api_response?, original)
          admin.update_column(:auth_source_id, old_source)
        end
      end
    end
  end

  test 'route-specific selected encoder change keeps users index on Rails' do
    require_sqlite_candidate
    with_candidate_data(1) do
      with_admin_token do |token|
        encoder = ActiveSupport.json_encoder
        original = encoder.instance_method(:encode)
        begin
          encoder.define_method(:encode) do |value|
            if value.is_a?(Hash) && (value.key?('users') || value.key?(:users))
              '{"changed":"encoder"}'
            else
              original.bind_call(self, value)
            end
          end
          assert_equal '{"probe":"\u0026\u003c\u003e\u2028\u2029"}',
                       {'probe' => "&<>\u2028\u2029"}.to_json
          get PATH, headers: owner_headers(token)
          assert_response :ok
          assert_nil response.headers[OWNER_HEADER]
          assert_equal '{"changed":"encoder"}', response.body
        ensure
          encoder.define_method(:encode, original)
        end
      end
    end
  end

  test 'overlong collection keeps Rails response' do
    require_sqlite_candidate
    with_candidate_data(26) do
      with_admin_token do |token|
        get PATH, headers: owner_headers(token)
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
      end
    end
  end

  test 'first API key use stays on Rails before later approval' do
    require_sqlite_candidate
    with_candidate_data(1) do
      with_admin_token do |token|
        token.update_column(:updated_on, nil)
        get PATH, headers: owner_headers(token)
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
        get PATH, headers: owner_headers(token)
        assert_response :no_content
        assert_equal 'approved', response.headers[OWNER_HEADER]
      end
    end
  end

  test 'unsupported request metadata and query parameters stay on Rails' do
    require_sqlite_candidate
    with_candidate_data(1) do
      with_admin_token do |token|
        {'X-Redmine-Nometa' => '1', 'If-None-Match' => '"old"',
         'Forwarded' => 'for=synthetic', 'Cookie' => 'sid=synthetic'}.each do |name, value|
          get PATH, headers: owner_headers(token).merge(name => value)
          assert_not_equal 204, response.status
          assert_nil response.headers[OWNER_HEADER]
        end
        get "#{PATH}?limit=1", headers: owner_headers(token)
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
        Redmine::Plugin.stubs(:registered_plugins).returns({synthetic: Object.new})
        get PATH, headers: owner_headers(token)
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
      end
    end
  end

  test 'changed user mail method retains ordinary Rails rendering' do
    require_sqlite_candidate
    with_candidate_data(1) do
      with_admin_token do |token|
        User.any_instance.stubs(:mail).returns('monkeypatched@example.test')
        get PATH, headers: owner_headers(token)
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
        assert_equal 'monkeypatched@example.test', response.parsed_body.fetch('users').first.fetch('mail')
      end
    end
  end

  test 'changed visible custom values retain ordinary Rails rendering' do
    require_sqlite_candidate
    with_candidate_data(1) do
      with_admin_token do |token|
        field = stub(name: 'Synthetic field', multiple?: false)
        custom_value = stub(custom_field_id: 5001, custom_field: field, value: 'synthetic value')
        User.any_instance.stubs(:visible_custom_field_values).returns([custom_value])
        get PATH, headers: owner_headers(token)
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
        rendered = response.parsed_body.fetch('users').first.fetch('custom_fields')
        assert_equal [{'id' => 5001, 'name' => 'Synthetic field', 'value' => 'synthetic value'}], rendered
      end
    end
  end

  test 'non administrator and invalid API keys retain Rails authorization' do
    require_sqlite_candidate
    with_candidate_data(2) do
      member = Token.create!(user: User.find(2), action: 'api')
      begin
        member.update_column(:updated_on, Time.current)
        get PATH, headers: owner_headers(member)
        assert_not_equal 204, response.status
        assert_nil response.headers[OWNER_HEADER]
        get PATH, headers: {'X-Redmine-API-Key' => 'invalid', OWNER_HEADER => OWNER_TOKEN}
        assert_not_equal 204, response.status
        assert_nil response.headers[OWNER_HEADER]
      ensure
        member.destroy!
      end
    end
  end

  test 'missing default email and changed Gravatar policy retain Rails' do
    require_sqlite_candidate
    with_candidate_data(1) do
      with_admin_token do |token|
        address = User.find(1).email_address
        begin
          address.update_column(:is_default, false)
          get PATH, headers: owner_headers(token)
          assert_response :ok
          assert_nil response.headers[OWNER_HEADER]
        ensure
          address.update_column(:is_default, true)
        end
        with_settings(gravatar_enabled: '1') do
          get PATH, headers: owner_headers(token)
          assert_response :ok
          assert_nil response.headers[OWNER_HEADER]
        end
      end
    end
  end

  test 'user custom field definition retains ordinary Rails response' do
    require_sqlite_candidate
    field = UserCustomField.first&.attributes
    skip 'No UserCustomField fixture is available' unless field

    with_candidate_data(1) do
      with_admin_token do |token|
        CustomField.insert_all!([field])
        get PATH, headers: owner_headers(token)
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
      ensure
        UserCustomField.delete_all
      end
    end
  end

  test 'changed email after approval rejects the Python snapshot' do
    require_sqlite_candidate
    with_candidate_data(1) do
      with_admin_token do |token|
        get PATH, headers: {'X-Redmine-API-Key' => token.value}
        assert_response :ok
        get PATH, headers: owner_headers(token)
        assert_response :no_content
        approval = %w[
          X-Redmine-Python-Users-Index-Admin-ID X-Redmine-Python-Users-Index-IDs
          X-Redmine-Python-Users-Index-Count X-Redmine-Python-Users-Index-Offset
          X-Redmine-Python-Users-Index-Limit X-Redmine-Python-Users-Index-Digest
        ].index_with {|name| response.headers[name]}
        address = User.find(1).email_address
        old_address = address.address
        begin
          address.update_column(:address, 'changed-after-approval@example.test')
          rendered, errors, status = python_process_from_approval(approval)
          assert_not status.success?
          assert_empty rendered
          assert_includes errors, 'approval changed'
          get PATH, headers: {'X-Redmine-API-Key' => token.value}
          assert_equal 'changed-after-approval@example.test', response.parsed_body.fetch('users').first.fetch('mail')
        ensure
          address.update_column(:address, old_address)
        end
      end
    end
  end

  test 'SQL write during authentication rejects ownership' do
    require_sqlite_candidate
    with_candidate_data(1) do
      with_admin_token do |token|
        triggered = false
        subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
          next if triggered || !payload[:sql].to_s.match?(/\ASELECT\b/i) || !payload[:sql].to_s.include?('users')

          triggered = true
          User.where(id: 1).update_all('updated_on = updated_on')
        end
        begin
          get PATH, headers: owner_headers(token)
          assert triggered
          assert_response :ok
          assert_nil response.headers[OWNER_HEADER]
        ensure
          ActiveSupport::Notifications.unsubscribe(subscriber)
        end
      end
    end
  end

  test 'other adapters keep ordinary Rails response' do
    skip 'SQLite ownership approval is tested separately' if ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    with_admin_token do |token|
      get PATH, headers: owner_headers(token)
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]
    end
  end
end
