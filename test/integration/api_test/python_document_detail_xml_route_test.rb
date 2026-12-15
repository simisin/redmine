# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'

class Redmine::ApiTest::PythonDocumentDetailXmlRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  OWNER_HEADER = 'X-Redmine-Python-Document-Detail-Xml-Preflight'
  OWNER_TOKEN = 'synthetic-document-detail-xml-token-2026'
  PUBLIC_HOST = 'redmine.example.test'

  def setup
    super
    keys = %w[REDMINE_PYTHON_FRONT_DOCUMENT_DETAIL_XML_OWNER
              REDMINE_PYTHON_FRONT_DOCUMENT_DETAIL_XML_OWNER_TOKEN
              REDMINE_PYTHON_FRONT_DOCUMENT_DETAIL_XML_PUBLIC_HOST TZ]
    @saved_env = keys.index_with {|key| ENV[key]}
    ENV['REDMINE_PYTHON_FRONT_DOCUMENT_DETAIL_XML_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_DOCUMENT_DETAIL_XML_OWNER_TOKEN'] = OWNER_TOKEN
    ENV['REDMINE_PYTHON_FRONT_DOCUMENT_DETAIL_XML_PUBLIC_HOST'] = PUBLIC_HOST
    ENV['TZ'] = 'UTC'
    User.current = nil
    Redmine::PluginLoader.stubs(:directories).returns([])
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    Redmine::Hook.stubs(:listeners).returns([])
    @admin = User.find(1)
    @token_id = Token.maximum(:id).to_i + 1_000_000
    Token.insert_all!([{
                        id: @token_id, user_id: @admin.id, action: 'api', value: 'a' * 40,
      created_on: Time.now.utc, updated_on: Time.now.utc
                      }])
    @document_id = Document.maximum(:id).to_i + 1_000_000
    Document.insert_all!([{
                           id: @document_id, project_id: 1, category_id: 1,
      title: 'Document & < 海', description: nil, created_on: Time.utc(2020, 1, 1)
                         }])
    @attachment_ids = []
    @extra_token_ids = []
  end

  def teardown
    Attachment.where(:id => @attachment_ids).delete_all if @attachment_ids
    Document.where(:id => @document_id).delete_all if @document_id
    Token.where(:id => @extra_token_ids).delete_all if @extra_token_ids
    Token.where(:id => @token_id).delete_all if @token_id
    @saved_env&.each {|key, value| value.nil? ? ENV.delete(key) : ENV[key] = value}
    User.current = nil
    super
  end

  def route
    "/documents/#{@document_id}.xml"
  end

  def rack_request(path = route, marked: true, extra_headers: {})
    User.current = nil
    env = Rack::MockRequest.env_for("https://#{PUBLIC_HOST}#{path}", :method => 'GET')
    env.delete('HTTP_COOKIE')
    headers = {
      'Accept-Encoding' => 'identity', 'Host' => PUBLIC_HOST,
      'X-Redmine-API-Key' => 'a' * 40,
      'X-Forwarded-For' => '127.0.0.1', 'X-Forwarded-Host' => PUBLIC_HOST,
      'X-Forwarded-Port' => '443', 'X-Forwarded-Proto' => 'https'
    }
    headers[OWNER_HEADER] = OWNER_TOKEN if marked
    headers.merge!(extra_headers)
    headers.each do |name, value|
      env["HTTP_#{name.upcase.tr('-', '_')}"] = value unless name == 'Host'
    end
    env['HTTP_HOST'] = headers['Host']
    status, response_headers, chunks = Rails.application.call(env)
    body = +''
    chunks.each {|chunk| body << chunk}
    chunks.close if chunks.respond_to?(:close)
    [status, response_headers, body.b]
  end

  def header(headers, name)
    headers.find {|key, _value| key.casecmp?(name)}&.last
  end

  def add_attachment(created_on)
    id = Attachment.maximum(:id).to_i + 1_000_000
    Attachment.insert_all!([{
                             id: id, container_type: 'Document', container_id: @document_id,
      filename: "document_#{id}.txt", disk_filename: '', filesize: 1,
      content_type: 'text/plain', digest: 'a' * 32,
      downloads: 0, author_id: @admin.id, created_on: created_on
                           }])
    @attachment_ids << id
    id
  end

  def python_body_from_approval(headers)
    database = File.expand_path(ActiveRecord::Base.connection_db_config.database, Rails.root)
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_document_detail_xml_route import document_detail_xml
      sys.stdout.buffer.write(document_detail_xml(
          Path(sys.argv[2]), document_id=int(sys.argv[3]),
          project_id=int(sys.argv[4]), category_id=int(sys.argv[5]),
          admin_id=int(sys.argv[6]), expected_digest=sys.argv[7]))
    PYTHON
    rendered, errors, status = Open3.capture3(
      {'TZ' => 'UTC'}, '/usr/bin/python3', '-I', '-S', '-c', script,
      Rails.root.join('tools').to_s, database,
      header(headers, 'X-Redmine-Python-Document-Detail-Xml-Document-ID'),
      header(headers, 'X-Redmine-Python-Document-Detail-Xml-Project-ID'),
      header(headers, 'X-Redmine-Python-Document-Detail-Xml-Category-ID'),
      header(headers, 'X-Redmine-Python-Document-Detail-Xml-Admin-ID'),
      header(headers, 'X-Redmine-Python-Document-Detail-Xml-Digest')
    )
    assert status.success?, errors
    rendered.b
  end

  def assert_owned_parity
    native_status, _native_headers, native = rack_request(marked: false)
    assert_equal 200, native_status
    status, headers, body = rack_request
    assert_equal 204, status
    assert_equal 'approved', header(headers, OWNER_HEADER)
    assert_equal 'private, no-store', header(headers, 'Cache-Control')
    assert_empty body
    assert_equal native, python_body_from_approval(headers)
  end

  test 'document detail XML matches native bytes with attachment ties' do
    skip 'The Document detail XML owner supports SQLite only' unless
      ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    with_settings(:rest_api_enabled => '1') do
      assert_owned_parity
      now = Time.utc(2021, 2, 3)
      add_attachment(now)
      add_attachment(now)
      assert_owned_parity
      6.times {|index| add_attachment(now + index + 1)}
      assert_owned_parity
      add_attachment(now + 10)
      _status, headers, = rack_request
      assert_nil header(headers, OWNER_HEADER)
    end
  end

  test 'alternate credentials encodings and unsupported data remain on Rails' do
    with_settings(:rest_api_enabled => '1') do
      [{'Authorization' => 'Basic synthetic'},
       {'Authorization' => 'Bearer synthetic'},
       {'Proxy-Authorization' => 'Basic synthetic'},
       {'X-Redmine-Switch-User' => 'admin'},
       {'X-Auth-Request-User' => 'admin'},
       {'X-API-Key' => 'synthetic'},
       {'Accept-Encoding' => 'gzip'},
       {'Accept-Encoding' => 'Identity'},
       {'X-Redmine-API-Key' => 'A' * 40},
       {'X-Redmine-API-Key' => 'a' * 39},
       {'X-Redmine-Nometa' => ''},
       {'Cookie' => ''},
       {'If-None-Match' => '"synthetic"'}].each do |extra|
        _status, headers, = rack_request(route, extra_headers: extra)
        assert_nil header(headers, OWNER_HEADER)
      end
      _status, headers, = rack_request("#{route}?key=synthetic")
      assert_nil header(headers, OWNER_HEADER)
      Document.where(:id => @document_id).update_all(:title => "invalid\u0001title")
      _status, headers, = rack_request
      assert_nil header(headers, OWNER_HEADER)
    end
  end

  test 'plugin and first-use API token write remain on Rails' do
    with_settings(:rest_api_enabled => '1') do
      Redmine::PluginLoader.stubs(:directories).returns(['synthetic-plugin'])
      _status, headers, = rack_request
      assert_nil header(headers, OWNER_HEADER)
      Redmine::PluginLoader.stubs(:directories).returns([])
      Token.where(:id => @token_id).update_all(:updated_on => nil)
      _status, headers, = rack_request
      assert_nil header(headers, OWNER_HEADER)
    end
  end

  test 'current source guard and non-SQLite fallback are explicit' do
    with_settings(:rest_api_enabled => '1') do
      native_status, = rack_request(marked: false)
      assert_equal 200, native_status
      _status, headers, = rack_request
      if ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
        assert_equal 'approved', header(headers, OWNER_HEADER)
      else
        assert_nil header(headers, OWNER_HEADER)
      end
    end
  end

  test 'source pin drift cannot produce a private approval' do
    skip 'The Document detail XML owner supports SQLite only' unless
      ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    with_settings(:rest_api_enabled => '1') do
      Digest::SHA256.stubs(:file).returns(Struct.new(:hexdigest).new('0' * 64))
      _status, headers, = rack_request
      assert_nil header(headers, OWNER_HEADER)
    end
  end

  test 'nonadmin key and private project use ordinary Rails authorization' do
    with_settings(:rest_api_enabled => '1') do
      non_admin = User.find(2)
      assert non_admin.active?
      assert_equal false, non_admin.admin?
      extra_id = Token.maximum(:id).to_i + 1_000_001
      Token.insert_all!([{
                          id: extra_id, user_id: non_admin.id, action: 'api',
        value: 'b' * 40, created_on: Time.now.utc, updated_on: Time.now.utc
                        }])
      @extra_token_ids << extra_id
      status, headers, = rack_request(extra_headers: {'X-Redmine-API-Key' => 'b' * 40})
      assert_not_equal 204, status
      assert_nil header(headers, OWNER_HEADER)

      Project.where(:id => 1).update_all(:is_public => false)
      begin
        status, headers, = rack_request
        assert_equal 200, status
        assert_nil header(headers, OWNER_HEADER)
      ensure
        Project.where(:id => 1).update_all(:is_public => true)
      end
    end
  end
end
