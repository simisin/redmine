# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'

class Redmine::ApiTest::PythonProjectDocumentsIndexXmlRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  OWNER_HEADER = 'X-Redmine-Python-Project-Documents-Index-Xml-Preflight'
  OWNER_TOKEN = 'synthetic-project-documents-xml-token-2026'
  PUBLIC_HOST = 'redmine.example.test'

  def setup
    super
    keys = %w[REDMINE_PYTHON_FRONT_PROJECT_DOCUMENTS_INDEX_XML_OWNER
              REDMINE_PYTHON_FRONT_PROJECT_DOCUMENTS_INDEX_XML_OWNER_TOKEN
              REDMINE_PYTHON_FRONT_PROJECT_DOCUMENTS_INDEX_XML_PUBLIC_HOST TZ]
    @saved_env = keys.index_with {|key| ENV[key]}
    ENV['REDMINE_PYTHON_FRONT_PROJECT_DOCUMENTS_INDEX_XML_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_PROJECT_DOCUMENTS_INDEX_XML_OWNER_TOKEN'] = OWNER_TOKEN
    ENV['REDMINE_PYTHON_FRONT_PROJECT_DOCUMENTS_INDEX_XML_PUBLIC_HOST'] = PUBLIC_HOST
    ENV['TZ'] = 'UTC'
    User.current = nil
    Redmine::PluginLoader.stubs(:directories).returns([])
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    Redmine::Hook.stubs(:listeners).returns([])
    @anonymous = User.anonymous
    Group.anonymous
    @role = Role.anonymous
    @role_permissions = @role.permissions_before_type_cast
    @role.add_permission!(:view_documents) unless @role.allowed_to?(:view_documents)
    @project_id = Project.unscoped.maximum(:id).to_i + 1_000_000
    Project.insert_all!([{id: @project_id, name: 'Docs & < 海',
                          identifier: "documents-xml-parity-#{@project_id}",
                          status: Project::STATUS_ACTIVE, is_public: true, parent_id: nil}])
    EnabledModule.insert_all!([{project_id: @project_id, name: 'documents'}])
    @category = DocumentCategory.create!(:name => 'Category & < Q', :active => true)
    @document_ids = []
    @attachment_ids = []
  end

  def teardown
    Attachment.where(:id => @attachment_ids).delete_all if @attachment_ids
    Document.where(:id => @document_ids).delete_all if @document_ids
    @category&.destroy
    EnabledModule.where(:project_id => @project_id).delete_all if @project_id
    Project.unscoped.where(:id => @project_id).delete_all if @project_id
    @role&.update_column(:permissions, @role_permissions) if @role_permissions
    @saved_env&.each {|key, value| value.nil? ? ENV.delete(key) : ENV[key] = value}
    User.current = nil
    super
  end

  def route
    "/projects/#{@project_id}/documents.xml"
  end

  def rack_request(path = route, marked: true, extra_headers: {})
    User.current = nil
    env = Rack::MockRequest.env_for("https://#{PUBLIC_HOST}#{path}", :method => 'GET')
    env.delete('HTTP_COOKIE')
    headers = {
      'Accept-Encoding' => 'identity', 'Host' => PUBLIC_HOST,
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

  def add_documents(count)
    starting = @document_ids.length
    first_id = Document.maximum(:id).to_i + 1_000_000
    now = Time.utc(2020, 1, 1)
    rows = Array.new(count) do |index|
      number = starting + index
      id = first_id + index
      {id: id, project_id: @project_id, category_id: @category.id,
       title: number.zero? ? "A & < 海 \"line\nmore\rend" : "Document #{number}",
       description: number.zero? ? nil : 'Description & < text',
       created_on: now - number}
    end
    Document.insert_all!(rows) unless rows.empty?
    @document_ids.concat(rows.map {|row| row.fetch(:id)})
  end

  def add_attachment(document_id, created_on)
    id = Attachment.maximum(:id).to_i + 1_000_000
    Attachment.insert_all!([{id: id, container_type: 'Document', container_id: document_id,
                             filename: "document_#{id}.txt", disk_filename: '', filesize: 1,
                             content_type: 'text/plain', digest: 'a' * 32,
                             downloads: 0, author_id: 2, created_on: created_on}])
    @attachment_ids << id
    id
  end

  def python_body_from_approval(headers)
    database = File.expand_path(ActiveRecord::Base.connection_db_config.database, Rails.root)
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_project_documents_index_xml_route import project_documents_index_xml
      ids = () if not sys.argv[8] else tuple(int(value) for value in sys.argv[8].split(','))
      sys.stdout.buffer.write(project_documents_index_xml(
          Path(sys.argv[2]), project_id=int(sys.argv[3]),
          anonymous_id=int(sys.argv[4]), role_id=int(sys.argv[5]),
          group_id=int(sys.argv[6]), expected_count=int(sys.argv[7]),
          expected_ids=ids, expected_digest=sys.argv[9], expected_host=sys.argv[10]))
    PYTHON
    rendered, errors, status = Open3.capture3(
      {'TZ' => 'UTC'}, '/usr/bin/python3', '-I', '-S', '-c', script,
      Rails.root.join('tools').to_s, database,
      header(headers, 'X-Redmine-Python-Project-Documents-Index-Xml-Project-ID'),
      header(headers, 'X-Redmine-Python-Project-Documents-Index-Xml-Anonymous-ID'),
      header(headers, 'X-Redmine-Python-Project-Documents-Index-Xml-Role-ID'),
      header(headers, 'X-Redmine-Python-Project-Documents-Index-Xml-Group-ID'),
      header(headers, 'X-Redmine-Python-Project-Documents-Index-Xml-Count'),
      header(headers, 'X-Redmine-Python-Project-Documents-Index-Xml-IDs'),
      header(headers, 'X-Redmine-Python-Project-Documents-Index-Xml-Digest'),
      PUBLIC_HOST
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

  test 'zero one attachment tie and twenty five documents match native XML bytes' do
    skip 'The Documents XML owner supports SQLite only' unless
      ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    with_settings(:rest_api_enabled => '1', :login_required => '0') do
      assert_owned_parity
      add_documents(1)
      assert_owned_parity
      now = Time.utc(2021, 2, 3)
      add_attachment(@document_ids.first, now)
      add_attachment(@document_ids.first, now)
      assert_owned_parity
      add_documents(24)
      assert_owned_parity
    end
  end

  test 'credentials empty nometa and unsupported documents stay on Rails' do
    with_settings(:rest_api_enabled => '1', :login_required => '0') do
      add_documents(1)
      [{'X-Redmine-Nometa' => ''}, {'Cookie' => ''},
       {'Authorization' => 'Basic synthetic'}, {'X-Redmine-API-Key' => 'synthetic'},
       {'If-None-Match' => '"synthetic"'}, {'Range' => 'bytes=0-1'}].each do |extra|
        _status, headers, = rack_request(route, extra_headers: extra)
        assert_nil header(headers, OWNER_HEADER)
      end
      Document.where(:id => @document_ids.first).update_all(:category_id => 0)
      _status, headers, = rack_request
      assert_nil header(headers, OWNER_HEADER)
    end
  end

  test 'private project revoked role and excess documents stay on Rails' do
    with_settings(:rest_api_enabled => '1', :login_required => '0') do
      add_documents(1)
      Project.unscoped.where(:id => @project_id).update_all(:is_public => false)
      _status, headers, = rack_request
      assert_nil header(headers, OWNER_HEADER)
      Project.unscoped.where(:id => @project_id).update_all(:is_public => true)
      @role.remove_permission!(:view_documents)
      _status, headers, = rack_request
      assert_nil header(headers, OWNER_HEADER)
      @role.add_permission!(:view_documents)
      add_documents(25)
      _status, headers, = rack_request
      assert_nil header(headers, OWNER_HEADER)
    end
  end

  test 'attachment bounds and timestamp precision keep native Rails ownership' do
    with_settings(:rest_api_enabled => '1', :login_required => '0') do
      add_documents(1)
      now = Time.utc(2021, 2, 3)
      nine_ids = Array.new(9) {|index| add_attachment(@document_ids.first, now + index)}
      _status, headers, = rack_request
      assert_nil header(headers, OWNER_HEADER)

      Attachment.where(:id => nine_ids.last).delete_all
      @attachment_ids.delete(nine_ids.last)
      Attachment.where(:id => nine_ids.first).update_all(:created_on => now + 0.123)
      _status, headers, = rack_request
      assert_nil header(headers, OWNER_HEADER)
    end
  end

  test 'invalid XML text and unsupported document custom fields stay on Rails' do
    with_settings(:rest_api_enabled => '1', :login_required => '0') do
      add_documents(1)
      Document.where(:id => @document_ids.first).update_all(:title => "invalid\u0001title")
      _status, headers, = rack_request
      assert_nil header(headers, OWNER_HEADER)

      Document.where(:id => @document_ids.first).update_all(:title => 'Valid title')
      field = DocumentCustomField.create!(:name => 'Unsupported documents field',
                                          :field_format => 'string')
      begin
        _status, headers, = rack_request
        assert_nil header(headers, OWNER_HEADER)
      ensure
        field.destroy
      end
    end
  end

  test 'loaded Ruby plugin keeps Documents XML on Rails' do
    with_settings(:rest_api_enabled => '1', :login_required => '0') do
      add_documents(1)
      Redmine::PluginLoader.stubs(:directories).returns(['synthetic-plugin'])
      status, headers, = rack_request
      assert_equal 200, status
      assert_nil header(headers, OWNER_HEADER)
    end
  end
end
