# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'
require 'pathname'

class Redmine::ApiTest::PythonDocumentsRouteTest < Redmine::ApiTest::Base
  # The separate SQLite reader needs committed test fixtures.
  self.use_transactional_tests = false
  OWNER_HEADER = 'X-Redmine-Python-Documents-Preflight'
  OWNER_TOKEN = 'synthetic-documents-token-for-tests-only'
  DETAIL_OWNER_HEADER = 'X-Redmine-Python-Document-Detail-Preflight'
  DETAIL_OWNER_TOKEN = 'synthetic-document-detail-token-for-tests-only'

  def setup
    Setting.stubs(:rest_api_enabled=)
    Setting.stubs(:rest_api_enabled?).returns(true)
    super
    Setting.stubs(:login_required?).returns(false)
  end

  test 'authorized document index with attachments matches independent Python bytes' do
    require_sqlite_candidate
    get '/projects/1/documents.json', :headers => credentials('jsmith')
    assert_response :success
    assert_equal [3, 2, 1], response.parsed_body.fetch('documents').map {|row| row.fetch('id')}
    assert_equal Document.find(3).updated_on.iso8601, response.parsed_body.fetch('documents').first.fetch('updated_on')
    assert_python_documents_match(1)
  end

  test 'empty project document index matches independent Python bytes' do
    require_sqlite_candidate
    module_record = EnabledModule.create!(:project_id => 3, :name => 'documents')
    get '/projects/3/documents.json', :headers => credentials('admin')
    assert_response :success
    assert_empty response.parsed_body.fetch('documents')
    assert_python_documents_match(3)
  ensure
    module_record&.destroy
  end

  test 'API key document index matches independent Python bytes' do
    require_sqlite_candidate
    token = Token.create!(:user => User.find(2), :action => 'api')
    get '/projects/1/documents.json', :headers => {'X-Redmine-API-Key' => token.value}
    assert_response :success
    assert_python_documents_match(1)
  ensure
    token&.destroy
  end

  test 'missing attachment timestamp falls back to document creation time' do
    require_sqlite_candidate
    attachment = Attachment.find(21)
    old_created_on = attachment.created_on
    attachment.update_column(:created_on, nil)
    get '/projects/1/documents.json', :headers => credentials('jsmith')
    assert_response :success
    expected = Document.find(3).created_on.iso8601
    assert_equal expected, response.parsed_body.fetch('documents').first.fetch('updated_on')
    assert_python_documents_match(1)
  ensure
    attachment&.update_column(:created_on, old_created_on) if old_created_on
  end

  test 'Unicode and HTML-sensitive fields match independent Python bytes' do
    require_sqlite_candidate
    project = Project.find(1)
    document = Document.find(2)
    category = DocumentCategory.find(1)
    old_project_name, old_title, old_description, old_category_name =
      project.name, document.title, document.description, category.name
    project.update_columns(:name => '名称 & <Project>')
    document.update_columns(:title => "日本語 & <Title> \u2028", :description => "Description \u2029")
    category.update_columns(:name => 'Category & <One>')

    get '/projects/1/documents.json', :headers => credentials('jsmith')
    assert_response :success
    assert_includes response.body, '\u2028'
    assert_includes response.body, '\u2029'
    assert_python_documents_match(1)
  ensure
    project&.update_columns(:name => old_project_name) if old_project_name
    document&.update_columns(:title => old_title, :description => old_description) if old_title
    category&.update_columns(:name => old_category_name) if old_category_name
  end

  test 'authorized preflight is bound to the exact project and Rails permission' do
    with_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([])
      get '/projects/1/documents.json', :headers => credentials('jsmith').merge(OWNER_HEADER => OWNER_TOKEN)
      assert_response :no_content
      assert_equal 'approved', response.headers[OWNER_HEADER]
      assert_empty response.body

      get '/projects/2/documents.json', :headers => {OWNER_HEADER => OWNER_TOKEN}
      assert_response :forbidden

      Setting.stubs(:login_required?).returns(true)
      get '/projects/1/documents.json', :headers => {OWNER_HEADER => OWNER_TOKEN}
      assert_response :unauthorized

      Setting.stubs(:login_required?).returns(false)
      other_project = Project.find(1)
      Project.stubs(:find).returns(other_project)
      get '/projects/3/documents.json', :headers => credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
      assert_response :success
      assert_nil response.headers[OWNER_HEADER]
    end
  end

  test 'noncanonical and incompatible requests keep Rails response' do
    with_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([])
      headers = credentials('jsmith').merge(OWNER_HEADER => OWNER_TOKEN)
      get '/projects/01/documents.json', :headers => headers
      assert_response :success
      assert_nil response.headers[OWNER_HEADER]
      get '/projects/1/documents.json?limit=1', :headers => headers
      assert_response :success
      assert_equal 1, response.parsed_body.fetch('documents').size
      assert_nil response.headers[OWNER_HEADER]
      get '/projects/1/documents.json', :headers => headers.merge('X-Redmine-Nometa' => '1')
      assert_response :success
      assert_nil response.parsed_body['total_count']
      assert_nil response.headers[OWNER_HEADER]
      get '/projects/ecookbook/documents.json', :headers => headers
      assert_response :success
      assert_nil response.headers[OWNER_HEADER]
      get '/projects/1/documents.xml', :headers => headers
      assert_response :success
      assert_equal 'application/xml', response.media_type
    end
  end

  test 'invalid marker plugins and document custom fields keep Rails JSON' do
    field = nil
    with_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([])
      get '/projects/1/documents.json', :headers => credentials('jsmith').merge(OWNER_HEADER => 'invalid')
      assert_response :success
      assert_nil response.headers[OWNER_HEADER]

      Redmine::Plugin.stubs(:registered_plugins).returns({:synthetic => Object.new})
      get '/projects/1/documents.json', :headers => credentials('jsmith').merge(OWNER_HEADER => OWNER_TOKEN)
      assert_response :success
      assert_nil response.headers[OWNER_HEADER]

      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns(['synthetic'])
      get '/projects/1/documents.json', :headers => credentials('jsmith').merge(OWNER_HEADER => OWNER_TOKEN)
      assert_response :success
      assert_nil response.headers[OWNER_HEADER]

      Redmine::PluginLoader.stubs(:directories).returns([])
      field = DocumentCustomField.generate!(:name => 'Author', :field_format => 'string')
      get '/projects/1/documents.json', :headers => credentials('jsmith').merge(OWNER_HEADER => OWNER_TOKEN)
      assert_response :success
      assert_nil response.headers[OWNER_HEADER]
    end
  ensure
    field&.destroy
  end

  test 'document detail matches committed Python bytes and preserves index bytes' do
    previous_tz = ENV['TZ']
    ENV['TZ'] = 'UTC'
    require_sqlite_candidate
    with_rest_api_setting do
      [1, 2].each do |id|
        get "/documents/#{id}.json", :headers => credentials('admin')
        assert_response :success
        assert_python_document_detail_match(id)
      end
      attachments = Document.find(1).attachments.to_a
      assert_operator attachments.size, :>=, 2
      last_attachment = attachments.last
      previous_timestamp = last_attachment.created_on
      begin
        last_attachment.update_column(:created_on, attachments.first.created_on)
        get '/documents/1.json', :headers => credentials('admin')
        assert_response :success
        assert_python_document_detail_match(1)
      ensure
        last_attachment.update_column(:created_on, previous_timestamp)
      end
      project = Project.find(1)
      category = DocumentCategory.find(1)
      document = Document.find(1)
      old_values = [project.name, category.name, document.title, document.description]
      begin
        project.update_columns(:name => '名称 & <Project>')
        category.update_columns(:name => '分類 & <Category>')
        document.update_columns(:title => "題名 & <Title> \u2028", :description => "説明 \u2029")
        get '/documents/1.json', :headers => credentials('admin')
        assert_response :success
        assert_python_document_detail_match(1)
        get '/projects/1/documents.json', :headers => credentials('admin')
        assert_response :success
        assert_python_documents_match(1)
      ensure
        project.update_columns(:name => old_values[0])
        category.update_columns(:name => old_values[1])
        document.update_columns(:title => old_values[2], :description => old_values[3])
      end
    end
  ensure
    ENV['TZ'] = previous_tz
  end

  test 'document detail preflight binds Rails authorization and metadata' do
    require_sqlite_candidate
    with_detail_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([])
      headers = credentials('admin').merge(DETAIL_OWNER_HEADER => DETAIL_OWNER_TOKEN)
      get '/documents/1.json', :headers => headers
      assert_response :no_content
      assert_equal 'approved', response.headers[DETAIL_OWNER_HEADER]
      assert_equal '1', response.headers['X-Redmine-Python-Document-Detail-Document-ID']
      assert_equal '1', response.headers['X-Redmine-Python-Document-Detail-Project-ID']
      assert_equal '1', response.headers['X-Redmine-Python-Document-Detail-Category-ID']
      assert_equal '1', response.headers['X-Redmine-Python-Document-Detail-Admin-ID']
      assert_match(/\A[0-9a-f]{64}\z/, response.headers['X-Redmine-Python-Document-Detail-Digest'])
      assert_empty response.body

      get '/documents/1.json', :headers => credentials('jsmith').merge(DETAIL_OWNER_HEADER => DETAIL_OWNER_TOKEN)
      assert_response :success
      assert_nil response.headers[DETAIL_OWNER_HEADER]
      get '/documents/1.json', :headers => {DETAIL_OWNER_HEADER => DETAIL_OWNER_TOKEN}
      assert_not_equal 204, response.status
      assert_nil response.headers[DETAIL_OWNER_HEADER]
      get '/documents/999999.json', :headers => headers
      assert_response :not_found
      assert_nil response.headers[DETAIL_OWNER_HEADER]
    end
  end

  test 'document detail ineligible requests and plugin presence use Rails' do
    with_detail_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([])
      headers = credentials('admin').merge(DETAIL_OWNER_HEADER => DETAIL_OWNER_TOKEN)
      get '/documents/01.json', :headers => headers
      assert_response :success
      assert_nil response.headers[DETAIL_OWNER_HEADER]
      get '/documents/1.json?include=attachments', :headers => headers
      assert_response :success
      assert_nil response.headers[DETAIL_OWNER_HEADER]
      get '/documents/1.json', :headers => headers.merge('If-None-Match' => '"stale"')
      assert_not_equal 204, response.status
      get '/documents/1.json', :headers => headers.merge('Range' => 'bytes=0-1')
      assert_not_equal 204, response.status
      get '/documents/1.json', :headers => headers.merge('X-Redmine-Nometa' => '1')
      assert_response :success
      assert_nil response.headers[DETAIL_OWNER_HEADER]
      get '/documents/1.json', :headers => credentials('admin').merge(DETAIL_OWNER_HEADER => 'invalid')
      assert_response :success
      assert_nil response.headers[DETAIL_OWNER_HEADER]
      Redmine::Plugin.stubs(:registered_plugins).returns({:synthetic => Object.new})
      get '/documents/1.json', :headers => headers
      assert_response :success
      assert_nil response.headers[DETAIL_OWNER_HEADER]
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns(['synthetic'])
      get '/documents/1.json', :headers => headers
      assert_response :success
      assert_nil response.headers[DETAIL_OWNER_HEADER]
    end
  end

  test 'document detail preflight rejects changed project module custom fields and REST state' do
    require_sqlite_candidate
    with_detail_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([])
      headers = credentials('admin').merge(DETAIL_OWNER_HEADER => DETAIL_OWNER_TOKEN)
      project = Project.find(1)
      original_public, original_status = project.is_public, project.status
      module_record = project.enabled_module('documents')
      field = nil
      begin
        project.update_column(:is_public, false)
        get '/documents/1.json', :headers => headers
        assert_nil response.headers[DETAIL_OWNER_HEADER]
        project.update_column(:is_public, original_public)

        project.update_column(:status, Project::STATUS_CLOSED)
        get '/documents/1.json', :headers => headers
        assert_nil response.headers[DETAIL_OWNER_HEADER]
        project.update_column(:status, original_status)

        module_record.destroy!
        get '/documents/1.json', :headers => headers
        assert_nil response.headers[DETAIL_OWNER_HEADER]
        module_record = EnabledModule.create!(:project_id => project.id, :name => 'documents')

        field = DocumentCustomField.generate!(:name => 'Author', :field_format => 'string')
        get '/documents/1.json', :headers => headers
        assert_nil response.headers[DETAIL_OWNER_HEADER]
        field.destroy!
        field = nil

        Setting.stubs(:rest_api_enabled?).returns(false)
        get '/documents/1.json', :headers => headers
        assert_not_equal 204, response.status
      ensure
        project.update_columns(:is_public => original_public, :status => original_status)
        field&.destroy!
        EnabledModule.create!(:project_id => project.id, :name => 'documents') unless
          EnabledModule.exists?(:project_id => project.id, :name => 'documents')
      end
    end
  end

  test 'document detail preflight rejects a GET body and restores its cursor' do
    require_sqlite_candidate
    with_detail_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([])
      headers = credentials('admin').merge(DETAIL_OWNER_HEADER => DETAIL_OWNER_TOKEN)
      [0, 7].each do |position|
        body = StringIO.new('payload')
        body.seek(position)
        get '/documents/1.json', :headers => headers,
            :env => {'rack.input' => body, 'CONTENT_LENGTH' => '0'}
        assert_not_equal 204, response.status
        assert_equal position, body.pos
      end
      reader, writer = IO.pipe
      writer.close
      begin
        get '/documents/1.json', :headers => headers,
            :env => {'rack.input' => reader, 'CONTENT_LENGTH' => '0'}
        assert_response :success
        assert_equal 1, response.parsed_body.fetch('document').fetch('id')
        assert_nil response.headers[DETAIL_OWNER_HEADER]
      ensure
        reader.close
      end
    end
  end

  test 'document detail remains Rails-owned on non-SQLite databases' do
    skip 'SQLite owner can be approved here' if ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    with_detail_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([])
      get '/documents/1.json', :headers => credentials('admin').merge(DETAIL_OWNER_HEADER => DETAIL_OWNER_TOKEN)
      assert_response :success
      assert_nil response.headers[DETAIL_OWNER_HEADER]
    end
  end

  private

  def require_sqlite_candidate
    skip 'The Python documents owner supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
  end

  def with_owner_token
    previous = ENV['REDMINE_PYTHON_FRONT_DOCUMENTS_OWNER_TOKEN']
    ENV['REDMINE_PYTHON_FRONT_DOCUMENTS_OWNER_TOKEN'] = OWNER_TOKEN
    yield
  ensure
    ENV['REDMINE_PYTHON_FRONT_DOCUMENTS_OWNER_TOKEN'] = previous
  end

  def with_detail_owner_token
    previous = [ENV['REDMINE_PYTHON_FRONT_DOCUMENT_DETAIL_OWNER'],
                ENV['REDMINE_PYTHON_FRONT_DOCUMENT_DETAIL_OWNER_TOKEN'], ENV['TZ']]
    ENV['REDMINE_PYTHON_FRONT_DOCUMENT_DETAIL_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_DOCUMENT_DETAIL_OWNER_TOKEN'] = DETAIL_OWNER_TOKEN
    ENV['TZ'] = 'UTC'
    yield
  ensure
    ENV['REDMINE_PYTHON_FRONT_DOCUMENT_DETAIL_OWNER'] = previous&.[](0)
    ENV['REDMINE_PYTHON_FRONT_DOCUMENT_DETAIL_OWNER_TOKEN'] = previous&.[](1)
    ENV['TZ'] = previous&.[](2)
  end

  def with_rest_api_setting
    setting = Setting.find_by(:name => 'rest_api_enabled')
    existed = !setting.nil?
    previous = setting&.value
    if setting
      setting.update_columns(:value => '1')
    else
      setting = Setting.create!(:name => 'rest_api_enabled', :value => '1')
    end
    yield
  ensure
    if existed
      setting&.update_columns(:value => previous)
    else
      setting&.destroy
    end
  end

  def assert_python_document_detail_match(document_id)
    data = response.parsed_body.fetch('document')
    fields = [data.fetch('project').fetch('name'), data.fetch('category').fetch('name'),
              data.fetch('title'), data.fetch('description'), data.fetch('created_on'),
              data.fetch('updated_on')]
    digest = Digest::SHA256.hexdigest(fields.map do |field|
      next '-1:'.b if field.nil?

      encoded = field.encode(Encoding::UTF_8).b
      "#{encoded.bytesize}:".b + encoded
    end.join)
    database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
    database = Rails.root.join(database) unless database.absolute?
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_documents_route import document_detail_json
      sys.stdout.buffer.write(document_detail_json(
          Path(sys.argv[2]), int(sys.argv[3]),
          expected_document_id=int(sys.argv[3]), expected_project_id=int(sys.argv[4]),
          expected_category_id=int(sys.argv[5]), expected_admin_id=int(sys.argv[6]),
          expected_digest=sys.argv[7]))
    PYTHON
    environment = {
      'PATH' => ENV.fetch('PATH', '/usr/bin:/bin'), 'PYTHONUTF8' => '1',
      'PYTHONDONTWRITEBYTECODE' => '1', 'TZ' => 'UTC'
    }
    candidate, error, status = Open3.capture3(
      environment, 'python3', '-c', script, Rails.root.join('tools').to_s,
      database.to_s, document_id.to_s, data.fetch('project').fetch('id').to_s,
      data.fetch('category').fetch('id').to_s, User.find_by_login('admin').id.to_s,
      digest, :chdir => Rails.root.to_s, :unsetenv_others => true
    )
    assert status.success?, "Python document detail renderer failed (exit #{status.exitstatus}): #{error.lines.last}"
    assert_equal response.body, candidate, 'Python document detail JSON differs from Rails bytes'
  end

  def assert_python_documents_match(project_id)
    database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
    database = Rails.root.join(database) unless database.absolute?
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_documents_route import documents_json
      sys.stdout.buffer.write(documents_json(Path(sys.argv[2]), int(sys.argv[3])))
    PYTHON
    environment = {
      'PATH' => ENV.fetch('PATH', '/usr/bin:/bin'),
      'PYTHONUTF8' => '1',
      'PYTHONDONTWRITEBYTECODE' => '1'
    }
    environment['TZ'] = ENV['TZ'] if ENV.key?('TZ')
    candidate, _error, status = Open3.capture3(
      environment, 'python3', '-c', script, Rails.root.join('tools').to_s,
      database.to_s, project_id.to_s, :chdir => Rails.root.to_s,
      :unsetenv_others => true
    )
    assert status.success?, "Python document renderer failed (exit #{status.exitstatus})"
    assert_equal response.body, candidate, 'Python document JSON differs from Rails bytes'
  end
end
