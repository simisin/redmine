# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'
require 'pathname'

class Redmine::ApiTest::PythonIssueStatusRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false
  OWNER_HEADER = 'X-Redmine-Python-Issue-Status-Json-Preflight'
  OWNER_TOKEN = 'synthetic-test-token-with-no-production-use'
  PUBLIC_HOST = 'www.example.com'

  def setup
    super
    @previous_login_required = Setting.login_required
    Setting.login_required = '0'
  end

  def teardown
    Setting.login_required = @previous_login_required
    super
  end

  test 'anonymous issue status JSON matches the Python read-only candidate' do
    require_sqlite_candidate
    get '/issue_statuses.json'
    assert_response :success
    assert_python_issue_status_candidate_matches
  end

  test 'API-key issue status JSON matches the Python read-only candidate' do
    require_sqlite_candidate
    token = Token.create!(:user => User.find(1), :action => 'api')
    get '/issue_statuses.json', :headers => {'X-Redmine-API-Key' => token.value}
    assert_response :success
    assert_python_issue_status_candidate_matches
  ensure
    token&.destroy
  end

  test 'invalid API key follows anonymous access when login is optional' do
    require_sqlite_candidate
    get '/issue_statuses.json', :headers => {'X-Redmine-API-Key' => 'invalid'}
    assert_response :success
    assert_python_issue_status_candidate_matches
  end

  test 'login-required anonymous issue status JSON is denied before comparison' do
    Setting.login_required = '1'
    get '/issue_statuses.json'
    assert_response :unauthorized
  end

  test 'invalid API key follows Rails denial when login is required' do
    Setting.login_required = '1'
    get '/issue_statuses.json', :headers => {'X-Redmine-API-Key' => 'invalid'}
    assert_response :unauthorized
  end

  test 'valid private preflight binds the complete JSON status list' do
    require_sqlite_candidate
    etag_middlewares = Rails.application.middleware.select {|middleware| middleware.klass == Rack::ETag}
    assert_equal 1, etag_middlewares.length
    assert_equal ['no-cache'], etag_middlewares.first.args
    assert_nil etag_middlewares.first.block
    with_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([])
      User.anonymous
      IssueStatus.sorted.to_a
      User.current = nil
      get '/issue_statuses.json', :headers => front_headers
      assert_response :success
      ordinary_body = response.body.b
      2.times do
        get '/issue_statuses.json', :headers => front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
      end
      assert_response :no_content
      assert_equal 'approved', response.headers[OWNER_HEADER]
      assert_equal IssueStatus.count.to_s, response.headers['X-Redmine-Python-Issue-Status-Json-Count']
      assert_empty response.body
      assert_equal ordinary_body, approved_python_body
    end
  end

  test 'preflight denies anonymous and invalid API keys when login is required' do
    with_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([])
      Setting.login_required = '1'
      get '/issue_statuses.json', :headers => front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
      assert_response :unauthorized
      get '/issue_statuses.json', :headers => front_headers.merge(OWNER_HEADER => OWNER_TOKEN,
                                                                  'X-Redmine-API-Key' => 'invalid')
      assert_response :unauthorized
    end
  end

  test 'valid API key uses ordinary Rails JSON when login is required' do
    with_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([])
      Setting.login_required = '1'
      token = Token.create!(:user => User.find(1), :action => 'api')
      get '/issue_statuses.json', :headers => front_headers.merge(OWNER_HEADER => OWNER_TOKEN,
                                                                  'X-Redmine-API-Key' => token.value)
      assert_response :success
      assert_nil response.headers[OWNER_HEADER]
    ensure
      token&.destroy
    end
  end

  test 'invalid or absent preflight token preserves the normal Rails JSON response' do
    with_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([])
      get '/issue_statuses.json', :headers => front_headers.merge(OWNER_HEADER => 'invalid')
      assert_response :success
      assert response.parsed_body.key?('issue_statuses')
      get '/issue_statuses.json'
      assert_response :success
      assert response.parsed_body.key?('issue_statuses')
    end
  end

  test 'registered and non-registering plugin directories force Rails fallback' do
    with_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({:synthetic => Object.new})
      Redmine::PluginLoader.stubs(:directories).returns([])
      get '/issue_statuses.json', :headers => front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
      assert_response :success
      assert response.parsed_body.key?('issue_statuses')
    end

    with_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([Object.new])
      get '/issue_statuses.json', :headers => front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
      assert_response :success
      assert response.parsed_body.key?('issue_statuses')
    end

    with_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns(nil)
      get '/issue_statuses.json', :headers => front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
      assert_response :success
      assert response.parsed_body.key?('issue_statuses')
    end
  end

  test 'Python can render the complete core JSON without a Rails response body' do
    require_sqlite_candidate
    get '/issue_statuses.json'
    assert_response :success
    assert_python_issue_status_candidate_matches(:independent => true)
  end

  test 'Python-owned core JSON matches Rails for Unicode and escaped text' do
    require_sqlite_candidate
    status = IssueStatus.find(1)
    original_name = status.name
    original_description = status.description
    status.update_columns(:name => '日本語 "Ready"', :description => "A & <B> \u2028 \u2029")
    get '/issue_statuses.json'
    assert_response :success
    assert_python_issue_status_candidate_matches(:independent => true)
  ensure
    status&.update_columns(:name => original_name, :description => original_description)
  end

  test 'approved JSON matches Rails for controls and supplementary Unicode' do
    require_sqlite_candidate
    status = IssueStatus.find(1)
    original = [status.name, status.description]
    status.update_columns(name: "Emoji 😀 \n\t", description: "Control \u0001 & <B>")
    with_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([])
      User.anonymous
      IssueStatus.sorted.to_a
      User.current = nil
      get '/issue_statuses.json', headers: front_headers
      assert_response :success
      ordinary_body = response.body.b
      get '/issue_statuses.json', headers: front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
      assert_response :no_content
      assert_equal 'approved', response.headers[OWNER_HEADER]
      assert_equal ordinary_body, approved_python_body
    end
  ensure
    status&.update_columns(name: original[0], description: original[1]) if original
  end

  test 'NUL text stays on Rails because SQLite text substr truncates it' do
    require_sqlite_candidate
    status = IssueStatus.find(1)
    original = [status.name, status.description]
    status.update_columns(name: "NUL \u0000 text")
    with_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([])
      get '/issue_statuses.json', headers: front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
      assert_response :success
      assert_nil response.headers[OWNER_HEADER]
    end
  ensure
    status&.update_columns(name: original[0], description: original[1]) if original
  end

  test 'JSON generator method drift refuses owner approval' do
    require_sqlite_candidate
    with_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([])
      original = JSON.method(:generate)
      JSON.define_singleton_method(:generate) do |value, *args|
        encoded = original.call(value, *args)
        encoded.include?('\\u0001') ? encoded.gsub('\\u0001', 'changed') : encoded
      end
      get '/issue_statuses.json', headers: front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
      assert_response :success
      assert_nil response.headers[OWNER_HEADER]
    ensure
      JSON.define_singleton_method(:generate, original) if original
    end
  end

  test 'JSON generator source drift refuses owner approval' do
    require_sqlite_candidate
    with_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([])
      original = Digest::SHA256.method(:file)
      changed = Struct.new(:hexdigest).new('0' * 64)
      target = File.join(Gem.loaded_specs['json'].full_gem_path, 'lib/json/common.rb')
      Digest::SHA256.define_singleton_method(:file) do |path|
        path.to_s == target ? changed : original.call(path)
      end
      get '/issue_statuses.json', headers: front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
      assert_response :success
      assert_nil response.headers[OWNER_HEADER]
    ensure
      Digest::SHA256.define_singleton_method(:file, original) if original
    end
  end

  test 'ActiveSupport JSON escaping drift refuses owner approval' do
    require_sqlite_candidate
    with_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([])
      previous = ActiveSupport::JSON::Encoding.escape_html_entities_in_json
      ActiveSupport::JSON::Encoding.escape_html_entities_in_json = false
      get '/issue_statuses.json', headers: front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
      assert_response :success
      assert_nil response.headers[OWNER_HEADER]
    ensure
      ActiveSupport::JSON::Encoding.escape_html_entities_in_json = previous
    end
  end

  test 'Rack ETag generator drift refuses owner approval' do
    require_sqlite_candidate
    with_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([])
      Rack::ETag.any_instance.stubs(:digest_body).returns('changed')
      get '/issue_statuses.json', headers: front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
      assert_response :success
      assert_nil response.headers[OWNER_HEADER]
    end
  end

  test 'changed Rack ETag middleware options refuse owner approval' do
    require_sqlite_candidate
    with_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([])
      middleware = Rails.application.middleware.find {|item| item.klass == Rack::ETag}
      middleware.stubs(:args).returns(['public, max-age=3600'])
      get '/issue_statuses.json', headers: front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
      assert_response :success
      assert_nil response.headers[OWNER_HEADER]
    end
  end

  test 'unregistered extra hook prevents private status approval' do
    require_sqlite_candidate
    with_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([])
      Redmine::Hook.stubs(:listeners).returns([Object.new])
      get '/issue_statuses.json', headers: front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
      assert_response :success
      assert_nil response.headers[OWNER_HEADER]
      assert_includes response.body, 'issue_statuses'
    end
  end

  test 'duplicate Rack ETag middleware refuses owner approval' do
    require_sqlite_candidate
    with_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([])
      middleware = Rails.application.middleware.find {|item| item.klass == Rack::ETag}
      Rails.application.middleware.stubs(:select).returns([middleware, middleware])
      get '/issue_statuses.json', headers: front_headers.merge(OWNER_HEADER => OWNER_TOKEN)
      assert_response :success
      assert_nil response.headers[OWNER_HEADER]
    end
  end

  private

  def front_headers
    {
      'Host' => PUBLIC_HOST,
      'X-Forwarded-Proto' => 'https',
      'X-Forwarded-Host' => PUBLIC_HOST,
      'X-Forwarded-Port' => '443',
      'X-Forwarded-For' => '127.0.0.1'
    }
  end

  def approved_python_body
    database = File.expand_path(ActiveRecord::Base.connection_db_config.database, Rails.root)
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_issue_status_route import issue_status_approved_json
      sys.stdout.buffer.write(issue_status_approved_json(
          Path(sys.argv[2]), expected_anonymous_id=int(sys.argv[3]),
          expected_count=int(sys.argv[4]), expected_digest=sys.argv[5]))
    PYTHON
    rendered, errors, status = Open3.capture3(
      {'TZ' => 'UTC'}, '/usr/bin/python3', '-c', script,
      Rails.root.join('tools').to_s, database,
      response.headers['X-Redmine-Python-Issue-Status-Json-Anonymous-ID'],
      response.headers['X-Redmine-Python-Issue-Status-Json-Count'],
      response.headers['X-Redmine-Python-Issue-Status-Json-Digest']
    )
    assert status.success?, errors
    rendered.b
  end

  def require_sqlite_candidate
    skip 'The issue status candidate supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
  end

  def with_owner_token
    names = %w[
      REDMINE_PYTHON_FRONT_ISSUE_STATUS_OWNER
      REDMINE_PYTHON_FRONT_ISSUE_STATUS_OWNER_TOKEN
      REDMINE_PYTHON_FRONT_ISSUE_STATUS_PUBLIC_HOST TZ
    ]
    previous = names.index_with {|name| ENV[name]}
    ENV['REDMINE_PYTHON_FRONT_ISSUE_STATUS_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_ISSUE_STATUS_OWNER_TOKEN'] = OWNER_TOKEN
    ENV['REDMINE_PYTHON_FRONT_ISSUE_STATUS_PUBLIC_HOST'] = PUBLIC_HOST
    ENV['TZ'] = 'UTC'
    yield
  ensure
    previous&.each {|name, value| value.nil? ? ENV.delete(name) : ENV[name] = value}
  end

  def assert_python_issue_status_candidate_matches(independent: false)
    statuses = response.parsed_body.fetch('issue_statuses')
    assert_kind_of Array, statuses
    assert_equal IssueStatus.count, statuses.length

    database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
    database = Rails.root.join(database) unless database.absolute?
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_issue_status_route import issue_status_json, issue_status_json_with_oracle
      sys.stdout.buffer.write(
        issue_status_json(Path(sys.argv[2])) if sys.argv[3] == 'independent'
        else issue_status_json_with_oracle(Path(sys.argv[2]), sys.stdin.buffer.read())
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

    assert status.success?, "Python issue status candidate failed (exit #{status.exitstatus})"
    assert response.body == candidate, 'Python issue status JSON differs from Rails bytes'
  end
end
