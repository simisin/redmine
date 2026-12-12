# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'digest'
require 'open3'

class Redmine::ApiTest::PythonCustomFieldsIndexRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  OWNER_HEADER = 'X-Redmine-Python-Custom-Fields-Index-Preflight'
  OWNER_TOKEN = 'synthetic-custom-fields-index-owner-token-2026'
  PATH = '/custom_fields.json'
  BACKUP_TABLE = 'python_custom_fields_index_backup'

  def setup
    super
    @saved_env = %w[REDMINE_PYTHON_FRONT_CUSTOM_FIELDS_INDEX_OWNER REDMINE_PYTHON_FRONT_CUSTOM_FIELDS_INDEX_OWNER_TOKEN TZ].index_with {|key| ENV[key]}
    ENV['REDMINE_PYTHON_FRONT_CUSTOM_FIELDS_INDEX_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_CUSTOM_FIELDS_INDEX_OWNER_TOKEN'] = OWNER_TOKEN
    ENV['TZ'] = 'UTC'
    Redmine::PluginLoader.stubs(:directories).returns([])
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    @saved_settings = Setting.where(name: %w[rest_api_enabled login_required]).map(&:attributes)
    Setting.where(name: %w[rest_api_enabled login_required]).delete_all
    Setting.insert_all!([{name: 'rest_api_enabled', value: '1'}, {name: 'login_required', value: '0'}])
    User.current = nil
    @admin_token = Token.create!(user: User.find(1), action: 'api')
    @admin_token.update_column(:updated_on, Time.current)
  end

  def teardown
    @admin_token&.destroy!
    Setting.where(name: %w[rest_api_enabled login_required]).delete_all
    Setting.insert_all!(@saved_settings) if @saved_settings.present?
    @saved_env&.each {|key, value| value.nil? ? ENV.delete(key) : ENV[key] = value}
    User.current = nil
    super
  end

  test 'empty simple custom fields index approves administrator ownership' do
    require_sqlite_candidate
    with_simple_custom_fields(0) do
      assert_owned_parity
    end
  end

  test 'one Unicode simple custom field preserves Rails JSON bytes' do
    require_sqlite_candidate
    with_simple_custom_fields(1) do
      CustomField.where(id: 5001).update_all(
        name: '海 & <tag> "', description: "日本語\u2028説明", regexp: '.*',
        default_value: 'A & <B>', searchable: false, visible: false,
        editable: false, is_required: true, is_filter: false, multiple: false
      )
      assert_owned_parity
    end
  end

  test 'changed JSON escaping settings use actual Rails bytes' do
    require_sqlite_candidate
    with_simple_custom_fields(1) do
      CustomField.where(id: 5001).update_all(name: "A & <tag> \u2028")
      {'escape_html_entities_in_json' => '& <tag>',
       'escape_js_separators_in_json' => "\u2028"}.each do |setting, unescaped|
        original = ActiveSupport.public_send(setting)
        begin
          ActiveSupport.public_send("#{setting}=", false)
          get PATH, headers: owner_headers
          assert_response :ok
          assert_nil response.headers[OWNER_HEADER]
          assert_includes response.body, unescaped
        ensure
          ActiveSupport.public_send("#{setting}=", original)
        end
      end
    end
  end

  test 'changed builder and JSON dispatch use actual Rails rendering' do
    require_sqlite_candidate
    with_simple_custom_fields(1) do
      structure = Redmine::Views::Builders::Structure
      original_builder = structure.instance_method(:method_missing)
      begin
        structure.define_method(:method_missing) do |name, *args, &block|
          args[0] = 'Changed by builder' if name == :name
          original_builder.bind_call(self, name, *args, &block)
        end
        get PATH, headers: owner_headers
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
        assert_equal 'Changed by builder', response.parsed_body.fetch('custom_fields').first.fetch('name')
      ensure
        structure.define_method(:method_missing, original_builder)
      end

      original_json = Hash.instance_method(:to_json)
      begin
        Hash.define_method(:to_json) do |options = nil|
          if key?('custom_fields') || key?(:custom_fields)
            '{"changed":"hash"}'
          else
            original_json.bind_call(self, options)
          end
        end
        get PATH, headers: owner_headers
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
        assert_equal '{"changed":"hash"}', response.body
      ensure
        Hash.remove_method(:to_json)
      end
    end
  end

  test 'changed array builder and JSONP reader use Rails rendering' do
    require_sqlite_candidate
    with_simple_custom_fields(1) do
      structure = Redmine::Views::Builders::Structure
      original_array = structure.instance_method(:array)
      begin
        structure.define_method(:array) do |tag, options = {}, &block|
          original_array.bind_call(self, tag, options, &block)
          @struct.last[:changed] = 'array'
        end
        get PATH, headers: owner_headers
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
        assert_equal 'array', response.parsed_body.fetch('changed')
      ensure
        structure.define_method(:array, original_array)
      end

      builder = Redmine::Views::Builders::Json
      original_jsonp = builder.instance_method(:jsonp)
      begin
        builder.define_method(:jsonp) {'changed'}
        get PATH, headers: owner_headers
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
        assert response.body.start_with?('changed(')
        assert_equal 'application/javascript; charset=utf-8', response.headers['Content-Type']
      ensure
        builder.define_method(:jsonp, original_jsonp)
      end
    end
  end

  test 'route-specific selected encoder change stays on Rails' do
    require_sqlite_candidate
    with_simple_custom_fields(1) do
      encoder = ActiveSupport.json_encoder
      original = encoder.instance_method(:encode)
      begin
        encoder.define_method(:encode) do |value|
          if value.is_a?(Hash) && (value.key?('custom_fields') || value.key?(:custom_fields))
            '{"changed":"encoder"}'
          else
            original.bind_call(self, value)
          end
        end
        assert_equal '{"probe":"\u0026\u003c\u003e\u2028\u2029"}',
                     {'probe' => "&<>\u2028\u2029"}.to_json
        get PATH, headers: owner_headers
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
        assert_equal '{"changed":"encoder"}', response.body
      ensure
        encoder.define_method(:encode, original)
      end
    end
  end

  test 'cached encoder instance change stays on Rails' do
    require_sqlite_candidate
    with_simple_custom_fields(1) do
      cached = ActiveSupport::JSON::Encoding.instance_variable_get(:@encoder_without_options)
      original = cached.method(:encode)
      begin
        cached.define_singleton_method(:encode) do |value|
          if value.is_a?(Hash) && (value.key?('custom_fields') || value.key?(:custom_fields))
            '{"changed":"cached"}'
          else
            original.call(value)
          end
        end
        assert_equal '{"probe":"\u0026\u003c\u003e\u2028\u2029"}',
                     {'probe' => "&<>\u2028\u2029"}.to_json
        get PATH, headers: owner_headers
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
        assert_equal '{"changed":"cached"}', response.body
      ensure
        cached.singleton_class.remove_method(:encode)
      end
    end
  end

  test 'changed JSON coder state keeps Unicode output on Rails' do
    require_sqlite_candidate
    with_simple_custom_fields(1) do
      CustomField.where(id: 5001).update_all(name: '海')
      coder = ActiveSupport.json_encoder.const_get(:CODER, false)
      original = coder.instance_variable_get(:@state)
      begin
        coder.instance_variable_set(
          :@state, JSON::Ext::Generator::State.new(ascii_only: true, strict: true).freeze
        )
        get PATH, headers: owner_headers
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
        assert_includes response.body, '\\u6d77'
      ensure
        coder.instance_variable_set(:@state, original)
      end
    end
  end

  test 'changed frozen generator method keeps actual Rails output' do
    require_sqlite_candidate
    with_simple_custom_fields(1) do
      coder = ActiveSupport.json_encoder.const_get(:CODER, false)
      original_state = coder.instance_variable_get(:@state)
      replacement = JSON::Ext::Generator::State.new(original_state.to_h)
      original_generate = replacement.method(:generate)
      replacement.define_singleton_method(:generate) do |value, output = nil|
        json = original_generate.call(value, output)
        if value.is_a?(Hash) && (value.key?('custom_fields') || value.key?(:custom_fields))
          json.sub('"custom_fields":', '"changed":"generator","custom_fields":')
        else
          json
        end
      end
      begin
        coder.instance_variable_set(:@state, replacement.freeze)
        assert_equal '{"probe":"\u0026\u003c\u003e\u2028\u2029"}',
                     {'probe' => "&<>\u2028\u2029"}.to_json
        get PATH, headers: owner_headers
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
        assert_includes response.body, '"changed":"generator"'
      ensure
        coder.instance_variable_set(:@state, original_state)
      end
    end
  end

  test 'JSON 3 canonical generator option keeps changed bytes on Rails' do
    require_sqlite_candidate
    skip 'JSON 3.3.0 option is unavailable' unless Gem.loaded_specs['json'].version.to_s == '3.3.0'

    with_simple_custom_fields(1) do
      get PATH, headers: {'X-Redmine-API-Key' => @admin_token.value}
      assert_response :ok
      baseline = response.body
      coder = ActiveSupport.json_encoder.const_get(:CODER, false)
      original_state = coder.instance_variable_get(:@state)
      begin
        coder.instance_variable_set(
          :@state,
          JSON::Ext::Generator::State.new(original_state.to_h.merge(rfc8785: true)).freeze
        )
        get PATH, headers: owner_headers
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
        assert_not_equal baseline, response.body
      ensure
        coder.instance_variable_set(:@state, original_state)
      end
    end
  end

  test 'twenty five simple fields preserve the complete ordered collection' do
    require_sqlite_candidate
    with_simple_custom_fields(25) { assert_owned_parity }
  end

  test 'more than twenty five fields and other formats retain Rails response' do
    require_sqlite_candidate
    with_simple_custom_fields(26) do
      get PATH, headers: owner_headers
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]
    end
    with_simple_custom_fields(1) do
      CustomField.where(id: 5001).update_all(field_format: 'date')
      get PATH, headers: owner_headers
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]
    end
  end

  test 'role joins reject ownership while non-rendered custom values do not' do
    require_sqlite_candidate
    with_simple_custom_fields(1) do
      get PATH, headers: {'X-Redmine-API-Key' => @admin_token.value}
      assert_response :ok
      get PATH, headers: owner_headers
      assert_response :no_content
      assert_equal 'approved', response.headers[OWNER_HEADER]
      custom_value = {
        customized_type: 'User', customized_id: 2,
        custom_field_id: 5001, value: 'synthetic'
      }
      CustomValue.insert_all!([custom_value])
      get PATH, headers: owner_headers
      assert_response :no_content
      assert_equal 'approved', response.headers[OWNER_HEADER]
      ActiveRecord::Base.connection.execute(
        'INSERT INTO custom_fields_roles (custom_field_id, role_id) VALUES (5001, 1)'
      )
      get PATH, headers: owner_headers
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]
    ensure
      CustomValue.where(custom_field_id: 5001, customized_id: 2, value: 'synthetic').delete_all
      ActiveRecord::Base.connection.execute('DELETE FROM custom_fields_roles WHERE custom_field_id = 5001')
    end
  end

  test 'first use API token write stays on Rails before later ownership' do
    require_sqlite_candidate
    with_simple_custom_fields(1) do
      fresh = Token.create!(user: User.find(1), action: 'api')
      begin
        fresh.update_column(:updated_on, nil)
        get PATH, headers: owner_headers(fresh.value)
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
        get PATH, headers: owner_headers(fresh.value)
        assert_response :no_content
        assert_equal 'approved', response.headers[OWNER_HEADER]
      ensure
        fresh.destroy!
      end
    end
  end

  test 'authorization, plugin and unsupported requests keep Rails response' do
    member = Token.create!(user: User.find(2), action: 'api')
    begin
      get PATH, headers: owner_headers(member.value)
      assert_not_equal 204, response.status
      get PATH, headers: owner_headers('invalid')
      assert_not_equal 204, response.status
      get PATH, headers: owner_headers.merge('If-None-Match' => '"old"')
      assert_not_equal 204, response.status
      get PATH, headers: owner_headers.merge('Forwarded' => 'for=synthetic')
      assert_not_equal 204, response.status
      get "#{PATH}?include=roles", headers: owner_headers
      assert_not_equal 204, response.status
      Redmine::Plugin.stubs(:registered_plugins).returns({synthetic: Object.new})
      get PATH, headers: owner_headers
      assert_not_equal 204, response.status
    ensure
      member.destroy!
    end
  end

  test 'custom field format monkeypatch retains ordinary Rails rendering' do
    require_sqlite_candidate
    with_simple_custom_fields(1) do
      get PATH, headers: {'X-Redmine-API-Key' => @admin_token.value}
      assert_response :ok
      CustomField.any_instance.stubs(:possible_values_options).returns([['Synthetic', 'synthetic']])
      get PATH, headers: owner_headers
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]
      assert_equal [{'value' => 'synthetic', 'label' => 'Synthetic'}],
                   response.parsed_body.fetch('custom_fields').first.fetch('possible_values')
    end
  end

  test 'stale field approval rejects Python rendering and keeps Rails data current' do
    require_sqlite_candidate
    with_simple_custom_fields(1) do
      get PATH, headers: {'X-Redmine-API-Key' => @admin_token.value}
      assert_response :ok
      get PATH, headers: owner_headers
      assert_response :no_content
      ids = response.headers['X-Redmine-Python-Custom-Fields-Index-IDs']
      CustomField.where(id: 5001).update_all(name: 'Changed after approval')

      rendered, errors, status = python_custom_fields_process(ids)
      assert_not status.success?
      assert_empty rendered
      assert_includes errors, 'Custom field approval changed'

      get PATH, headers: {'X-Redmine-API-Key' => @admin_token.value}
      assert_response :ok
      assert_equal 'Changed after approval', response.parsed_body.fetch('custom_fields').first.fetch('name')
    end
  end

  test 'SQL write during authorization rejects ownership' do
    require_sqlite_candidate
    with_simple_custom_fields(1) do
      triggered = false
      subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
        next if triggered || !payload[:sql].to_s.match?(/\ASELECT\b/i) || !payload[:sql].to_s.include?('users')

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

  test 'non SQLite adapters keep ordinary Rails response' do
    skip 'SQLite ownership approval is tested separately' if ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    get PATH, headers: owner_headers
    assert_response :ok
    assert_nil response.headers[OWNER_HEADER]
  end

  private

  def require_sqlite_candidate
    skip 'Python custom fields ownership requires SQLite' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
  end

  def owner_headers(token = @admin_token.value)
    {'X-Redmine-API-Key' => token, OWNER_HEADER => OWNER_TOKEN}
  end

  def with_simple_custom_fields(count)
    connection = ActiveRecord::Base.connection
    connection.execute("CREATE TEMP TABLE #{BACKUP_TABLE} AS SELECT * FROM custom_fields")
    CustomField.unscoped.delete_all
    if count.positive?
      CustomField.insert_all!((1..count).map do |index|
        {id: 5000 + index, type: 'UserCustomField', name: "Simple #{index}",
         field_format: 'string'}
      end)
    end
    yield
  ensure
    if connection
      CustomField.unscoped.delete_all
      connection.execute("INSERT INTO custom_fields SELECT * FROM #{BACKUP_TABLE}")
      connection.execute("DROP TABLE #{BACKUP_TABLE}")
    end
  end

  def assert_owned_parity
    get PATH, headers: {'X-Redmine-API-Key' => @admin_token.value}
    assert_response :ok
    rails_body = response.body.b
    rails_headers = response.headers.slice('Content-Type', 'Content-Length', 'Cache-Control', 'ETag')
    get PATH, headers: owner_headers
    assert_response :no_content
    assert_equal 'approved', response.headers[OWNER_HEADER]
    assert_equal 'no-cache', response.headers['Cache-Control']
    assert_nil response.headers['ETag']
    assert_empty response.body
    ids = response.headers['X-Redmine-Python-Custom-Fields-Index-IDs']
    assert_equal rails_body, render_python_custom_fields(ids)
    assert_equal 'application/json; charset=utf-8', rails_headers['Content-Type']
    assert_equal 'max-age=0, private, must-revalidate', rails_headers['Cache-Control']
    assert_equal %(W/"#{Digest::SHA256.hexdigest(rails_body)[0, 32]}"), rails_headers['ETag']
    assert_equal rails_body.bytesize.to_s, rails_headers['Content-Length']
  end

  def render_python_custom_fields(ids)
    rendered, errors, status = python_custom_fields_process(ids)
    assert status.success?, errors
    rendered.b
  end

  def python_custom_fields_process(ids)
    database = File.expand_path(ActiveRecord::Base.connection_db_config.database, Rails.root)
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_custom_fields_route import custom_fields_index_json
      ids = () if not sys.argv[4] else tuple(int(value) for value in sys.argv[4].split(','))
      sys.stdout.buffer.write(custom_fields_index_json(
          Path(sys.argv[2]), int(sys.argv[3]), ids,
          int(sys.argv[5]), sys.argv[6]))
    PYTHON
    Open3.capture3(
      {'TZ' => 'UTC'}, '/usr/bin/python3', '-c', script,
      Rails.root.join('tools').to_s, database,
      response.headers['X-Redmine-Python-Custom-Fields-Index-Admin-ID'], ids,
      response.headers['X-Redmine-Python-Custom-Fields-Index-Count'],
      response.headers['X-Redmine-Python-Custom-Fields-Index-Digest']
    )
  end
end
