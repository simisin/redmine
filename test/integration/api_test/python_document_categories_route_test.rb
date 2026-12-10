# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'
require 'pathname'

class Redmine::ApiTest::PythonDocumentCategoriesRouteTest < Redmine::ApiTest::Base
  # The Python subprocess needs committed fixtures from the SQLite file.
  self.use_transactional_tests = false
  OWNER_HEADER = 'X-Redmine-Python-Document-Categories-Preflight'
  OWNER_TOKEN = 'synthetic-categories-token-with-no-production-use'

  def setup
    # Base toggles this setting in SQLite; keep this suite's settings process-local.
    Setting.stubs(:rest_api_enabled=)
    Setting.stubs(:rest_api_enabled?).returns(true)
    super
    Setting.stubs(:login_required?).returns(false)
  end

  test 'anonymous document category JSON matches the Python read-only candidate' do
    require_sqlite_candidate
    get '/enumerations/document_categories.json'
    assert_response :success
    assert_python_document_categories_candidate_matches
  end

  test 'API-key document category JSON matches the Python read-only candidate' do
    require_sqlite_candidate
    token = Token.create!(:user => User.find(1), :action => 'api')
    get '/enumerations/document_categories.json', :headers => {'X-Redmine-API-Key' => token.value}
    assert_response :success
    assert_python_document_categories_candidate_matches
  ensure
    token&.destroy
  end

  test 'invalid API key follows anonymous access when login is optional' do
    require_sqlite_candidate
    get '/enumerations/document_categories.json', :headers => {'X-Redmine-API-Key' => 'invalid'}
    assert_response :success
    assert_python_document_categories_candidate_matches
  end

  test 'shared inactive category ordering and stored default flags are preserved' do
    require_sqlite_candidate
    get '/enumerations/document_categories.json'
    assert_response :success
    categories = response.parsed_body.fetch('document_categories')
    assert_equal [1, 2, 3, 16], categories.map {|category| category.fetch('id')}
    assert_equal false, categories.last.fetch('active')
    assert_equal [false, false, false, false], categories.map {|category| category.fetch('is_default')}
    assert_equal 1, DocumentCategory.default.id
    assert_python_document_categories_candidate_matches
  end

  test 'Python independently renders the core category JSON bytes' do
    require_sqlite_candidate
    get '/enumerations/document_categories.json'
    assert_response :success
    assert_python_document_categories_candidate_matches(:independent => true)
  end

  test 'login-required anonymous document category JSON is denied before comparison' do
    Setting.stubs(:login_required?).returns(true)
    get '/enumerations/document_categories.json'
    assert_response :unauthorized
  end

  test 'invalid API key follows Rails denial when login is required' do
    Setting.stubs(:login_required?).returns(true)
    get '/enumerations/document_categories.json', :headers => {'X-Redmine-API-Key' => 'invalid'}
    assert_response :unauthorized
  end

  test 'private preflight follows Rails authentication and skips core rendering' do
    with_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([])
      get '/enumerations/document_categories.json', :headers => {OWNER_HEADER => OWNER_TOKEN}
      assert_response :no_content
      assert_equal 'approved', response.headers[OWNER_HEADER]
      assert_empty response.body

      Setting.stubs(:login_required?).returns(true)
      get '/enumerations/document_categories.json', :headers => {OWNER_HEADER => OWNER_TOKEN}
      assert_response :unauthorized
      token = Token.create!(:user => User.find(1), :action => 'api')
      get '/enumerations/document_categories.json', :headers => {
        OWNER_HEADER => OWNER_TOKEN, 'X-Redmine-API-Key' => token.value
      }
      assert_response :no_content
    ensure
      token&.destroy
    end
  end

  test 'invalid token, plugins, and custom fields preserve Rails JSON' do
    with_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([])
      get '/enumerations/document_categories.json', :headers => {OWNER_HEADER => 'invalid'}
      assert_response :success
      get '/enumerations/document_categories.json?unused=1', :headers => {OWNER_HEADER => OWNER_TOKEN}
      assert_response :success

      DocumentCategoryCustomField.stubs(:exists?).returns(true)
      get '/enumerations/document_categories.json', :headers => {OWNER_HEADER => OWNER_TOKEN}
      assert_response :success
      DocumentCategoryCustomField.stubs(:exists?).returns(false)
      Redmine::Plugin.stubs(:registered_plugins).returns({:synthetic => Object.new})
      get '/enumerations/document_categories.json', :headers => {OWNER_HEADER => OWNER_TOKEN}
      assert_response :success
    end
  end

  test 'initialized plugin directories preserve Rails JSON' do
    with_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns(['synthetic'])
      get '/enumerations/document_categories.json', :headers => {OWNER_HEADER => OWNER_TOKEN}
      assert_response :success
      assert response.parsed_body.fetch('document_categories').any?
    end
  end

  private

  def require_sqlite_candidate
    skip 'The document category candidate supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
  end

  def with_owner_token
    previous = ENV['REDMINE_PYTHON_FRONT_DOCUMENT_CATEGORIES_OWNER_TOKEN']
    ENV['REDMINE_PYTHON_FRONT_DOCUMENT_CATEGORIES_OWNER_TOKEN'] = OWNER_TOKEN
    yield
  ensure
    ENV['REDMINE_PYTHON_FRONT_DOCUMENT_CATEGORIES_OWNER_TOKEN'] = previous
  end

  def assert_python_document_categories_candidate_matches(independent: false)
    categories = response.parsed_body.fetch('document_categories')
    assert_kind_of Array, categories
    assert_equal DocumentCategory.shared.count, categories.length

    database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
    database = Rails.root.join(database) unless database.absolute?
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_document_categories_route import document_categories_json, document_categories_json_with_oracle
      sys.stdout.buffer.write(
        document_categories_json(Path(sys.argv[2])) if sys.argv[3] == 'independent'
        else document_categories_json_with_oracle(Path(sys.argv[2]), sys.stdin.buffer.read())
      )
    PYTHON
    environment = {
      'PATH' => ENV.fetch('PATH', '/usr/bin:/bin'),
      'PYTHONUTF8' => '1',
      'PYTHONDONTWRITEBYTECODE' => '1'
    }
    candidate, _error, status = Open3.capture3(
      environment,
      'python3', '-c', script, Rails.root.join('tools').to_s,
      database.to_s, independent ? 'independent' : 'shadow',
      :stdin_data => response.body,
      :chdir => Rails.root.to_s,
      :unsetenv_others => true
    )

    assert status.success?, "Python document category candidate failed (exit #{status.exitstatus})"
    assert response.body == candidate, 'Python document category JSON differs from Rails bytes'
  end
end
