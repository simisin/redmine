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
    candidate, _error, status = Open3.capture3(
      environment, 'python3', '-c', script, Rails.root.join('tools').to_s,
      database.to_s, project_id.to_s, :chdir => Rails.root.to_s,
      :unsetenv_others => true
    )
    assert status.success?, "Python document renderer failed (exit #{status.exitstatus})"
    assert_equal response.body, candidate, 'Python document JSON differs from Rails bytes'
  end
end
