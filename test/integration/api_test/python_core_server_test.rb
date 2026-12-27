# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'

# Use isolated, committed fixtures because the Python ASGI requests open independent connections.
class Redmine::ApiTest::PythonCoreServerTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  PATHS = %w[
    /issue_statuses /trackers /enumerations/issue_priorities /enumerations/document_categories
    /enumerations/time_entry_activities /projects /projects/ecookbook /projects/1/memberships /memberships/1
    /roles /roles/1 /groups/10 /users/2 /search /projects/1/search /projects/1/issue_categories /issue_categories/1
    /projects/1/wiki/index /projects/1/wiki /projects/1/wiki/CookBook_documentation
    /projects/1/wiki/CookBook_documentation/2 /projects/1/versions /versions/1 /queries
    /issues /projects/1/issues /issues/1 /relations/2 /time_entries /projects/1/time_entries /time_entries/1
    /news /projects/1/news /news/1 /projects/1/documents /documents/1 /projects/1/files /attachments/4
  ].freeze

  def setup
    super
    skip 'Requires an isolated server with a dedicated REST account' unless ENV['REDMINE_SERVER_TEST_PYTHON']

    @config = ActiveRecord::Base.connection_db_config
    assert Rails.env.test?
    assert_match(/_test\z/, @config.database)
    assert_includes %w[postgresql mysql2 trilogy], @config.adapter
    set_fixtures_attachments_directory
    Setting.login_required = '0'
    Setting.default_language = 'en'
    User.anonymous
  end

  test 'direct REST reads match Rails on committed server rows' do
    targets = PATHS.product(%w[json xml]).map do |path, format|
      "#{path}.#{format}" + (path.end_with?('/search') ? '?q=recipe' : '')
    end
    targets += %w[/projects.json?is_public=1 /projects/1.xml?include=trackers,issue_categories,enabled_modules
                  /issues/1.json?include=journals,attachments,relations,children,allowed_statuses
                  /issues/2.json?include=changesets /issues.xml?status_id=*&limit=2 /issues.json?subject=~recipe /users/2.xml?include=memberships
                  /projects/1/files.xml?sort=size:desc /projects/1/files.json?sort=downloads:desc,filename /time_entries.xml?issue_id=1 /search.json?q=recipe&offset=99]
    compare_reads(targets)
    role = Role.generate!(:permissions => [:view_issues, :manage_issue_relations])
    member = Member.create!(:project => Project.find(1), :principal => Group.anonymous, :roles => [role])
    compare_reads(%w[/issues/2/relations.json /issues/2/relations.xml])
  ensure
    member&.destroy!
    role&.destroy!
  end

  test 'an administrator can read journal details without a project role' do
    https!
    user = User.generate!(:language => 'en', :admin => true)
    key = Token.create!(:user => user, :action => 'api')
    compare_reads(%w[/issues/1.json?include=journals /issues/1.xml?include=journals],
                  'X-Redmine-API-Key' => key.value)
  ensure
    https!(false)
    user&.destroy!
  end

  test 'direct API key and OAuth requests enforce live permissions and revocation' do
    https!
    user = User.generate!
    project = Project.generate!(:is_public => false)
    membership = User.add_to_project(user, project, Role.find(1))
    key = Token.create!(:user => user, :action => 'api')
    key.update_column(:updated_on, 5.minutes.ago)
    before = key.reload.updated_on
    path = "/projects/#{project.id}.json"
    assert_equal 401, native([path]).first['status']
    headers = {'X-Redmine-API-Key' => key.value}
    assert_equal 200, native([path], headers).first['status']
    assert_operator key.reload.updated_on, :>, before
    compare_reads([path, '/projects.xml?is_public=0', '/issues/1.json', '/trackers.xml'], headers)
    application = Doorkeeper::Application.create!(
      :name => 'Direct REST', :redirect_uri => 'http://localhost/callback', :scopes => 'view_project'
    )
    token = Doorkeeper::AccessToken.create!(
      :application_id => application.id, :resource_owner_id => user.id, :scopes => 'view_project', :expires_in => 7200
    )
    bearer = {'Authorization' => "Bearer #{token.plaintext_token}"}
    compare_reads([path], bearer)
    token.revoke
    assert_equal 401, native([path], bearer).first['status']
    membership.destroy!
    key.update_column(:updated_on, 5.minutes.ago)
    before = key.reload.updated_on
    assert_equal 503, native(['/trackers.json'], headers, :fail_render => true).first['status']
    assert_equal before, key.reload.updated_on
    assert_equal 403, native([path], headers).first['status']
    assert_operator key.reload.updated_on, :>, before
    key.destroy!
    assert_equal 401, native([path], headers).first['status']
    set_fixtures_attachments_directory
    Setting.login_required = '1'
    assert_equal 401, native(['/trackers.json']).first['status']
    Setting.rest_api_enabled = '0'
    assert_equal 403, native(['/trackers.json']).first['status']
  ensure
    https!(false)
    token&.destroy!
    application&.destroy!
    project&.reload&.destroy!
    user&.destroy!
  end

  private

  def compare_reads(paths, headers={})
    results = native(paths, headers)
    assert_equal paths.size, results.size
    errors = []
    paths.zip(results).each do |path, result|
      get path, :headers => headers
      if result['status'] != 200 || response.status != 200
        errors << "#{path} Python #{result['status']} Rails #{response.status}"
      elsif result['digest'] != Digest::SHA256.hexdigest(response.body)
        errors << "#{path} body mismatch"
      else
        assert_equal response.headers['Content-Type'], result['media'], path
        assert_equal 'private, no-store', result['cache'] if headers.any?
      end
    end
    assert_empty errors, errors.join("\n")
  end

  def native(paths, headers={}, fail_render: false)
    options = @config.configuration_hash
    postgres = @config.adapter == 'postgresql'
    settings = {
      'REDMINE_PYTHON_CORE_DB_ENGINE' => postgres ? 'postgresql' : 'mysql',
      'REDMINE_PYTHON_CORE_DB_SOCKET' => options.fetch(postgres ? :host : :socket),
      'REDMINE_PYTHON_CORE_DB_NAME' => @config.database,
      'REDMINE_PYTHON_CORE_DB_USER' => ENV.fetch('REDMINE_SERVER_TEST_READER'),
      'REDMINE_PYTHON_CORE_FILES' => Attachment.storage_path.to_s,
      'REDMINE_PYTHON_CORE_PUBLIC_HOST' => 'www.example.com'
    }
    %w[PROJECT ISSUE CATALOG].each {|mode| settings["REDMINE_PYTHON_CORE_#{mode}_MODE"] = 'oauth+api-key'}
    output, error, status = Open3.capture3(
      settings, ENV.fetch('REDMINE_SERVER_TEST_PYTHON'), '-I', '-B', '-c', script, Rails.root.join('tools').to_s,
      :stdin_data => JSON.generate([paths, headers, fail_render])
    )
    assert status.success?, error.lines.last
    JSON.parse(output)
  end

  def script
    <<~PYTHON
      import asyncio, hashlib, json, sys
      import httpx
      sys.path.insert(0, sys.argv[1])
      from python_core import create_app

      async def run():
          paths, headers, fail_render = json.load(sys.stdin)
          if fail_render:
              import python_catalog
              python_catalog.MAX_BODY = 1
          app = create_app()
          results = []
          async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                       base_url=("https" if headers else "http") + "://www.example.com") as client:
              for path in paths:
                  response = await client.get(path, headers=headers)
                  if path == "/trackers.json" and not headers and response.status_code == 200:
                      head = await client.head(path)
                      assert head.status_code == 200 and not head.content
                      assert head.headers["content-length"] == str(len(response.content))
                      check = await client.get(path, headers={"If-None-Match": response.headers["etag"]})
                      assert check.status_code == 304 and not check.content
                  results.append(dict(status=response.status_code, media=response.headers.get("content-type"),
                                      cache=response.headers.get("cache-control"),
                                      digest=hashlib.sha256(response.content).hexdigest()))
          print(json.dumps(results))

      asyncio.run(run())
    PYTHON
  end
end
