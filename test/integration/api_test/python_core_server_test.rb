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

  test 'direct project saves maintain the Rails hierarchy and reject partial changes' do
    skip 'Requires the dedicated writer' unless ENV['REDMINE_SERVER_TEST_WRITER']

    https!
    user = User.generate!(:language => 'en', :admin => true)
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    attrs = {:name => 'Server project', :identifier => 'write-server', :is_public => false, :tracker_ids => [1],
             :enabled_module_names => %w[issue_tracking wiki]}
    with_busy_writer do
      assert_save 503, 'POST', '/projects.json', :project => attrs
    end
    assert_not Project.exists?(:identifier => 'write-server')
    assert_equal 401, native(['/projects.json'], {}, :method => 'POST', :payload => {:project => attrs}).first['status']
    assert_save 201, 'POST', '/projects.json', :project => attrs
    project = Project.find_by!(:identifier => 'write-server')
    assert_equal [1], project.tracker_ids
    assert_equal 'Wiki', project.wiki.start_page
    assert_not project.is_public?
    assert_save 422, 'POST', '/projects.json', :project => attrs
    assert_save 204, 'PATCH', '/projects/write-server.xml', :project => {:name => 'Updated', :parent_id => 1}
    assert_equal 'Updated', project.reload.name
    assert_equal 1, project.parent_id
    assert_includes Project.find(1).descendants, project
    compare_reads(['/projects/write-server.json?include=trackers,enabled_modules'], @headers)
    %w[close reopen archive unarchive].zip([5, 1, 9, 1]).each do |action, expected|
      assert_save 204, 'PUT', "/projects/write-server/#{action}.json"
      assert_equal expected, project.reload.status
    end
    assert_save 405, 'DELETE', '/projects/write-server.json'
    Setting.notified_events = []
    Setting.webhooks_enabled = '0'
    attrs = {:subject => 'Parent', :project_id => project.id, :tracker_id => 1}
    assert_save 201, 'POST', '/issues.json', :issue => attrs
    parent = project.issues.find_by!(:subject => 'Parent')
    child = attrs.merge(:subject => 'Child', :parent_issue_id => parent.id)
    assert_save 201, 'POST', '/issues.xml', :issue => child
    assert_equal ['Child'], parent.reload.children.pluck(:subject)
    assert_equal 4, parent.rgt
    child = parent.children.first
    assert_save 204, 'PATCH', "/issues/#{child.id}.json", :issue => {:parent_issue_id => ''}
    assert_nil child.reload.parent_id
    assert_equal 2, parent.reload.rgt
    assert_save 204, 'PATCH', "/issues/#{child.id}.json", :issue => {:parent_issue_id => parent.id}
    assert_equal parent.id, child.reload.root_id
  ensure
    https!(false)
    project&.reload&.destroy!
    user&.destroy!
  end

  test 'direct issue saves match Rails with OAuth scopes and workflow requirements' do
    skip 'Requires the dedicated writer' unless ENV['REDMINE_SERVER_TEST_WRITER']

    https!
    user = User.generate!(:language => 'en')
    project = Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1])
    role = Role.generate!(:permissions => [:view_issues, :add_issues])
    User.add_to_project(user, project, role)
    WorkflowTransition.create!(:role_id => role.id, :tracker_id => 1, :old_status_id => 0, :new_status_id => 5)
    WorkflowPermission.create!(:role_id => role.id, :tracker_id => 1, :old_status_id => 5,
                               :field_name => 'description', :rule => 'required')
    app = Doorkeeper::Application.create!(
      :name => 'Write Issue', :redirect_uri => 'http://localhost/callback', :scopes => 'view_issues add_issues'
    )
    Setting.notified_events = []
    Setting.webhooks_enabled = '0'
    %w[view_issues add_issues].each do |scope|
      token = Doorkeeper::AccessToken.create!(
        :application_id => app.id, :resource_owner_id => user.id, :scopes => scope, :expires_in => 7200
      )
      @headers = {'Authorization' => "Bearer #{token.plaintext_token}"}
      attrs = {:subject => 'Workflow', :project_id => project.id}
      assert_save(scope == 'add_issues' ? 422 : 403, 'POST', '/issues.json', :issue => attrs)
      attrs[:description] = 'Required'
      post '/issues.json', :params => {:issue => attrs}, :headers => @headers, :as => :json
      assert_response(scope == 'add_issues' ? 201 : 403)
      assert_save response.status, 'POST', '/issues.json', :issue => attrs
      token.revoke
      assert_save 401, 'POST', '/issues.json', :issue => attrs
    end
    fields = %w[subject description project_id tracker_id author_id status_id priority_id done_ratio is_private]
    records = project.issues.order(:id).map {|issue| issue.attributes.slice(*fields)}
    assert_equal 2, records.size
    assert_equal records.first, records.last
  ensure
    https!(false)
    if app
      Doorkeeper::AccessToken.where(:application_id => app.id).delete_all
      app.destroy!
    end
    project&.reload&.destroy!
    role&.destroy!
    user&.destroy!
  end

  test 'direct issue saves commit notifications and history and enforce capacity and locking' do
    skip 'Requires the dedicated writer' unless ENV['REDMINE_SERVER_TEST_WRITER']

    https!
    user = User.generate!(:language => 'en', :admin => true)
    reader = User.generate!(:language => 'en', :mail_notification => 'all')
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    project = Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1])
    role = Role.generate!(:permissions => [:view_issues, :use_webhooks])
    User.add_to_project(reader, project, role)
    hook = Webhook.new(:user => reader, :events => %w[issue.created issue.updated], :active => true,
                       :url => 'https://receiver.example/issue')
    hook.save!(:validate => false)
    hook.projects << project
    %w[python_issue_notifications python_issue_updates python_webhook_deliveries].each do |table|
      assert_equal 0, ActiveRecord::Base.connection.select_value("SELECT COUNT(*) FROM #{table} WHERE state='pending'")
    end
    Setting.notified_events = %w[issue_added issue_updated]
    Setting.webhooks_enabled = '1'
    attrs = {:project_id => project.id, :subject => 'Server issue', :tracker_id => 1, :watcher_user_ids => [reader.id]}
    denied = native(['/issues.json'], @headers, :method => 'POST', :payload => {:issue => attrs}, :fail_render => true)
    assert_equal 503, denied.first['status']
    assert_equal 0, project.issues.count
    assert_equal 0, queued('python_webhook_deliveries', 'webhook_id', hook.id, reader.id)
    assert_save 201, 'POST', '/issues.json', :issue => attrs
    issue = project.issues.find_by!(:subject => 'Server issue')
    assert_equal user.id, issue.author_id
    assert issue.watched_by?(reader)
    assert_equal issue.id, issue.root_id
    assert_equal 1, queued('python_issue_notifications', 'issue_id', issue.id, reader.id)
    assert_equal [true], native([], @headers, :method => 'CREATION_MAIL')
    limit = IssueBoardLimit.create!(:project => project, :issue_status_id => issue.status_id, :maximum_issues => 1)
    assert_save 422, 'POST', '/issues.json', :issue => attrs
    assert_equal 1, project.issues.count
    limit.destroy!
    path = "/issues/#{issue.id}.json"
    update = {:subject => 'Edited', :notes => 'Review', :lock_version => issue.lock_version}
    assert_save 204, 'PUT', path, :issue => update
    assert_equal 'Edited', issue.reload.subject
    assert_equal ['Review'], issue.journals.pluck(:notes)
    assert_equal 1, queued('python_issue_updates', 'issue_id', issue.id, reader.id)
    assert_equal 2, queued('python_webhook_deliveries', 'webhook_id', hook.id, reader.id)
    assert_save 422, 'PATCH', path, :issue => update.merge(:subject => 'Stale')
    assert_equal 'Edited', issue.reload.subject
    assert_equal 1, issue.journals.count
    compare_reads([path + '?include=journals,watchers'], @headers)
    assert_equal [true, 'skipped', 'sent', 1], native([], @headers, :method => 'WORKERS')
    assert_equal 0, queued('python_issue_updates', 'issue_id', issue.id, reader.id)
    assert_equal 0, queued('python_webhook_deliveries', 'webhook_id', hook.id, reader.id)
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => reader, :action => 'api').value}
    assert_save 403, 'POST', '/issues.json', :issue => attrs
    assert_equal 1, project.issues.count
  ensure
    https!(false)
    hook&.destroy!
    project&.reload&.destroy!
    reader&.destroy!
    user&.destroy!
    role&.destroy!
  end

  private

  def with_busy_writer
    connection = ActiveRecord::Base.connection
    if @config.adapter == 'postgresql'
      assert connection.select_value('SELECT pg_try_advisory_lock(734613, 1)')
      release = 'SELECT pg_advisory_unlock(734613, 1)'
    else
      lock = "CONCAT('redmine:', MD5(DATABASE()))"
      assert_equal 1, connection.select_value("SELECT GET_LOCK(#{lock}, 0)")
      release = "SELECT RELEASE_LOCK(#{lock})"
    end
    yield
  ensure
    connection.execute(release) if release
  end

  def queued(table, column, id, user)
    ActiveRecord::Base.connection.select_value(
      "SELECT COUNT(*) FROM #{table} WHERE #{column}=#{id} AND user_id=#{user} AND state='pending'"
    )
  end

  def assert_save(expected, method, path, payload=nil)
    result = native([path], @headers, :method => method, :payload => payload).first
    assert_equal expected, result['status'], "#{method} #{path}"
  end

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

  def native(paths, headers={}, fail_render: false, method: 'GET', payload: nil)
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
    if method != 'GET'
      settings['REDMINE_PYTHON_CORE_DB_WRITER'] = ENV.fetch('REDMINE_SERVER_TEST_WRITER')
      %w[PROJECT_WRITE ISSUE_WRITE ISSUE_UPDATE].each do |mode|
        settings["REDMINE_PYTHON_CORE_#{mode}_MODE"] = 'oauth+api-key'
      end
    end
    output, error, status = Open3.capture3(
      settings, ENV.fetch('REDMINE_SERVER_TEST_PYTHON'), '-I', '-B', '-c', script, Rails.root.join('tools').to_s,
      :stdin_data => JSON.generate([paths, headers, fail_render, method, payload])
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
          paths, headers, fail_render, method, payload = json.load(sys.stdin)
          if fail_render:
              import python_catalog
              python_catalog.MAX_BODY = 1
          app = create_app()
          if method in ("WORKERS", "CREATION_MAIL"):
              from unittest.mock import patch
              from python_core_issue_mail import queue, updates
              from python_core_webhooks import deliver_next
              with patch("smtplib.SMTP") as relay, patch("python_core_webhook_http.post", return_value="sent") as post:
                  if method == "CREATION_MAIL":
                      print(json.dumps([queue.deliver_next(app.database, 1234)]))
                      assert relay.return_value.send_message.call_count == 1
                      return
                  sent = updates.deliver_next(app.database, 1234)
                  assert relay.return_value.send_message.call_count == 1
                  outcomes = [deliver_next(app.database, None) for _ in range(2)]
                  print(json.dumps([sent, *outcomes, post.call_count]))
                  return
          results = []
          async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                       base_url=("https" if headers else "http") + "://www.example.com") as client:
              for path in paths:
                  response = await client.request(method, path, headers=headers, json=payload)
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
