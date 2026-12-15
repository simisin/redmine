# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'

class Redmine::ApiTest::PythonProjectFilesIndexXmlRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  OWNER_HEADER = 'X-Redmine-Python-Project-Files-Index-Xml-Preflight'
  OWNER_TOKEN = 'synthetic-project-files-xml-token-2026'
  PUBLIC_HOST = 'redmine.example.test'

  def setup
    super
    keys = %w[REDMINE_PYTHON_FRONT_PROJECT_FILES_INDEX_XML_OWNER
              REDMINE_PYTHON_FRONT_PROJECT_FILES_INDEX_XML_OWNER_TOKEN
              REDMINE_PYTHON_FRONT_PROJECT_FILES_INDEX_XML_PUBLIC_HOST TZ]
    @saved_env = keys.index_with {|key| ENV[key]}
    ENV['REDMINE_PYTHON_FRONT_PROJECT_FILES_INDEX_XML_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_PROJECT_FILES_INDEX_XML_OWNER_TOKEN'] = OWNER_TOKEN
    ENV['REDMINE_PYTHON_FRONT_PROJECT_FILES_INDEX_XML_PUBLIC_HOST'] = PUBLIC_HOST
    ENV['TZ'] = 'UTC'
    User.current = nil
    Redmine::PluginLoader.stubs(:directories).returns([])
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    Redmine::Hook.stubs(:listeners).returns([])

    @anonymous = User.anonymous
    @role = Role.anonymous
    @role_permissions = @role.permissions_before_type_cast
    @role.add_permission!(:view_files) unless @role.allowed_to?(:view_files)
    @project_id = Project.unscoped.maximum(:id).to_i + 1_000_000
    Project.insert_all!([{id: @project_id, name: 'Files XML parity',
                          identifier: "files-xml-parity-#{@project_id}",
                          status: Project::STATUS_ACTIVE, is_public: true, parent_id: nil}])
    EnabledModule.insert_all!([{project_id: @project_id, name: 'files'}])
    @attachment_ids = []
  end

  def teardown
    Attachment.where(id: @attachment_ids).delete_all if @attachment_ids
    Version.where(id: @version_id).delete_all if @version_id
    EnabledModule.where(project_id: @project_id).delete_all if @project_id
    Project.unscoped.where(id: @project_id).delete_all if @project_id
    @role&.update_column(:permissions, @role_permissions) if @role_permissions
    @saved_env&.each {|key, value| value.nil? ? ENV.delete(key) : ENV[key] = value}
    User.current = nil
    super
  end

  def route
    "/projects/#{@project_id}/files.xml"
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

  def add_files(count)
    starting = @attachment_ids.length
    first_id = Attachment.maximum(:id).to_i + 1_000_000
    rows = Array.new(count) do |index|
      number = starting + index
      id = first_id + index
      {
        id: id, container_type: 'Project', container_id: @project_id,
        filename: format('sample_%02d.zip', number), disk_filename: '', filesize: 320,
        content_type: 'application/octet-stream',
        description: number.zero? ? 'Sea & <tag> 日本語' : nil,
        digest: 'a' * 32, downloads: 0, author_id: 2,
        created_on: Time.utc(2026, 12, 13)
      }
    end
    Attachment.insert_all!(rows) unless rows.empty?
    @attachment_ids.concat(rows.map {|row| row.fetch(:id)})
  end

  def python_body_from_approval(headers)
    database = File.expand_path(ActiveRecord::Base.connection_db_config.database, Rails.root)
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_project_files_index_xml_route import project_files_index_xml
      sys.stdout.buffer.write(project_files_index_xml(
          Path(sys.argv[2]), project_id=int(sys.argv[3]),
          anonymous_id=int(sys.argv[4]), role_id=int(sys.argv[5]),
          expected_digest=sys.argv[6], expected_host=sys.argv[7]))
    PYTHON
    rendered, errors, status = Open3.capture3(
      {'TZ' => 'UTC'}, '/usr/bin/python3', '-I', '-S', '-c', script,
      Rails.root.join('tools').to_s, database,
      header(headers, 'X-Redmine-Python-Project-Files-Index-Xml-Project-ID'),
      header(headers, 'X-Redmine-Python-Project-Files-Index-Xml-Anonymous-ID'),
      header(headers, 'X-Redmine-Python-Project-Files-Index-Xml-Role-ID'),
      header(headers, 'X-Redmine-Python-Project-Files-Index-Xml-Digest'),
      PUBLIC_HOST
    )
    assert status.success?, errors
    rendered.b
  end

  test 'zero one and twenty five rows match native XML byte for byte' do
    skip 'The Files XML owner supports SQLite only' unless
      ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    with_settings(:rest_api_enabled => '1', :login_required => '0',
                  :user_format => 'firstname_lastname') do
      [0, 1, 25].each do |count|
        add_files(count - @attachment_ids.length)
        native_status, _native_headers, native = rack_request(marked: false)
        assert_equal 200, native_status
        status, headers, body = rack_request
        assert_equal 204, status
        assert_equal 'approved', header(headers, OWNER_HEADER)
        assert_empty body
        assert_equal 'SAMEORIGIN', header(headers, 'X-Frame-Options')
        assert_equal 'nosniff', header(headers, 'X-Content-Type-Options')
        assert_equal 'noopen', header(headers, 'X-Download-Options')
        assert_equal 'none', header(headers, 'X-Permitted-Cross-Domain-Policies')
        assert_equal '1; mode=block', header(headers, 'X-XSS-Protection')
        assert_equal 'strict-origin-when-cross-origin', header(headers, 'Referrer-Policy')
        assert_equal native, python_body_from_approval(headers)
      end
    end
  end

  test 'credentials policy and unsupported metadata keep ordinary Rails' do
    with_settings(:rest_api_enabled => '1', :login_required => '0',
                  :user_format => 'firstname_lastname') do
      add_files(1)
      [{'Cookie' => ''}, {'X-Redmine-Nometa' => ''},
       {'Authorization' => 'Basic synthetic'},
       {'X-Redmine-API-Key' => 'synthetic'},
       {'If-None-Match' => '"synthetic"'},
       {'If-Modified-Since' => 'Sun, 06 Nov 1994 08:49:37 GMT'},
       {'Range' => 'bytes=0-1'}].each do |extra|
        status, headers, = rack_request(extra_headers: extra)
        assert_includes [200, 401, 403, 404], status
        assert_nil header(headers, OWNER_HEADER)
      end
      ['../bad.zip', 'bad%2f.zip', 'folder/bad.zip'].each do |filename|
        Attachment.where(id: @attachment_ids.first).update_all(:filename => filename)
        status, headers, = rack_request
        assert_equal 200, status
        assert_nil header(headers, OWNER_HEADER)
      end
    end
  end

  test 'project and anonymous policy denials never issue private approval' do
    with_settings(:rest_api_enabled => '1', :login_required => '0',
                  :user_format => 'firstname_lastname') do
      add_files(1)
      Project.unscoped.where(:id => @project_id).update_all(:is_public => false)
      _status, headers, = rack_request
      assert_nil header(headers, OWNER_HEADER)
      Project.unscoped.where(:id => @project_id).update_all(:is_public => true)

      Project.unscoped.where(:id => @project_id).update_all(:status => Project::STATUS_CLOSED)
      _status, headers, = rack_request
      assert_nil header(headers, OWNER_HEADER)
      Project.unscoped.where(:id => @project_id).update_all(:status => Project::STATUS_ACTIVE)

      EnabledModule.where(:project_id => @project_id).delete_all
      _status, headers, = rack_request
      assert_nil header(headers, OWNER_HEADER)
      EnabledModule.insert_all!([{project_id: @project_id, name: 'files'}])

      @role.remove_permission!(:view_files)
      _status, headers, = rack_request
      assert_nil header(headers, OWNER_HEADER)
      @role.add_permission!(:view_files)

      with_settings(:login_required => '1') do
        _status, headers, = rack_request
        assert_nil header(headers, OWNER_HEADER)
      end
    end
  end

  test 'row limit negative values and a version container stay on Rails' do
    with_settings(:rest_api_enabled => '1', :login_required => '0',
                  :user_format => 'firstname_lastname') do
      add_files(26)
      status, headers, = rack_request
      assert_equal 200, status
      assert_nil header(headers, OWNER_HEADER)

      Attachment.where(id: @attachment_ids.last).delete_all
      @attachment_ids.pop
      {'filesize' => -1, 'downloads' => -1}.each do |field, value|
        Attachment.where(id: @attachment_ids.first).update_all(field => value)
        status, headers, = rack_request
        assert_equal 200, status
        assert_nil header(headers, OWNER_HEADER)
        Attachment.where(id: @attachment_ids.first).update_all(field => 0)
      end

      @version_id = Version.maximum(:id).to_i + 1_000_000
      Version.insert_all!([{id: @version_id, project_id: @project_id, name: 'v1'}])
      status, headers, = rack_request
      assert_equal 200, status
      assert_nil header(headers, OWNER_HEADER)
    end
  end

  test 'missing builtin denies private approval before native authorization' do
    with_settings(:rest_api_enabled => '1', :login_required => '0',
                  :user_format => 'firstname_lastname') do
      @role.update_column(:builtin, 0)
      status, headers, body = rack_request
      assert_equal 204, status
      assert_nil header(headers, OWNER_HEADER)
      assert_empty body
    ensure
      @role.update_column(:builtin, Role::BUILTIN_ANONYMOUS)
    end
  end

  test 'runtime helper override denies private approval' do
    with_settings(:rest_api_enabled => '1', :login_required => '0',
                  :user_format => 'firstname_lastname') do
      [:python_project_files_index_xml_digest,
       :python_project_files_index_xml_text?].each do |name|
        original = FilesController.instance_method(name)
        begin
          FilesController.send(:define_method, name) {|*| 'synthetic override'}
          FilesController.send(:private, name)
          status, headers, = rack_request
          assert_equal 200, status
          assert_nil header(headers, OWNER_HEADER)
        ensure
          FilesController.send(:define_method, name, original)
          FilesController.send(:private, name)
        end
      end
    end
  end

  test 'plugins use ordinary Rails with the new flag disabled' do
    ENV['REDMINE_PYTHON_FRONT_PROJECT_FILES_INDEX_XML_OWNER'] = '0'
    Redmine::Plugin.stubs(:registered_plugins).returns({synthetic: Object.new})
    with_settings(:rest_api_enabled => '1', :login_required => '0') do
      status, headers, = rack_request
      assert_equal 200, status
      assert_nil header(headers, OWNER_HEADER)
    end
  end
end
