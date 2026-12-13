# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'
require 'pathname'

class Redmine::ApiTest::PythonAttachmentMetadataShadowTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  def setup
    super
    @saved_tz = ENV['TZ']
    ENV['TZ'] = 'UTC'
    set_fixtures_attachments_directory
    User.current = nil
  end

  def teardown
    @saved_tz.nil? ? ENV.delete('TZ') : ENV['TZ'] = @saved_tz
    User.current = nil
    set_tmp_attachments_directory
    super
  end

  test 'Rails authorized attachment JSON matches bounded Python metadata bytes' do
    unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
      skip 'The attachment shadow uses SQLite only'
    end
    with_settings(rest_api_enabled: '1', user_format: 'firstname_lastname') do
      get '/attachments/7.json', headers: credentials('jsmith')
      assert_response :ok
      assert_equal 'application/json', response.media_type
      assert_equal 7, response.parsed_body.fetch('attachment').fetch('id')
      assert_equal 'archive.zip', response.parsed_body.fetch('attachment').fetch('filename')
      body = response.body.b
      rendered, errors, status = shadow_process(body)
      assert status.success?, errors
      assert_equal body, rendered.b
    end
  end

  test 'Rails denies unauthenticated attachment metadata before any Python comparison' do
    with_settings(rest_api_enabled: '1', login_required: '1') do
      get '/attachments/7.json'
      assert_response :unauthorized
    end
  end

  private

  def shadow_process(body)
    database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
    database = Rails.root.join(database) unless database.absolute?
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_attachment_metadata_shadow import attachment_metadata_shadow_json
      sys.stdout.buffer.write(attachment_metadata_shadow_json(
          Path(sys.argv[2]), int(sys.argv[3]), sys.argv[4],
          sys.stdin.buffer.read(), user_format='firstname_lastname'))
    PYTHON
    Open3.capture3(
      {'TZ' => 'UTC', 'PYTHONUTF8' => '1', 'PYTHONDONTWRITEBYTECODE' => '1'},
      '/usr/bin/python3', '-I', '-S', '-c', script,
      Rails.root.join('tools').to_s, database.to_s, '7', request.base_url,
      stdin_data: body.dup.force_encoding(Encoding::UTF_8)
    )
  end
end
