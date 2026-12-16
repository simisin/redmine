# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'

class Redmine::ApiTest::PythonCoreTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  CATALOG = %w[
    /issue_statuses /trackers /enumerations/issue_priorities
    /enumerations/document_categories /enumerations/time_entry_activities
  ].freeze

  def setup
    super
    skip 'Native catalog currently uses SQLite' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    @previous_login = Setting.login_required
    Setting.login_required = '0'
    User.anonymous
  end

  def teardown
    Setting.login_required = @previous_login if @previous_login
    super
  end

  test 'standalone Python matches Rails for all public catalog representations' do
    paths = CATALOG.product(%w[json xml]).map {|name, format| "#{name}.#{format}"}
    assert_catalog_parity(paths)
  end

  test 'custom fields, disabled fields and tracker descriptions match Rails' do
    tracker = Tracker.first
    original = tracker.attributes.slice('name', 'description', 'fields_bits')
    tracker.update_columns(:name => '日本語 <B>', :description => "A & \"B\" \u2028", :fields_bits => 5)
    activity = TimeEntryActivity.shared.first
    field = TimeEntryActivityCustomField.generate!(:field_format => 'list', :multiple => true,
                                                    :possible_values => %w[Monday Tuesday])
    hidden = TimeEntryActivityCustomField.generate!(:visible => false, :field_format => 'string')
    %w[Monday Tuesday].each do |day|
      CustomValue.create!(:customized => activity, :custom_field => field, :value => day)
    end
    CustomValue.create!(:customized => activity, :custom_field => hidden, :value => 'hidden item')
    get '/enumerations/time_entry_activities.json'
    entry = response.parsed_body.fetch('time_entry_activities').find {|item| item['id'] == activity.id}
    visible = entry.fetch('custom_fields').index_by {|item| item.fetch('id')}
    assert_equal %w[Monday Tuesday], visible.fetch(field.id).fetch('value')
    assert_not visible.key?(hidden.id)
    assert_catalog_parity(%w[/trackers.json /trackers.xml /enumerations/time_entry_activities.json
                             /enumerations/time_entry_activities.xml])
  ensure
    tracker.update_columns(original) if original
    [field, hidden].compact.each(&:destroy!)
  end

  test 'anonymous catalog access follows the current login requirement' do
    Setting.login_required = '1'
    get '/trackers.json'
    assert_response :unauthorized
    result = native_responses(['/trackers.json']).first
    assert_equal 401, result['status']
    assert_equal response.headers['WWW-Authenticate'], result['headers']['www-authenticate']
    assert_empty result['body']
  end

  private

  def assert_catalog_parity(paths)
    results = native_responses(paths)
    assert_equal paths.size, results.size
    paths.zip(results).each do |path, result|
      get path
      assert_response :success
      assert_equal 200, result['status'], path
      assert_equal response.body.b, result['body'].b, path
      %w[Content-Type Cache-Control ETag].each do |name|
        assert_equal response.headers[name], result['headers'][name.downcase], "#{path} #{name}"
      end
      assert_equal response.body.bytesize.to_s, result['headers']['content-length']
      assert_not_includes result['body'], 'hidden item'
    end
  end

  def native_responses(paths)
    database = Rails.root.join(ActiveRecord::Base.connection_db_config.database)
    script = <<~PYTHON
      import asyncio, json, sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_core import PythonCore

      async def run():
          app = PythonCore(Path(sys.argv[2]), "www.example.com")
          output = []
          for path in sys.argv[3:]:
              messages = []
              async def receive():
                  return {"type": "http.request"}
              async def send(event):
                  messages.append(event)
              await app({"type": "http", "path": path, "raw_path": path.encode(),
                         "method": "GET", "headers": [(b"host", b"www.example.com")]}, receive, send)
              start, response = messages
              output.append(dict(status=start["status"], body=response["body"].decode(),
                                 headers={k.decode(): v.decode() for k, v in start["headers"]}))
          print(json.dumps(output))

      asyncio.run(run())
    PYTHON
    output, error, status = Open3.capture3(
      'python3', '-I', '-S', '-B', '-c', script, Rails.root.join('tools').to_s, database.to_s, *paths
    )
    assert status.success?, error.lines.last
    JSON.parse(output)
  end
end
