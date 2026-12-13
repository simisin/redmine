# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'

class Redmine::ApiTest::PythonEnumerationsXmlOwnerTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  PUBLIC_HOST = 'www.example.com'
  ROUTES = [
    ['/enumerations/document_categories.xml', 'DOCUMENT_CATEGORIES_XML',
     'X-Redmine-Python-Document-Categories-Xml-Preflight',
     'synthetic-category-xml-token-only-001'],
    ['/enumerations/time_entry_activities.xml', 'TIME_ENTRY_ACTIVITIES_XML',
     'X-Redmine-Python-Time-Entry-Activities-Xml-Preflight',
     'synthetic-activity-xml-token-only-002']
  ].freeze

  def setup
    super
    @saved_env = {}
    ROUTES.each do |_, name, _, token|
      {
        "REDMINE_PYTHON_FRONT_#{name}_OWNER" => '1',
        "REDMINE_PYTHON_FRONT_#{name}_OWNER_TOKEN" => token,
        "REDMINE_PYTHON_FRONT_#{name}_PUBLIC_HOST" => PUBLIC_HOST
      }.each do |key, value|
        @saved_env[key] = ENV[key]
        ENV[key] = value
      end
    end
    @saved_env['TZ'] = ENV['TZ']
    ENV['TZ'] = 'UTC'
    @previous_login_required = Setting.login_required
    @previous_rest_api_enabled = Setting.rest_api_enabled
    Setting.login_required = '0'
    Setting.rest_api_enabled = '1'
    @saved_activity_custom_fields = TimeEntryActivityCustomField.all.map(&:attributes)
    TimeEntryActivityCustomField.delete_all
    User.anonymous
    DocumentCategory.shared.sorted.to_a
    TimeEntryActivity.shared.sorted.to_a
    User.current = nil
  end

  def teardown
    if @saved_activity_custom_fields
      TimeEntryActivityCustomField.delete_all
      TimeEntryActivityCustomField.insert_all!(@saved_activity_custom_fields) if @saved_activity_custom_fields.any?
    end
    Setting.login_required = @previous_login_required
    Setting.rest_api_enabled = @previous_rest_api_enabled
    @saved_env&.each {|key, value| value.nil? ? ENV.delete(key) : ENV[key] = value}
    User.current = nil
    super
  end

  test 'both XML lists approve twice without changing Rails state' do
    require_sqlite_candidate
    ROUTES.each do |path, _, marker, token|
      get path, :headers => front_headers
      assert_response :success
      native = response.body.b
      observer = SQLite3::Database.new(ActiveRecord::Base.connection_db_config.database)
      before = observer.get_first_value('PRAGMA data_version')
      2.times do
        get path, :headers => front_headers.merge(marker => token)
        assert_response :no_content
        assert_equal 'approved', response.headers[marker]
        assert_equal 'private, no-store', response.headers['Cache-Control']
        assert_nil response.headers['Set-Cookie']
        assert_empty response.body
      end
      assert_equal before, observer.get_first_value('PRAGMA data_version')
      assert native.start_with?('<?xml version="1.0" encoding="UTF-8"?>')
    ensure
      observer&.close
    end
  end

  test 'typed approval digest matches six pinned vectors' do
    name = '日本語 & <Ready>'
    category = ['document-category-xml-v1', 1, 'login_required=0', 'rest_api_enabled=1',
                'document_categories', 'document_category']
    activity = ['time-entry-activity-xml-v1', 1, 'login_required=0', 'rest_api_enabled=1',
                'time_entry_activities', 'time_entry_activity']
    vectors = [
      [category + [0, 0], '17cbf92d38d9a69d2e5fa3a67ce4e8ec162e152a895d0e8b144e9dc1f3548ceb'],
      [activity + [0, 0], '9d7992c0a7eb23b0c2e3c72668912dc751aa36d710f8f3ade06dcd72d9c1b105'],
      [category + [1, 0, 11, 3, 'DocumentCategory', nil, nil, name, true, false, 0],
       'd6f462383e26fa8df4fe9350236368732ce261408cedf492d4265b74db5f57a8'],
      [activity + [1, 0, 21, 4, 'TimeEntryActivity', nil, nil, name, false, true, 0],
       '519d8faac0a87b52aa968c4af70e8a9a70f8098f8ccd0ab7c3e326af9c55bb28'],
      [activity + [1, 0, 21, 4, 'TimeEntryActivity', nil, 19, name, false, true, 0],
       '9163972b8043a5d22d072f28fa2361d7d8f2eb13c93508ad176ce36f709df84b'],
      [activity + [1, 0, 21, 4, 'TimeEntryActivity', nil, nil, name, true, true, 0],
       '55404fc8f0c2f7f40f7f9dc2618d740a294a9d03daf81b744197f1cd4482690e']
    ]
    controller = EnumerationsController.new
    vectors.each do |values, expected|
      assert_equal expected, controller.send(:python_enumeration_xml_digest, values)
    end
  end

  private

  def front_headers
    {
      'Host' => PUBLIC_HOST,
      'Accept-Encoding' => 'identity',
      'X-Forwarded-Proto' => 'https',
      'X-Forwarded-Host' => PUBLIC_HOST,
      'X-Forwarded-Port' => '443',
      'X-Forwarded-For' => '127.0.0.1'
    }
  end

  def require_sqlite_candidate
    skip 'The XML owner supports SQLite only' unless
      ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
  end
end
