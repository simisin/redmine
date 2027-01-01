# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require_relative 'python_mail_comparison'
require 'csv'
require 'open3'
require 'tmpdir'
require 'redmine/git_host/db_identity'

# Use isolated, committed fixtures because the Python ASGI requests open independent connections.
class Redmine::ApiTest::PythonCoreServerTest < Redmine::ApiTest::Base
  include PythonMailComparison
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
    if @config.adapter != 'postgresql'
      offset = ActiveRecord::Base.connection.select_value('SELECT TIMESTAMPDIFF(SECOND, UTC_TIMESTAMP(), NOW())')
      assert_equal 0, offset, 'Set the Rails MySQL session time_zone to +00:00 before loading test data'
    end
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

  test 'direct project filter arrays follow Rails membership and bookmark changes' do
    https!
    user = User.generate!(:language => 'en')
    project = Project.generate!(:is_public => false)
    membership = User.add_to_project(user, project, Role.find(1))
    key = Token.create!(:user => user, :action => 'api')
    headers = {'X-Redmine-API-Key' => key.value}
    user.pref[:bookmarked_project_ids] = "1,#{project.id}"
    user.pref.save!
    paths = %w[
      /projects.json?f[]=&limit=2&group_by=is_public&sort=identifier
      /projects.xml?f[]=&group_by=is_public&sort=name,is_public:desc
      /projects.json?f[]=id&op[id]=%3D&v[id][]=mine
      /projects.xml?fields[]=id&operators[id]=%3D&values[id][]=bookmarks
      /projects.json?f[]=id&op[id]=%3D&v[id][]=mine&v[id][]=1&include=enabled_modules
      /projects.xml?f[]=is_public&op[is_public]=%3D&v[is_public][]=0
      /projects.json?f[]=parent_id&op[parent_id]=!&v[parent_id][]=1&sort=identifier
      /projects.xml?f[]=name&op[name]=~&v[name][]=cook
    ]
    compare_reads(paths, headers)
    membership.destroy!
    user.pref[:bookmarked_project_ids] = '3'
    user.pref.save!
    compare_reads(paths, headers)
  ensure
    https!(false)
    project&.reload&.destroy!
    user&.destroy!
  end

  test 'direct filter arrays match Rails on committed issue and time entry rows' do
    https!
    @time = true
    admin = User.generate!(:admin => true, :language => 'en')
    key = Token.create!(:user => admin, :action => 'api')
    paths = %w[
      /issues.json?set_filter=1&f[]=&limit=3&page=2
      /issues.xml?fields[]=tracker_id&operators[tracker_id]=%3D&values[tracker_id][]=1&values[tracker_id][]=2
      /issues.json?f[]=status_id&op[status_id]=o&f[]=author_id&op[author_id]=!&v[author_id][]=me
      /issues.xml?f[]=status_id&op[status_id]=ev&v[status_id][]=1
      /issues.json?f[]=project_id&op[project_id]=%3D&v[project_id][]=1&v[project_id][]=3
      /projects/1/issues.xml?f[]=subproject_id&op[subproject_id]=!*
      /time_entries.json?f[]=spent_on&op[spent_on]=%3E%3C&v[spent_on][]=2007-03-12&v[spent_on][]=2007-03-23
      /time_entries.xml?f[]=user_id&op[user_id]=!&v[user_id][]=me&sort=hours:desc
      /time_entries.json?f[]=issue.tracker_id&op[issue.tracker_id]=%3D&v[issue.tracker_id][]=1
      /projects/1/time_entries.xml?f[]=subproject_id&op[subproject_id]=!*
    ]
    headers = {'X-Redmine-API-Key' => key.value}
    compare_reads(paths, headers)
    key.destroy!
    # Public lists fall back to anonymous visibility when the key is unknown.
    public_paths = [paths.first, paths.last]
    fallback = native(public_paths, headers)
    assert_equal [200, 200], fallback.pluck('status')
    assert_equal native(public_paths).pluck('digest'), fallback.pluck('digest')
    Setting.login_required = '1'
    assert_equal [401, 401], native(public_paths, headers).pluck('status')
  ensure
    https!(false)
    admin&.destroy!
  end

  test 'direct versions match Rails when insertion order differs from ID order' do
    project = Project.generate!(:is_public => true, :enabled_module_names => ['issue_tracking'])
    first_id = Version.maximum(:id).to_i + 1
    Version.generate!(:id => first_id + 1, :project => project)
    Version.generate!(:id => first_id, :project => project)
    compare_reads(%w[json xml].map {|format| "/projects/#{project.id}/versions.#{format}"})
  ensure
    project&.reload&.destroy!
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

  test 'direct issue mentions compare literal logins before database lookup' do
    skip 'Requires the dedicated writer' unless ENV['REDMINE_SERVER_TEST_WRITER']

    https!
    actor = User.generate!(:admin => true)
    actor.pref.update!(:no_self_notified => '1')
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => actor, :action => 'api').value}
    reader = User.generate!(:login => 'mention-reader', :mail_notification => 'only_my_events')
    project = Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1])
    role = Role.generate!(:permissions => [:view_issues])
    User.add_to_project(reader, project, role)
    with_settings(:notified_events => %w[issue_added issue_updated], :webhooks_enabled => '0',
                  :text_formatting => 'common_mark') do
      mention = "@#{reader.login}"
      old = mention.upcase
      attrs = {:project_id => project.id, :subject => 'Server mentions', :description => "(#{old}),", :tracker_id => 1}
      assert_save 201, 'POST', '/issues.json', :issue => attrs
      issue = project.issues.find_by!(:subject => attrs[:subject])
      User.current = actor
      reference = Issue.new(:project => project, :author => actor, :tracker_id => 1)
      reference.send(:get_mentioned_users, nil, attrs[:description])
      expected = reference.mentioned_users.map(&:mail)
      assert_equal expected.size, queued('python_issue_notifications', 'issue_id', issue.id, reader.id)
      assert_equal expected, native([], @headers, :method => 'MENTION_MAIL')
      path = "/issues/#{issue.id}.json"
      text = "確認#{mention}、お願いします"
      assert_save 204, 'PATCH', path, :issue => {:description => text}
      reference.send(:get_mentioned_users, attrs[:description], text)
      assert_equal [reader], reference.mentioned_users.to_a
      assert_equal [reader.mail], native([], @headers, :method => 'MENTION_MAIL')
      assert_save 204, 'PATCH', path, :issue => {:description => "Review #{mention}."}
      assert_save 204, 'PATCH', path, :issue => {:notes => text, :private_notes => true}
      assert_equal 0, queued('python_issue_updates', 'issue_id', issue.id, reader.id)
      assert_save 204, 'PATCH', path, :issue => {:notes => text}
      assert_equal 1, queued('python_issue_updates', 'issue_id', issue.id, reader.id)
      reader.update!(:mail_notification => 'none')
      assert_equal [], native([], @headers, :method => 'MENTION_MAIL')
      assert_equal 0, queued('python_issue_updates', 'issue_id', issue.id, reader.id)
    end
  ensure
    User.current = nil
    https!(false)
    project&.reload&.destroy!
    reader&.destroy!
    actor&.destroy!
    role&.destroy!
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
    Setting.plain_text_mail = '0'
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
    sent, created, mid, reference = native([], @headers, :method => 'CREATION_MAIL')
    assert sent
    root = "<#{Mailer.message_id_for(issue, reader)}>"
    assert_equal [root, root], [mid, reference]
    assert_equal "#{issue.tracker} ##{issue.id}: Server issue", Nokogiri::HTML.fragment(created).at_css('h1 a').text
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
    sent, first, second, count, text, html, mid, reference = native([], @headers, :method => 'WORKERS')
    assert_equal ["<#{Mailer.message_id_for(issue.journals.sole, reader)}>", root], [mid, reference]
    assert_equal [true, 'skipped', 'sent', 1], [sent, first, second, count]
    change = 'Subject changed from Server issue to Edited'
    assert_includes text.lines.map(&:strip), change
    fragment = Nokogiri::HTML.fragment(html)
    assert_equal change, fragment.at_css('ul.journal.details li').text
    assert_equal "#{issue.tracker} ##{issue.id}: Edited", fragment.at_css('h1 a').text
    assert_equal 'open', fragment.at_css('h1 .badge-status-open').text
    assert_includes fragment.css('ul.details:not(.journal) li').map(&:text), "Status: #{issue.status}"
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

  test 'direct time entries match Rails and allow inline issue time' do
    skip 'Requires the dedicated writer' unless ENV['REDMINE_SERVER_TEST_WRITER']

    https!
    user = User.generate!(:language => 'en', :admin => true)
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    @time = true
    Setting.notified_events = []
    project = Project.generate!(:enabled_module_names => %w[issue_tracking time_tracking], :tracker_ids => [1])
    issue = Issue.generate!(:project => project, :tracker_id => 1)
    path = "/issues/#{issue.id}/time_entries.json"
    attrs = {:time_entry => {:hours => '1:30', :activity_id => 9, :spent_on => '2025-01-05', :comments => 'Direct'}}
    post path, :params => attrs, :headers => @headers, :as => :json
    assert_response :created
    failed = native([path], @headers, :method => 'POST', :payload => attrs, :fail_render => true).first
    assert_equal 503, failed['status']
    assert_equal 1, issue.time_entries.count
    assert_save 201, 'POST', path, attrs
    entries = issue.time_entries.order(:id).to_a
    assert_equal 2, entries.length
    fields = %w[project_id issue_id user_id author_id hours activity_id comments spent_on tyear tmonth tweek]
    assert_equal entries.first.attributes.slice(*fields), entries.last.attributes.slice(*fields)
    entry = entries.last
    item = "/time_entries/#{entry.id}.xml"
    assert_save 422, 'PATCH', item, :time_entry => {:hours => '-1'}
    assert_equal 1.5, entry.reload.hours
    assert_save 204, 'PUT', item, :time_entry => {:hours => '2:15'}
    assert_equal 2.25, entry.reload.hours
    compare_reads([item], @headers)
    assert_save 204, 'DELETE', item
    assert_not TimeEntry.exists?(entry.id)
    assert_save 204, 'PUT', "/issues/#{issue.id}.json",
                :issue => {:notes => 'With time'}, :time_entry => {:hours => '30m', :activity_id => 9}
    assert_equal [1.5, 0.5], issue.time_entries.order(:id).pluck(:hours)
    role = Role.generate!(:permissions => [:view_issues])
    User.add_to_project(user, project, role)
    user.update_column(:admin, false)
    post path, :params => attrs, :headers => @headers, :as => :json
    assert_response :forbidden
    assert_save 403, 'POST', path, attrs
    assert_equal 2, issue.time_entries.count
  ensure
    https!(false)
    project&.reload&.destroy!
    user&.destroy!
    role&.destroy!
  end

  test 'direct browser CSV imports persist issue time and user records without REST access' do
    project = created = nil
    with_browser_user do |admin, password|
      admin.update_column(:admin, true)
      @browser_modes = {
        'ISSUE_MODE' => 'read', 'ISSUE_WRITE_MODE' => 'create', 'ISSUE_IMPORT_MODE' => 'import',
        'TIME_MODE' => 'edit', 'TIME_IMPORT_MODE' => 'import',
        'USER_ADMIN_MODE' => 'edit', 'USER_IMPORT_MODE' => 'import'
      }
      with_settings(:rest_api_enabled => '0', :notified_events => [], :webhooks_enabled => '0') do
        Tempfile.create('import-key') do |key|
          key.binmode
          key.write(SecureRandom.random_bytes(32))
          key.flush
          @import_key = File.realpath(key.path)
          browser_login(admin, password)
          project = Project.generate!(:enabled_module_names => %w[issue_tracking time_tracking], :tracker_ids => [1])
          issue = browser_csv(admin, '/issues', "Subject;Key\nCSV plan;1\n",
                              {'subject' => '0', 'tracker' => 'value:1'}, project)
          assert_equal ['CSV plan', admin.id], project.issues.find(issue).attributes.values_at('subject', 'author_id')
          entry = browser_csv(admin, '/time_entries', "Date;Hours;Issue\n2025-01-05;1:30;#{issue}\n",
                              {'spent_on' => '0', 'hours' => '1', 'issue_id' => '2',
                               'activity' => 'value:9', 'user' => "value:#{admin.id}"}, project)
          assert_equal [1.5, issue], project.time_entries.find(entry).attributes.values_at('hours', 'issue_id')
          id = browser_csv(admin, '/users', "Login;First;Last;Mail\nbrowsercsv;CSV;Worker;browsercsv@example.org\n",
                           {'login' => '0', 'firstname' => '1', 'lastname' => '2', 'mail' => '3'}, nil, password)
          created = User.find(id)
          assert_equal 'browsercsv@example.org', created.mail
          assert_not created.admin?
        end
      end
    end
  ensure
    created&.destroy!
    project&.reload&.destroy!
  end

  test 'direct CSV imports preserve issue trees and links across batches and isolate failed rows' do
    skip 'Requires the dedicated writer' unless ENV['REDMINE_SERVER_TEST_WRITER']

    https!
    @selection_modes = %w[ISSUE_WRITE CATEGORY_WRITE VERSION_WRITE RELATION_WRITE]
    user = User.generate!(:language => 'en', :admin => true)
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    project = Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1])
    assert_save 200, 'GET', "/issues/imports/new?project_id=#{project.id}"
    csv = "Subject;Key;Parent;Next;Category;Version\nChild;a;g;;Reports;Release\nSource;b;;f;;\n" \
          ";c;;;Discard;Unused\nFourth;d;;;;\nFifth;e;;;;\nTarget;f;;;;\nRoot;g;;;;\n"
    record = stage_csv('IssueImport', csv, project)
    run = map_csv(record, 'tracker' => 'value:1', 'subject' => '0', 'unique_id' => '1', 'parent_issue_id' => '2',
                  'relation_relates' => '3', 'category' => '4', 'fixed_version' => '5',
                  'create_categories' => '1', 'create_versions' => '1')
    first = csv_params(run)
    @selection_modes.delete('RELATION_WRITE')
    assert_save 403, 'POST', run, first
    assert_empty record.items
    @selection_modes << 'RELATION_WRITE'
    failed = native([run], @headers, :method => 'POST', :payload => first, :fail_event => true).first
    assert_equal 503, failed['status']
    assert_empty project.issues
    assert_empty record.items.reload
    assert_save 302, 'POST', run, first
    assert_equal [7, 1, 2, 3, 4], record.items.order(:id).pluck(:position)
    assert_equal ['Reports'], project.issue_categories.pluck(:name)
    assert_equal ['Release'], project.versions.pluck(:name)
    assert_save 409, 'POST', run, first
    assert_save 302, 'POST', run, csv_params(run)
    assert_includes issue_page("/imports/#{record.filename}").text, '6 saved, 1 failed'
    ids = record.items.reload.pluck(:unique_id, :obj_id).to_h
    assert_equal %w[a b c d e f g], ids.keys.sort
    assert_nil ids['c']
    assert_equal ids['g'], Issue.find(ids['a']).parent_id
    assert IssueRelation.exists?(:issue_from_id => ids['b'], :issue_to_id => ids['f'], :relation_type => 'relates')
    assert record.reload.finished?
    assert_not record.settings.key?('data')
  ensure
    https!(false)
    record&.destroy!
    project&.reload&.destroy!
    user&.destroy!
  end

  test 'direct CSV imports enforce time upload ownership and clear staged data' do
    skip 'Requires the dedicated writer' unless ENV['REDMINE_SERVER_TEST_WRITER']

    https!
    @selection_modes = %w[TIME_ENTRY TIME_ENTRY_WRITE]
    user = User.generate!(:language => 'en', :admin => true)
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    other = User.generate!(:admin => true)
    headers = {'X-Redmine-API-Key' => Token.create!(:user => other, :action => 'api').value}
    project = Project.generate!(:enabled_module_names => %w[issue_tracking time_tracking], :tracker_ids => [1])
    issue = Issue.generate!(:project => project, :tracker_id => 1)
    csv = "Date;Hours;Issue;Note\n2025-01-05;1:30;#{issue.id};\"Plan; review\"\n2025-01-06;bad;;Skip\n"
    previous = stage_csv('TimeEntryImport', csv, project)
    cancelled = stage_csv('TimeEntryImport', csv, project)
    assert previous.reload.finished?
    assert_not previous.settings.key?('data')
    path = "/imports/#{cancelled.filename}/settings"
    assert_equal 404, native([path], headers).first['status']
    original = cancelled.filename
    cancelled.update_column(:filename, 'A' * 40)
    assert_save 404, 'GET', "/imports/#{'a' * 40}/settings"
    cancelled.update_column(:filename, original)
    assert_save 302, 'POST', path, csv_params(path, 'cancel')
    assert cancelled.reload.finished?
    assert_not cancelled.settings.key?('data')
    record = stage_csv('TimeEntryImport', csv, project)
    run = map_csv(record, 'activity' => 'value:9', 'spent_on' => '0', 'hours' => '1',
                  'issue_id' => '2', 'comments' => '3', 'user' => "value:#{user.id}")
    data = csv_params(run)
    assert_save 302, 'POST', run, data
    assert_save 302, 'POST', run, data
    assert_includes issue_page("/imports/#{record.filename}").text, '1 saved, 1 failed'
    assert_equal [[1.5, 'Plan; review', issue.id]], project.time_entries.pluck(:hours, :comments, :issue_id)
    assert_not record.reload.settings.key?('data')
  ensure
    https!(false)
    [previous, cancelled, record].compact.each(&:destroy!)
    project&.reload&.destroy!
    other&.destroy!
    user&.destroy!
  end

  test 'direct CSV imports keep user rows private and reject duplicate accounts' do
    skip 'Requires the dedicated writer' unless ENV['REDMINE_SERVER_TEST_WRITER']

    https!
    @selection_modes = %w[USER_INDEX USER_IMPORT]
    user = User.generate!(:language => 'en')
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    record = nil
    Tempfile.create('import-key') do |key|
      key.binmode
      key.write(SecureRandom.random_bytes(32))
      key.flush
      @import_key = File.realpath(key.path)
      assert_save 403, 'GET', '/users/imports/new'
      user.update_column(:admin, true)
      assert_save 200, 'GET', '/users/imports/new'
      csv = "Login;First;Last;Mail\ncsvworker;CSV;Worker;worker@example.org\n" \
            "CSVWORKER;Second;User;second@example.org\nanother;Third;User;WORKER@example.org\n"
      record = stage_csv('UserImport', csv)
      assert_not_includes Base64.strict_decode64(record.settings.fetch('data')), 'csvworker'
      run = map_csv(record, 'login' => '0', 'firstname' => '1', 'lastname' => '2', 'mail' => '3')
      assert_not_includes issue_page(run).text, 'csvworker'
      params = csv_params(run)
      user.update_column(:admin, false)
      assert_save 403, 'POST', run, params
      user.update_column(:admin, true)
      assert_save 302, 'POST', run, params
      assert_includes issue_page("/imports/#{record.filename}").text, '1 saved, 2 failed'
      assert_not record.reload.settings.key?('data')
      created = User.find_by!(:login => 'csvworker')
      assert_equal 'worker@example.org', created.mail
      assert_not created.admin?
    end
  ensure
    https!(false)
    User.where(:id => record.items.pluck(:obj_id)).destroy_all if record
    record&.destroy!
    user&.destroy!
  end

  test 'direct browser time enforces form scope, refreshes sessions and rechecks access on bulk writes' do
    role = nil
    with_time_browser do |user, project|
      permissions = [:view_issues, :view_time_entries, :log_time, :edit_own_time_entries]
      role = Role.generate!(:permissions => permissions)
      User.add_to_project(user, project, role)
      user.update_column(:admin, false)
      issue = Issue.generate!(:project => project, :tracker_id => 1)
      path = "/issues/#{issue.id}/time_entries"
      list = "/projects/#{project.identifier}/time_entries"
      assert browse('/my/account').at_css('a[href="/time_entries"]')
      assert browse('/my/page').at_css('a[href="/time_entries"]')
      @browser_time = 'read'
      assert_not browse(list).at_css('a[href$="/time_entries/new"]')
      browse("#{path}/new", :status => 403)
      browse(path, {'time_entry[hours]' => '2'}, :status => 405)
      @browser_time = 'edit'
      attrs = {'time_entry[activity_id]' => '9', 'time_entry[hours]' => '1:30', 'time_entry[spent_on]' => '2025-01-05'}
      data = browser_fields("#{path}/new", path).merge(attrs)
      browse(list, data, :status => 403)
      browse(path, data, :status => 403, :origin => 'https://other.example.net')
      browse(path, data.merge('time_entry[hours]' => '-1'), :status => 422)
      assert_empty project.time_entries
      token = Token.find_by!(:user => user, :action => 'session')
      token.update_columns(:created_on => 3.minutes.ago, :updated_on => 2.minutes.ago)
      before = token.updated_on
      with_busy_writer {browse(path, data, :status => 503)}
      browse(path, data, :status => 302, :location => "/projects/#{project.id}/time_entries")
      assert_operator token.reload.updated_on, :>, before
      browse(list, browser_fields("#{list}/new", list).merge(attrs), :status => 302)
      entries = project.time_entries.order(:id)
      assert_equal [[issue.id, 1.5], [nil, 1.5]], entries.pluck(:issue_id, :hours)
      assert_equal 2, browse(list).css('tr.time-entry').size
      selection = entries.ids.to_query('ids')
      update = '/time_entries/bulk_update'
      fields = browser_fields("/time_entries/bulk_edit?#{selection}", update)
      fields.merge!('ids[]' => entries.ids, 'time_entry[comments]' => 'Reviewed', 'time_entry[hours]' => '45m')
      browse(update, fields, :status => 302)
      assert_equal [[0.75, 'Reviewed']] * 2, entries.pluck(:hours, :comments)
      browse(update, fields, :status => 409)
      remove = '/time_entries/destroy'
      confirm = browser_fields("#{remove}?#{selection}", remove).merge('ids[]' => entries.ids, 'confirm' => '1')
      role.update!(:permissions => [:view_issues, :view_time_entries])
      browse(remove, confirm, :status => 403)
      assert_equal 2, entries.count
      role.update!(:permissions => permissions)
      browse(remove, confirm, :status => 302)
      assert_empty project.time_entries.reload
      token.destroy!
      browse(path, data, :status => 401)
      browse(list, :status => 302, :location => '/login')
    end
  ensure
    role&.destroy!
  end

  test 'direct browser issue periods preserve weekly tokens and numeric ranges in Rails' do
    with_issue_browser('ISSUE_MODE' => 'read+schedule', 'QUERY_MODE' => 'edit') do |user, project, base|
      User.current = user
      attrs = {:project => project, :tracker_id => 1, :author => user}
      today = user.today
      previous = Issue.generate!(attrs.merge(:subject => 'Earlier milestone', :start_date => today - 10, :due_date => today))
      current = Issue.generate!(attrs.merge(:subject => 'New milestone', :start_date => today, :due_date => today + 7))
      number = "><#{previous.id}|#{current.id}"
      options = {'query[name]' => 'Previous two weeks', 'status_id' => '*', 'issue_id' => number,
                 'start_date' => 'l2w', 'due_date' => 'w'}
      create = "/projects/#{project.id}/queries"
      fields = browser_fields("#{create}/new", create)
      browse(create, fields.merge(options), :status => 302)
      saved = IssueQuery.find_by!(:project => project, :user => user, :name => 'Previous two weeks')
      assert saved.valid?, saved.errors.full_messages.join(', ')
      assert_equal 'l2w', saved.operator_for('start_date')
      assert_equal [previous.id], saved.issues.map(&:id)
      listing = browse("#{base}?query_id=#{saved.id}")
      assert_includes listing.text, previous.subject
      assert_not_includes listing.text, current.subject
      edit = browse("/queries/#{saved.id}/edit")
      assert_equal number, edit.at_css("input[name='issue_id']")['value']
      assert_equal 'l2w', edit.at_css("input[name='start_date']")['value']
      %w[calendar gantt].each do |view|
        page = browse("#{base}/#{view}?year=#{today.year}&month=#{today.month}&issue_id=%3E%3D#{current.id}&due_date=nw")
        assert_includes page.text, current.subject
        assert_not_includes page.text, previous.subject
      end
    ensure
      User.current = nil
      saved&.destroy!
    end
  end

  test 'direct browser issue history round trips through Rails and schedules' do
    with_issue_browser('ISSUE_MODE' => 'read+schedule', 'QUERY_MODE' => 'edit') do |user, project, base|
      User.current = user
      User.add_to_project(user, project, Role.find(1))
      issue = Issue.generate!(:project => project, :tracker_id => 1, :author => user, :assigned_to => user,
                              :status_id => 1, :subject => 'Reopened task',
                              :start_date => '2026-01-01', :due_date => '2026-01-02')
      issue.init_journal(user)
      issue.update!(:status_id => 2, :assigned_to => nil)
      issue.update_column(:updated_on, issue.created_on + 1.hour)
      options = {'query[name]' => 'Recent work', 'status_id' => 'cf1', 'tracker_id' => 'ev1',
                 'assigned_to_id' => 'cfme', 'priority_id' => "ev#{issue.priority_id}",
                 'updated_on' => '*', 'closed_on' => '!*'}
      create = "/projects/#{project.id}/queries"
      fields = browser_fields("#{create}/new", create)
      browse(create, fields.merge(options), :status => 302)
      saved = IssueQuery.find_by!(:project => project, :user => user, :name => 'Recent work')
      assert saved.valid?, saved.errors.full_messages.join(', ')
      assert_equal [issue.id], saved.issues.map(&:id)
      listing = browse("#{base}?query_id=#{saved.id}")
      assert_includes listing.text, issue.subject
      edit = browse("/queries/#{saved.id}/edit")
      assert_equal 'cfme', edit.at_css("select[name='assigned_to_id'] option[selected]")['value']
      %w[calendar gantt].each do |schedule|
        page = browse("#{base}/#{schedule}?year=2026&month=1&status_id=cf1&assigned_to_id=cfme&updated_on=*")
        assert_includes page.text, issue.subject
      end
    ensure
      User.current = nil
      saved&.destroy!
    end
  end

  test 'direct browser issue links preserve Rails filters across schedules and edits' do
    with_issue_browser('ISSUE_MODE' => 'read+schedule', 'QUERY_MODE' => 'edit') do |user, project, base|
      User.current = user
      category = IssueCategory.create!(:project => project, :name => 'Design')
      review = IssueCategory.create!(:project => project, :name => 'Review')
      attrs = {:project => project, :tracker_id => 1, :author => user}
      parent = Issue.generate!(attrs.dup)
      child = Issue.generate!(attrs.merge(:parent_issue_id => parent.id, :subject => 'Design handoff',
                                          :category => category, :start_date => '2026-01-01', :due_date => '2026-01-02'))
      peer = Issue.generate!(attrs.merge(:subject => 'Dependent task'))
      child.init_journal(user)
      child.update!(:category => review)
      IssueRelation.create!(:issue_from => child, :issue_to => peer, :relation_type => 'relates')
      options = {'query[name]' => 'Dependencies', 'category_id' => "cf#{category.id}",
                 'parent_id' => "~#{parent.id}", 'relates' => "=p#{project.id}", 'child_id' => '!*'}
      create = "/projects/#{project.id}/queries"
      fields = browser_fields("#{create}/new", create)
      browse(create, fields.merge(options), :status => 302)
      saved = IssueQuery.find_by!(:project => project, :user => user, :name => 'Dependencies')
      assert saved.valid?, saved.errors.full_messages.join(', ')
      assert_equal [child.id], saved.issues.map(&:id)
      listing = browse("#{base}?query_id=#{saved.id}")
      assert_includes listing.text, child.subject
      assert_not_includes listing.text, peer.subject
      edit = browse("/queries/#{saved.id}/edit")
      assert_equal "=p#{project.id}", edit.at_css("input[name='relates']")['value']
      assert_equal "cf#{category.id}", edit.at_css("input[name='category_id']")['value']
      %w[calendar gantt].each do |schedule|
        page = browse("#{base}/#{schedule}?year=2026&month=1&parent_id=#{parent.id}&relates=*o")
        assert_includes page.text, child.subject
      end
    ensure
      User.current = nil
      saved&.destroy!
    end
  end

  test 'direct browser saved arrays round trip through Rails issue queries' do
    with_issue_browser('ISSUE_MODE' => 'read+schedule', 'QUERY_MODE' => 'edit') do |user, project, base|
      User.current = user
      issue = Issue.generate!(:project => project, :tracker_id => 1, :author => user, :subject => 'A|B milestone')
      other = Issue.generate!(:project => project, :tracker_id => 1, :author => user, :subject => 'Other milestone')
      target = "/projects/#{project.id}/queries"
      fields = browser_fields("#{target}/new?f[]=", target)
      attrs = {'query[name]' => 'Saved issue range', 'sort' => 'id', 'f[]' => %w[issue_id subject],
               'op[issue_id]' => '><', 'v[issue_id][]' => [issue.id.to_s, other.id.to_s],
               'op[subject]' => '~', 'v[subject][]' => ['A|B'], 'c[]' => %w[subject priority]}
      browse(target, fields.merge(attrs), :status => 302)
      saved = IssueQuery.find_by!(:project => project, :name => 'Saved issue range')
      assert saved.valid?, saved.errors.full_messages.join(', ')
      assert_equal ['A|B'], saved.values_for('subject')
      assert_equal [issue.id], saved.issues.map(&:id)
      member = "/queries/#{saved.id}"
      edit = browser_fields("#{member}/edit", member)
      browse(member, edit.merge(attrs).merge('v[subject][]' => ['Other']), :status => 302)
      assert_equal [other.id], saved.reload.issues.map(&:id)
      assert_equal ["issue-#{other.id}"], browse("#{base}?query_id=#{saved.id}").css('tr.ticket').pluck('id')
      browse(member, edit.merge(attrs), :status => 409)
    ensure
      User.current = nil
      saved&.destroy!
    end
  end

  test 'direct issue scalar columns match Rails labels links and exports' do
    with_issue_browser('QUERY_MODE' => 'edit') do |user, project, base|
      User.current = user
      options = {:is_for_all => true, :tracker_ids => [1], :is_filter => false}
      fields = []
      fields << IssueCustomField.generate!(
        options.merge(:field_format => 'list', :possible_values => ['Zulu / 3', 'Alpha, Beta'], :multiple => true,
                      :url_pattern => 'https://labels.example/%project_identifier%/%value%')
      )
      %w[int float date bool].each do |kind|
        fields << IssueCustomField.generate!(options.merge(:field_format => kind, :url_pattern => 'https://data.example/%value%'))
      end
      %w[int float].each do |kind|
        fields << IssueCustomField.generate!(options.merge(:field_format => kind, :thousands_delimiter => '1'))
      end
      issue = Issue.generate!(:project => project, :tracker_id => 1, :author => user)
      values = [['Zulu / 3', 'Alpha, Beta'], '+002', '1.50', '2024-02-29', '0', '12345', '1234.50']
      issue.custom_field_values = fields.map {|f| f.id.to_s}.zip(values).to_h
      issue.save!
      issue.reload
      columns = fields.map {|field| QueryCustomFieldColumn.new(field)}
      filter = columns.map {|column| "c[]=#{column.name}"}.join('&')
      page = browse("#{base}?#{filter}")
      row = page.at_css("#issue-#{issue.id}")
      with_locale 'en' do
        helper = IssuesController.helpers
        columns.each do |column|
          expected = Nokogiri::HTML.fragment(helper.column_content(column, issue))
          cell = row.at_css("td[data-column='#{column.name}']")
          assert_equal expected.text, cell.text, column.caption
          links = expected.css('a').pluck('href')
          if column.custom_field.field_format == 'list'
            # Python keeps each substituted value inside one URL component.
            prefix = "https://labels.example/#{project.identifier}/"
            assert_equal ["#{prefix}Alpha,%20Beta", "#{prefix}Zulu%20/%203"], links
            links = ["#{prefix}Alpha%2C%20Beta", "#{prefix}Zulu%20%2F%203"]
          end
          assert_equal links, cell.css('a').pluck('href'), column.caption
        end
        csv = browse("#{base}.csv?#{filter}", :raw => true)
        expected = columns.map {|column| helper.csv_content(column, issue).to_s}
        assert_equal [issue.id.to_s, *expected], CSV.parse(csv).last
      end
    ensure
      User.current = nil
      fields&.each(&:destroy!)
    end
  end

  test 'direct issue text columns and saved order match Rails' do
    with_issue_browser('QUERY_MODE' => 'edit') do |user, project, base|
      User.current = user
      options = {:is_for_all => true, :tracker_ids => [1], :is_filter => false}
      notes = IssueCustomField.generate!(options.merge(:field_format => 'text', :full_width_layout => '1'))
      link = IssueCustomField.generate!(options.merge(:field_format => 'link'))
      build = IssueCustomField.generate!(
        options.merge(:field_format => 'string', :url_pattern => 'https://ci.example/%project_identifier%/%id%/%value%')
      )
      fields = [notes, link, build]
      keys = fields.map {|f| "cf_#{f.id}"}
      issues = [%w[Zulu alpha], %w[Alpha zulu]].map do |note, host|
        issue = Issue.generate!(:project => project, :tracker_id => 1, :author => user)
        values = ["#{note} <item>\nNext", "#{host}.example", 'QA / 1']
        issue.custom_field_values = fields.map {|f| f.id.to_s}.zip(values).to_h
        issue.save!
        issue
      end
      path = "/projects/#{project.id}/queries"
      form = browser_fields("#{path}/new?sort=#{keys.first}", path)
      data = {'query[name]' => 'Review details', 'status_id' => '*', 'c[]' => keys, 'sort' => keys.first}
      browse(path, form.merge(data), :status => 302)
      saved = IssueQuery.find_by!(:project => project, :name => 'Review details')
      assert_equal keys, saved.column_names.map(&:to_s)
      page = browse("#{base}?query_id=#{saved.id}")
      assert_equal saved.issues.map {|item| "issue-#{item.id}"}, page.css('tr.ticket').pluck('id')
      assert_equal 2, page.css('tr.issue-block').size
      assert_includes page.css('tr.issue-block').text, 'Zulu <item>'
      assert_equal 2, page.css('tr.issue-block br').size
      issues.each do |issue|
        row = page.at_css("#issue-#{issue.id}")
        assert_equal "http://#{issue.custom_field_value(link)}", row.at_css("td[data-column='#{keys[1]}'] a")['href']
        expected = "https://ci.example/#{project.identifier}/#{issue.id}/QA%20%2F%201"
        assert_equal expected, row.at_css("td[data-column='#{keys[2]}'] a")['href']
      end
      saved.sort_criteria = [[keys[1], 'asc']]
      page = browse("#{base}?query_id=#{saved.id}&sort=#{keys[1]}")
      assert_equal saved.issues.map {|item| "issue-#{item.id}"}, page.css('tr.ticket').pluck('id')
    ensure
      User.current = nil
      saved&.destroy!
      fields&.each(&:destroy!)
    end
  end

  test 'direct issue record columns and query order match Rails' do
    with_issue_browser('QUERY_MODE' => 'edit') do |user, project, base|
      User.current = user
      other = User.find(2)
      [user, other].each do |reviewer|
        Member.create!(:project => project, :principal => reviewer, :roles => [Role.find(1)])
      end
      first = Version.create!(:project => project, :name => 'Zulu', :effective_date => Date.current)
      last = Version.create!(:project => project, :name => 'Alpha', :effective_date => Date.current + 3)
      fields = %w[user version enumeration progressbar].map do |kind|
        IssueCustomField.generate!(:field_format => kind, :tracker_ids => [1], :is_filter => false)
      end
      phase = fields[2]
      start = phase.enumerations.create!(:name => 'Waiting')
      finish = phase.enumerations.create!(:name => 'Complete')
      rows = [[user, last, finish, '100'], [other, first, start, '20'], [user, first, finish, '0']]
      rows.each do |reviewer, version, state, progress|
        issue = Issue.generate!(:project => project, :tracker_id => 1, :author => user)
        values = [reviewer.id.to_s, version.id.to_s, state.id.to_s, progress]
        issue.custom_field_values = fields.map {|f| f.id.to_s}.zip(values).to_h
        issue.save!
      end
      keys = fields.map {|f| "cf_#{f.id}"}
      path = "/projects/#{project.id}/queries"
      form = browser_fields("#{path}/new?sort=#{keys[0]}&group_by=#{keys[2]}", path)
      data = {'query[name]' => 'Delivery details', 'status_id' => '*', 'c[]' => keys,
              'group_by' => keys[2], 'sort' => "#{keys[0]},#{keys[1]}:desc,#{keys[3]}"}
      browse(path, form.merge(data), :status => 302)
      saved = IssueQuery.find_by!(:project => project, :name => 'Delivery details')
      assert_equal keys[2], saved.group_by
      page = browse("#{base}?query_id=#{saved.id}")
      assert_equal saved.issues.map {|item| "issue-#{item.id}"}, page.css('tr.ticket').pluck('id')
      assert_equal 2, page.css('tr.issue-group').size
      assert_includes page.css("td[data-column='#{keys[0]}']").text, other.name
      assert_includes page.css("td[data-column='#{keys[1]}']").text, first.name
      assert_includes page.css("td[data-column='#{keys[2]}']").text, start.name
      assert_equal %w[0 100 20], page.css("td[data-column='#{keys[3]}'] progress").pluck('value').sort
      keys.each do |key|
        saved.group_by = key
        saved.sort_criteria = [[key, 'desc'], ['id', 'asc']]
        page = browse("#{base}?group_by=#{key}&sort=#{key}:desc,id")
        assert_equal saved.issues.map {|item| "issue-#{item.id}"}, page.css('tr.ticket').pluck('id'), key
        assert_equal key == keys.last ? 3 : 2, page.css('tr.issue-group').size
      end
    ensure
      User.current = nil
      saved&.destroy!
      fields&.each(&:destroy!)
    end
  end

  test 'direct custom issue order and groups match Rails' do
    with_issue_browser('QUERY_MODE' => 'edit') do |user, project, base|
      User.current = user
      attrs = {:project => project, :tracker_id => 1, :author => user}
      options = {:is_for_all => true, :tracker_ids => [1], :is_filter => false}
      points = IssueCustomField.generate!(options.merge(:field_format => 'int'))
      cost = IssueCustomField.generate!(options.merge(:field_format => 'float'))
      stage = IssueCustomField.generate!(options.merge(:field_format => 'list', :possible_values => %w[Alpha Beta]))
      [[10, 1.25, 'Alpha'], [2, 10.5, 'Alpha'], [nil, nil, 'Beta'], ['+02', 0.75, nil]].each do |n, price, lane|
        issue = Issue.generate!(attrs)
        issue.custom_field_values = {points.id => n, cost.id => price, stage.id => lane}.transform_values(&:to_s)
        issue.save!
      end
      score = "cf_#{points.id}"
      price = "cf_#{cost.id}"
      lane = "cf_#{stage.id}"
      path = "/projects/#{project.id}/queries"
      form = browser_fields("#{path}/new?sort=#{score}&group_by=#{lane}", path)
      data = {'query[name]' => 'By lane', 'sort' => "#{score},#{price}:desc", 'group_by' => lane,
              'status_id' => '*', 'c[]' => ['subject']}
      browse(path, form.merge(data), :status => 302)
      saved = IssueQuery.find_by!(:project => project, :name => 'By lane')
      assert_equal lane, saved.group_by
      assert_equal [[score, 'asc'], [price, 'desc']], saved.sort_criteria
      page = browse("#{base}?query_id=#{saved.id}")
      assert_equal saved.issues.map {|item| "issue-#{item.id}"}, page.css('tr.ticket').pluck('id')
      assert_equal 3, page.css('tr.issue-group').size
      assert_includes page.css('tr.issue-group').text, 'Alpha'
      [score, price, lane].each do |key|
        saved.group_by = nil
        saved.sort_criteria = [[key, 'asc'], ['id', 'desc']]
        page = browse("#{base}?sort=#{key},id:desc")
        assert_equal saved.issues.map {|item| "issue-#{item.id}"}, page.css('tr.ticket').pluck('id'), key
      end
      saved.group_by = score
      saved.sort_criteria = [[score, 'desc'], [price, 'asc']]
      page = browse("#{base}?group_by=#{score}&sort=#{score}:desc,#{price}")
      assert_equal saved.issues.map {|item| "issue-#{item.id}"}, page.css('tr.ticket').pluck('id')
      assert_equal 3, page.css('tr.issue-group').size
    ensure
      User.current = nil
      saved&.destroy!
      [points, cost, stage].compact.each(&:destroy!)
    end
  end

  test 'direct browser issue order matches Rails across groups and permission scopes' do
    with_issue_browser('QUERY_MODE' => 'edit') do |user, project, base|
      User.current = user
      other = User.find(2)
      attrs = {:project => project, :tracker_id => 1, :author => user}
      version = Version.create!(:project => project, :name => 'Next', :effective_date => Date.current)
      parent = Issue.generate!(attrs.merge(:assigned_to => user, :fixed_version => version))
      child = Issue.generate!(attrs.merge(:parent_issue_id => parent.id, :estimated_hours => 4))
      third = Issue.generate!(attrs.merge(:author => other, :estimated_hours => 3))
      Journal.create!(:journalized => parent, :user => user, :notes => 'Private entry', :private_notes => true)
      Journal.create!(:journalized => child, :user => other, :notes => 'New entry')
      Journal.create!(:journalized => third, :user => user, :notes => 'Notes')
      TimeEntry.generate!(:project => project, :user => user, :issue => child, :hours => 1.5)
      TimeEntry.generate!(:project => project, :user => user, :issue => parent, :hours => 2.25)
      path = "/projects/#{project.id}/queries"
      form = browser_fields("#{path}/new?f[]=", path)
      sort = 'last_updated_by:desc,total_estimated_hours:desc,total_spent_hours'
      data = {'query[name]' => 'Contributors', 'sort' => sort, 'group_by' => 'author', 'c[]' => ['subject']}
      browse(path, form.merge(data), :status => 302)
      saved = IssueQuery.find_by!(:project => project, :name => 'Contributors')
      assert_equal 'author', saved.group_by
      assert_equal [%w[last_updated_by desc], %w[total_estimated_hours desc], %w[total_spent_hours asc]], saved.sort_criteria
      page = browse("#{base}?query_id=#{saved.id}")
      assert_equal saved.issues.map {|issue| "issue-#{issue.id}"}, page.css('tr.ticket').pluck('id')
      assert_equal 2, page.css('tr.issue-group').size
      assert_includes page.css('tr.issue-group').text, other.name
      %w[assigned_to fixed_version author last_updated_by total_spent_hours spent_hours
         total_estimated_hours estimated_remaining_hours is_private closed_on].each do |key|
        saved.group_by = nil
        saved.sort_criteria = [[key, 'desc']]
        listing = browse("#{base}?sort=#{key}:desc")
        assert_equal saved.issues.map {|issue| "issue-#{issue.id}"}, listing.css('tr.ticket').pluck('id'), key
      end
    ensure
      User.current = nil
      saved&.destroy!
    end
  end

  test 'direct browser hierarchy columns and parent order match Rails' do
    with_issue_browser('QUERY_MODE' => 'edit', 'TIME_MODE' => 'read') do |user, project, base|
      User.current = user
      attrs = {:project => project, :tracker_id => 1}
      parent = Issue.generate!(attrs.merge(:subject => 'Parent & scope', :estimated_hours => 2))
      child = Issue.generate!(attrs.merge(:parent_issue_id => parent.id, :estimated_hours => 3.25, :is_private => true))
      other = Issue.generate!(attrs)
      TimeEntry.generate!(:project => project, :user => user, :issue => child, :hours => 1.5)
      TimeEntry.generate!(:project => project, :user => user, :issue => parent, :hours => 2.25)
      path = "/projects/#{project.id}/queries"
      form = browser_fields("#{path}/new?f[]=", path)
      columns = %w[parent parent.subject total_estimated_hours spent_hours total_spent_hours is_private]
      browse(path, form.merge('query[name]' => 'Hierarchy', 'c[]' => columns, 'sort' => 'parent:desc'), :status => 302)
      saved = IssueQuery.find_by!(:project => project, :name => 'Hierarchy')
      assert_equal columns.map(&:to_sym), saved.column_names
      issues = saved.issues
      assert_equal [other.id, parent.id, child.id], issues.map(&:id)
      page = browse("#{base}?query_id=#{saved.id}")
      assert_equal issues.map {|issue| "issue-#{issue.id}"}, page.css('tr.ticket').pluck('id')
      row = page.at_css("#issue-#{child.id}")
      assert_equal "/issues/#{parent.id}", row.at_css("td[data-column='parent'] a")['href']
      assert_equal parent.subject, row.at_css("td[data-column='parent.subject']").text
      assert_equal 'Yes', row.at_css("td[data-column='is_private']").text
      current = issues.detect {|issue| issue.id == parent.id}
      row = page.at_css("#issue-#{parent.id}")
      assert_equal current.total_estimated_hours, row.at_css("td[data-column='total_estimated_hours']").text.to_f
      assert_equal current.spent_hours, row.at_css("td[data-column='spent_hours']").text.to_f
      assert_equal current.total_spent_hours, row.at_css("td[data-column='total_spent_hours']").text.to_f
      link = row.at_css("td[data-column='total_spent_hours'] a")
      assert_equal "/projects/#{project.id}/time_entries?issue_id=~#{parent.id}", link['href']
    ensure
      User.current = nil
      saved&.destroy!
    end
  end

  test 'direct browser history columns agree with Rails issue queries' do
    with_issue_browser('QUERY_MODE' => 'edit') do |user, project, base|
      User.current = user
      issue = Issue.generate!(:project => project, :tracker_id => 1, :description => 'History overview')
      issue.add_watcher(user)
      Journal.create!(:journalized => issue, :user => User.find(2), :notes => 'Internal note', :private_notes => true)
      change = Journal.new(:journalized => issue, :user => user, :notes => '')
      change.details.build(:property => 'attr', :prop_key => 'subject', :old_value => 'Old', :value => issue.subject)
      change.save!
      path = "/projects/#{project.id}/queries"
      fields = browser_fields("#{path}/new?f[]=", path)
      columns = %w[watcher_users description last_updated_by last_notes]
      browse(path, fields.merge('query[name]' => 'Issue history', 'c[]' => columns), :status => 302)
      saved = IssueQuery.find_by!(:project => project, :name => 'Issue history')
      assert_equal columns.map(&:to_sym), saved.column_names
      assert_equal [:description, :last_notes], saved.block_columns.map(&:name)
      current = saved.issues.detect {|row| row.id == issue.id}
      assert_equal 'Internal note', current.last_notes
      assert_equal user, current.last_updated_by
      page = browse("#{base}?query_id=#{saved.id}")
      row = page.at_css("#issue-#{issue.id}")
      assert_equal current.watcher_users.map(&:name), row.css("td[data-column='watcher_users'] li").map(&:text)
      assert_equal current.last_updated_by.name, row.at_css("td[data-column='last_updated_by']").text
      assert_equal current.description, page.at_css("#issue-#{issue.id}-description .wiki").text.strip
      assert_equal current.last_notes, page.at_css("#issue-#{issue.id}-last_notes .wiki").text.strip
    ensure
      User.current = nil
      saved&.destroy!
    end
  end

  test 'direct browser issue relations and totals round trip through Rails' do
    with_issue_browser('QUERY_MODE' => 'edit', 'RELATION_MODE' => 'read') do |user, project, base|
      User.current = user
      first = Issue.generate!(:project => project, :tracker_id => 1, :estimated_hours => 2)
      last = Issue.generate!(:project => project, :tracker_id => 1, :estimated_hours => 3.25)
      relation = IssueRelation.create!(:issue_from => first, :issue_to => last, :relation_type => 'blocks')
      path = "/projects/#{project.id}/queries"
      form = browser_fields("#{path}/new?f[]=&t[]=estimated_hours", path)
      attrs = {'query[name]' => 'Related work', 'sort' => 'id', 'f[]' => ['issue_id'],
               'op[issue_id]' => '><', 'v[issue_id][]' => [first.id.to_s, last.id.to_s],
               'c[]' => %w[subject relations], 't[]' => ['', 'estimated_hours']}
      browse(path, form.merge(attrs), :status => 302)
      saved = IssueQuery.find_by!(:project => project, :name => 'Related work')
      assert_equal [:estimated_hours], saved.totalable_names
      assert_equal [:subject, :relations], saved.column_names
      assert_equal 5.25, saved.total_for(:estimated_hours)
      url = "#{base}?query_id=#{saved.id}&limit=1"
      page = browse(url)
      assert_includes page.at_css('.issue-totals').text, 'Estimated hours: 5.25'
      cell = "td[data-column='relations']"
      assert_equal relation.to_s(first).downcase, page.at_css(cell).text.downcase
      assert_equal "/issues/#{last.id}", page.at_css("#{cell} a")['href']
      assert_equal relation.to_s(last).downcase, browse("#{url}&page=2").at_css(cell).text.downcase
      assert_nil browse("#{url}&t[]=").at_css('.issue-totals')
      member = "/queries/#{saved.id}"
      edit = browser_fields("#{member}/edit", member)
      browse(member, edit.merge(attrs).merge('t[]' => ['']), :status => 302)
      assert_empty saved.reload.totalable_names
      assert_nil browse(url).at_css('.issue-totals')
    ensure
      User.current = nil
      saved&.destroy!
    end
  end

  test 'direct browser saved arrays retain Rails time grouping and hours' do
    with_time_browser do |user, project|
      @browser_queries = true
      @browser_time = 'read'
      User.current = user
      issue = Issue.generate!(:project => project, :tracker_id => 1)
      entry = TimeEntry.generate!(:issue => issue, :user => user, :hours => 1.25)
      TimeEntry.generate!(:issue => issue, :user => user, :hours => 3.5)
      target = "/projects/#{project.id}/queries"
      fields = browser_fields("#{target}/new?type=TimeEntryQuery&f[]=", target)
      attrs = {'query[name]' => 'Saved hour range', 'fields[]' => ['hours'], 'operators[hours]' => '><',
               'values[hours][]' => %w[1 2], 'group_by' => 'activity', 'sort' => 'hours:desc'}
      browse(target, fields.merge(attrs), :status => 302)
      saved = TimeEntryQuery.find_by!(:project => project, :name => 'Saved hour range')
      assert saved.valid?, saved.errors.full_messages.join(', ')
      assert_equal %w[1 2], saved.values_for('hours')
      assert_equal 'activity', saved.group_by
      assert_equal [entry.id], saved.results_scope.map(&:id)
      report = browse("/projects/#{project.id}/time_entries/report.csv?criteria[]=project&query_id=#{saved.id}", nil, :raw => true)
      assert_includes report, ',1.25,1.25'
    ensure
      User.current = nil
      saved&.destroy!
    end
  end

  test 'direct browser filter arrays match Rails issues and charts' do
    with_issue_browser('ISSUE_MODE' => 'read+schedule') do |user, project, base|
      User.current = user
      attrs = {:project => project, :tracker_id => 1, :author => user, :start_date => '2026-01-03', :due_date => '2026-01-04'}
      first = Issue.generate!(attrs.merge(:subject => 'Selected issue'))
      other = Issue.generate!(attrs.merge(:subject => 'Omitted issue'))
      values = [first.id.to_s, first.id.to_s]
      query = IssueQuery.new(:name => 'Issue range', :project => project, :filters => {})
      query.add_filter('issue_id', '><', values)
      assert query.valid?, query.errors.full_messages.join(', ')
      assert_equal [first.id], query.issues.map(&:id)
      fields = "fields[]=issue_id&operators[issue_id]=%3E%3C&values[issue_id][]=#{first.id}&values[issue_id][]=#{first.id}"
      page = browse("#{base}?#{fields}")
      assert_equal ["issue-#{first.id}"], page.css('tr.ticket').pluck('id')
      %w[gantt calendar].each do |view|
        chart = browse("#{base}/#{view}?year=2026&month=1&#{fields}")
        assert_includes chart.text, first.subject
        assert_not_includes chart.text, other.subject
      end
    ensure
      User.current = nil
    end
  end

  test 'direct browser filter arrays match Rails time entries and grouped totals' do
    with_time_browser do |user, project|
      User.current = user
      issue = Issue.generate!(:project => project, :tracker_id => 1, :author => user)
      entry = TimeEntry.generate!(:issue => issue, :user => user, :hours => 1.25)
      TimeEntry.generate!(:issue => issue, :user => user, :hours => 3.5)
      query = TimeEntryQuery.new(:name => 'Hours range', :project => project, :filters => {})
      query.add_filter('hours', '><', %w[1 2])
      assert query.valid?, query.errors.full_messages.join(', ')
      assert_equal [entry.id], query.results_scope.map(&:id)
      base = "/projects/#{project.id}/time_entries"
      fields = 'f[]=hours&op[hours]=%3E%3C&v[hours][]=1&v[hours][]=2'
      page = browse("#{base}?#{fields}")
      assert_equal ["time-entry-#{entry.id}"], page.css('tr.time-entry').pluck('id')
      report = browse("#{base}/report.csv?criteria[]=project&#{fields}", nil, :raw => true)
      assert_includes report, ',1.25,1.25'
      assert_not_includes report, '3.50'
    ensure
      User.current = nil
    end
  end

  test 'direct browser issue membership and spent time round trip through Rails' do
    with_issue_browser('ISSUE_MODE' => 'read+schedule', 'QUERY_MODE' => 'edit') do |user, project, base|
      role = Role.find(1)
      User.add_to_project(user, project, role)
      group = Group.generate!
      group.users << user
      issue = Issue.generate!(:project => project, :tracker_id => 1, :author => user, :assigned_to => user,
                              :subject => 'Team delivery', :start_date => '2026-01-01', :due_date => '2026-01-02')
      TimeEntry.generate!(:issue => issue, :hours => 1.5, :user => user)
      Issue.generate!(:project => project, :tracker_id => 1, :author => user, :subject => 'Pending estimate')
      attrs = {'query[name]' => 'Team effort', 'author.group' => group.id.to_s, 'author.role' => role.id.to_s,
               'member_of_group' => '*', 'assigned_to_role' => role.id.to_s, 'spent_time' => '>=1:30'}
      fields = browser_fields('/queries/new', '/queries')
      browse('/queries', fields.merge(attrs), :status => 302)
      saved = IssueQuery.find_by!(:user => user, :name => 'Team effort')
      User.current = user
      assert saved.valid?, saved.errors.full_messages.join(', ')
      assert_equal [issue.id], saved.issues.map(&:id)
      listing = browse("#{base}?query_id=#{saved.id}")
      assert_includes listing.text, issue.subject
      assert_not_includes listing.text, 'Pending estimate'
      edit = browse("/queries/#{saved.id}/edit")
      assert_equal '>=1:30', edit.at_css("input[name='spent_time']")['value']
      assert_equal '*', edit.at_css("input[name='member_of_group']")['value']
      page = browse("#{base}/gantt?year=2026&month=1&assigned_to_role=#{role.id}&spent_time=1.5")
      assert_includes page.text, issue.subject
    ensure
      User.current = nil
      saved&.destroy!
      group&.destroy!
    end
  end

  test 'direct browser issue associations save Rails filters across lists and schedules' do
    with_issue_browser('ISSUE_MODE' => 'read+schedule', 'QUERY_MODE' => 'edit') do |user, project, base|
      site = VersionCustomField.generate!(:field_format => 'string', :is_filter => true)
      skill = UserCustomField.generate!(:field_format => 'string', :is_filter => true)
      CustomValue.create!(:custom_field => skill, :customized => user, :value => 'Review')
      release = Version.generate!(:project => project, :effective_date => '2026-01-02',
                                  :custom_field_values => {site.id.to_s => 'London'})
      issue = Issue.generate!(:project => project, :tracker_id => 1, :author => user, :fixed_version => release,
                              :subject => 'Scheduled delivery', :start_date => '2026-01-01', :due_date => '2026-01-02')
      Issue.generate!(:project => project, :tracker_id => 1, :author => user, :subject => 'Unplanned work')
      attrs = {'query[name]' => 'Delivery dates', "fixed_version.cf_#{site.id}" => '~ond',
               "author.cf_#{skill.id}" => 'Review', 'fixed_version.status' => 'open',
               'fixed_version.due_date' => '2026-01-02', 'fixed_version_id' => release.id.to_s}
      fields = browser_fields('/queries/new', '/queries')
      browse('/queries', fields.merge(attrs), :status => 302)
      saved = IssueQuery.find_by!(:user => user, :name => 'Delivery dates')
      User.current = user
      assert saved.valid?, saved.errors.full_messages.join(', ')
      assert_equal [issue.id], saved.issues.map(&:id)
      listing = browse("#{base}?query_id=#{saved.id}")
      assert_includes listing.text, issue.subject
      assert_not_includes listing.text, 'Unplanned work'
      edit = browse("/queries/#{saved.id}/edit")
      assert_equal 'open', edit.at_css("input[name='fixed_version.status']")['value']
      %w[calendar gantt].each do |schedule|
        page = browse("#{base}/#{schedule}?year=2026&month=1&fixed_version.due_date=2026-01-02")
        assert_equal '2026-01-02', page.at_css("input[name='fixed_version.due_date']")['value']
        assert_includes page.text, issue.subject
      end
    ensure
      User.current = nil
      saved&.destroy!
      site&.destroy!
      skill&.destroy!
    end
  end

  test 'direct browser linked version filters round trip through Rails time queries' do
    with_time_browser do |user, project|
      @browser_queries = true
      @browser_time = 'read'
      field = TimeEntryCustomField.create!(:name => 'Billing release', :field_format => 'version', :is_filter => true)
      site = VersionCustomField.generate!(:field_format => 'string', :is_filter => true)
      release = Version.generate!(:project => project, :effective_date => '2026-01-02',
                                  :custom_field_values => {site.id.to_s => 'London'})
      issue = Issue.generate!(:project => project, :tracker_id => 1)
      entry = TimeEntry.generate!(:issue => issue, :user => user)
      entry.custom_field_values = {field.id.to_s => release.id.to_s}
      entry.save!
      TimeEntry.generate!(:issue => issue, :user => user)
      key = "cf_#{field.id}"
      attribute = "#{key}.cf_#{site.id}"
      attrs = {'query[name]' => 'Billing dates', attribute => '~ond', "#{key}.status" => 'open',
               "#{key}.due_date" => '2026-01-02'}
      fields = browser_fields('/queries/new?type=TimeEntryQuery', '/queries')
      browse('/queries', fields.merge(attrs), :status => 302)
      saved = TimeEntryQuery.find_by!(:user => user, :name => 'Billing dates')
      User.current = user
      assert saved.valid?, saved.errors.full_messages.join(', ')
      assert_equal [entry.id], saved.results_scope.map(&:id)
      listing = browse("/time_entries?query_id=#{saved.id}")
      assert_equal ["time-entry-#{entry.id}"], listing.css('tr.time-entry').pluck('id')
      edit = browse("/queries/#{saved.id}/edit")
      assert_equal '~ond', edit.at_css("input[name='#{attribute}']")['value']
    ensure
      User.current = nil
      saved&.destroy!
      field&.destroy!
      site&.destroy!
    end
  end

  test 'direct browser time custom filters share Rails queries and scope all exports' do
    with_time_browser do |user, project|
      @browser_queries = true
      @browser_time = 'read'
      field = TimeEntryCustomField.create!(:name => 'Invoice units', :field_format => 'int', :is_filter => true)
      phase = IssueCustomField.generate!(:field_format => 'string', :tracker_ids => [1], :is_for_all => true,
                                         :is_filter => true)
      issue = Issue.generate!(:project => project, :tracker_id => 1)
      issue.custom_field_values = {phase.id.to_s => 'Morning'}
      issue.save!
      visible = TimeEntry.generate!(:issue => issue, :user => user, :hours => 1.75)
      visible.custom_field_values = {field.id.to_s => '8'}
      visible.save!
      TimeEntry.generate!(:issue => issue, :hours => 2)
      attrs = {'query[name]' => 'Invoice', "cf_#{field.id}" => '>=5', "issue.cf_#{phase.id}" => '~Morning',
               'project.status' => '1', 'sort' => 'hours:desc'}
      fields = browser_fields('/queries/new?type=TimeEntryQuery', '/queries')
      browse('/queries', fields.merge(attrs), :status => 302)
      saved = TimeEntryQuery.find_by!(:user => user, :name => 'Invoice')
      User.current = user
      assert saved.valid?, saved.errors.full_messages.join(', ')
      assert_equal [visible.id], saved.results_scope.map(&:id)
      filter = "query_id=#{saved.id}"
      listing = browse("/time_entries?#{filter}")
      assert_equal ["time-entry-#{visible.id}"], listing.css('tr.time-entry').pluck('id')
      assert_includes browse("/time_entries/report.csv?criteria[]=issue&#{filter}&encoding=UTF-8").text, '1.75'
      assert_equal 2, browse("/time_entries.csv?#{filter}&encoding=UTF-8").text.lines.size
      assert_equal 1, browse("/time_entries.atom?#{filter}").css('entry').size
      edit = browse("/queries/#{saved.id}/edit")
      assert_equal '>=5', edit.at_css("input[name='cf_#{field.id}']")['value']
    ensure
      User.current = nil
      saved&.destroy!
      field&.destroy!
      phase&.destroy!
    end
  end

  test 'direct browser project query editor preserves Rails filters, display, roles and revisions' do
    with_project_browser('QUERY_MODE' => 'edit', 'PROJECT_ADMIN_MODE' => 'read') do |user, project|
      [ProjectQuery, ProjectAdminQuery].each do |kind|
        admin = kind == ProjectAdminQuery
        index = admin ? '/admin/projects' : '/projects'
        fields = browser_fields("/queries/new?type=#{kind.name}", '/queries')
        attrs = {'query[name]' => "Browser #{kind.name}", 'query[visibility]' => '1', 'query[role_ids][]' => ['1'],
                 'id' => project.id.to_s, 'status' => '1', 'display_type' => 'list', 'group_by' => 'is_public',
                 'sort' => 'name:desc', 'c[]' => %w[name identifier], 'created_on' => 'w'}
        browse('/queries', fields.merge(attrs), :status => 302)
        saved = kind.find_by!(:user => user, :name => attrs['query[name]'])
        assert_equal kind, saved.class
        assert saved.valid?, saved.errors.full_messages.join(', ')
        assert_equal [1], saved.role_ids
        assert_equal 'list', saved.display_type
        assert_equal [:name, :identifier], saved.column_names
        assert_equal [%w[name desc]], saved.sort_criteria
        assert_equal 'w', saved.filters['created_on'][:operator]
        assert_equal [project.id], saved.results_scope.map(&:id)
        path = "/queries/#{saved.id}"
        assert browse("#{index}?query_id=#{saved.id}").at_css("a[href='#{path}/edit']")
        edit = browser_fields("#{path}/edit", path)
        update = attrs.merge(edit).merge('query[visibility]' => '0', 'display_type' => admin ? 'list' : 'board')
        browse(path, update, :status => 302)
        assert_empty saved.reload.role_ids
        assert_equal update['display_type'], saved.options[:display_type]
        browse(path, update, :status => 409)
        deletion = browser_fields("#{path}/edit", path, 'delete')
        browse(path, deletion, :status => 302)
        assert_not Query.exists?(saved.id)
      ensure
        saved.destroy! if saved && Query.exists?(saved.id)
      end
    end
  end

  test 'direct browser weekly filters select recent projects and spent time' do
    with_project_browser('TIME_MODE' => 'read') do |user, project|
      recent = TimeEntry.generate!(:project => project, :user => user, :spent_on => user.today - 10)
      TimeEntry.generate!(:project => project, :user => user, :spent_on => user.today)
      project.update_columns(:created_on => 10.days.ago)
      assert_includes browse('/projects.csv?created_on=l2w&encoding=UTF-8', :raw => true), project.name
      assert_not_includes browse('/projects.csv?created_on=w&encoding=UTF-8', :raw => true), project.name
      path = "/projects/#{project.id}/time_entries"
      listing = browse("#{path}?spent_on=l2w")
      assert_equal ["time-entry-#{recent.id}"], listing.css('tr.time-entry').pluck('id')
      assert_equal 'l2w', listing.at_css('input[name=spent_on]')['value']
      assert_equal 1, browse("#{path}.atom?spent_on=w").css('entry').size
    end
  end

  test 'direct browser time queries retain their type and filter lists, reports and exports' do
    with_time_browser do |user, project|
      @browser_queries = true
      @browser_time = 'read'
      issue = Issue.generate!(:project => project, :tracker_id => 1)
      visible = TimeEntry.generate!(:issue => issue, :hours => 1.75, :spent_on => '2026-12-18')
      TimeEntry.generate!(:issue => issue, :hours => 3, :spent_on => '2026-12-19')
      browse('/queries/new', :status => 404)
      fields = browser_fields('/queries/new?type=TimeEntryQuery', '/queries')
      attrs = {'query[name]' => 'Browser time', 'issue_id' => issue.id.to_s,
               'from' => '2026-12-18', 'to' => '2026-12-18', 'sort' => 'hours:desc'}
      browse('/queries', fields.merge(attrs).merge('type' => 'IssueQuery'), :status => 403)
      browse('/queries', fields.merge(attrs), :status => 302)
      saved = TimeEntryQuery.find_by!(:user => user, :name => 'Browser time')
      assert saved.valid?, saved.errors.full_messages.join(', ')
      filter = "query_id=#{saved.id}"
      listing = browse("/time_entries?#{filter}")
      assert_equal ["time-entry-#{visible.id}"], listing.css('tr.time-entry').pluck('id')
      assert_not listing.at_css('a.open-menu')
      assert_includes browse("/time_entries/report.csv?criteria[]=issue&#{filter}&encoding=UTF-8").text, '1.75'
      assert_equal 2, browse("/time_entries.csv?#{filter}&encoding=UTF-8").text.lines.size
      assert_equal 1, browse("/time_entries.atom?#{filter}").css('entry').size
      path = "/queries/#{saved.id}"
      edit = browser_fields("#{path}/edit", path)
      browse(path, edit.merge(attrs).merge('query[name]' => 'Modified'), :status => 302)
      assert_equal 'Modified', saved.reload.name
      browse(path, edit.merge(attrs), :status => 409)
      deletion = browser_fields("#{path}/edit", path, 'delete')
      browse(path, deletion.merge('authenticity_token' => edit['authenticity_token']), :status => 403)
      browse(path, deletion, :status => 302)
      assert_not TimeEntryQuery.exists?(saved.id)
    ensure
      saved.destroy! if saved && TimeEntryQuery.exists?(saved.id)
    end
  end

  test 'direct browser time file fields check storage, restrict downloads and clean up replacements' do
    skip 'Requires a bound test directory' unless ENV['REDMINE_SERVER_TEST_FILES']

    with_time_browser do |user, project|
      @browser_files = ENV.fetch('REDMINE_SERVER_TEST_FILES')
      field = TimeEntryCustomField.generate!(:field_format => 'attachment')
      key = "time_entry[custom_field_values][#{field.id}]"
      path = "/projects/#{project.identifier}/time_entries"
      fields = browser_fields("#{path}/new", path).merge('time_entry[activity_id]' => '9', 'time_entry[hours]' => '1',
                                                        'upload' => [key, 'receipt.txt', 'First receipt'])
      browse(path, fields, :status => 403)
      @browser_time = 'edit+files'
      Dir.mktmpdir do |unbound|
        @browser_files = unbound
        browse(path, fields, :status => 503)
      end
      @browser_files = ENV.fetch('REDMINE_SERVER_TEST_FILES')
      browse(path, fields.merge('time_entry[hours]' => '-1'), :status => 422)
      assert_not Attachment.exists?(:author => user)
      browse(path, fields, :status => 302)
      entry = project.time_entries.first
      attachment = Attachment.find(entry.custom_field_value(field))
      download = "/attachments/download/#{attachment.id}"
      assert_equal 'First receipt', browse(download).text
      browse('/attachments/download/4', :status => 403)
      update = '/time_entries/bulk_update'
      edit = browser_fields("/time_entries/#{entry.id}/edit", update)
      edit['ids[]'] = [entry.id]
      edit['upload'] = [key, 'replacement.txt', 'Second receipt']
      browse(update, edit, :status => 302)
      browse(update, edit, :status => 409)
      browse(download, :status => 404)
      replacement = Attachment.find(entry.reload.custom_field_value(field))
      assert_equal 'Second receipt', browse("/attachments/download/#{replacement.id}").text
      remove = '/time_entries/destroy'
      deletion = browser_fields("#{remove}?ids[]=#{entry.id}", remove).merge('ids[]' => [entry.id], 'confirm' => '1')
      browse(remove, deletion, :status => 302)
      assert_not Attachment.exists?(replacement.id)
      [attachment, replacement].each do |file|
        assert_not File.exist?(File.join(@browser_files, file.disk_directory, file.disk_filename))
      end
    ensure
      field&.destroy!
    end
  end

  test 'direct time forms create entries and review bulk changes before deletion' do
    skip 'Requires the dedicated writer' unless ENV['REDMINE_SERVER_TEST_WRITER']

    https!
    @time = true
    user = User.generate!(:language => 'en', :admin => true)
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    project = Project.generate!(:enabled_module_names => %w[issue_tracking time_tracking], :tracker_ids => [1])
    issue = Issue.generate!(:project => project, :tracker_id => 1)
    path = "/issues/#{issue.id}/time_entries"
    list = "/projects/#{project.identifier}/time_entries"
    assert_save 200, 'GET', '/time_entries/new'
    assert_save 200, 'HEAD', "#{list}/new"
    assert issue_page("#{path}/new").at_css("form[action='#{path}']")
    data = {'time_entry[activity_id]' => '9', 'time_entry[hours]' => '1:30', 'time_entry[spent_on]' => '2025-01-05'}
    denied = native([path], @headers.merge('Origin' => 'https://example.org'), :method => 'POST', :payload => data)
    assert_equal 403, denied.first['status']
    assert_save 422, 'POST', path, data.merge('time_entry[hours]' => '-1')
    assert_empty project.time_entries
    assert_save 302, 'POST', path, data
    assert_save 302, 'POST', list, data.merge('time_entry[hours]' => '45m')
    entries = project.time_entries.order(:id)
    assert_equal [[issue.id, 1.5], [nil, 0.75]], entries.pluck(:issue_id, :hours)
    ids = entries.ids
    page = issue_page(list)
    assert page.at_css('a.open-menu')
    assert page.at_css('a[href$="/time_entries/new"]')
    assert page.at_css("a[href='/time_entries/imports/new?project_id=#{project.id}']")
    selection = ids.to_query('ids')
    menu = "/time_entries/context_menu?#{selection}"
    edit = "/time_entries/bulk_edit?#{selection}"
    revision = form_revision(menu)
    assert_equal revision, form_revision(edit)
    change = {'ids[]' => ids, 'revision' => revision, 'time_entry[hours]' => '1:15', 'time_entry[comments]' => 'Review'}
    update = '/time_entries/bulk_update'
    assert_save 422, 'POST', update, change.merge('time_entry[hours]' => '-2')
    assert_equal [1.5, 0.75], entries.pluck(:hours)
    with_settings(:timelog_max_hours_per_day => '24') do
      partial = change.merge('time_entry[hours]' => '13')
      result = native([update], @headers, :method => 'POST', :payload => partial).first
      assert_equal 422, result['status']
      assert_includes result['listing'], 'Saved 1 of 2 entries'
      assert_equal [13.0, 0.75], entries.pluck(:hours)
    end
    change['revision'] = form_revision(edit)
    assert_save 302, 'POST', update, change
    assert_equal [[1.25, 'Review']] * 2, entries.pluck(:hours, :comments)
    assert_save 409, 'POST', update, change.merge('time_entry[comments]' => 'Stale')
    remove = '/time_entries/destroy'
    confirm = {'ids[]' => ids, 'revision' => form_revision("#{remove}?#{selection}"), 'confirm' => '1'}
    role = Role.generate!(:permissions => [:view_issues, :view_time_entries])
    User.add_to_project(user, project, role)
    user.update_column(:admin, false)
    assert_save 403, 'POST', path, data
    assert_save 403, 'POST', remove, confirm
    assert_equal ['Review', 'Review'], entries.pluck(:comments)
    user.update_column(:admin, true)
    assert_save 409, 'POST', remove, confirm.merge('revision' => form_revision(edit))
    assert_save 302, 'DELETE', remove, confirm
    assert_empty project.time_entries.reload
  ensure
    https!(false)
    project&.reload&.destroy!
    user&.destroy!
    role&.destroy!
  end

  test 'direct time forms roll back invalid uploads and replace individual field files' do
    enable_files
    user = User.generate!(:language => 'en', :admin => true)
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    project = Project.generate!(:enabled_module_names => %w[issue_tracking time_tracking], :tracker_ids => [1])
    field = TimeEntryCustomField.generate!(:field_format => 'attachment')
    key = "time_entry[custom_field_values][#{field.id}]"
    path = '/time_entries'
    data = {'time_entry[activity_id]' => '9', 'time_entry[project_id]' => project.id.to_s,
            'time_entry[hours]' => '1', 'upload' => [key, 'receipt.txt', 'First receipt']}
    before = Dir.glob(File.join(@files, '**', '*')).select {|file| File.file?(file)}
    root, @files = @files, nil
    assert_save 403, 'POST', path, data
    @files = root
    assert_save 422, 'POST', path, data.merge('time_entry[hours]' => '-1')
    assert_equal before, Dir.glob(File.join(@files, '**', '*')).select {|file| File.file?(file)}
    assert_not Attachment.exists?(:author => user)
    assert_empty project.time_entries
    assert_save 302, 'POST', path, data
    entry = project.time_entries.reload.first
    file = Attachment.find(entry.custom_field_value(field))
    assert_equal 'First receipt', File.binread(stored_path(file))
    edit = "/time_entries/#{entry.id}/edit"
    assert_includes issue_page(edit).text, 'receipt.txt'
    change = {'ids[]' => [entry.id], 'revision' => form_revision(edit), 'upload' => [key, 'new.txt', 'Updated']}
    assert_save 302, 'POST', '/time_entries/bulk_update', change
    assert_not File.exist?(stored_path(file))
    replacement = Attachment.find(entry.reload.custom_field_value(field))
    assert_equal 'Updated', File.binread(stored_path(replacement))
    remove = '/time_entries/destroy'
    assert_save 302, 'POST', remove, 'ids[]' => [entry.id], 'revision' => form_revision("#{remove}?ids[]=#{entry.id}"),
                'confirm' => '1'
    assert_not Attachment.exists?(replacement.id)
    assert_not File.exist?(stored_path(replacement))
  ensure
    https!(false)
    project&.reload&.destroy!
    field&.destroy!
    user&.destroy!
  end

  test 'direct time entry attachments follow the saved custom value' do
    enable_files
    user = User.generate!(:language => 'en', :admin => true)
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    project = Project.generate!(:enabled_module_names => %w[issue_tracking time_tracking], :tracker_ids => [1])
    issue = Issue.generate!(:project => project, :tracker_id => 1)
    field = TimeEntryCustomField.generate!(:field_format => 'attachment')
    file = stage_file(user, 'first.txt', 'First time entry')
    attrs = {:hours => '25m', :activity_id => 9, :custom_fields => [{:id => field.id, :value => {:token => file.token}}]}
    assert_save 201, 'POST', "/issues/#{issue.id}/time_entries.json", :time_entry => attrs
    entry = issue.time_entries.first
    assert_equal file.id.to_s, entry.custom_field_value(field)
    assert_equal entry, file.reload.container.customized
    replacement = stage_file(user, 'second.txt', 'Second time entry')
    target = "/time_entries/#{entry.id}.json"
    assert_save 204, 'PUT', target, :time_entry => {:custom_field_values => {field.id => {:token => replacement.token}}}
    assert_not Attachment.exists?(file.id)
    assert_not File.exist?(stored_path(file))
    assert_equal entry, replacement.reload.container.customized
    assert_save 204, 'DELETE', target
    assert_not Attachment.exists?(replacement.id)
    assert_not File.exist?(stored_path(replacement))
  ensure
    https!(false)
    project&.reload&.destroy!
    field&.destroy!
    user&.destroy!
  end

  test 'direct files bind project and version uploads, count downloads and retry cleanup' do
    enable_files
    user = User.generate!(:language => 'en', :admin => true)
    reader = User.generate!(:language => 'en', :mail_notification => 'all')
    role = Role.generate!(:permissions => [:view_files])
    project = Project.generate!(:enabled_module_names => %w[files issue_tracking])
    User.add_to_project(reader, project, role)
    version = Version.generate!(:project => project)
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    data = "Shared bytes #{project.id}"
    first = stage_file(user, 'guide.txt', data)
    second = stage_file(user, 'release.txt', data)
    assert_equal stored_path(first), stored_path(second)
    path = "/projects/#{project.identifier}/files.json"
    attrs = {:file => {:token => first.token, :filename => 'shared.txt'}}
    with_settings(:notified_events => ['file_added'], :protocol => 'https', :host_name => 'redmine.example') do
      assert_save 204, 'POST', path, attrs
      assert_equal project, first.reload.container
      assert_equal 1, queued('python_file_notifications', 'project_id', project.id, reader.id)
      assert_equal [true], native([], @headers, :method => 'FILE_MAIL')
      assert_equal 0, queued('python_file_notifications', 'project_id', project.id, reader.id)
      assert_save 404, 'POST', path, attrs
    end
    with_settings(:notified_events => []) do
      assert_save 204, 'POST', path, :version_id => version.id, :attachments => [{:token => second.token}]
    end
    assert_equal version, second.reload.container
    @releases = :edit
    assert_save 422, 'DELETE', "/versions/#{version.id}.json"
    assert_equal version, second.reload.container
    item = "/attachments/#{first.id}.json"
    assert_save 204, 'PUT', item, :attachment => {:description => 'Updated'}
    assert_equal 'Updated', first.reload.description
    download = "/attachments/download/#{first.id}/shared.txt"
    result = native([download], @headers.merge('Range' => 'bytes=1-4')).first
    assert_equal 206, result['status']
    assert_equal Digest::SHA256.hexdigest(data[1..4]), result['digest']
    assert_equal 1, first.reload.downloads
    restricted = {'X-Redmine-API-Key' => Token.create!(:user => reader, :action => 'api').value}
    assert_equal 403, native([item], restricted, :method => 'DELETE').first['status']
    assert_save 204, 'DELETE', item
    assert_equal data, File.binread(stored_path(second))
    result = native(["/attachments/#{second.id}.xml"], @headers, :method => 'DEFER_DELETE').first
    assert_equal 204, result['status']
    assert_not Attachment.exists?(second.id)
    assert File.exist?(stored_path(second))
    assert_equal [true, false], native([], @headers, :method => 'CLEAN')
    assert_not File.exist?(stored_path(second))
  ensure
    https!(false)
    project&.reload&.destroy!
    reader&.destroy!
    role&.destroy!
    user&.destroy!
  end

  test 'direct files reject a different storage root and roll back an interrupted upload' do
    enable_files
    user = User.generate!(:language => 'en', :admin => true)
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    target = '/uploads.json?filename=rollback.txt'
    root = @files
    Dir.mktmpdir do |dir|
      @files = dir
      assert_save 503, 'POST', target, 'Wrong directory'
      assert_empty Dir.children(dir)
    end
    @files = root
    before = Dir.glob(File.join(root, '*/*/*'))
    result = native([target], @headers, :method => 'POST', :payload => 'Interrupted', :fail_render => true).first
    assert_equal 503, result['status']
    assert_equal before, Dir.glob(File.join(root, '*/*/*'))
    assert_empty Attachment.where(:author => user)
  ensure
    https!(false)
    user&.destroy!
  end

  test 'direct issue attachment removals deliver each callback and the committed journal' do
    skip 'Requires a separate worker' unless ENV['REDMINE_SERVER_TEST_WORKER']

    enable_files
    admin = User.generate!(:language => 'en', :admin => true)
    project = Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1])
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => admin, :action => 'api').value}
    files = %w[first.txt second.txt].map {|name| stage_file(admin, name, name)}
    attrs = {:project_id => project.id, :subject => 'Attachments', :tracker_id => 1,
             :uploads => files.map {|file| {:token => file.token}}}
    assert_save 201, 'POST', '/issues.json', :issue => attrs
    issue = project.issues.first
    hook = Webhook.new(:user => admin, :events => %w[issue.updated], :active => true, :url => 'https://receiver.example/remove')
    hook.save!(:validate => false)
    hook.projects << project
    with_settings(:webhooks_enabled => '1') do
      removal = {:deleted_attachment_ids => files.reverse.map(&:id)}
      assert_save 204, 'PATCH', "/issues/#{issue.id}.json", :issue => removal
      assert_equal %w[first.txt second.txt], issue.reload.journals.last.details.map(&:old_value)
      files.each {|file| assert_not File.exist?(stored_path(file))}
      assert_equal 3, queued('python_webhook_deliveries', 'webhook_id', hook.id, admin.id)
      assert_equal [1, 2, 2], native([], @headers, :method => 'ATTACHMENT_EVENTS')
      assert_equal 0, queued('python_webhook_deliveries', 'webhook_id', hook.id, admin.id)
    end
  ensure
    https!(false)
    hook&.destroy!
    project&.reload&.destroy!
    admin&.destroy!
  end

  test 'direct files on issues preserve ownership and rollback failed edits' do
    enable_files
    user = User.generate!(:language => 'en')
    role = Role.generate!(:issues_visibility => 'default', :permissions => [:view_issues, :add_issues, :edit_issues, :log_time])
    project = Project.generate!(:enabled_module_names => %w[issue_tracking time_tracking], :tracker_ids => [1])
    User.add_to_project(user, project, role)
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    first = stage_file(user, 'create.txt', 'Initial attachment')
    attrs = {:project_id => project.id, :subject => 'With files', :tracker_id => 1, :uploads => [{:token => first.token}]}
    assert_save 201, 'POST', '/issues.json', :issue => attrs
    issue = project.issues.first
    assert_equal issue, first.reload.container
    page = issue_page("/issues/#{issue.id}")
    assert_equal 'create.txt', page.at_css("a[href*='/attachments/download/#{first.id}/']")&.text
    assert page.at_css("a[href='/issues/#{issue.id}/edit']")
    assert page.at_css("a[href='/issues/#{issue.id}/time_entries/new']")
    second = stage_file(user, 'edit.txt', 'Added on update')
    target = "/issues/#{issue.id}.json"
    update = {:issue => {:uploads => [{:token => second.token}], :notes => 'Edited'}}
    assert_save 422, 'PATCH', target, update.merge(:time_entry => {:hours => '-1', :activity_id => 9})
    assert_nil second.reload.container_id
    assert_empty issue.time_entries
    assert_save 204, 'PATCH', target, update.merge(:time_entry => {:hours => '1', :activity_id => 9})
    assert_equal issue, second.reload.container
    assert_equal [1.0], issue.time_entries.reload.pluck(:hours)
    [first, second].each do |file|
      assert_save 204, 'DELETE', "/attachments/#{file.id}.json"
      assert_not File.exist?(stored_path(file))
    end
    assert_empty issue.attachments.reload
  ensure
    https!(false)
    project&.reload&.destroy!
    user&.destroy!
    role&.destroy!
  end

  test 'direct copy preserves links and shared files through issue subtree deletion' do
    enable_files
    @remove = true
    user = User.generate!(:language => 'en', :admin => true)
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    project = Project.generate!(:enabled_module_names => %w[issue_tracking time_tracking], :tracker_ids => [1])
    original = Issue.generate!(:project => project, :tracker_id => 1, :author => user)
    Issue.generate!(:parent_issue_id => original.id, :project => project, :tracker_id => 1, :author => user)
    file = stage_file(user, 'copy.txt', 'Keep the original')
    assert_save 204, 'PATCH', "/issues/#{original.id}.json", :issue => {:uploads => [{:token => file.token}]}
    path = "/projects/#{project.id}/issues.json?copy_from=#{original.id}&copy_subtasks=1&link_copy=1"
    attrs = {:issue => {:subject => 'Duplicate'}}
    with_settings(:copy_attachments_on_issue_copy => 'ask', :link_copied_issue => 'ask') do
      post path, :headers => @headers, :params => attrs, :as => :json
      assert_response :created
      reference = Issue.find(response.parsed_body['issue']['id'])
      assert_equal 1, reference.children.count
      assert_save 201, 'POST', "#{path}&copy_attachments=1", attrs
      copy = project.issues.where(:subject => 'Duplicate').order(:id).last
      assert_not_equal reference.id, copy.id
      fields = %w[subject author_id tracker_id project_id status_id priority_id]
      assert_equal reference.attributes.slice(*fields), copy.attributes.slice(*fields)
      assert_equal reference.children.pluck(:subject), copy.children.pluck(:subject)
      assert IssueRelation.exists?(:issue_from_id => original.id, :issue_to_id => copy.id, :relation_type => 'copied_to')
      assert_equal file.disk_filename, copy.attachments.first.disk_filename
      child = copy.children.first
      assert_save 201, 'POST', "/issues/#{child.id}/time_entries.json", :time_entry => {:activity_id => 9, :hours => '1:30'}
      logged = child.time_entries.first
      remove = "/issues/#{copy.id}.xml?todo=reassign&reassign_to_id="
      assert_save 406, 'DELETE', "#{remove}#{child.id}"
      assert_equal child.id, logged.reload.issue_id
      assert_save 204, 'DELETE', "#{remove}#{original.id}"
      assert_equal original.id, logged.reload.issue_id
      assert_not Issue.exists?(child.id)
      assert_not IssueRelation.exists?(:issue_to_id => copy.id)
      assert_equal 'Keep the original', File.binread(stored_path(file))
      assert_save 404, 'DELETE', "/issues/#{copy.id}.json"
      assert_save 204, 'DELETE', "/issues/#{original.id}.json"
      assert_not TimeEntry.exists?(logged.id)
      assert_not File.exist?(stored_path(file))
    end
  ensure
    https!(false)
    project&.reload&.destroy!
    user&.destroy!
  end

  test 'direct issue deletion rejects unauthorized selection and retains nullified hours' do
    skip 'Requires a writer' unless ENV['REDMINE_SERVER_TEST_WRITER']

    https!
    @remove = true
    @time = true
    Setting.notified_events = []
    user = User.generate!(:language => 'en')
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    project = Project.generate!(:enabled_module_names => %w[issue_tracking time_tracking], :tracker_ids => [1])
    role = Role.generate!(:permissions => [:view_issues, :log_time])
    User.add_to_project(user, project, role)
    first, second = Array.new(2) {Issue.generate!(:project => project, :tracker_id => 1)}
    assert_save 201, 'POST', "/issues/#{first.id}/time_entries.json", :time_entry => {:activity_id => 9, :hours => 2}
    entry = first.time_entries.first
    url = "/issues.json?ids[]=#{first.id}&ids[]=#{second.id}&todo=nullify"
    assert_save 403, 'DELETE', url
    assert_equal 2, project.issues.count
    role.add_permission! :delete_issues
    with_settings(:timelog_required_fields => []) do
      assert_save 204, 'DELETE', url
    end
    assert_nil entry.reload.issue_id
    assert_equal project.id, entry.project_id
    assert_empty project.issues.reload
  ensure
    https!(false)
    project&.reload&.destroy!
    user&.destroy!
    role&.destroy!
  end

  test 'direct project deletion revalidates the tree and retries after a constraint failure' do
    skip 'Requires a separate project worker' unless ENV['REDMINE_SERVER_TEST_WORKER']

    enable_files
    @remove = true
    db = ActiveRecord::Base.connection
    assert_equal 0, db.select_value('SELECT COUNT(*) FROM python_project_deletions WHERE completed_on IS NULL')
    admin = User.generate!(:admin => true, :language => 'en')
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => admin, :action => 'api').value}
    parent = Project.generate!
    child = Project.generate_with_parent!(parent)
    outside = Project.generate!
    version = Version.generate!(:project => child, :sharing => 'system')
    outside.update_column(:default_version_id, version.id)
    retained = Issue.generate!(:project => outside)
    retained.update_column(:fixed_version_id, version.id)
    issue = Issue.generate!(:project => child)
    time = TimeEntry.generate!(:issue => issue)
    query = IssueQuery.generate!(:project => child, :visibility => Query::VISIBILITY_ROLES, :roles => [Role.find(1)])
    repo = Repository::Git.create!(:project => child, :identifier => 'local', :url => '/tmp/local.git')
    change = Changeset.generate!(:repository => repo, :issues => [issue])
    file = stage_file(admin, 'remove.txt', 'Project file')
    assert_save 204, 'PATCH', "/issues/#{issue.id}.json", :issue => {:uploads => [{:token => file.token}]}
    path = "/projects/#{parent.identifier}.json"
    guard = "test_deletion_guard_#{issue.id}"
    db.execute("CREATE TABLE #{guard} (project_id INTEGER NOT NULL)")
    created = true
    assert_save 503, 'DELETE', path
    assert_equal 1, parent.reload.status
    db.drop_table(guard)
    created = false
    assert_save 204, 'DELETE', path
    assert_equal [10, 10], [parent.reload.status, child.reload.status]
    job = db.select_value("SELECT id FROM python_project_deletions WHERE project_id=#{parent.id} AND completed_on IS NULL")
    assert job
    admin.update_column(:admin, false)
    assert_equal ['denied'], native([], @headers, :method => 'PROJECT_JOB')
    admin.update_column(:admin, true)
    previous = issue.reload.subject
    issue.update_column(:subject, 'Changed after scheduling')
    assert_equal ['changed'], native([], @headers, :method => 'PROJECT_JOB')
    assert_nil db.select_value("SELECT outcome FROM python_project_deletions WHERE id=#{job}")
    issue.update_column(:subject, previous)
    db.execute("CREATE TABLE #{guard} (linked INTEGER NOT NULL, FOREIGN KEY (linked) REFERENCES issues(id))")
    created = true
    db.execute("INSERT INTO #{guard} (linked) VALUES (#{issue.id})")
    assert_equal ['failed'], native([], @headers, :method => 'PROJECT_JOB')
    assert_equal 'mail_destroy_project_failed', db.select_value("SELECT outcome FROM python_project_deletions WHERE id=#{job}")
    assert_equal version.id, outside.reload.default_version_id
    assert_equal version.id, retained.reload.fixed_version_id
    assert_equal [issue.id], change.reload.issue_ids
    assert_equal [1], query.reload.role_ids
    assert_equal 'Project file', File.binread(stored_path(file))
    db.drop_table(guard)
    created = false
    assert_equal ['queued'], native([], @headers, :method => 'PROJECT_RETRY', :payload => job)
    assert_equal ['completed'], native([], @headers, :method => 'PROJECT_JOB')
    assert_equal ['empty'], native([], @headers, :method => 'PROJECT_JOB')
    assert_not Project.exists?(:id => [child.id, parent.id])
    assert_not Issue.exists?(issue.id)
    assert_not TimeEntry.exists?(time.id)
    assert_not Attachment.exists?(file.id)
    assert_not File.exist?(stored_path(file))
    assert_not Changeset.exists?(change.id)
    assert_not IssueQuery.exists?(query.id)
    assert_nil retained.reload.fixed_version_id
    assert_nil outside.reload.default_version_id
    assert_equal [true, true, false, 2], native([], @headers, :method => 'PROJECT_MAIL')
  ensure
    db.drop_table(guard) if created
    https!(false)
    Project.find_by(:id => parent.id)&.destroy! if parent
    outside&.reload&.destroy!
    admin&.destroy!
  end

  test 'direct issue deletion delivers issue and time snapshots to eligible subscribers' do
    skip 'Requires a writer' unless ENV['REDMINE_SERVER_TEST_WRITER']

    https!
    @remove = true
    Setting.notified_events = []
    admin = User.generate!(:admin => true, :language => 'en')
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => admin, :action => 'api').value}
    project = Project.generate!(:enabled_module_names => %w[issue_tracking time_tracking], :tracker_ids => [1])
    issue = Issue.generate!(:project => project, :tracker_id => 1)
    TimeEntry.generate!(:issue => issue, :user => admin)
    hook = Webhook.new(:user => admin, :events => %w[issue.deleted time_entry.deleted], :active => true,
                       :url => 'https://receiver.example/delete')
    hook.save!(:validate => false)
    hook.projects << project
    with_settings(:webhooks_enabled => '1') do
      assert_save 204, 'DELETE', "/issues/#{issue.id}.json"
      assert_equal 2, queued('python_webhook_deliveries', 'webhook_id', hook.id, admin.id)
      assert_equal ['sent', 'sent', 'empty', 2], native([], @headers, :method => 'DELETE_EVENTS')
      assert_equal 0, queued('python_webhook_deliveries', 'webhook_id', hook.id, admin.id)
    end
  ensure
    https!(false)
    hook&.destroy!
    project&.reload&.destroy!
    admin&.destroy!
  end

  test 'direct group and membership writes preserve independent grants' do
    https!
    @grants = true
    admin = User.generate!(:admin => true, :language => 'en')
    user = User.generate!
    project = Project.generate!
    child = Project.generate_with_parent!(project, :inherit_members => true)
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    attrs = {:group => {:name => 'Server team', :twofa_required => true, :user_ids => [user.id]}}
    path = "/projects/#{project.id}/memberships.json"
    assert_save 403, 'POST', '/groups.json', attrs
    assert_save 403, 'POST', path, :membership => {:user_id => user.id, :role_ids => [1]}
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => admin, :action => 'api').value}
    failed = native(['/groups.json'], @headers, :method => 'POST', :payload => attrs, :fail_render => true)
    assert_equal 503, failed.first['status']
    assert_not Group.exists?(:lastname => 'Server team')
    assert_save 201, 'POST', '/groups.json', attrs
    team = Group.find_by!(:lastname => 'Server team')
    assert team.twofa_required?
    base = "/groups/#{team.id}"
    assert_save 422, 'POST', '/groups.json', :group => {:name => 'SERVER TEAM'}
    assert_save 204, 'PATCH', "#{base}.json", :group => {:twofa_required => nil}
    assert_nil team.reload.twofa_required
    assert_save 204, 'PATCH', "#{base}.json", :group => {:name => 'New team', :twofa_required => false}
    assert_not team.reload.twofa_required?
    assert_equal 'New team', team.lastname
    grant = {:membership => {:user_id => team.id, :role_ids => [2]}}
    failed = native([path], @headers, :method => 'POST', :payload => grant, :fail_render => true)
    assert_equal 503, failed.first['status']
    assert_not Member.exists?(:project => [project, child], :user_id => [user.id, team.id])
    assert_save 201, 'POST', path, grant
    member = Member.find_by!(:project => project, :user_id => team.id)
    inherited = Member.find_by!(:project => child, :user_id => user.id)
    assert_equal [2], inherited.role_ids
    compare_reads(["#{base}.json?include=users,memberships", "/memberships/#{member.id}.xml"], @headers)
    assert_save 422, 'DELETE', "/memberships/#{inherited.id}.json"
    assert_save 204, 'PUT', "/memberships/#{member.id}.json", :membership => {:role_ids => [3]}
    assert_equal [3], inherited.reload.role_ids
    assert_save 204, 'DELETE', "#{base}/users/#{user.id}.xml"
    assert_not Member.exists?(:user_id => user.id, :project => [project, child])
    assert_save 201, 'POST', path, :membership => {:user_id => user.id, :role_ids => [2]}
    direct = Member.find_by!(:project => project, :user_id => user.id)
    assert_save 204, 'POST', "#{base}/users.json", :user_id => user.id
    assert_equal [2, 3], direct.reload.role_ids.sort
    assert_save 204, 'DELETE', "#{base}.json"
    assert_not Group.exists?(team.id)
    assert_not Member.exists?(:user_id => team.id)
    assert_equal [2], direct.reload.role_ids
    assert_equal [2], Member.find_by!(:project => child, :user_id => user.id).role_ids
    assert_save 204, 'DELETE', "/memberships/#{direct.id}.xml"
    assert_not Member.exists?(:user_id => user.id, :project => [project, child])
  ensure
    https!(false)
    project&.reload&.destroy!
    team.destroy! if team && Group.exists?(team.id)
    user&.destroy!
    admin&.destroy!
  end

  test 'direct browser user email administration checks the actor and revokes only target logins' do
    skip 'Requires a separate notification worker' unless ENV['REDMINE_SERVER_TEST_WORKER']

    with_browser_user do |admin, password|
      with_settings(:rest_api_enabled => '0', :max_additional_emails => '5') do
        admin.update_column(:admin, true)
        target = User.generate!
        @browser_modes = {'USER_ADMIN_MODE' => 'edit'}
        browser_login(admin, password)
        cookie = @browser_cookie
        path = "/users/#{target.id}"
        base = "#{path}/email_addresses"
        browse(base, :status => 403)
        assert_nil browse("#{path}/edit").at_css("a[href='#{base}']")
        @browser_modes['USER_EMAIL_MODE'] = 'edit'
        assert browse(path).at_css("a[href='#{base}']")
        assert browse("#{path}/edit").at_css("a[href='#{base}']")
        assert_includes browse(base).at_css('h1').text, target.login
        backup = 'managed@example.net'
        auth = {'password' => password}
        add = browser_fields(base).merge(auth).merge('email_address[address]' => backup)
        browse(base, add.merge('password' => 'incorrect'), :status => 401)
        browse(base, add, :origin => 'https://other.example.com', :status => 403)
        browse("/users/#{admin.id}/email_addresses", add, :status => 403)
        admin.update_column(:admin, false)
        browse(base, add, :status => 403)
        admin.update_column(:admin, true)
        browse(base, add, :status => 302, :location => base)
        browse(base, add, :status => 409)
        assert_equal [target.mail, backup], native([], {}, :method => 'USER_LOCAL_MAIL')
        extra = target.email_addresses.find_by!(:address => backup)
        detail = "#{base}/#{extra.id}"
        toggle = browser_fields(base, detail, 'patch').merge(auth)
        remove = browser_fields(base, detail, 'delete').merge(auth)
        browse(detail, toggle, :status => 302, :location => base)
        assert_not extra.reload.notify?
        assert_equal [target.mail, backup], native([], {}, :method => 'USER_LOCAL_MAIL')
        browse(detail, remove, :status => 409)
        tokens = %w[session recovery autologin].map {|action| Token.create!(:user => target, :action => action)}
        key = Token.create!(:user => target, :action => 'api')
        remove = browser_fields(base, detail, 'delete').merge(auth)
        @browser_modes.delete('USER_EMAIL_MODE')
        browse(detail, remove, :status => 403)
        @browser_modes['USER_EMAIL_MODE'] = 'edit'
        browse(detail, remove, :status => 302, :location => base)
        assert_not EmailAddress.exists?(extra.id)
        assert_not Token.exists?(:id => tokens.map(&:id))
        assert Token.exists?(key.id)
        assert cookie == @browser_cookie
        assert_equal 1, Token.where(:action => 'session', :user => admin).count
        browse('/my/account')
        replacement = User.generate!(:mail => backup)
        assert_equal [target.mail], native([], {}, :method => 'USER_LOCAL_MAIL')
        assert_equal 0, queued('python_user_notifications', 'user_id', target.id, target.id)
      ensure
        replacement&.destroy!
        target&.destroy!
      end
    end
  end

  test 'direct browser user profile matches visible Rails counts and the latest ten authored events' do
    with_project_browser('ISSUE_MODE' => 'read', 'USER_ADMIN_MODE' => 'read') do |admin, project, _base|
      member = User.generate!
      group = Group.generate!
      group.users << member
      reported = Issue.generate!(:project => project, :tracker_id => 1, :author => member, :subject => 'Reported issue')
      reported.update_columns(:assigned_to_id => member.id, :is_private => true)
      assigned = Issue.generate!(:project => project, :tracker_id => 1, :author => admin, :subject => 'Team task')
      assigned.update_columns(:assigned_to_id => group.id, :status_id => IssueStatus.where(:is_closed => true).first.id)
      11.times do |index|
        Journal.create!(:journalized => reported, :user => member, :notes => "Profile note #{index}.",
                        :created_on => (index + 1).minutes.ago)
      end
      path = "/users/#{member.id}"
      page = browse(path)
      visible = Issue.visible(admin)
      scopes = [visible.assigned_to(member.reload), visible.where(:author_id => member.id)]
      rows = page.css('table tbody tr')
      assert_equal 2, rows.length
      scopes.each_with_index do |scope, index|
        counts = [scope.open.count, scope.open(false).count, scope.count]
        assert_equal counts, rows[index].css('td').map {|cell| cell.text.to_i}
        rows[index].css('td a').each_with_index do |link, column|
          assert_equal counts[column], browse(link['href']).css('tr[id^="issue-"]').length
        end
      end
      assert_equal 10, page.css('article').length
      assert_includes page.text, 'Profile note 0.'
      assert_not_includes page.text, 'Profile note 10.'
      assert_not_includes page.text, 'Team task'
      activity = page.at_css("a[href^='/activity?user_id=']")
      assert_includes browse(activity['href']).text, reported.subject
      project.disable_module!(:issue_tracking)
      refreshed = browse(path)
      assert_equal [0] * 6, refreshed.css('table td').map {|cell| cell.text.to_i}
      assert_empty refreshed.css('article')
    ensure
      group&.destroy!
      member&.destroy!
    end
  end

  test 'direct structured user filters match Rails on committed rows' do
    https!
    @accounts = true
    admin = User.generate!(:admin => true)
    key = Token.create!(:user => admin, :action => 'api')
    paths = %w[
      /users.json?set_filter=1&f[]=status&op[status]=%3D&v[status][]=1&v[status][]=3&limit=2&page=2
      /users.json?f[]=name&op[name]=~&v[name][]=jsmith&name=admin&nometa=1
      /users.json?f[]=last_login_on&op[last_login_on]=!*&sort=login:desc
      /users.json?f[]=admin&op[admin]=%3D&v[admin][]=0&f[]=status&op[status]=!&v[status][]=3
      /users.xml?f[]=&include=auth_source
    ]
    compare_reads(paths, 'X-Redmine-API-Key' => key.value)
    admin.update_column(:admin, false)
    assert_equal 403, native([paths.first], {'X-Redmine-API-Key' => key.value}).first['status']
  ensure
    https!(false)
    admin&.destroy!
  end

  test 'direct browser user query editor saves Rails searches without account write access' do
    with_browser_user do |admin, password|
      @browser_modes = {'USER_ADMIN_MODE' => 'read', 'QUERY_MODE' => 'edit'}
      admin.update_column(:admin, true)
      browser_login(admin, password)
      assert browse('/users').at_css('a[href*="type=UserQuery"]')
      fields = browser_fields('/queries/new?type=UserQuery', '/queries')
      attrs = {'query[name]' => 'Account selection', 'login' => admin.login, 'status' => '1',
               'sort' => 'auth_source.name,login:desc', 'c[]' => %w[login mail status], 'query[visibility]' => '2'}
      browse('/queries', fields.merge(attrs), :status => 302)
      saved = UserQuery.find_by!(:user => admin, :name => 'Account selection')
      assert saved.valid?, saved.errors.full_messages.join(', ')
      assert_equal [:login, :mail, :status], saved.column_names
      assert_equal [%w[auth_source.name asc], %w[login desc]], saved.sort_criteria
      assert_equal [admin.id], saved.results_scope.map(&:id)
      path = "/queries/#{saved.id}"
      listing = browse("/users?query_id=#{saved.id}")
      assert_equal ["user-#{admin.id}"], listing.css('tbody tr').pluck('id')
      assert listing.at_css("a[href='#{path}/edit']")
      assert_nil listing.at_css("a[href='/users/#{admin.id}/edit']")
      assert_includes browse("/users.csv?query_id=#{saved.id}&encoding=UTF-8", :raw => true), admin.login
      edit = browser_fields("#{path}/edit", path)
      change = edit.merge(attrs).merge('query[name]' => 'Revised selection', 'query[visibility]' => '0')
      browse(path, change, :status => 302)
      assert_equal 'Revised selection', saved.reload.name
      browse(path, change, :status => 409)
      deletion = browser_fields("#{path}/edit", path, 'delete')
      admin.update_column(:admin, false)
      browse(path, deletion, :status => 403)
      admin.update_column(:admin, true)
      browse(path, deletion, :status => 302)
      assert_not Query.exists?(saved.id)
    ensure
      saved.destroy! if saved && Query.exists?(saved.id)
    end
  end

  test 'direct browser user administration persists accounts and reviews bulk actions without REST' do
    skip 'Requires a separate notification worker' unless ENV['REDMINE_SERVER_TEST_WORKER']

    with_browser_user do |admin, password|
      with_settings(:rest_api_enabled => '0', :notified_events => [], :webhooks_enabled => '0') do
        @browser_modes = {'USER_ADMIN_MODE' => 'read'}
        browse('/users', :status => 302, :location => '/login')
        browser_login(admin, password)
        browse('/users', :status => 403)
        admin.update_column(:admin, true)
        assert browse('/my/account').at_css('a[href="/users"]')
        assert_nil browse('/users').at_css('a[href="/users/new"]')
        @browser_modes['USER_ADMIN_MODE'] = 'edit'
        secret = SecureRandom.hex(18) + 'Az7!'
        address = 'sessionuser@example.net'
        data = browser_fields('/users/new', '/users').merge(
          'user[login]' => 'sessionuser', 'user[firstname]' => 'Session', 'user[lastname]' => 'Account',
          'user[password]' => secret, 'user[password_confirmation]' => secret,
          'user[mail]' => address, 'user[language]' => 'en', 'send_information' => '1', 'sudo_password' => password
        )
        browse('/users', data, :origin => 'https://other.example.com', :status => 403)
        browse('/users', data.except('authenticity_token'), :status => 403)
        browse('/users', data.merge('sudo_password' => 'wrong'), :status => 403)
        assert_not User.exists?(:login => 'sessionuser')
        browse('/users', data, :status => 302)
        target = User.find_by!(:login => 'sessionuser')
        assert target.check_password?(secret)
        assert_equal [address], native([], {}, :method => 'USER_LOCAL_MAIL')
        path = "/users/#{target.id}"
        assert browse('/users?name=sessionuser').at_css("a[href='#{path}']")
        assert_includes browse(path).text, address
        assert_not Token.exists?(:user => target, :action => 'api')
        form = browser_fields("#{path}/edit", path).merge('user[lastname]' => 'Edited', 'sudo_password' => password)
        browse(path, form, :status => 302, :location => "#{path}/edit")
        assert_equal 'Edited', target.reload.lastname
        browse(path, form, :status => 409)
        assert_nil browse('/users').at_css('button[formaction="/users/bulk_destroy"]')
        @browser_modes['USER_DELETE_MODE'] = 'delete'
        %w[lock unlock destroy].each do |action|
          url = "/users/bulk_#{action}"
          token = browse('/users?status=*&name=sessionuser').at_css("button[formaction='#{url}']")['value']
          review = browse(url, {'ids[]' => [target.id], 'authenticity_token' => token})
          fields = review.css("form[action='#{url}'] input[type=hidden]").to_h {|input| [input['name'], input['value']]}
          fields['sudo_password'] = password
          if action == 'destroy'
            browse(url, fields.merge('confirm' => 'No'))
            assert User.exists?(target.id)
            fields['confirm'] = 'Yes'
            admin.update_column(:admin, false)
            browse(url, fields, :status => 403)
            admin.update_column(:admin, true)
          end
          browse(url, fields, :status => 302, :location => '/users')
          assert target.reload.locked? if action == 'lock'
          assert target.reload.active? if action == 'unlock'
        end
        assert_not User.exists?(target.id)
      ensure
        User.find_by(:id => target.id)&.destroy! if target
      end
    end
  end

  test 'direct user saves preserve Rails login, preferences, grants and notices' do
    https!
    @accounts = true
    admin = User.generate!(:admin => true, :language => 'en')
    reader = User.generate!
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => reader, :action => 'api').value}
    secret = SecureRandom.hex(20) + 'Az7!'
    fields = {:login => 'serveraccount', :firstname => 'Test', :lastname => 'Account',
              :mail => 'serveraccount@example.net', :password => secret, :language => 'en'}
    attrs = {:user => fields, :pref => {:time_zone => 'Tokyo', :hide_mail => false}, :send_information => true}
    assert_save 403, 'POST', '/users.json', attrs
    assert_save 403, 'DELETE', "/users/#{admin.id}.json"
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => admin, :action => 'api').value}
    failed = native(['/users.json'], @headers, :method => 'POST', :payload => attrs, :fail_render => true)
    assert_equal 503, failed.first['status']
    assert_not User.exists?(:login => fields[:login])
    assert_save 201, 'POST', '/users.json', attrs
    user = User.find_by!(:login => fields[:login])
    assert user.check_password?(secret)
    assert_equal 'Tokyo', user.pref.time_zone
    assert_not user.pref.hide_mail?
    assert_equal 1, queued('python_user_notifications', 'user_id', user.id, user.id)
    assert_equal [fields[:mail]], native([], @headers, :method => 'USER_MAIL')
    assert_save 422, 'POST', '/users.xml', :user => fields.merge(:login => 'SERVERACCOUNT', :mail => 'new@example.net')
    assert_save 422, 'POST', '/users.json', :user => fields.merge(:login => 'other', :mail => fields[:mail].upcase)
    path = "/users/#{user.id}.json"
    # Rails issues an API key on the administrator read. Python omits it.
    assert_not Token.exists?(:user => user, :action => 'api')
    profile = native([path], @headers).first
    assert_equal 200, profile['status']
    assert_not Token.exists?(:user => user, :action => 'api')
    get path, :headers => @headers
    assert_response :success
    expected = response.parsed_body
    assert expected.fetch('user').delete('api_key').present?
    assert_equal Digest::SHA256.hexdigest(JSON.generate(expected)), profile['digest']
    group = Group.generate!
    project = Project.generate!
    User.add_to_project(group, project, Role.find(2))
    update = {:user => {:lastname => 'Modified', :group_ids => [group.id], :mail_notification => 'selected',
                        :notified_project_ids => [project.id], :must_change_passwd => true}}
    assert_save 403, 'PUT', path, update
    assert_not_equal 'Modified', user.reload.lastname
    @grants = true
    assert_save 204, 'PUT', path, update
    assert_equal 'Modified', user.reload.lastname
    assert user.must_change_passwd?
    assert Member.find_by!(:project => project, :user_id => user.id).mail_notification?
    assert_save 204, 'PATCH', path, :user => {:mail => 'changed@example.net', :password => secret.reverse}
    assert user.reload.check_password?(secret.reverse)
    assert_equal ['changed@example.net', fields[:mail]], native([], @headers, :method => 'USER_MAIL')
    %w[session autologin recovery].each {|action| Token.create!(:user => user, :action => action)}
    assert_save 400, 'DELETE', "#{path}?lock=0"
    assert_save 204, 'DELETE', "#{path}?lock=1"
    assert user.reload.locked?
    assert_equal ['api'], Token.where(:user => user).pluck(:action)
    assert_save 204, 'PATCH', path, :user => {:status => 1}, :send_information => true
    user.email_addresses.first.update_column(:address, 'Changed@example.net')
    assert_equal [], native([], @headers, :method => 'USER_MAIL')
    assert_save 204, 'PATCH', path, :user => {:lastname => 'Updated'}, :send_information => true
    assert_equal 1, queued('python_user_notifications', 'user_id', user.id, user.id)
    assert_save 204, 'DELETE', path
    assert_not User.exists?(user.id)
    assert_not Member.exists?(:user_id => user.id)
    assert_not Token.exists?(:user_id => user.id)
    assert_equal [], native([], @headers, :method => 'USER_MAIL')
    assert_equal 0, queued('python_user_notifications', 'user_id', user.id, user.id)
  ensure
    https!(false)
    project&.reload&.destroy!
    group&.destroy!
    user.destroy! if user && User.exists?(user.id)
    reader&.destroy!
    admin&.destroy!
  end

  test 'direct user deletion protects pending jobs, preserves history and retires only staged imports' do
    enable_files
    @accounts = true
    db = ActiveRecord::Base.connection
    admin = User.generate!(:admin => true)
    user = User.generate!
    project = Project.generate!
    issue = Issue.generate!(:project => project, :author => user)
    issue.update_column(:assigned_to_id, user.id)
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    file = stage_file(user, 'history.txt', 'Preserve this upload')
    file.update_columns(:container_type => 'Issue', :container_id => issue.id)
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => admin, :action => 'api').value}
    path = "/users/#{user.id}.xml"
    db.execute(<<~SQL)
      INSERT INTO python_project_deletions(project_id,user_id,as_admin,tree_json,created_on,content_digest)
      VALUES(#{project.id},#{user.id},FALSE,'[]',CURRENT_TIMESTAMP,'#{'0' * 64}')
    SQL
    assert_save 503, 'DELETE', path
    assert User.exists?(user.id)
    db.execute("DELETE FROM python_project_deletions WHERE user_id=#{user.id} AND completed_on IS NULL")
    original = @files
    Dir.mktmpdir do |dir|
      @files = dir
      assert_save 503, 'DELETE', path
      assert_equal user.id, issue.reload.author_id
      assert_equal user.id, file.reload.author_id
    end
    @files = original
    marker = '{"python_issue_import":1,"processed":0}'
    identifiers = ['a' * 48, 'B' * 48, 'c' * 32, 'd' * 48]
    identifiers.each_with_index do |name, i|
      settings = i == 3 ? marker.upcase : marker
      db.execute(<<~SQL)
        INSERT INTO imports(type,user_id,filename,settings,created_at,updated_at)
        VALUES('IssueImport',#{user.id},#{db.quote(name)},#{db.quote(settings)},CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)
      SQL
    end
    assert_save 204, 'DELETE', path
    assert_save 404, 'DELETE', path
    assert_equal User.anonymous.id, issue.reload.author_id
    assert_nil issue.assigned_to_id
    assert_equal User.anonymous.id, file.reload.author_id
    assert_equal 'Preserve this upload', File.binread(stored_path(file))
    assert_equal [identifiers.first], Import.where(:user_id => user.id, :finished => true).pluck(:filename)
    assert_equal identifiers.drop(1), Import.where(:user_id => user.id, :finished => false).order(:id).pluck(:filename)
    assert_save 204, 'DELETE', "/attachments/#{file.id}.json"
  ensure
    https!(false)
    if user
      db.execute("DELETE FROM python_project_deletions WHERE user_id=#{user.id} AND completed_on IS NULL")
      Import.where(:user_id => user.id).delete_all
      user.destroy! if User.exists?(user.id)
    end
    project&.reload&.destroy!
    admin&.destroy!
  end

  test 'direct user changes require administrator scope and recheck mailbox ownership' do
    https!
    @accounts = true
    admin = User.generate!(:admin => true)
    user = User.generate!
    old = user.mail
    app = Doorkeeper::Application.create!(
      :name => 'Manage users', :redirect_uri => 'http://localhost/callback', :scopes => 'admin view_issues'
    )
    path = "/users/#{user.id}.json"
    %w[view_issues admin].each do |scope|
      token = Doorkeeper::AccessToken.create!(
        :application_id => app.id, :resource_owner_id => admin.id, :scopes => scope, :expires_in => 7200
      )
      @headers = {'Authorization' => "Bearer #{token.plaintext_token}"}
      assert_save(scope == 'admin' ? 204 : 403, 'PATCH', path, :user => {:mail => 'next@example.net'})
      assert_equal(scope == 'admin' ? 'next@example.net' : old, user.reload.mail)
      token.revoke
      assert_save 401, 'DELETE', path
    end
    assert_equal 1, queued('python_user_notifications', 'user_id', user.id, user.id)
    replacement = User.generate!(:mail => old)
    assert_equal [], native([], @headers, :method => 'USER_MAIL')
    assert_equal 0, queued('python_user_notifications', 'user_id', user.id, user.id)
  ensure
    https!(false)
    if app
      Doorkeeper::AccessToken.where(:application_id => app.id).delete_all
      app.destroy!
    end
    replacement&.destroy!
    user&.destroy!
    admin&.destroy!
  end

  test 'direct browser site admin sets user defaults and email restrictions for both runtimes' do
    with_browser_user do |admin, password|
      admin.update_column(:admin, true)
      @browser_modes = {'SITE_ADMIN_MODE' => 'edit', 'USER_ADMIN_MODE' => 'edit'}
      names = %w[max_additional_emails email_domains_allowed email_domains_denied unsubscribe default_users_hide_mail
                 default_notification_option default_users_no_self_notified default_users_time_zone default_users_auto_watch_on]
      with_clean_preferences(names) do
        browser_login(admin, password)
        path = '/settings/edit?tab=users'
        page = browse(path)
        zones = page.css('select[name="settings[default_users_time_zone]"] option').pluck('value').reject(&:empty?)
        assert_equal ActiveSupport::TimeZone.all.map(&:name).sort, zones.sort
        form = preference_fields(path, password)
        assert_equal 9, form.keys.grep(/\Asettings\[/).size
        form.merge!('settings[max_additional_emails]' => '2', 'settings[unsubscribe]' => '0',
                    'settings[email_domains_allowed]' => 'example.net, .example.net',
                    'settings[email_domains_denied]' => 'blocked.example.net',
                    'settings[default_users_hide_mail]' => '0', 'settings[default_notification_option]' => 'only_owner',
                    'settings[default_users_no_self_notified]' => '0', 'settings[default_users_time_zone]' => 'Auckland',
                    'settings[default_users_auto_watch_on][]' => ['', 'issue_assigned_to_me'])
        browse(path, form.merge('settings[max_additional_emails]' => '-1'), :status => 422)
        assert_empty Setting.where(:name => names)
        browse(path, form, :status => 302, :location => '/settings?tab=users')
        Setting.clear_cache
        assert_not Setting.unsubscribe?
        assert_equal '2', Setting.max_additional_emails
        assert EmailAddress.valid_domain?('person@sub.example.net')
        assert_not EmailAddress.valid_domain?('person@blocked.example.net')
        assert_not EmailAddress.valid_domain?('person@example.com')
        preferences = UserPreference.new
        assert_equal 'Auckland', preferences.time_zone
        assert_equal ['issue_assigned_to_me'], preferences.auto_watch_on
        assert_not preferences.hide_mail?
        assert_not preferences.no_self_notified
        created = User.generate!(:mail_notification => '', :mail => 'new-defaults@example.net')
        assert_equal 'only_owner', created.reload.mail_notification
        assert browse('/users/new').at_css('select[name="pref[time_zone]"] option[value="Auckland"][selected]')
        browse(path, form, :status => 409)
      ensure
        created&.destroy!
      end
    end
  end

  test 'direct browser site admin saves time rules and numeric totals across filtered pages' do
    with_time_browser do |_user, project, password|
      @browser_modes = {'SITE_ADMIN_MODE' => 'edit'}
      names = %w[timelog_required_fields timelog_max_hours_per_day timelog_accept_0_hours timelog_accept_future_dates
                 timelog_accept_closed_issues time_entry_list_defaults]
      with_clean_preferences(names) do
        field = TimeEntryCustomField.create!(:name => 'Cost amount', :field_format => 'int', :visible => true)
        issue = Issue.generate!(:project => project, :tracker_id => 1)
        [3, 7].each do |amount|
          entry = TimeEntry.generate!(:issue => issue, :hours => 1, :spent_on => '2025-01-05')
          entry.custom_field_values = {field.id.to_s => amount.to_s}
          entry.save!
        end
        path = '/settings/edit?tab=timelog'
        fields = preference_fields(path, password)
        fields.keys.grep(/\[column_names\]/).each {|name| fields[name] = ''}
        totals = 'settings[time_entry_list_defaults][totalable_names][]'
        fields.merge!('settings[timelog_required_fields][]' => ['', 'issue_id', 'comments'],
                      'settings[timelog_max_hours_per_day]' => '8', 'settings[timelog_accept_0_hours]' => '0',
                      'settings[timelog_accept_future_dates]' => '0', 'settings[timelog_accept_closed_issues]' => '0',
                      'settings[time_entry_list_defaults][column_names][hours]' => '1',
                      'settings[time_entry_list_defaults][column_names][issue.tracker]' => '2',
                      totals => ['', "cf_#{field.id}"])
        browse(path, fields, :status => 302, :location => '/settings?tab=timelog')
        Setting.clear_cache
        assert_equal %w[issue_id comments], Setting.timelog_required_fields
        assert_equal '8', Setting.timelog_max_hours_per_day
        assert_not Setting.timelog_accept_0_hours?
        assert_not Setting.timelog_accept_future_dates?
        assert_not Setting.timelog_accept_closed_issues?
        query = TimeEntryQuery.new(:project => project)
        assert_equal [:hours, :'issue.tracker'], query.default_columns_names
        assert_equal [:"cf_#{field.id}"], query.default_totalable_names
        list = "/projects/#{project.identifier}/time_entries?group_by=spent_on&limit=1"
        page = browse(list)
        assert_equal 1, page.css('tr.time-entry').size
        assert_equal 2, page.text.scan('Cost amount: 10').size
        assert_not_includes page.text, 'Total time'
        fields = preference_fields(path, password)
        browse(path, fields.merge(totals => ['']), :status => 302)
        Setting.clear_cache
        assert_empty TimeEntryQuery.new.default_totalable_names
        assert_not_includes browse(list).text, 'Cost amount:'
      ensure
        field&.destroy!
      end
    end
  end

  test 'direct browser site admin disables paired authentication with fresh proof and user administration' do
    with_browser_user do |admin, password|
      admin.update_column(:admin, true)
      with_settings(:twofa => '1', :rest_api_enabled => '0') do
        assert_empty User.where.not(:twofa_scheme => nil)
        Dir.mktmpdir do |directory|
          @browser_modes = {'TWOFA_MODE' => 'totp+manage', 'SITE_ADMIN_MODE' => 'edit'}
          @twofa_key = File.join(directory, 'derived')
          seed = ROTP::Base32.random
          Redmine::Configuration.with 'database_cipher_key' => SecureRandom.hex(32) do
            File.open(@twofa_key, 'wb', 0o600) {|file| file.write(Redmine::Ciphering.cipher_key)}
            admin.update!(:twofa_totp_key => seed, :twofa_scheme => 'totp')
          end
          backup = Token.create!(:user => admin, :action => 'twofa_backup_code')
          backup.update_column(:value, SecureRandom.hex(6))
          target = '/account/twofa'
          browser_login(admin, password, "#{target}/confirm")
          fields = browser_fields("#{target}/confirm", target).merge('twofa_code' => backup.value)
          browse(target, fields, :status => 302, :location => '/my/account')
          assert_equal [admin.mail], native([], {}, :method => 'USER_LOCAL_MAIL')
          path = '/settings/edit?tab=authentication'
          form = preference_fields(path, password).merge('settings[twofa]' => '0', 'confirm_unpair' => '1')
          browse(path, form.merge('twofa_code' => backup.value), :status => 422)
          assert_equal 'totp', admin.reload.twofa_scheme
          @browser_modes['USER_ADMIN_MODE'] = 'edit'
          browse(path, form, :status => 422)
          code = ROTP::TOTP.new(seed).at(Process.clock_gettime(Process::CLOCK_REALTIME).to_i)
          browse(path, form.merge('twofa_code' => code), :status => 302, :location => '/login')
          Setting.clear_cache
          assert_not Setting.twofa?
          assert_nil @browser_cookie
          assert_nil admin.reload.twofa_scheme
          assert_nil admin[:twofa_totp_key]
          assert_not Token.exists?(:user => admin, :action => 'session')
          assert_equal 2, native([], {}, :method => 'USER_LOCAL_MAIL').count(admin.mail)
        end
      end
    end
  end

  test 'direct incoming mail creates an issue with a file and a journal without REST' do
    skip 'Requires dedicated mail roles and storage' unless ENV['REDMINE_SERVER_TEST_INCOMING_READER'] &&
      ENV['REDMINE_SERVER_TEST_INCOMING_WRITER'] && ENV['REDMINE_SERVER_TEST_FILES']
    @files = ENV.fetch('REDMINE_SERVER_TEST_FILES')
    project = Project.generate!(:enabled_module_names => ['issue_tracking'], :tracker_ids => [1])
    key = SecureRandom.hex(20)
    with_browser_user do |admin, _password|
      admin.update_column(:admin, true)
      with_settings :mail_handler_api_enabled => '1', :mail_handler_api_key => key, :rest_api_enabled => '0',
                    :webhooks_enabled => '0' do
        data = [key, project.identifier, admin.mail, @files]
        assert_equal [403, 201], native([], {}, :method => 'INCOMING', :payload => data)
        issue = project.issues.sole
        assert_equal [admin.id, 'Incoming', 'First'], [issue.author_id, issue.subject, issue.description]
        attachment = issue.attachments.sole
        assert_equal 'report.txt', attachment.filename
        assert_equal "Report\n", File.binread(stored_path(attachment))
        assert_equal [201], native([], {}, :method => 'INCOMING', :payload => data + [issue.id])
        assert_equal 'Follow up', issue.reload.journals.sole.notes
      end
    end
  ensure
    project&.issues&.each do |item|
      item.attachments.each {|file| File.delete(stored_path(file)) if File.file?(stored_path(file))}
    end
    project&.destroy!
  end

  test 'direct commit effects match Rails issue rules and time attribution' do
    skip 'Requires trusted import roles' unless ENV['REDMINE_SERVER_TEST_EFFECTS_READER'] &&
      ENV['REDMINE_SERVER_TEST_EFFECTS_WRITER']
    project = Project.generate!(:enabled_module_names => %w[issue_tracking time_tracking repository], :tracker_ids => [1])
    user = User.generate!(:login => 'Fixture')
    role = Role.generate!(:permissions => [:view_issues, :log_time])
    User.add_to_project(user, project, role)
    issues = Array.new(2) {Issue.generate!(:project => project, :tracker_id => 1, :status_id => 1, :done_ratio => 0)}
    duplicates = issues.map do |issue|
      duplicate = Issue.generate!(:project => project, :tracker_id => 1, :status_id => 1)
      IssueRelation.create!(:issue_from => duplicate, :issue_to => issue, :relation_type => 'duplicates')
      duplicate
    end
    key = SecureRandom.hex(20)
    rules = [{'keywords' => 'fixes, closes', 'status_id' => '5', 'done_ratio' => '90', 'if_tracker_id' => '1'}]
    with_settings :sys_api_enabled => '1', :sys_api_key => key, :rest_api_enabled => '0', :default_language => 'en',
                  :notified_events => [], :webhooks_enabled => '0', :commit_logtime_enabled => '1',
                  :commit_logtime_activity_id => '9', :issue_done_ratio => 'issue_field',
                  :close_duplicate_issues => '1', :commit_update_keywords => rules do
      Dir.mktmpdir('effects-') do |directory|
        root = File.join(directory, 'mirrors')
        Dir.mkdir(root, 0o700)
        Dir.mkdir(File.join(directory, 'locks'), 0o700)
        mirror = File.join(root, 'sample.git')
        fixture_git(directory, 'init', '--bare', '--initial-branch=main', mirror)
        repo = Repository::Git.create!(:project => project, :identifier => 'sample', :url => mirror)
        committed = Time.iso8601('2025-01-02T00:15:00+09:00')
        repo.update_columns(:root_url => mirror, :created_on => committed - 1.day)
        tree = fixture_git(mirror, 'mktree')
        head = fixture_git(mirror, 'commit-tree', tree, '-m', "Fixes ##{issues.first.id} @1h15min", :committed => committed)
        fixture_git(mirror, 'update-ref', 'refs/heads/main', head)
        File.write(File.join(directory, 'registry'), JSON.generate(:version => 1, :repositories => {repo.id => mirror}),
                   :perm => 0o600)
        data = [directory, project.id, key]
        assert_equal [200, 200], native([], {}, :method => 'EFFECTS', :payload => data)
        change = repo.changesets.sole
        assert_equal [head, user.id, [issues.first.id]], [change.scmid, change.user_id, change.issue_ids]
        # The database timestamp is UTC. Rails takes the working day from the original Git offset.
        revision = repo.scm.revisions('', nil, head).sole
        assert_equal committed.getutc, change.committed_on
        assert_equal committed.to_date, change.commit_date
        assert_equal committed.utc_offset, revision.time.utc_offset
        Changeset.create!(:repository => repo, :revision => 'b' * 40, :scmid => 'b' * 40,
                          :committed_on => revision.time, :committer => change.committer,
                          :comments => "Fixes ##{issues.last.id} @1h15min")
        assert_equal [5, 5], duplicates.map {|item| item.reload.status_id}
        actual, expected = issues.zip([head, 'b' * 40]).map do |issue, sha|
          issue.reload
          entry = issue.time_entries.sole
          journal = issue.journals.where.not(:notes => [nil, '']).sole
          assert_equal [5, 90, 1.25, user.id], [issue.status_id, issue.done_ratio, entry.hours, journal.user_id]
          assert_not_nil issue.closed_on
          [entry.user_id, entry.author_id, entry.activity_id, entry.spent_on, entry.comments.sub(sha, 'SHA'),
           journal.notes.sub(sha, 'SHA'), journal.details.map {|d| [d.prop_key, d.old_value, d.value]}.sort]
        end
        assert_equal expected, actual
      end
    end
  ensure
    project&.destroy!
    role&.destroy!
    user&.destroy!
  end

  test 'direct repository service registers and imports a local Git repository' do
    project = Project.generate!(:enabled_module_names => ['repository'])
    key = SecureRandom.hex(20)
    with_settings :sys_api_enabled => '1', :sys_api_key => key, :enabled_scm => ['Git'], :rest_api_enabled => '0' do
      Dir.mktmpdir('sys-') do |directory|
        root = File.join(directory, 'mirrors')
        Dir.mkdir(root, 0o700)
        Dir.mkdir(File.join(directory, 'locks'), 0o700)
        mirror = File.join(root, 'sample.git')
        fixture_git(directory, 'init', '--bare', '--initial-branch=main', mirror)
        blob = fixture_git(mirror, 'hash-object', '-w', '--stdin', :input => "example\n")
        tree = fixture_git(mirror, 'mktree', :input => "100644 blob #{blob}\tsample.txt\n")
        head = fixture_git(mirror, 'commit-tree', tree, '-m', 'First revision')
        fixture_git(mirror, 'update-ref', 'refs/heads/main', head)
        File.write(File.join(directory, 'registry'), JSON.generate(:version => 1, :repositories => {project.id => mirror}),
                   :perm => 0o600)
        result = native([], {}, :method => 'SYS', :payload => [directory, project.id, project.identifier, key])
        assert_equal [201, 409, 200, 200], result.first
        repo = project.reload.repository
        assert_instance_of Repository::Git, repo
        assert_equal({'id' => repo.id, 'url' => mirror}, result.last)
        assert_equal head, repo.git_host_checkpoint_sha
        change = repo.changesets.sole
        assert_equal 'First revision', change.comments
        assert_equal 'sample.txt', change.filechanges.sole.path
      end
    end
  ensure
    project&.destroy!
  end

  test 'direct browser site admin saves mail and repository settings' do
    with_browser_user do |admin, password|
      admin.update_column(:admin, true)
      @browser_modes = {'SITE_ADMIN_MODE' => 'edit'}
      names = %w[mail_from plain_text_mail show_status_changes_in_mail_subject emails_header emails_footer notified_events
                 mail_handler_api_enabled mail_handler_api_key mail_handler_body_delimiters mail_handler_enable_regex_delimiters
                 mail_handler_excluded_filenames mail_handler_enable_regex_excluded_filenames mail_handler_preferred_body_part
                 enabled_scm autofetch_changesets sys_api_enabled sys_api_key repository_log_display_limit commit_logs_formatting
                 commit_ref_keywords commit_cross_project_ref commit_logtime_enabled commit_logtime_activity_id commit_update_keywords]
      with_clean_preferences(names) do
        browser_login(admin, password)
        path = '/settings/edit?tab=notifications'
        form = preference_fields(path, password)
        browse(path, form, :status => 302)
        assert_empty Setting.where(:name => names)
        form['settings[notified_events][]'] = ['', 'news_added', 'issue_updated']
        form['settings[emails_header]'] = 'Service update'
        browse(path, form, :status => 302)
        Setting.clear_cache
        assert_equal %w[news_added issue_updated], Setting.notified_events
        assert_equal 'Service update', Setting.emails_header
        action = '/admin/test_email'
        browse(action, browser_fields(path, action).merge('sudo_password' => password), :status => 202)
        assert_equal [admin.mail], native([], {}, :method => 'USER_LOCAL_MAIL')

        path = '/settings/edit?tab=mail_handler'
        key = SecureRandom.hex(20)
        form = preference_fields(path, password).merge('settings[mail_handler_api_key]' => key,
                                                       'settings[mail_handler_api_enabled]' => '1')
        browse(path, form, :status => 302)
        Setting.clear_cache
        assert Setting.mail_handler_api_enabled?
        assert Setting.mail_handler_api_key == key
        assert_includes native([], {}, :method => 'USER_LOCAL_MAIL'), admin.mail

        path = '/settings/edit?tab=repositories'
        form = preference_fields(path, password).merge('settings[sys_api_key]' => '')
        form['settings[enabled_scm][]'] = ['', 'Git']
        form['settings[commit_update_keywords][0][keywords]'] = 'Fixes,Closes'
        form['settings[commit_update_keywords][0][done_ratio]'] = '100'
        browse(path, form, :status => 302)
        Setting.clear_cache
        assert_equal ['Git'], Setting.enabled_scm
        assert_equal [{'keywords' => %w[fixes closes], 'done_ratio' => '100', 'status_id' => '0'}],
                     Setting.commit_update_keywords_array
        assert_includes native([], {}, :method => 'USER_LOCAL_MAIL'), admin.mail
      end
    end
  end

  test 'direct browser site admin saves authentication and integrations and queues security notices' do
    with_browser_user do |admin, password|
      admin.update_column(:admin, true)
      @browser_modes = {'SITE_ADMIN_MODE' => 'edit'}
      names = %w[login_required autologin self_registration show_custom_fields_on_registration password_min_length
                 password_required_char_classes password_max_age lost_password twofa session_lifetime session_timeout
                 rest_api_enabled jsonp_enabled webhooks_enabled]
      with_clean_preferences(names) do
        browser_login(admin, password)
        path = '/settings/edit?tab=authentication'
        form = preference_fields(path, password)
        assert_equal '1', form['settings[login_required]']
        browse(path, form, :status => 302)
        assert_empty Setting.where(:name => names)
        assert_equal 0, queued('python_user_notifications', 'user_id', admin.id, admin.id)
        classes = %w[uppercase digits special_chars]
        form.merge!('settings[login_required]' => '0', 'settings[autologin]' => '30',
                    'settings[password_required_char_classes][]' => ['', *classes],
                    'settings[password_min_length]' => '14', 'settings[session_lifetime]' => '480',
                    'settings[session_timeout]' => '120', 'settings[self_registration]' => '1',
                    'settings[lost_password]' => '0', 'settings[show_custom_fields_on_registration]' => '0')
        browse(path, form, :status => 302, :location => '/settings?tab=authentication')
        Setting.clear_cache
        assert_equal classes, Setting.password_required_char_classes
        assert_equal '14', Setting.password_min_length
        assert_equal '30', Setting.autologin
        assert_equal '480', Setting.session_lifetime
        assert_equal '120', Setting.session_timeout
        assert_equal '1', Setting.self_registration
        assert_not Setting.lost_password?
        assert_not Setting.show_custom_fields_on_registration?
        assert_not Setting.login_required?
        assert_equal 1, queued('python_user_notifications', 'user_id', admin.id, admin.id)
        assert_includes native([], {}, :method => 'USER_LOCAL_MAIL'), admin.mail
        path = '/settings/edit?tab=integrations'
        form = preference_fields(path, password)
        form.merge!('settings[rest_api_enabled]' => '1', 'settings[jsonp_enabled]' => '1',
                    'settings[webhooks_enabled]' => '1')
        browse(path, form, :status => 302, :location => '/settings?tab=integrations')
        Setting.clear_cache
        assert Setting.rest_api_enabled?
        assert Setting.jsonp_enabled?
        assert Setting.webhooks_enabled?
        assert_equal 1, queued('python_user_notifications', 'user_id', admin.id, admin.id)
        assert_includes native([], {}, :method => 'USER_LOCAL_MAIL'), admin.mail
      end
    end
  end

  test 'direct browser site admin updates Rails issue settings and list totals' do
    with_time_browser do |_user, project, password|
      @browser_modes = {'SITE_ADMIN_MODE' => 'edit', 'ISSUE_MODE' => 'read'}
      names = %w[cross_project_issue_relations link_copied_issue copy_attachments_on_issue_copy cross_project_subtasks
                 close_duplicate_issues issue_group_assignment assignee_dropdown_display_format
                 default_issue_start_date_to_creation_date default_issue_due_date_offset display_subprojects_issues
                 issue_done_ratio issue_done_ratio_interval non_working_week_days issues_export_limit gantt_items_limit
                 gantt_months_limit parent_issue_dates parent_issue_priority parent_issue_done_ratio issue_list_default_columns
                 issue_list_default_totals default_issue_query related_issues_default_columns display_related_issues_table_headers]
      with_clean_preferences(names) do
        path = '/settings/edit?tab=issues'
        form = preference_fields(path, password)
        assert_equal names.sort, form.keys.grep(/\Asettings\[/).map {|key| key.split(/[\[\]]/)[1]}.uniq.sort
        browse(path, form, :status => 302)
        assert_empty Setting.where(:name => names)
        form.keys.grep(/\[column_names\]/).each {|name| form[name] = ''}
        totals = %w[estimated_hours estimated_remaining_hours spent_hours]
        form.merge!('settings[non_working_week_days][]' => ['', '1', '7'],
                    'settings[issue_list_default_totals][]' => ['', *totals],
                    'settings[issue_list_default_columns][column_names][subject]' => '2',
                    'settings[issue_list_default_columns][column_names][status]' => '1',
                    'settings[related_issues_default_columns][column_names][status]' => '1',
                    'settings[default_issue_due_date_offset]' => '0',
                    'settings[assignee_dropdown_display_format]' => 'groups_then_users')
        browse(path, form, :status => 302, :location => '/settings?tab=issues')
        Setting.clear_cache
        assert_equal %w[1 7], Setting.non_working_week_days
        assert_equal %w[status subject], Setting.issue_list_default_columns
        assert_equal %w[status], Setting.related_issues_default_columns
        assert_equal totals, Setting.issue_list_default_totals
        assert_equal '0', Setting.default_issue_due_date_offset
        assert_equal 'groups_then_users', Setting.assignee_dropdown_display_format
        issue = Issue.generate!(:project => project, :tracker_id => 1, :estimated_hours => 4, :done_ratio => 50)
        TimeEntry.generate!(:issue => issue, :hours => 1, :spent_on => '2025-01-05')
        page = browse("/projects/#{project.id}/issues?status_id=*&limit=1")
        assert_equal %w[status subject], page.css('tr.ticket td[data-column]').pluck('data-column')
        summary = page.at_css('.issue-totals').text
        assert_includes summary, 'Estimated hours: 4.00'
        assert_includes summary, 'Estimated remaining hours: 2.00'
        assert_includes summary, 'Spent hours: 1.00'
      end
    end
  end

  test 'direct browser site admin updates Rails attachment settings and repository encodings' do
    with_browser_user do |admin, password|
      admin.update_column(:admin, true)
      @browser_modes = {'SITE_ADMIN_MODE' => 'edit'}
      names = %w[attachment_max_size bulk_download_max_size attachment_extensions_allowed attachment_extensions_denied
                 file_max_size_displayed diff_max_lines_displayed repositories_encodings]
      with_clean_preferences(names) do
        browser_login(admin, password)
        path = '/settings/edit?tab=attachments'
        form = preference_fields(path, password)
        assert_equal names.sort.map {|name| "settings[#{name}]"}, form.keys.grep(/\Asettings\[/).sort
        names.each {|name| assert_equal Setting[name].to_s, form["settings[#{name}]"]}
        browse(path, form, :status => 302)
        assert_empty Setting.where(:name => names)
        form.merge!('settings[attachment_max_size]' => '100', 'settings[bulk_download_max_size]' => '400',
                    'settings[attachment_extensions_allowed]' => ".txt,\r\npdf, png",
                    'settings[attachment_extensions_denied]' => 'pDF', 'settings[file_max_size_displayed]' => '30',
                    'settings[diff_max_lines_displayed]' => '75', 'settings[repositories_encodings]' => 'UTF-8, Windows-31J')
        browse(path, form, :status => 302, :location => '/settings?tab=attachments')
        Setting.clear_cache
        assert_equal '100', Setting.attachment_max_size
        assert_equal '400', Setting.bulk_download_max_size
        assert_equal '30', Setting.file_max_size_displayed
        assert_equal '75', Setting.diff_max_lines_displayed
        assert Attachment.valid_extension?('TXT')
        assert Attachment.valid_extension?('.png')
        assert_not Attachment.valid_extension?('pdf')
        assert_not Attachment.valid_extension?('jpg')
        assert_equal '日本語', Redmine::CodesetUtil.to_utf8_by_setting('日本語'.encode('Windows-31J'))
        browse(path, form, :status => 409)
      end
    end
  end

  test 'direct browser site admin saves display preferences for Rails and local pages' do
    with_browser_user do |user, password|
      with_settings(:ui_theme => '', :default_language => 'en', :user_format => :firstname_lastname,
                    :thumbnails_size => '100', :wiki_tablesort_enabled => '0') do
        user.update_column(:admin, true)
        @browser_modes = {'SITE_ADMIN_MODE' => 'edit'}
        browser_login(user, password)
        path = '/settings/edit?tab=display'
        fields = preference_fields(path, password)
        assert_equal 15, fields.keys.grep(/\Asettings\[/).size
        fields.merge!('settings[ui_theme]' => 'alternate', 'settings[default_language]' => 'ja',
                      'settings[user_format]' => 'username', 'settings[thumbnails_size]' => '120',
                      'settings[wiki_tablesort_enabled]' => '1')
        browse(path, fields.merge('settings[thumbnails_size]' => '-1'), :status => 422)
        browse(path, fields, :status => 302, :location => '/settings?tab=display')
        Setting.clear_cache
        assert_equal 'alternate', Setting.ui_theme
        assert_equal 'ja', Setting.default_language
        assert_equal :username, Setting.user_format
        assert_equal '120', Setting.thumbnails_size
        assert Setting.wiki_tablesort_enabled?
        assert_includes browse('/').at_css('style').text, 'color:#125566'
        browse(path, fields, :status => 409)
      end
    end
  end

  test 'direct browser site admin saves new project defaults and directory columns for Rails' do
    with_browser_user do |user, password|
      user.update_column(:admin, true)
      @browser_modes = {'SITE_ADMIN_MODE' => 'edit', 'PROJECT_MODE' => 'read+create'}
      names = %w[default_projects_public default_projects_modules default_projects_tracker_ids new_project_user_role_id
                 sequential_project_identifiers project_list_display_type project_list_defaults default_project_query]
      with_clean_preferences(names) do
        Setting.project_list_defaults = {:column_names => %w[name identifier]}
        browser_login(user, password)
        path = '/settings/edit?tab=projects'
        trackers = 'settings[default_projects_tracker_ids][]'
        modules = 'settings[default_projects_modules][]'
        fields = preference_fields(path, password)
        assert_equal ['', '*'], fields.fetch(trackers)
        assert_equal '1', fields.fetch('settings[project_list_defaults][column_names][name]')
        browse(path, fields, :status => 302, :location => '/settings?tab=projects')
        assert_equal 1, Setting.where(:name => names).count
        tracker = Tracker.sorted.first!
        fields.merge!(trackers => ['', tracker.id.to_s], modules => ['', 'issue_tracking', 'wiki'],
                      'settings[default_projects_public]' => '0', 'settings[project_list_display_type]' => 'list',
                      'settings[project_list_defaults][column_names][name]' => '2',
                      'settings[project_list_defaults][column_names][identifier]' => '1')
        browse(path, fields, :status => 302, :location => '/settings?tab=projects')
        Setting.clear_cache
        assert_equal %w[identifier name], Setting.project_list_defaults.symbolize_keys.fetch(:column_names)
        assert_equal 'list', Setting.project_list_display_type
        assert_equal %w[issue_tracking wiki], Setting.default_projects_modules
        assert_equal [tracker.id.to_s], Setting.default_projects_tracker_ids
        project = Project.new
        assert_not project.is_public?
        assert_equal [tracker.id], project.tracker_ids
        assert_equal %w[issue_tracking wiki], project.enabled_module_names.sort
        assert browse('/projects/new').at_css('input[value="wiki"][checked]')
        assert_nil browse('/projects/new').at_css('input[value="news"][checked]')
        fields = preference_fields(path, password)
        browse(path, fields.merge(trackers => ['']), :status => 302)
        Setting.clear_cache
        assert_empty Project.new.tracker_ids
        fields = preference_fields(path, password)
        browse(path, fields.merge(trackers => ['', '*']), :status => 302)
        Setting.clear_cache
        assert_nil Setting.default_projects_tracker_ids
        assert_equal Tracker.sorted.ids, Project.new.tracker_ids
      end
    end
  end

  test 'direct browser site admin edits general settings with REST disabled and live authorization' do
    with_browser_user do |user, password|
      with_settings(:rest_api_enabled => '0', :app_title => 'First title', :welcome_text => 'Original',
                    :feeds_limit => '15', :reactions_enabled => '1') do
        @browser_modes = {'SITE_ADMIN_MODE' => 'edit', 'USER_ADMIN_MODE' => 'read'}
        browser_login(user, password)
        browse('/admin', :status => 403)
        user.update_column(:admin, true)
        assert browse('/my/account').at_css('a[href="/admin"]')
        index = browse('/admin')
        assert index.at_css('a[href="/users"]')
        assert index.at_css('a[href="/settings"]')
        assert_nil index.at_css('a[href="/groups"]')
        path = '/settings/edit'
        form = browse('/settings?tab=general').at_css("form[action='#{path}']")
        fields = form.css('input[name]').to_h {|input| [input['name'], input['value']]}
        form.css('select').each {|select| fields[select['name']] = select.at_css('option[selected]')['value']}
        fields.merge!('sudo_password' => password, 'settings[app_title]' => 'Team <Board>',
                      'settings[welcome_text]' => 'Shared homepage', 'settings[feeds_limit]' => '12',
                      'settings[reactions_enabled]' => '0')
        browse(path, fields.merge('settings[feeds_limit]' => '-1'), :status => 422)
        assert_equal 'First title', Setting.find_by!(:name => 'app_title').value
        user.update_column(:admin, false)
        browse(path, fields, :status => 403)
        user.update_column(:admin, true)
        Setting.where(:name => 'feeds_limit').delete_all
        browse(path, fields, :status => 409)
        fields.merge!(browser_fields('/settings', path))
        browse(path, fields, :status => 302, :location => '/settings?tab=general')
        Setting.clear_cache
        assert_equal 'Team <Board>', Setting.app_title
        assert_equal 'Shared homepage', Setting.welcome_text
        assert_equal '12', Setting.feeds_limit
        assert_not Setting.reactions_enabled?
        assert_not Setting.rest_api_enabled?
        assert_equal 1, Setting.where(:name => 'feeds_limit').where.not(:updated_on => nil).count
        assert_equal 'Team <Board>', browse('/').at_css('h1').text
        browse(path, fields, :status => 409)
        @browser_modes['SITE_ADMIN_MODE'] = 'read'
        assert_nil browse('/settings').at_css('form')
        browse(path, fields, :status => 405)
      end
    end
  end

  test 'direct browser self delete requires a fresh Rails authenticator code' do
    skip 'Requires the dedicated writer' unless ENV['REDMINE_SERVER_TEST_WRITER']

    password = SecureRandom.hex(18) + 'Az!'
    user = User.generate!(:language => 'en', :password => password, :password_confirmation => password)
    with_settings(:rest_api_enabled => '0', :twofa => '2', :unsubscribe => '1') do
      Dir.mktmpdir do |directory|
        @browser_modes = {'TWOFA_MODE' => 'totp', 'SELF_DELETE_MODE' => 'delete'}
        @twofa_key = File.join(directory, 'derived')
        seed = ROTP::Base32.random
        Redmine::Configuration.with 'database_cipher_key' => SecureRandom.hex(32) do
          File.open(@twofa_key, 'wb', 0o600) {|file| file.write(Redmine::Ciphering.cipher_key)}
          user.update!(:twofa_totp_key => seed, :twofa_scheme => 'totp')
        end
        backup = Token.create!(:user => user, :action => 'twofa_backup_code')
        backup.update_column(:value, SecureRandom.hex(6))
        target = '/account/twofa'
        confirm = "#{target}/confirm"
        browser_login(user, password, confirm)
        fields = browser_fields(confirm, target).merge('twofa_code' => backup.value)
        browse(target, fields, :status => 302, :location => '/my/account')
        assert_equal [user.mail], native([], {}, :method => 'USER_LOCAL_MAIL')
        path = '/my/account/destroy'
        fields = browser_fields(path).merge('password' => password, 'confirm' => '1')
        browse(path, fields.merge('twofa_code' => backup.value), :status => 401)
        assert User.exists?(user.id)
        code = ROTP::TOTP.new(seed).at(Process.clock_gettime(Process::CLOCK_REALTIME).to_i)
        browse(path, fields.merge('twofa_code' => code), :status => 302, :location => '/')
        assert_not User.exists?(user.id)
        assert_nil @browser_cookie
      end
    end
  ensure
    user.destroy! if user && User.exists?(user.id)
  end

  test 'direct browser self delete rechecks policy and preserves shared history without REST' do
    enable_files
    @browser_files = @files
    @browser_modes = {'SELF_DELETE_MODE' => 'delete+files'}
    password = SecureRandom.hex(18) + 'Az!'
    user = User.generate!(:language => 'en', :password => password, :password_confirmation => password)
    project = Project.generate!
    issue = Issue.generate!(:project => project, :author => user)
    issue.update_column(:assigned_to_id, user.id)
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    file = stage_file(user, 'shared.txt', 'Keep this history')
    file.update_columns(:container_type => 'Issue', :container_id => issue.id)
    path = '/my/account/destroy'
    with_settings(:rest_api_enabled => '0', :twofa => '0', :unsubscribe => '1') do
      browser_login(user, password)
      assert browse('/my/account').at_css("a[href='#{path}']")
      fields = browser_fields(path).merge('password' => password, 'confirm' => '1')
      browse(path, fields.merge('password' => 'wrong'), :status => 401)
      with_settings(:unsubscribe => '0') do
        browse(path, fields, :status => 302, :location => '/my/account')
        assert_nil browse('/my/account').at_css("a[href='#{path}']")
      end
      @browser_modes['SELF_DELETE_MODE'] = 'delete'
      browse(path, fields, :status => 403)
      assert User.exists?(user.id)
      @browser_modes['SELF_DELETE_MODE'] = 'delete+files'
      browse(path, fields, :status => 302, :location => '/')
      assert_nil @browser_cookie
      browse(path, :status => 302, :location => '/login')
      assert_not User.exists?(user.id)
      assert_not Token.exists?(:user_id => user.id)
      assert_not EmailAddress.exists?(:user_id => user.id)
      assert_equal User.anonymous.id, issue.reload.author_id
      assert_nil issue.assigned_to_id
      assert_equal User.anonymous.id, file.reload.author_id
      assert_equal 'Keep this history', File.binread(stored_path(file))
    end
    # The test server stores uploads outside Rails' attachment directory.
    admin = User.generate!(:admin => true)
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => admin, :action => 'api').value}
    assert_save 204, 'DELETE', "/attachments/#{file.id}.json"
    assert_not File.exist?(stored_path(file))
  ensure
    https!(false)
    admin&.destroy!
    file.destroy! if file && Attachment.exists?(file.id)
    project&.reload&.destroy!
    user.destroy! if user && User.exists?(user.id)
  end

  test 'direct browser registration activation and recovery interoperate with Rails tokens without REST' do
    with_browser_user do
      with_settings(:self_registration => '1', :lost_password => '1', :rest_api_enabled => '0',
                    :protocol => 'https', :host_name => 'www.example.com') do
        @browser_modes = {'REGISTRATION_MODE' => 'local'}
        login = "account#{SecureRandom.hex(8)}"
        password = SecureRandom.hex(18) + 'Az!'
        register = '/account/register'
        activate = '/account/activate'
        recover = '/account/lost_password'
        data = browser_fields(register).merge(
          'user[login]' => login, 'user[mail]' => "#{login}@example.org",
          'user[firstname]' => 'New', 'user[lastname]' => 'Member', 'pref[hide_mail]' => '1',
          'user[password]' => password, 'user[password_confirmation]' => password
        )
        browse(register, data)
        user = User.find_by!(:login => login)
        assert user.registered?
        assert_not user.admin?
        assert user.pref.hide_mail?
        assert user.check_password?(password)
        token = Token.find_by!(:user => user, :action => 'register')
        assert Token.find_token('register', token.value)
        assert_equal [user.mail], native([], {}, :method => 'USER_LOCAL_MAIL')
        fields = browser_fields("#{activate}?token=#{token.value}", activate).merge('intent' => 'confirm')
        assert user.reload.registered?
        browse(activate, fields, :status => 302, :location => '/login')
        assert user.reload.active?
        assert_not Token.exists?(token.id)
        browser_login(user, password)
        @browser_cookie = nil
        browse(recover, browser_fields(recover).merge('mail' => user.mail.upcase))
        recovery = Token.find_by!(:user => user, :action => 'recovery')
        assert Token.find_token('recovery', recovery.value)
        assert_equal [user.mail], native([], {}, :method => 'USER_LOCAL_MAIL')
        replacement = Token.create!(:user => user, :action => 'recovery')
        fields = browser_fields("#{recover}?token=#{replacement.value}", recover).merge('intent' => 'confirm')
        reset = browse(recover, fields)
        password = SecureRandom.hex(18) + 'Az!'
        payload = reset.css('form input[type=hidden]').to_h {|input| [input['name'], input['value']]}
        payload['new_password'] = password
        payload['new_password_confirmation'] = password
        browse(recover, payload, :status => 302, :location => '/login')
        assert_not Token.exists?(:user => user, :action => %w[session recovery])
        assert user.reload.check_password?(password)
        assert_equal [user.mail], native([], {}, :method => 'USER_LOCAL_MAIL')
        browser_login(user, password)
      ensure
        User.find_by(:login => login)&.destroy! if login
      end
    end
  end

  test 'direct browser pairing stores a Rails encrypted key and rotates backup codes without REST' do
    with_browser_user do |user, password|
      with_settings(:twofa => '2', :rest_api_enabled => '0') do
        Dir.mktmpdir do |directory|
          @browser_modes = {'TWOFA_MODE' => 'totp+manage'}
          @twofa_key = File.join(directory, 'derived')
          Redmine::Configuration.with 'database_cipher_key' => SecureRandom.hex(32) do
            File.open(@twofa_key, 'wb', 0o600) {|file| file.write(Redmine::Ciphering.cipher_key)}
            select = '/my/twofa/select_scheme'
            activate = '/my/twofa/totp/activate'
            confirm = "#{activate}/confirm"
            browser_login(user, password, select)
            browse('/my/account', :status => 302, :location => '/login')
            fields = browser_fields(select, "#{activate}/init").merge('scheme' => 'totp')
            browse("#{activate}/init", fields, :status => 302, :location => confirm)
            assert_not Token.exists?(:user => user, :action => 'session')
            assert user.reload[:twofa_totp_key].start_with?('aes-256-cbc:')
            seed = user.twofa_totp_key
            assert browse(confirm).at_css('code').text == seed
            fields = browser_fields(confirm, activate)
            now = Process.clock_gettime(Process::CLOCK_REALTIME).to_i
            code = ROTP::TOTP.new(seed).at(now)
            browse(activate, fields.merge('twofa_code' => code), :status => 302, :location => '/my/account')
            assert_equal 'totp', user.reload.twofa_scheme
            assert_equal [user.mail], native([], {}, :method => 'USER_LOCAL_MAIL')
            browse('/my/account')
            browse(confirm, :status => 403)
            backup = '/my/twofa/backup_codes'
            create = "#{backup}/create"
            fields = browser_fields("#{backup}/confirm", create).merge('password' => password, 'confirm' => '1')
            previous = Token.create!(:user => user, :action => 'twofa_backup_code')
            previous.update_column(:value, SecureRandom.hex(6))
            codes = browse(create, fields.merge('twofa_code' => previous.value)).css('code').map(&:text)
            assert_equal 10, codes.uniq.size
            tokens = Token.where(:user => user, :action => 'twofa_backup_code')
            assert tokens.pluck(:value).sort == codes.sort
            assert_equal [user.mail, user.mail], native([], {}, :method => 'USER_LOCAL_MAIL')
            fields = browser_fields("#{backup}/confirm", create).merge('password' => password, 'confirm' => '1')
            replacement = browse(create, fields.merge('twofa_code' => codes.first)).css('code').map(&:text)
            assert_equal 10, replacement.uniq.size
            assert_not replacement.intersect?(codes)
            assert_equal [user.mail, user.mail], native([], {}, :method => 'USER_LOCAL_MAIL')
            remove = '/my/twofa/totp/deactivate'
            fields = browser_fields("#{remove}/confirm", remove).merge('password' => password, 'confirm' => '1')
            browse(remove, fields.merge('twofa_code' => replacement.first), :status => 302, :location => '/login')
            assert_not tokens.exists?
            assert_not Token.exists?(:user => user, :action => 'session')
            assert_nil user.reload[:twofa_totp_key]
            assert_nil user.twofa_scheme
            assert_equal [user.mail, user.mail], native([], {}, :method => 'USER_LOCAL_MAIL')
            browser_login(user, password, select)
          end
        end
      end
    end
  end

  test 'direct browser twofa accepts Rails encrypted TOTP and single use backup codes without REST' do
    with_browser_user do |user, password|
      with_settings(:twofa => '2', :rest_api_enabled => '0') do
        Dir.mktmpdir do |directory|
          @browser_modes = {'TWOFA_MODE' => 'totp'}
          @twofa_key = File.join(directory, 'derived')
          seed = ROTP::Base32.random
          Redmine::Configuration.with 'database_cipher_key' => SecureRandom.hex(32) do
            File.open(@twofa_key, 'wb', 0o600) {|file| file.write(Redmine::Ciphering.cipher_key)}
            user.twofa_totp_key = seed
            user.twofa_scheme = 'totp'
            user.save!
          end
          assert user[:twofa_totp_key].start_with?('aes-256-cbc:')
          target = '/account/twofa'
          confirm = "#{target}/confirm"
          browser_login(user, password, confirm)
          browse('/my/account', :status => 302, :location => '/login')
          assert_not Token.exists?(:user => user, :action => 'session')
          fields = browser_fields(confirm, target)
          browse(target, fields.merge('twofa_code' => 'invalid'), :status => 401)
          fields = browser_fields(confirm, target)
          now = Process.clock_gettime(Process::CLOCK_REALTIME).to_i
          code = ROTP::TOTP.new(seed).at(now)
          browse(target, fields.merge('twofa_code' => code), :status => 302, :location => '/my/account')
          assert_equal now.div(30) * 30, user.reload.twofa_totp_last_used_at
          assert_not Token.exists?(:user => user, :action => 'python_twofa')
          browse('/my/account')
          browse('/my/page')
          browse('/logout', browser_fields('/logout'), :status => 302, :location => '/login')
          browser_login(user, password, confirm)
          browse(target, browser_fields(confirm, target).merge('twofa_code' => code), :status => 401)
          backup = Token.create!(:user => user, :action => 'twofa_backup_code')
          backup.update_column(:value, SecureRandom.hex(6))
          fields = browser_fields(confirm, target).merge('twofa_code' => backup.value.upcase)
          browse(target, fields, :status => 302, :location => '/my/account')
          assert_not Token.exists?(backup.id)
          assert_equal [user.mail], native([], {}, :method => 'USER_LOCAL_MAIL')
          user.update_column(:twofa_scheme, nil)
          browse('/my/account', :status => 302, :location => '/login')
        end
      end
    end
  end

  test 'direct browser login and dashboard work without REST and enforce origin and session limits' do
    with_browser_user do |user, password|
      with_settings(:rest_api_enabled => '0') do
        browse('/')
        browse('/robots.txt')
        browse('/my/account', :status => 302, :location => '/login')
        fields = browser_fields('/login').merge('username' => user.login, 'password' => password)
        with_busy_writer {browse('/login', fields, :status => 503)}
        browse('/login', fields, :status => 403, :origin => 'https://other.example.net')
        browse('/login', fields.merge('authenticity_token' => 'invalid'), :status => 403)
        sessions = Token.where(:user => user, :action => 'session')
        10.times {sessions.create!}
        oldest = sessions.minimum(:id)
        browser_login(user, password)
        assert_equal 10, sessions.count
        assert_not sessions.exists?(oldest)
        assert user.reload.last_login_on
        browse('/')
        browse('/my/account')
        browse('/my/api_key', :status => 403)
        data = browser_fields('/my/page', '/my/add_block').merge('block' => 'news')
        browse('/my/add_block', data, :status => 302, :location => '/my/page')
        browse('/my/add_block', data, :status => 409)
        assert_includes user.reload.pref.my_page_layout.values.flatten, 'news'
        browse('/logout', browser_fields('/logout'), :status => 302, :location => '/login')
        assert_not @browser_cookie
        assert_equal 9, sessions.count
        with_settings(:login_required => '1') do
          browse('/', :status => 302, :location => '/login')
          assert_includes browse('/robots.txt').text, 'Disallow: /'
        end
      end
    end
  end

  test 'direct browser password changes replace sessions and enforce account and lifetime policy' do
    with_browser_user do |user, password|
      user.update_column(:must_change_passwd, true)
      browser_login(user, password, '/my/password')
      browse('/my/account', :status => 302, :location => '/my/password')
      previous = @browser_cookie
      replacement = SecureRandom.hex(18) + 'Az!'
      fields = browser_fields('/my/password').merge('password' => password, 'new_password' => replacement)
      browse('/my/password', fields.merge('new_password_confirmation' => password), :status => 422)
      browse('/my/password', fields.merge('new_password_confirmation' => replacement), :status => 302, :location => '/my/account')
      assert_equal [user.mail], native([], {}, :method => 'USER_MAIL')
      assert user.reload.check_password?(replacement)
      assert_not user.must_change_passwd?
      assert @browser_cookie && @browser_cookie != previous
      browse('/my/account')
      Token.where(:user => user, :action => 'session').update_all(:created_on => 2.hours.ago, :updated_on => 2.hours.ago)
      browse('/my/account', :status => 302, :location => '/login')
      browser_login(user, replacement)
      user.update_column(:status, User::STATUS_LOCKED)
      browse('/my/account', :status => 302, :location => '/login')
      user.update_column(:status, User::STATUS_ACTIVE)
      browser_login(user, replacement)
      with_settings(:twofa => '2') do
        browse('/my/account', :status => 302, :location => '/login')
      end
    end
  end

  test 'direct browser profile, keys and extra addresses require a current session' do
    with_browser_user do |user, password|
      with_settings(:rest_api_enabled => '1', :max_additional_emails => '5') do
        browser_login(user, password)
        previous = user.mail
        current = 'browser@example.net'
        backup = 'additional@example.net'
        path = '/my/account'
        auth = {'password' => password}
        fields = browser_fields(path).merge(auth).merge('user[firstname]' => 'Mary', 'user[mail]' => current)
        cookie = @browser_cookie
        browse(path, fields, :status => 302, :location => path)
        assert_equal [current, previous], native([], {}, :method => 'USER_MAIL')
        assert @browser_cookie && @browser_cookie != cookie
        assert_equal 'Mary', user.reload.firstname
        assert_equal current, user.mail
        %w[/my/api_key /my/atom_key].each do |key|
          fields = browser_fields(key).merge(auth).merge('intent' => 'reset')
          cookie = @browser_cookie
          assert browse(key, fields).at_css('code')
          assert @browser_cookie && @browser_cookie != cookie
          browse(key, fields, :status => 403)
        end
        base = "/users/#{user.id}/email_addresses"
        fields = browser_fields(base).merge(auth).merge('email_address[address]' => backup)
        browse(base, fields, :status => 302, :location => base)
        assert_equal [current, backup], native([], {}, :method => 'USER_MAIL')
        extra = user.email_addresses.find_by!(:address => backup)
        detail = "#{base}/#{extra.id}"
        browse(detail, browser_fields(base, detail, 'patch').merge(auth), :status => 302, :location => base)
        assert_equal [current, backup], native([], {}, :method => 'USER_MAIL')
        assert_not extra.reload.notify?
        browse(detail, browser_fields(base, detail, 'delete').merge(auth), :status => 302, :location => base)
        assert_equal [current, backup], native([], {}, :method => 'USER_MAIL')
        assert_not EmailAddress.exists?(extra.id)
        browse(path)
      end
    end
  end

  test 'direct personal settings persist across requests and reject stale forms' do
    https!
    @personal = :profile
    user = User.generate!(:language => 'en')
    project = Project.generate!
    User.add_to_project(user, project, Role.find(2))
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    path = '/my/account'
    api = "#{path}.json"
    first = form_revision(path)
    assert_save 400, 'PUT', api, :user => {:admin => true}
    assert_save 400, 'PUT', api, :user => {:mail => 'disabled@example.net'}
    assert_save 403, 'PUT', api, :user => {:notified_project_ids => ['999999']}
    assert_save 422, 'PUT', api, :user => {:firstname => ''}, :pref => {:time_zone => 'Tokyo'}
    assert_not_equal 'Tokyo', user.reload.pref.time_zone
    attrs = {:firstname => 'Avery', :language => 'fr', :mail_notification => 'selected',
             :notified_project_ids => [project.id], :custom_fields => [{:id => 4, :value => '555-0188'}]}
    pref = {:time_zone => 'Tokyo', :hide_mail => false, :comments_sorting => 'desc',
            :auto_watch_on => ['issue_assigned_to_me'], :recently_used_projects => '8'}
    assert_save 204, 'PUT', api, :user => attrs, :pref => pref
    assert_equal 'Avery', user.reload.firstname
    assert_equal 'fr', user.language
    assert_equal '555-0188', user.custom_field_value(4)
    assert_equal [project.id], user.notified_projects_ids
    assert_equal 'Tokyo', user.pref.time_zone
    assert_not user.pref.hide_mail?
    assert_equal 'desc', user.pref.comments_sorting
    assert_equal ['issue_assigned_to_me'], user.pref.auto_watch_on
    assert_equal 8, user.pref.recently_used_projects
    form = {'_method' => 'put', 'user[lastname]' => 'West', 'pref[textarea_font]' => 'monospace'}
    assert_save 409, 'POST', path, form.merge('revision' => first)
    assert_not_equal 'West', user.reload.lastname
    form['revision'] = form_revision(path)
    assert_save 302, 'POST', path, form
    assert_equal 'West', user.reload.lastname
    assert_equal 'monospace', user.pref.textarea_font
    assert_equal 'desc', user.pref.comments_sorting
    assert_save 204, 'PUT', "#{path}.xml", '<user><lastname>North</lastname></user>'
    assert_equal 'North', user.reload.lastname
    assert_not user.admin?
    assert_not Token.exists?(:user => user, :action => 'session')
  ensure
    https!(false)
    project&.reload&.destroy!
    user&.destroy!
  end

  test 'direct personal email edits recheck aliases, ownership and delivery' do
    https!
    @personal = :email
    user = User.generate!
    admin = User.generate!(:admin => true)
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    administrator = {'X-Redmine-API-Key' => Token.create!(:user => admin, :action => 'api').value}
    base = "/users/#{user.id}/email_addresses"
    assert_equal 403, native(["/users/#{admin.id}/email_addresses"], @headers).first['status']
    assert_equal 403, native([base], administrator).first['status']
    @accounts = true
    assert_equal 200, native([base], administrator).first['status']
    @accounts = false
    previous = user.mail
    current = 'primary@example.net'
    backup = 'secondary@example.net'
    sessions = %w[session recovery autologin].map {|action| Token.create!(:user => user, :action => action)}
    assert_save 204, 'PUT', '/my/account.json', :user => {:mail => current, :custom_fields => [{:id => 4, :value => '555'}]}
    assert_equal current, user.reload.mail
    assert_equal '555', user.custom_field_value(4)
    assert_not Token.exists?(:id => sessions.map(&:id))
    assert_equal [current, previous], native([], @headers, :method => 'USER_MAIL')
    primary = user.email_addresses.find_by!(:is_default => true)
    form = {'revision' => form_revision(base), 'email_address[address]' => backup}
    assert_save 404, 'DELETE', "#{base}/#{primary.id}", 'revision' => form['revision']
    assert_save 422, 'POST', base, form.merge('email_address[address]' => current.upcase)
    assert_save 302, 'POST', base, form
    assert_save 409, 'POST', base, form
    extra = user.email_addresses.find_by!(:address => backup)
    assert extra.notify?
    extra.update_column(:address, 'Secondary@example.net')
    assert_equal [current], native([], @headers, :method => 'USER_MAIL')
    extra.update_column(:address, backup)
    detail = "#{base}/#{extra.id}"
    assert_save 302, 'POST', detail, '_method' => 'patch', 'revision' => form_revision(base), 'notify' => '0'
    assert_not extra.reload.notify?
    assert_equal [current, backup], native([], @headers, :method => 'USER_MAIL')
    assert_save 302, 'PATCH', detail, 'revision' => form_revision(base), 'notify' => '1'
    assert extra.reload.notify?
    assert_equal [current, backup], native([], @headers, :method => 'USER_MAIL')
    recovery = Token.create!(:user => user, :action => 'recovery')
    assert_save 302, 'DELETE', detail, 'revision' => form_revision(base)
    assert_not EmailAddress.exists?(extra.id)
    assert_not Token.exists?(recovery.id)
    replacement = User.generate!(:mail => backup)
    assert_equal [current], native([], @headers, :method => 'USER_MAIL')
    assert_equal 0, queued('python_user_notifications', 'user_id', user.id, user.id)
  ensure
    https!(false)
    replacement&.destroy!
    user&.destroy!
    admin&.destroy!
  end

  test 'direct personal email changes roll back without the notification queue' do
    https!
    @personal = :email
    db = ActiveRecord::Base.connection
    user = User.generate!
    original = user.mail
    name = user.firstname
    session = Token.create!(:user => user, :action => 'session')
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    db.execute('ALTER TABLE python_user_notifications RENAME TO unavailable_user_notifications')
    renamed = true
    assert_save 503, 'PUT', '/my/account.json', :user => {:mail => 'new@example.net', :firstname => 'Modified'}
    assert_equal original, user.reload.mail
    assert_equal name, user.firstname
    assert Token.exists?(session.id)
  ensure
    db.execute('ALTER TABLE unavailable_user_notifications RENAME TO python_user_notifications') if renamed
    https!(false)
    user&.destroy!
  end

  test 'direct directory filters and exports respect administrator access' do
    https!
    @accounts = true
    user = User.generate!
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    paths = %w[/users /users.csv /users/new]
    assert_equal [403, 403, 403], native(paths, @headers).pluck('status')
    admin = User.find(1)
    token = Token.create!(:user => admin, :action => 'api')
    @headers = {'X-Redmine-API-Key' => token.value}
    log_user('admin', 'admin')
    assert_save 200, 'GET', '/users?status=*&name=smith&sort=mail'
    field = UserCustomField.create!(:name => 'Region', :field_format => 'enumeration')
    choice = field.enumerations.create!(:name => 'East')
    CustomValue.create!(:customized => user, :custom_field => field, :value => choice.id.to_s)
    paths = %w[/users.csv?name=smith&sort=mail&c[]=login&c[]=mail&c[]=cf_4 /users.csv?admin=1&c[]=login]
    paths << "/users.csv?c[]=login&c[]=cf_#{field.id}"
    paths.zip(native(paths, @headers)).each do |path, result|
      assert_equal 200, result['status'], path
      get path
      assert_response :success
      assert_equal Digest::SHA256.hexdigest(response.body), result['digest'], path
    end
  ensure
    https!(false)
    token&.destroy!
    field&.destroy!
    user&.destroy!
  end

  test 'direct directory account and project forms reject stale or unauthorized edits' do
    https!
    @accounts = true
    admin = User.generate!(:admin => true, :language => 'en')
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => admin, :action => 'api').value}
    fields = {'user[login]' => 'formuser', 'user[firstname]' => 'Form', 'user[lastname]' => 'Example',
              'user[mail]' => 'formuser@example.net', 'user[language]' => 'en', 'user[generate_password]' => '1',
              'user[custom_field_values][4]' => '123', 'pref[hide_mail]' => '0', 'pref[time_zone]' => 'Tokyo'}
    assert_save 302, 'POST', '/users', fields.merge('revision' => form_revision('/users/new'))
    user = User.find_by!(:login => 'formuser')
    assert_equal 'Tokyo', user.pref.time_zone
    assert_equal '123', user.custom_field_value(4)
    base = "/users/#{user.id}"
    assert_save 403, 'GET', "#{base}/edit?tab=memberships"
    @grants = true
    group = Group.generate!
    update = {'revision' => form_revision("#{base}/edit"), 'user[lastname]' => 'Changed',
              'user[group_ids][]' => [group.id], 'pref[comments_sorting]' => 'desc'}
    assert_save 302, 'PUT', base, update
    assert_equal 'Changed', user.reload.lastname
    assert_equal 'desc', user.pref.comments_sorting
    assert_equal [group.id], user.group_ids
    assert_save 409, 'PUT', base, update
    project = Project.generate!
    path = "#{base}/memberships"
    grant = {'revision' => form_revision("#{path}/new"), 'membership[project_ids][]' => [project.id],
             'membership[role_ids][]' => ['2']}
    assert_save 302, 'POST', path, grant
    member = Member.find_by!(:user => user, :project => project)
    assert_equal [2], member.role_ids
    assert_save 200, 'GET', "#{base}/edit?tab=memberships"
    path = "#{path}/#{member.id}"
    assert_save 302, 'PUT', path, 'revision' => form_revision("#{path}/edit"), 'membership[role_ids][]' => ['3']
    assert_equal [3], member.reload.role_ids
    assert_save 302, 'DELETE', path, 'revision' => form_revision("#{path}/edit"), 'confirm' => '1'
    assert_not Member.exists?(member.id)
  ensure
    https!(false)
    project&.reload&.destroy!
    group&.destroy!
    user&.destroy!
    admin&.destroy!
  end

  test 'direct directory bulk actions protect the caller and roll back the whole selection' do
    enable_files
    @accounts = true
    db = ActiveRecord::Base.connection
    admin = User.generate!(:admin => true, :language => 'en')
    first = User.generate!
    second = User.generate!
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => admin, :action => 'api').value}
    ids = {'ids[]' => [admin.id, first.id, second.id]}
    assert_save 403, 'POST', '/users/bulk_lock', ids
    @bulk = true
    assert_save 302, 'POST', '/users/bulk_lock', ids
    assert admin.reload.active?
    assert first.reload.locked?
    assert second.reload.locked?
    assert_save 302, 'POST', '/users/bulk_unlock', ids
    assert first.reload.active?
    assert second.reload.active?
    path = '/users/bulk_destroy'
    review = ids.merge('_method' => 'delete')
    revision = lambda do
      result = native([path], @headers, :method => 'POST', :payload => review).first
      assert_equal 200, result['status']
      result.fetch('revision')
    end
    confirmed = review.merge('confirm' => 'Yes', 'revision' => revision.call)
    first.update_column(:lastname, 'Changed')
    assert_save 409, 'POST', path, confirmed
    confirmed['revision'] = revision.call
    project = Project.generate!
    db.execute(<<~SQL)
      INSERT INTO python_project_deletions(project_id,user_id,as_admin,tree_json,created_on,content_digest)
      VALUES(#{project.id},#{second.id},FALSE,'[]',CURRENT_TIMESTAMP,'#{'0' * 64}')
    SQL
    assert_save 503, 'POST', path, confirmed
    assert User.exists?(first.id)
    assert User.exists?(second.id)
    db.execute("DELETE FROM python_project_deletions WHERE user_id=#{second.id}")
    assert_save 302, 'POST', path, confirmed
    assert admin.reload.active?
    assert_not User.exists?(first.id)
    assert_not User.exists?(second.id)
  ensure
    https!(false)
    db.execute("DELETE FROM python_project_deletions WHERE user_id=#{second.id}") if second
    project&.reload&.destroy!
    [first, second, admin].compact.each {|user| user.destroy! if User.exists?(user.id)}
  end

  test 'direct team directories and member exports follow Rails visibility and ordering' do
    https!
    @grants = :read
    user = User.generate!
    team = Group.generate!(:name => 'Testing team')
    project = Project.generate!
    User.add_to_project(team, project, Role.find(1))
    base = "/groups/#{team.id}"
    assert_equal 200, native([base]).first['status']
    with_settings :login_required => '1' do
      assert_equal 401, native([base]).first['status']
    end
    settings = "/projects/#{project.identifier}/settings"
    reader = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    paths = ['/groups', "#{base}/edit", "#{settings}/members"]
    assert_equal [403, 403, 403], native(paths, reader).pluck('status')
    User.add_to_project(user, project, [Role.find(2), Role.find(3)])
    assert_equal [403, 403, 200], native(paths, reader).pluck('status')
    token = Token.create!(:user => User.find(1), :action => 'api')
    @headers = {'X-Redmine-API-Key' => token.value}
    log_user('admin', 'admin')
    paths = ['/groups', '/groups?name=team', "#{settings}/members", "#{settings}?tab=members"]
    paths.zip(native(paths, @headers)).each do |path, result|
      assert_equal 200, result['status'], path
      assert_nil result['revision']
      get path
      assert_response :success
      expected = response.parsed_body.css('tr[id^="group-"], tr[id^="member-"]').pluck('id')
      assert_not_empty expected
      assert_equal expected, result['rows'], path
    end
    assert_save 403, 'GET', "/projects/#{project.id}/memberships/new"
    assert_save 405, 'POST', '/groups', 'group[name]' => 'Blocked'
    path = "/projects/#{project.identifier}/memberships.csv?encoding=UTF-8"
    result = native([path], @headers).first
    assert_equal 200, result['status']
    get path
    assert_response :success
    assert_equal Digest::SHA256.hexdigest(response.body), result['digest']
  ensure
    https!(false)
    token&.destroy!
    project&.reload&.destroy!
    team&.destroy!
    user&.destroy!
  end

  test 'direct browser group administration preserves independent grants after reviewed removal' do
    with_browser_user do |admin, password|
      with_settings(:rest_api_enabled => '0', :notified_events => [], :webhooks_enabled => '0') do
        admin.update_column(:admin, true)
        @browser_modes = {'USER_ADMIN_MODE' => 'edit', 'GROUP_ADMIN_MODE' => 'edit', 'GROUP_DELETE_MODE' => 'delete',
                          'PROJECT_MODE' => 'read', 'MEMBERSHIP_MODE' => 'edit'}
        user = User.generate!
        project = Project.generate!
        child = Project.generate_with_parent!(project, :inherit_members => true)
        browser_login(admin, password)
        sudo = {'sudo_password' => password}
        form = browser_fields('/groups/new', '/groups').merge(sudo).merge('group[name]' => 'Session team')
        browse('/groups', form, :status => 302, :location => '/groups')
        team = Group.find_by!(:lastname => 'Session team')
        base = "/groups/#{team.id}"
        rename = browser_fields("#{base}/edit", base).merge(sudo).merge('group[name]' => 'Renamed session team')
        browse(base, rename, :status => 302, :location => '/groups')
        assert_equal 'Renamed session team', team.reload.lastname
        browse(base, rename, :status => 409)
        path = "#{base}/users"
        link = browser_fields("#{path}/new?q=#{user.login}", path).merge(sudo).merge('user_ids[]' => [user.id])
        browse(path, link, :status => 302, :location => "#{base}/edit?tab=users")
        assert_equal [user.id], team.reload.user_ids

        {"/users/#{user.id}" => '2', base => '3'}.each do |principal, role|
          direct = "#{principal}/memberships"
          grant = browser_fields("#{direct}/new", direct).merge(sudo).merge(
            'membership[project_ids][]' => [project.id], 'membership[role_ids][]' => [role]
          )
          browse(direct, grant, :status => 302, :location => "#{principal}/edit?tab=memberships")
          browse("#{principal}/edit?tab=memberships")
        end
        inherited = Member.find_by!(:project => child, :user => user)
        assert_equal [2, 3], inherited.role_ids.sort
        mid = Member.find_by!(:project => project, :user => user).id
        target = "/users/#{user.id}/memberships/#{mid}"
        change = browser_fields("#{target}/edit", target, 'put').merge(sudo)
        browse(target, change.merge('_method' => 'delete', 'confirm' => '1'), :status => 403)
        assert_equal [2, 3], inherited.reload.role_ids.sort

        review = browser_fields("#{base}/edit?tab=users", path).merge('user_ids[]' => [user.id])
        doc = browse(path, review)
        fields = doc.css("form[action='#{path}'] input[type=hidden]").to_h {|input| [input['name'], input['value']]}
        browse(path, fields.merge(sudo).merge('confirm' => 'Yes'), :status => 302, :location => "#{base}/edit?tab=users")
        assert_empty team.reload.user_ids
        assert_equal [2], inherited.reload.role_ids
        remove = browser_fields("#{base}/delete", base).merge(sudo).merge('confirm' => 'Yes')
        browse(base, remove, :status => 302, :location => '/groups')
        assert_not Group.exists?(team.id)
        assert_equal [2], inherited.reload.role_ids
      ensure
        project&.reload&.destroy!
        team.destroy! if team && Group.exists?(team.id)
        user&.destroy!
      end
    end
  end

  test 'direct team forms protect builtins and preserve separate roles after reviewed removal' do
    https!
    @grants = true
    admin = User.generate!(:admin => true, :language => 'en')
    user = User.generate!
    project = Project.generate!
    child = Project.generate_with_parent!(project, :inherit_members => true)
    User.add_to_project(user, project, Role.find(2))
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => admin, :action => 'api').value}
    assert_save 403, 'GET', "/groups/#{Group.anonymous.id}/delete"
    assert_save 302, 'POST', '/groups', 'group[name]' => 'Form team', 'revision' => form_revision('/groups/new')
    team = Group.find_by!(:lastname => 'Form team')
    base = "/groups/#{team.id}"
    rename = {'group[name]' => 'Edited team', 'revision' => form_revision("#{base}/edit")}
    assert_save 302, 'PUT', base, rename
    assert_equal 'Edited team', team.reload.lastname
    assert_save 409, 'PUT', base, rename
    link = {'user_ids[]' => [user.id], 'revision' => form_revision("#{base}/users/new?q=#{user.login}")}
    assert_save 302, 'POST', "#{base}/users", link
    assert_equal [user.id], team.reload.user_ids
    grant = {'revision' => form_revision("#{base}/memberships/new"), 'membership[project_ids][]' => [project.id],
             'membership[role_ids][]' => ['3']}
    assert_save 302, 'POST', "#{base}/memberships", grant
    assert_save 200, 'GET', "#{base}/edit?tab=memberships"
    inherited = Member.find_by!(:project => child, :user => user)
    assert_equal [2, 3], inherited.role_ids.sort
    removal = {'_method' => 'delete', 'revision' => form_revision("#{base}/edit?tab=users"), 'user_ids[]' => [user.id]}
    review = native(["#{base}/users"], @headers, :method => 'POST', :payload => removal).first
    assert_equal 200, review['status']
    removal['confirm'] = 'Yes'
    assert_save 409, 'POST', "#{base}/users", removal
    assert_equal [2, 3], inherited.reload.role_ids.sort
    assert_save 302, 'POST', "#{base}/users", removal.merge('review' => review.fetch('review'))
    assert_empty team.reload.user_ids
    assert_equal [2], inherited.reload.role_ids
    assert_save 302, 'DELETE', base, 'confirm' => 'Yes', 'revision' => form_revision("#{base}/delete")
    assert_not Group.exists?(team.id)
    assert_equal [2], inherited.reload.role_ids
  ensure
    https!(false)
    project&.reload&.destroy!
    team.destroy! if team && Group.exists?(team.id)
    user&.destroy!
    admin&.destroy!
  end

  test 'direct team membership forms preserve notifications and reject stale and inherited changes' do
    https!
    @grants = true
    manager = User.generate!
    role = Role.generate!(:permissions => [:manage_members], :all_roles_managed => false, :users_visibility => 'all')
    role.managed_roles = [Role.find(2), Role.find(3)]
    project = Project.generate!
    child = Project.generate_with_parent!(project, :inherit_members => true)
    User.add_to_project(manager, project, role)
    user = User.generate!
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => manager, :action => 'api').value}
    base = "/projects/#{project.id}/memberships"
    assert_save 200, 'GET', "#{base}/autocomplete?q=#{user.login}"
    create = {'revision' => form_revision("#{base}/new?q=#{user.login}"), 'membership[user_ids][]' => [user.id],
              'membership[role_ids][]' => ['2']}
    assert_save 403, 'POST', base, create.merge('membership[role_ids][]' => ['1'])
    assert_not Member.exists?(:project => project, :user => user)
    assert_save 302, 'POST', base, create
    assert_save 409, 'POST', base, create
    member = Member.find_by!(:project => project, :user => user)
    member.update_column(:mail_notification, true)
    inherited = Member.find_by!(:project => child, :user => user)
    path = "/memberships/#{inherited.id}"
    assert_save 422, 'DELETE', path, 'revision' => form_revision("#{path}/edit"), 'confirm' => '1'
    path = "/memberships/#{member.id}"
    assert_save 302, 'POST', path, '_method' => 'put', 'revision' => form_revision("#{path}/edit"),
                'membership[role_ids][]' => ['3']
    assert_equal [3], inherited.reload.role_ids
    assert member.reload.mail_notification?
    remove = {'revision' => form_revision("#{path}/edit")}
    assert_save 422, 'DELETE', path, remove
    assert_save 302, 'DELETE', path, remove.merge('confirm' => '1')
    assert_not Member.exists?(:project => [project, child], :user => user)
  ensure
    https!(false)
    project&.reload&.destroy!
    user&.destroy!
    manager&.destroy!
    role&.destroy!
  end

  test 'direct policy pages restrict access and export the Rails permissions report' do
    https!
    @policies = :read
    user = User.generate!
    reader = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    pages = %w[/roles /roles/permissions /workflows /workflows/edit /workflows/permissions
               /trackers /trackers/fields /issue_statuses]
    assert_equal [403] * pages.size, native(pages, reader).pluck('status')
    token = Token.create!(:user => User.find(1), :action => 'api')
    @headers = {'X-Redmine-API-Key' => token.value}
    assert_equal [200] * pages.size, native(pages, @headers).pluck('status')
    assert_save 403, 'POST', '/roles', 'role[name]' => 'Blocked'
    assert_save 403, 'PATCH', '/workflows/update', 'role_id' => '2'
    log_user('admin', 'admin')
    paths = %w[/roles/permissions.csv /roles/permissions.csv?ids[]=4&ids[]=3&ids[]=5&encoding=UTF-8]
    paths.zip(native(paths, @headers)).each do |path, result|
      assert_equal 200, result['status'], path
      get path
      assert_response :success
      assert_equal Digest::SHA256.hexdigest(response.body), result['digest']
    end
  ensure
    https!(false)
    token&.destroy!
    user&.destroy!
  end

  %w[github gitlab bitbucket azure_devops].each do |provider|
    test "direct Git gateway records and replays #{provider} deliveries and cascades on revocation" do
      with_git_gateway(provider) do |_admin, connection|
        push = ['PUSH', @git_delivery, SecureRandom.uuid]
        event = ['EVENT', @git_delivery, SecureRandom.uuid]
        requests = "#{@git_target}/change_requests"
        results = gateway(['GET', @git_index], ['CREATE', @git_index, connection.repository_id],
                          ['UNSIGNED', @git_delivery, SecureRandom.uuid], push, push, event, event,
                          ['GET', requests], ['GET', "#{requests}/7/observation"])
        assert_equal [200, 422, 401, 202, 200, 202, 200, 200, 200], results.map(&:first)
        assert_equal provider, results.first.last.sole.fetch('provider')
        assert_equal 'pending', results[-2].last.sole.dig('refresh', 'status')
        assert_equal 'observed', results.last.last.fetch('status')
        assert_equal '2026-12-01T10:34:56.123456Z', results.last.last.fetch('event_at')
        assert_equal 2, connection.deliveries.count
        delivery = connection.deliveries.find_by!(:sync_status => 'pending')
        assert_equal ['refs/heads/main', 'b' * 40], [delivery.ref, delivery.after_sha]
        item = connection.change_request_events.sole
        assert_equal 7, item.number
        assert_equal results.last.last.fetch('state'), item.state
        refresh = GitHostChangeRequestRefreshRequest.find_by!(:git_host_change_request_event_id => item.id)
        assert_equal Redmine::GitHost::DbIdentity.sha256(connection), refresh.db_identity_sha256
        assert_equal 204, gateway(['DELETE', @git_target]).sole.first
        assert_not GitHostConnection.exists?(connection.id)
        assert_not GitHostDelivery.exists?(:git_host_connection_id => connection.id)
        assert_not GitHostChangeRequestEvent.exists?(item.id)
        assert_not GitHostChangeRequestRefreshRequest.exists?(refresh.id)
        assert connection.repository.reload.git_host_reference_only
      end
    end

    test "direct Git audit records #{provider} receipts and rolls back stale finalization" do
      skip 'Requires audit accounts' unless ENV['REDMINE_SERVER_TEST_AUDIT_READER'] && ENV['REDMINE_SERVER_TEST_AUDIT_WRITER']

      with_git_gateway(provider) do |_admin, connection|
        run = SecureRandom.uuid
        stale = SecureRandom.uuid
        repo = connection.repository
        expected = case provider
                   when 'github', 'azure_devops'
                     Changeset.generate!(:repository => repo, :revision => 'a' * 40, :scmid => 'a' * 40)
                     repo.update_columns(:git_host_checkpoint_sha => 'a' * 40, :git_host_checkpoint_ref => 'refs/heads/main')
                     provider == 'github' ? 'matching_at_read' : 'head_diverged_at_read'
                   when 'gitlab'
                     connection.update_column(:provider_instance, 'gitlab.com')
                     'uninitialized'
                   when 'bitbucket'
                     assert_equal 202, gateway(['PUSH', @git_delivery, SecureRandom.uuid]).sole.first
                     'queued_work'
                   end
        checkpoint = repo.git_host_checkpoint_sha
        payload = [connection.id, repo.id, run, stale]
        result = with_settings(:rest_api_enabled => '0') do
          native([], {}, :method => 'GIT_AUDIT', :payload => payload)
        end
        assert_equal 'reserved', result['rollback']
        assert_equal 'aborted', result['aborted']
        assert_equal 'committed', result['existing']
        assert_equal result['receipt'], result['replay']
        assert_equal checkpoint ? [run] : [], result['observations']
        assert_equal expected, result.dig('receipt', 'classification')
        assert_equal Redmine::GitHost::DbIdentity.sha256(connection), result.dig('receipt', 'binding_sha256')
        assert_equal 'aborted', GitHostPushHeadAuditFence.find_by!(:run_id => stale).status
        fence = GitHostPushHeadAuditFence.find_by!(:run_id => run)
        assert_predicate fence, :valid?
        assert_equal 'committed', fence.status
        record = GitHostPushHeadAuditRun.where(:git_host_connection_id => connection.id).sole
        assert_predicate record, :valid?
        assert_equal run, record.run_id
        assert_equal expected, record.classification
        assert_equal fence.request_fingerprint, record.request_fingerprint
        assert_equal record.recorded_at.utc.iso8601(6), result.dig('receipt', 'recorded_at')
        assert_equal '2026-12-14T00:00:00.000001Z', record.config_checked_at.utc.iso8601(6)
        assert_not record.authoritative
        assert_equal checkpoint.to_s, repo.reload.git_host_checkpoint_sha.to_s
        assert_equal 409, gateway(['DELETE', @git_target]).sole.first
      ensure
        GitHostPushHeadAuditRun.where(:run_id => [run, stale]).delete_all
        GitHostPushHeadAuditFence.where(:run_id => [run, stale]).delete_all
      end
    end

    test "direct Git push imports #{provider} history and recovers a missed commit" do
      skip 'Requires push accounts' unless ENV['REDMINE_SERVER_TEST_PUSH_READER'] && ENV['REDMINE_SERVER_TEST_PUSH_WRITER']

      with_git_gateway(provider) do |_admin, connection|
        with_settings(:rest_api_enabled => '0', :commit_ref_keywords => 'refs', :commit_cross_project_ref => '0') do
          check_git_push(connection)
        end
      ensure
        GitHostRecoveryRun.where(:git_host_connection_id => connection.id).delete_all if connection
      end
    end

    test "direct Git broker refreshes #{provider} requests without REST or provider credentials" do
      skip 'Requires broker accounts' unless ENV['REDMINE_SERVER_TEST_GIT_READER'] && ENV['REDMINE_SERVER_TEST_GIT_WRITER']

      with_git_gateway(provider) do |_admin, connection|
        payload = [connection.id, connection.project_id, provider, connection.provider_instance,
                   connection.external_repository_id, provider == 'github']
        result = with_settings(:rest_api_enabled => '0') do
          assert_equal 202, gateway(['EVENT', @git_delivery, SecureRandom.uuid]).sole.first
          native([], {}, :method => 'GIT_REFRESH', :payload => payload)
        end
        assert_equal [7], result.dig('known', 'numbers')
        assert result['premature']
        assert result['mismatch']
        assert_equal %w[completed completed], result['complete']
        assert_equal 'idle', result.dig('next', 'status')
        assert_equal [8], result.dig('discovery', 'possible_missing_event_numbers')
        assert_equal 'missing_from_journal', result.dig('state', 'comparison')
        %w[page discovery state].zip(%w[replay saved observed]).each do |created, replayed|
          assert_equal false, result.dig(created, 'replayed')
          assert_equal result.fetch(created).merge('replayed' => true), result.fetch(replayed)
        end
        refresh = GitHostChangeRequestRefreshRequest.find(result.dig('queued', 'request_id'))
        assert_equal 'completed', refresh.status
        assert_equal Redmine::GitHost::DbIdentity.sha256(connection), refresh.db_identity_sha256
        if provider == 'github'
          assert_equal %w[pending pending pending failed], result['failures']
          assert_equal refresh.previous_run_id, result.dig('failed', 'run_id')
          assert_equal 'timeout', refresh.previous_error_code
          assert_equal [false, true], result['retry'].pluck('replayed')
          assert result['stale']
          assert_equal 'missing', result.dig('rollback', 'status')
        end
        page = GitHostChangeRequestProviderSnapshotRun.find_by!(:git_host_connection_id => connection.id)
        assert_equal refresh.run_id, page.run_id
        assert_equal connection.change_request_events.sole.event_at, page.snapshots.sole.journal_event_at
        state = GitHostChangeRequestDiscoveredStateObservation.find_by!(:git_host_connection_id => connection.id)
        assert_equal result.dig('state', 'result_sha256'), state.result_sha256
        assert_discovery_history(state.discovery_run_id)
        assert_equal 204, gateway(['DELETE', @git_target]).sole.first
        assert_not GitHostChangeRequestProviderSnapshotRun.exists?(page.id)
        assert_not GitHostChangeRequestDiscoveredStateObservation.exists?(state.id)
      end
    end
  end

  test 'direct Git gateway rolls back partial events and protects retained policy records' do
    with_git_gateway('github') do |admin, connection|
      event = ['EVENT', @git_delivery, SecureRandom.uuid]
      assert_equal 503, gateway(event, :fail_event => true).sole.first
      assert_empty connection.deliveries.reload
      assert_empty connection.change_request_events.reload
      with_settings(:rest_api_enabled => '0') do
        results = gateway(['GET', @git_index], event, event)
        assert_equal [401, 202, 200], results.map(&:first)
      end
      admin.update_column(:admin, false)
      assert_equal [403, 403], gateway(['GET', @git_index], ['DELETE', @git_target]).map(&:first)
      admin.update_column(:admin, true)
      policy = GitHostPushHeadApplyPolicy.create!(
        :git_host_connection => connection, :deployment_id => SecureRandom.uuid,
        :generation => 1, :policy_sha256 => 'a' * 64, :enabled => false
      )
      assert_equal 409, gateway(['DELETE', @git_target]).sole.first
      assert GitHostPushHeadApplyPolicy.exists?(policy.id)
      assert_equal 1, connection.deliveries.reload.size
      policy.destroy!
      assert_equal 204, gateway(['DELETE', @git_target]).sole.first
    end
  end

  test 'direct browser Git host management and issue links work with REST disabled' do
    modes = {'PROJECT_MODE' => 'read', 'ISSUE_MODE' => 'read', 'GIT_HOST_MODE' => 'read+links+manage'}
    Dir.mktmpdir do |directory|
      @git_browser = File.realpath(directory)
      Dir.mkdir(File.join(directory, 'locks'), 0o700)
      key = Rails.application.key_generator.generate_key('redmine-git-host-secret-v1', 32)
      File.open(File.join(directory, 'key'), 'wb', 0o600) {|file| file.write(key)}
      with_browser_workspace('/projects', %w[issue_tracking repository], modes) do |_actor, project, password|
        issue = Issue.generate!(:project => project, :tracker_id => 1)
        repo = Repository::Git.create!(:project => project, :identifier => 'browser', :url => '/tmp/browser.git')
        base = "/projects/#{project.identifier}"
        index = "#{base}/git_host_connections"
        links = "#{base}/issues/#{issue.id}/git_host_change_requests"
        assert browse(base).at_css("a[href='#{index}']")
        assert browse("/issues/#{issue.id}").at_css("a[href='#{links}']")
        @git_provider = 'github'
        @git_secret = SecureRandom.hex(24)
        fields = browser_fields(index).merge(
          'sudo_password' => password, 'provider' => @git_provider, 'secret' => @git_secret,
          'repository_id' => repo.id.to_s, 'sync_enabled' => '1', 'provider_instance' => 'github.com',
          'external_repository_id' => '123'
        )
        browse(index, fields.except('authenticity_token'), :status => 403)
        browse(index, fields, :status => 302, :location => index)
        connection = GitHostConnection.find_by!(:repository_id => repo.id)
        assert connection.secret == @git_secret
        assert repo.reload.git_host_reference_only
        target = "#{index}/#{connection.id}"
        delivery = "#{index}/#{connection.public_id}/deliveries"
        assert_not_includes browse(index).text, @git_secret
        @headers = {}
        assert_equal 202, gateway(['EVENT', delivery, SecureRandom.uuid]).sole.first
        assert_includes browse("#{target}/change_requests/7/observation").text, 'observed'
        command = git_link_fields(links).merge('connection_id' => connection.id.to_s, 'number' => '7')
        browse(links, command, :status => 409)
        record_git_snapshot(connection)
        assert_includes browse("#{target}/change_requests/7/reconciliation_evidence").text, 'observed_match'
        2.times {browse(links, command, :status => 302, :location => links)}
        assert_equal [true, 1], connection.issue_links.pluck(:active, :version).sole
        browse(links, git_link_fields(links), :status => 302, :location => links)
        assert_equal [false, 2], connection.issue_links.reload.pluck(:active, :version).sole
        remove = browser_fields(index, target, 'delete').merge('sudo_password' => password)
        browse(target, remove, :status => 400)
        browse(target, remove.merge('confirm' => '1'), :status => 302, :location => index)
        assert_not GitHostConnection.exists?(connection.id)
        assert_empty connection.issue_link_commands.reload
        assert Issue.exists?(issue.id)
      end
    end
  end

  test 'direct Git gateway requires a current snapshot and persists versioned issue link receipts' do
    with_git_gateway('github') do |_admin, connection|
      issue = Issue.generate!(:project => connection.project, :tracker_id => 1)
      path = "/projects/#{connection.project.identifier}/issues/#{issue.id}/git_host_change_requests"
      evidence = "#{@git_target}/change_requests/7/reconciliation_evidence"
      activate = {:active => true, :command_id => SecureRandom.uuid, :connection_id => connection.id,
                  :expected_version => 0, :number => 7}
      link = ['POST', path, activate]
      results = gateway(['EVENT', @git_delivery, SecureRandom.uuid], link)
      assert_equal [202, 409], results.map(&:first)
      assert_equal 'snapshot_required', results.last.last.fetch('error')
      record_git_snapshot(connection)
      conflict = ['POST', path, activate.merge(:active => false)]
      remove = ['POST', path, activate.merge(:active => false, :expected_version => 1, :command_id => SecureRandom.uuid)]
      results = gateway(['GET', evidence], link, link, conflict, ['GET', path], remove, remove)
      assert_equal [200, 200, 200, 409, 200, 200, 200], results.map(&:first)
      assert_equal 'observed_match', results.first.last.fetch('evidence_status')
      assert_equal 'command_conflict', results[3].last.fetch('error')
      assert_equal 'recent', results[4].last.fetch('links').sole.fetch('observation_status')
      assert_equal [false, true, false, true], results.values_at(1, 2, 5, 6).map {|item| item.last.fetch('replayed')}
      assert_equal [[true, 1], [false, 2]], connection.issue_link_commands.order(:id).pluck(:result_active, :result_version)
      assert_equal [false, 2], connection.issue_links.pluck(:active, :version).sole
      assert_equal 204, gateway(['DELETE', @git_target]).sole.first
      assert_empty connection.issue_link_commands.reload
      assert_empty connection.issue_links.reload
      assert Issue.exists?(issue.id)
    end
  end

  test 'direct project administration lists active projects and validates status transitions' do
    with_project_admin do |admin|
      source = Project.generate!(:name => 'Administrative source')
      list = '/admin/projects?set_filter=1&f%5B%5D='
      base = "/projects/#{source.identifier}"
      @selection_modes = %w[PROJECT_ADMIN]
      assert_nil issue_page(list).at_css("a[href='#{base}/copy']")
      assert_save 403, 'GET', "#{base}/copy"
      @selection_modes << 'PROJECT_WRITE'
      assert issue_page(list).at_css("a[href='#{base}/copy']")
      %w[close reopen archive unarchive].zip([5, 1, 9, 1]).each do |action, status|
        path = "#{base}/#{action}"
        input = issue_page(list).at_css("form[action='#{path}'] input[name=revision]")
        assert_not_nil input, path
        assert_save 409, 'POST', path, 'revision' => 'old'
        assert_save 302, 'POST', path, 'revision' => input['value']
        assert_equal status, source.reload.status
      end
      admin.update_column(:admin, false)
      assert_save 403, 'GET', list
      assert_save 403, 'GET', "#{base}/copy"
    ensure
      source&.reload&.destroy!
    end
  end

  test 'direct project administration copies the same selected records as Rails' do
    with_project_admin do |admin|
      skip 'Requires bound storage' unless ENV['REDMINE_SERVER_TEST_FILES']

      @files = ENV.fetch('REDMINE_SERVER_TEST_FILES')
      source = Project.find(1)
      path = '/projects/ecookbook/copy'
      assert_equal 8, issue_page(path).css('input[type=checkbox][name="only[]"][checked]').size
      User.current = admin
      actual = expected = nil
      [%w[members versions issue_categories issues queries documents boards wiki], %w[members versions], ['']].each do |groups|
        data = {'project[name]' => 'Python copy', 'project[identifier]' => 'python-copy',
                'revision' => form_revision(path), 'only[]' => groups}
        result = native([path], @headers, :method => 'POST', :payload => data).first
        assert_equal 302, result['status'], groups.inspect
        assert_equal '/projects/python-copy/settings', result['location']
        actual = Project.find_by!(:identifier => 'python-copy')
        expected = Project.copy_from(source)
        expected.assign_attributes(:name => 'Rails copy', :identifier => 'rails-copy')
        # Compare after commit so Rails has applied its automatic watcher callbacks.
        Mailer.with_deliveries(false) {assert expected.copy(source, :only => groups)}
        assert_equal project_copy_state(expected.reload), project_copy_state(actual.reload), groups.inspect
        expected.reload.destroy!
        actual.reload.destroy!
      end
    ensure
      expected.destroy! if expected&.persisted?
      actual.destroy! if actual&.persisted?
      User.current = nil
    end
  end

  test 'direct project administration preserves Wiki parents and rolls back failed copy notifications' do
    skip 'Requires a separate worker' unless ENV['REDMINE_SERVER_TEST_WORKER']

    with_project_admin do |admin|
      reader = User.generate!(:language => 'en', :mail_notification => 'all')
      role = Role.generate!(:permissions => [:view_wiki_pages])
      source = Project.generate!(:enabled_module_names => %w[wiki], :is_public => false)
      member = User.add_to_project(reader, source, role)
      member.update_column(:mail_notification, true)
      parent = source.wiki.pages.create!(:title => 'Parent', :content => WikiContent.new(:text => 'Root', :author => admin))
      source.wiki.pages.create!(:title => 'Child', :parent => parent, :protected => true,
                                :content => WikiContent.new(:text => 'Child page', :author => admin))
      path = "/projects/#{source.identifier}/copy"
      copy = offline = nil
      with_settings(:notified_events => %w[wiki_content_added], :protocol => 'https', :host_name => 'redmine.example') do
        data = {'project[name]' => 'Wiki copy', 'project[identifier]' => 'wiki-copy', 'revision' => form_revision(path),
                'only[]' => %w[members wiki], 'notifications' => '1'}
        result = native([path], @headers, :method => 'POST', :payload => data, :fail_event => true).first
        assert_equal 503, result['status']
        assert_not Project.exists?(:identifier => 'wiki-copy')
        assert_save 302, 'POST', path, data
        copy = Project.find_by!(:identifier => 'wiki-copy')
        assert copy.memberships.find_by!(:user_id => reader.id).mail_notification
        page = copy.wiki.pages.find_by!(:title => 'Child')
        assert page.protected
        assert_equal copy.wiki.pages.find_by!(:title => 'Parent'), page.parent
        assert_equal 'Child page', page.content.text
        assert_equal 2, queued('python_wiki_notifications', 'project_id', copy.id, reader.id)
        2.times {assert_equal [true, 'empty', 1, 0], native([], {}, :method => 'WIKI_EVENTS')}
        assert_equal 0, queued('python_wiki_notifications', 'project_id', copy.id, reader.id)
      end
      data = {'project[name]' => 'Offline Wiki', 'project[identifier]' => 'offline-wiki',
              'project[enabled_module_names][]' => [''], 'only[]' => ['wiki'], 'revision' => form_revision(path)}
      assert_save 302, 'POST', path, data
      offline = Project.find_by!(:identifier => 'offline-wiki')
      assert_not offline.module_enabled?(:wiki)
      assert_equal 2, Wiki.find_by!(:project_id => offline.id).pages.count
    ensure
      offline&.destroy!
      copy&.destroy!
      source&.reload&.destroy!
      role&.destroy!
      reader&.destroy!
    end
  end

  test 'direct project administration rejects stale, unbound and unauthorized copies without partial records' do
    with_project_admin do |admin|
      skip 'Requires bound storage' unless ENV['REDMINE_SERVER_TEST_FILES']

      @files = ENV.fetch('REDMINE_SERVER_TEST_FILES')
      source = Project.generate!(:enabled_module_names => %w[files issue_tracking], :tracker_ids => [1])
      path = "/projects/#{source.id}/copy"
      data = {'project[name]' => 'Stored copy', 'project[identifier]' => 'stored-copy',
              'revision' => form_revision(path)}
      file = stage_file(admin, 'shared.txt', 'Shared content')
      file.update_columns(:container_type => 'Project', :container_id => source.id, :downloads => 7)
      assert_save 409, 'POST', path, data
      data['revision'] = form_revision(path)
      before = Project.order(:id).pluck(:id, :lft, :rgt)
      @files = nil
      assert_save 403, 'POST', path, data
      @files = ENV.fetch('REDMINE_SERVER_TEST_FILES')
      foreign = @headers.merge('Origin' => 'https://other.example')
      assert_equal 403, native([path], foreign, :method => 'POST', :payload => data).first['status']
      admin.update_column(:admin, false)
      assert_save 403, 'POST', path, data
      admin.update_column(:admin, true)
      assert_equal before, Project.order(:id).pluck(:id, :lft, :rgt)
      assert_save 302, 'POST', path, data
      copy = Project.find_by!(:identifier => 'stored-copy')
      attachment = copy.attachments.sole
      assert_not_equal file.id, attachment.id
      assert_equal 0, attachment.downloads
      assert_equal 7, file.reload.downloads
      assert_equal stored_path(file), stored_path(attachment)
      assert_equal 'Shared content', File.binread(stored_path(attachment))
    ensure
      copy&.destroy!
      source&.reload&.destroy!
      File.delete(stored_path(file)) if file && File.exist?(stored_path(file))
    end
  end

  test 'direct browser field administration updates choices and transfers stored values without REST' do
    with_browser_user do |admin, password|
      with_settings(:rest_api_enabled => '0', :notified_events => [], :webhooks_enabled => '0') do
        admin.update_column(:admin, true)
        @browser_modes = {'FIELD_ADMIN_MODE' => 'edit', 'FIELD_DELETE_MODE' => 'delete'}
        browser_login(admin, password)
        assert browse('/my/account').at_css('a[href="/custom_fields"]')
        auth = {'sudo_password' => password}
        path = '/custom_fields'
        create = "#{path}/new?type=GroupCustomField&custom_field[field_format]=enumeration"
        attrs = browser_fields(create, path).merge(auth).merge(
          'custom_field[name]' => 'District', 'custom_field[field_format]' => 'enumeration'
        )
        browse(path, attrs.merge('sudo_password' => 'incorrect'), :status => 403)
        browse(path, attrs, :status => 302)
        field = GroupCustomField.find_by!(:name => 'District')
        url = "#{path}/#{field.id}"
        edit = browser_fields("#{url}/edit", url, 'patch').merge(auth)
        browse(url, edit.merge('custom_field[name]' => 'Area'), :status => 302)
        assert_equal 'Area', field.reload.name
        choices = "#{url}/enumerations"
        %w[North South].each do |name|
          data = browser_fields(choices).merge(auth).merge('custom_field_enumeration[name]' => name)
          browse(choices, data, :status => 302)
        end
        first, second = field.enumerations.reload.order(:id)
        field.update_column(:default_value, first.id.to_s)
        value = CustomValue.create!(:customized => Group.first, :custom_field => field, :value => first.id.to_s)
        update = browser_fields(choices, choices, 'put').merge(auth)
        browse(choices, update.merge("custom_field_enumerations[#{second.id}][name]" => 'West'), :status => 302)
        assert_equal 'West', second.reload.name
        option = "#{choices}/#{first.id}"
        remove = browser_fields(choices, option).merge(auth).merge('confirm' => '1')
        browse(option, remove, :status => 422)
        browse(option, remove.merge('reassign_to_id' => second.id.to_s), :status => 302)
        assert_equal second.id.to_s, value.reload.value
        assert_equal second.id.to_s, field.reload.default_value
        delete = browser_fields("#{url}/edit", url, 'delete').merge(auth).merge('confirm' => '1')
        @browser_modes.delete('FIELD_DELETE_MODE')
        browse(url, delete, :status => 403)
        @browser_modes['FIELD_DELETE_MODE'] = 'delete'
        browse(url, delete, :status => 302)
        assert_not CustomValue.exists?(value.id)
        assert_not CustomField.exists?(field.id)
      ensure
        field.destroy! if field && CustomField.exists?(field.id)
      end
    end
  end

  test 'direct browser field administration requires fresh priority reassignment and live privileges' do
    with_browser_user do |admin, password|
      with_settings(:rest_api_enabled => '0', :notified_events => [], :webhooks_enabled => '0') do
        admin.update_column(:admin, true)
        @browser_modes = {'FIELD_ADMIN_MODE' => 'edit', 'FIELD_DELETE_MODE' => 'delete'}
        browser_login(admin, password)
        previous = IssuePriority.default
        path = '/enumerations'
        auth = {'sudo_password' => password}
        data = browser_fields("#{path}/new?type=IssuePriority", path).merge(auth)
        browse(path, data.merge('enumeration[type]' => 'IssuePriority', 'enumeration[name]' => 'Triage'), :status => 302)
        priority = IssuePriority.find_by!(:name => 'Triage')
        url = "#{path}/#{priority.id}"
        edit = browser_fields("#{url}/edit", url, 'patch').merge(auth)
        browse(url, edit.merge('enumeration[name]' => 'Expedite'), :status => 302)
        assert_equal 'Expedite', priority.reload.name
        remove = auth.merge('confirm' => '1', 'reassign_to_id' => previous.id.to_s)
        stale = browser_fields("#{url}/edit", url, 'delete').merge(remove)
        issue = Issue.generate!(:priority => priority)
        browse(url, stale, :status => 409)
        data = browser_fields("#{url}/edit", url, 'delete').merge(remove)
        admin.update_column(:admin, false)
        browse(url, data, :status => 403)
        assert_equal priority, issue.reload.priority
        admin.update_column(:admin, true)
        browse(url, data, :status => 302)
        assert_equal previous, issue.reload.priority
      ensure
        issue&.destroy!
        priority.destroy! if priority && IssuePriority.exists?(priority.id)
      end
    end
  end

  test 'direct browser field activity overrides follow project grants and preserve other projects' do
    with_browser_user do |member, password|
      with_settings(:rest_api_enabled => '0', :notified_events => [], :webhooks_enabled => '0') do
        project = Project.generate!(:enabled_module_names => %w[time_tracking])
        other = Project.generate!(:enabled_module_names => %w[time_tracking])
        role = Role.generate!(:permissions => [:manage_project_activities])
        User.add_to_project(member, project, role)
        shared = TimeEntryActivity.create!(:name => 'Verification')
        entry = TimeEntry.generate!(:project => project, :activity_id => shared.id)
        unrelated = TimeEntry.generate!(:project => other, :activity_id => shared.id)
        @browser_modes = {'PROJECT_MODE' => 'read', 'PROJECT_ACTIVITY_MODE' => 'edit'}
        browser_login(member, password)
        base = "/projects/#{project.identifier}"
        page = "#{base}/settings/activities"
        url = "#{base}/enumerations"
        data = browser_fields("#{base}/settings?tab=activities", url, 'put')
        prefix = "enumerations[#{shared.id}]"
        browse(url, data.merge("#{prefix}[parent_id]" => shared.id.to_s, "#{prefix}[active]" => '0'), :status => 302)
        child = TimeEntryActivity.find_by!(:project_id => project.id, :parent_id => shared.id)
        assert_equal child.id, entry.reload.activity_id
        assert_equal shared.id, unrelated.reload.activity_id
        assert_not_includes browse(page).text, 'Reset activities'
        @browser_modes['PROJECT_ACTIVITY_RESET_MODE'] = 'reset'
        reset = browser_fields(page, url, 'delete').merge('confirm' => '1')
        browse(url, reset, :status => 302)
        assert_equal shared.id, entry.reload.activity_id
        assert_not TimeEntryActivity.exists?(child.id)
        project.members.find_by!(:user_id => member.id).destroy!
        browse(url, data, :status => 403)
      ensure
        project&.reload&.destroy!
        other&.reload&.destroy!
        shared&.reload&.destroy!
        role&.destroy!
      end
    end
  end

  test 'direct field administration checks modes, OAuth scope, origin and current permissions' do
    with_field_admin do |admin|
      paths = %w[/custom_fields /enumerations /projects/1/settings/activities /projects/1/settings?tab=activities]
      @selection_modes = %w[FIELD_ADMIN MEMBERSHIP]
      assert_equal [200] * paths.size, native(paths, @headers).pluck('status')
      assert_save 403, 'GET', '/custom_fields/new?type=IssueCustomField'
      assert_save 403, 'POST', '/enumerations', 'revision' => 'missing'
      @selection_modes << 'FIELD_ADMIN_WRITE'
      app = Doorkeeper::Application.create!(
        :name => 'Field reader', :redirect_uri => 'http://localhost/callback', :scopes => 'view_project'
      )
      token = Doorkeeper::AccessToken.create!(
        :application_id => app.id, :resource_owner_id => admin.id, :scopes => 'view_project', :expires_in => 7200
      )
      bearer = {'Authorization' => "Bearer #{token.plaintext_token}"}
      assert_equal [403] * paths.size, native(paths, bearer).pluck('status')
      data = {'revision' => form_revision('/enumerations/new?type=DocumentCategory'),
              'enumeration[type]' => 'DocumentCategory', 'enumeration[name]' => 'Reports'}
      foreign = @headers.merge('Origin' => 'https://other.example')
      assert_equal 403, native(['/enumerations'], foreign, :method => 'POST', :payload => data).first['status']
      admin.update_column(:admin, false)
      assert_save 403, 'POST', '/enumerations', data
      assert_not DocumentCategory.exists?(:name => 'Reports')
    ensure
      token&.destroy!
      app&.destroy!
    end
  end

  test 'direct field administration keeps associations and collapses confirmed values per record' do
    with_field_admin do
      root = '/custom_fields'
      create = "#{root}/new?type=IssueCustomField"
      attrs = {'revision' => form_revision(create), 'type' => 'IssueCustomField',
               'custom_field[name]' => 'Region', 'custom_field[field_format]' => 'list',
               'custom_field[possible_values]' => "01\nWest\nEast", 'custom_field[multiple]' => '1',
               'custom_field[visible]' => '0', 'custom_field[tracker_ids][]' => %w[1 2],
               'custom_field[project_ids][]' => ['1'], 'custom_field[role_ids][]' => ['2']}
      assert_save 422, 'POST', root, attrs.merge('custom_field[role_ids][]' => [''])
      assert_save 302, 'POST', root, attrs
      field = IssueCustomField.find_by!(:name => 'Region')
      assert_equal %w[01 West East], field.possible_values
      assert_equal [1, 2], field.tracker_ids.sort
      assert_equal [1], field.project_ids
      assert_equal [2], field.role_ids
      assert field.multiple?
      path = "#{root}/#{field.id}"
      update = {'revision' => form_revision("#{path}/edit"), 'custom_field[multiple]' => '0', 'custom_field[visible]' => '1'}
      rule = WorkflowPermission.create!(:tracker_id => 1, :role_id => 2, :old_status_id => 1,
                                        :field_name => field.id.to_s, :rule => 'required')
      # A principal sharing an issue ID must keep its own value.
      [[Issue, 1, '01'], [Issue, 2, 'East'], [User, 1, 'East'], [Issue, 1, 'West']].each do |owner, id, value|
        CustomValue.create!(:customized => owner.find(id), :custom_field => field, :value => value)
      end
      assert_save 409, 'PATCH', path, update
      update['revision'] = form_revision("#{path}/edit")
      assert_save 422, 'PATCH', path, update
      assert_equal 4, field.custom_values.count
      assert_save 302, 'PATCH', path, update.merge('confirm' => '1')
      assert_not field.reload.multiple?
      assert_empty field.role_ids
      assert_equal [['Issue', 1, 'West'], ['Issue', 2, 'East'], ['Principal', 1, 'East']],
                   field.custom_values.order(:customized_type, :customized_id).pluck(:customized_type, :customized_id, :value)
      assert_save 302, 'DELETE', path, 'revision' => form_revision("#{path}/edit"), 'confirm' => '1'
      assert_not CustomField.exists?(field.id)
      assert_not WorkflowPermission.exists?(rule.id)
      assert_not CustomValue.exists?(:custom_field_id => field.id)
    ensure
      rule.destroy! if rule && WorkflowPermission.exists?(rule.id)
      field.destroy! if field && CustomField.exists?(field.id)
    end
  end

  test 'direct field administration copies choices and reassigns defaults and existing values' do
    with_field_admin do
      field = GroupCustomField.create!(:name => 'District', :field_format => 'enumeration')
      first = field.enumerations.create!(:name => 'North')
      field.update_column(:default_value, first.id.to_s)
      value = CustomValue.create!(:customized => Group.first, :custom_field => field, :value => first.id.to_s)
      choices = "/custom_fields/#{field.id}/enumerations"
      assert_save 302, 'POST', choices, 'revision' => form_revision(choices), 'custom_field_enumeration[name]' => 'Central'
      second = field.enumerations.find_by!(:name => 'Central')
      prefix = "custom_field_enumerations[#{second.id}]"
      assert_save 302, 'PUT', choices, 'revision' => form_revision(choices), "#{prefix}[active]" => '0', "#{prefix}[name]" => 'West'
      assert_not second.reload.active?
      copy_url = "/custom_fields/new?type=GroupCustomField&copy=#{field.id}"
      assert_save 302, 'POST', '/custom_fields', 'revision' => form_revision(copy_url), 'type' => 'GroupCustomField',
                  'copy' => field.id.to_s, 'custom_field[name]' => 'District copy'
      copy = GroupCustomField.find_by!(:name => 'District copy')
      assert_nil copy.default_value
      assert_equal [['North', true], ['West', false]], copy.enumerations.order(:position).pluck(:name, :active)
      assert_save 302, 'PATCH', choices, 'revision' => form_revision(choices), "#{prefix}[active]" => '1'
      remove = {'revision' => form_revision(choices), 'confirm' => '1'}
      assert_save 422, 'DELETE', "#{choices}/#{first.id}", remove
      assert_save 302, 'DELETE', "#{choices}/#{first.id}", remove.merge('reassign_to_id' => second.id.to_s)
      assert_equal second.id.to_s, value.reload.value
      assert_equal second.id.to_s, field.reload.default_value
      assert_equal 2, copy.enumerations.reload.size
    ensure
      copy&.destroy!
      field&.destroy!
    end
  end

  test 'direct field administration transfers issue priorities and preserves unrelated defaults' do
    with_field_admin do
      previous = IssuePriority.default
      category = DocumentCategory.default
      create = '/enumerations/new?type=IssuePriority'
      attrs = {'revision' => form_revision(create), 'enumeration[type]' => 'IssuePriority',
               'enumeration[name]' => 'Urgent review', 'enumeration[is_default]' => '1'}
      assert_save 302, 'POST', '/enumerations', attrs
      priority = IssuePriority.find_by!(:name => 'Urgent review')
      assert_equal priority, IssuePriority.default
      assert_equal 'default', priority.position_name
      assert_not previous.reload.is_default?
      assert_equal category, DocumentCategory.default
      path = "/enumerations/#{priority.id}"
      data = {'revision' => form_revision("#{path}/edit"), 'confirm' => '1'}
      issue = Issue.generate!(:priority => priority)
      lock = issue.lock_version
      assert_save 409, 'DELETE', path, data
      data['revision'] = form_revision("#{path}/edit")
      assert_save 422, 'DELETE', path, data
      assert_save 302, 'DELETE', path, data.merge('reassign_to_id' => previous.id.to_s)
      assert_equal previous, issue.reload.priority
      assert_equal lock + 1, issue.lock_version
      assert_not IssuePriority.exists?(priority.id)
    ensure
      issue&.destroy!
      priority.destroy! if priority && IssuePriority.exists?(priority.id)
      previous&.update!(:is_default => true)
    end
  end

  test 'direct field administration protects private activity values and rolls back blocked resets' do
    with_field_admin do
      project = Project.generate!(:enabled_module_names => %w[time_tracking])
      other = Project.generate!(:enabled_module_names => %w[time_tracking])
      sibling = TimeEntryActivity.create!(:name => 'Review')
      sibling_child = TimeEntryActivity.create!(:name => 'Review', :project => other, :parent => sibling)
      shared = TimeEntryActivity.create!(:name => 'Testing')
      hidden = TimeEntryActivityCustomField.generate!(:visible => false, :field_format => 'string')
      CustomValue.create!(:customized => shared, :custom_field => hidden, :value => 'Private detail')
      entry = TimeEntry.generate!(:project => project, :activity_id => shared.id)
      unrelated = TimeEntry.generate!(:project => other, :activity_id => shared.id)
      member = User.generate!
      role = Role.generate!(:permissions => [:manage_project_activities])
      User.add_to_project(member, project, role)
      admin_headers = @headers
      @headers = {'X-Redmine-API-Key' => Token.create!(:user => member, :action => 'api').value}
      @selection_modes << 'MEMBERSHIP'
      base = "/projects/#{project.identifier}"
      page = "#{base}/settings/activities"
      path = "#{base}/enumerations"
      revision = form_revision("#{base}/settings?tab=activities")
      assert_equal revision, form_revision(page)
      assert_not_includes issue_page(page).text, 'Private detail'
      assert_save 403, 'GET', '/custom_fields'
      prefix = "enumerations[#{shared.id}]"
      form = {'revision' => revision, "#{prefix}[parent_id]" => shared.id.to_s, "#{prefix}[active]" => '0'}
      assert_save 403, 'PUT', path, form.merge("#{prefix}[custom_field_values][#{hidden.id}]" => 'Changed')
      assert_save 302, 'PUT', path, form
      child = TimeEntryActivity.find_by!(:project_id => project.id, :parent_id => shared.id)
      assert_not child.active?
      assert_equal 'Private detail', child.custom_field_value(hidden)
      assert_equal child.id, entry.reload.activity_id
      assert_equal shared.id, unrelated.reload.activity_id
      member_headers = @headers
      @headers = admin_headers
      url = "/enumerations/#{shared.id}"
      assert_save 302, 'PATCH', url, 'revision' => form_revision("#{url}/edit"),
                  'enumeration[name]' => 'Quality', 'enumeration[position]' => '1'
      assert_equal ['Quality', 1], [child.reload.name, child.position]
      # The sibling moves down, and its override must follow it rather than the edited activity.
      assert_equal sibling.position + 1, sibling.reload.position
      assert_equal sibling.position, sibling_child.reload.position
      @headers = member_headers
      role.update_column(:default_time_entry_activity_id, child.id)
      reset = {'revision' => form_revision(page), 'confirm' => '1'}
      assert_save 422, 'DELETE', path, reset
      assert_equal child.id, entry.reload.activity_id
      role.update_column(:default_time_entry_activity_id, nil)
      assert_save 302, 'DELETE', path, reset
      assert_equal shared.id, entry.reload.activity_id
      assert_not TimeEntryActivity.exists?(child.id)
      project.members.find_by!(:user_id => member.id).destroy!
      assert_save 403, 'GET', page
    ensure
      role&.update_column(:default_time_entry_activity_id, nil)
      project&.reload&.destroy!
      other&.reload&.destroy!
      hidden&.destroy!
      shared&.reload&.destroy!
      sibling&.reload&.destroy!
      role&.destroy!
      member&.destroy!
    end
  end

  test 'direct browser role administration copies workflows and saves only displayed permissions' do
    with_browser_user do |admin, password|
      with_settings(:rest_api_enabled => '0', :notified_events => [], :webhooks_enabled => '0') do
        admin.update_column(:admin, true)
        @browser_modes = {'ROLE_ADMIN_MODE' => 'read'}
        browser_login(admin, password)
        assert browse('/my/account').at_css('a[href="/roles"]')
        assert_nil browse('/roles').at_css('a[href="/roles/new"]')
        browse('/roles/new', :status => 403)
        @browser_modes['ROLE_ADMIN_MODE'] = 'edit'
        sudo = {'sudo_password' => password}
        attrs = browser_fields('/roles/new?copy=2', '/roles').merge(sudo).merge(
          'role[name]' => 'Local planning', 'role[permissions][]' => %w[view_issues edit_issues], 'copy_workflow_from' => '2'
        )
        browse('/roles', attrs, :status => 302, :location => '/roles')
        role = Role.find_by!(:name => 'Local planning')
        count = WorkflowRule.where(:role_id => 2).count
        assert_operator count, :>, 0
        assert_equal count, WorkflowRule.where(:role_id => role.id).count
        path = "/roles/#{role.id}"
        assert_nil browse("#{path}/edit").at_css("input[value='delete']")
        change = browser_fields("#{path}/edit", path, 'put').merge(sudo).merge(
          'role[all_roles_managed]' => '0', 'role[managed_role_ids][]' => ['2'], 'role[assignable]' => '0',
          'role[permissions_all_trackers][view_issues]' => '0', 'role[permissions_tracker_ids][view_issues][]' => %w[1 3],
          'role[issues_visibility]' => 'own'
        )
        browse(path, change, :status => 302, :location => '/roles')
        assert_not role.reload.assignable?
        assert_equal 'own', role.issues_visibility
        assert_equal [2], role.managed_role_ids
        assert_equal [1, 3], role.permissions_tracker_ids(:view_issues).sort
        browse(path, change, :status => 409)
        matrix = '/roles/permissions'
        fields = browser_fields("#{matrix}?ids[]=#{role.id}", matrix).merge(sudo)
        fields["permissions[#{role.id}][]"] = %w[view_issues manage_members]
        browse(matrix, fields.merge('permissions[2][]' => ['']), :status => 409)
        assert_includes role.reload.permissions, :edit_issues
        browse(matrix, fields, :status => 302, :location => '/roles')
        assert_includes role.reload.permissions, :manage_members
        assert_not_includes role.permissions, :edit_issues

        @browser_modes['ROLE_DELETE_MODE'] = 'delete'
        removal = browser_fields("#{path}/edit", path, 'delete').merge(sudo).merge('confirm' => '1')
        project = Project.generate!
        member = User.add_to_project(admin, project, role)
        browse(path, removal, :status => 409)
        assert_nil browse("#{path}/edit").at_css("input[value='delete']")
        member.destroy!
        removal = browser_fields("#{path}/edit", path, 'delete').merge(sudo).merge('confirm' => '1')
        browse(path, removal, :status => 302, :location => '/roles')
        assert_not Role.exists?(role.id)
        assert_not WorkflowRule.exists?(:role_id => role.id)
      ensure
        project&.reload&.destroy!
        role.destroy! if role && Role.exists?(role.id)
      end
    end
  end

  test 'direct policy role forms preserve managed roles and protect builtins and assigned roles' do
    https!
    @policies = :edit
    admin = User.generate!(:admin => true)
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => admin, :action => 'api').value}
    attrs = {'role[name]' => 'Planning', 'role[permissions][]' => %w[view_issues edit_issues],
             'copy_workflow_from' => '2', 'revision' => form_revision('/roles/new?copy=2')}
    assert_save 302, 'POST', '/roles', attrs
    role = Role.find_by!(:name => 'Planning')
    assert role.assignable?
    assert_operator WorkflowRule.where(:role_id => role.id).count, :>, 0
    assert_equal WorkflowRule.where(:role_id => 2).count, WorkflowRule.where(:role_id => role.id).count
    path = "/roles/#{role.id}"
    update = {'role[all_roles_managed]' => '0', 'role[managed_role_ids][]' => ['2'], 'role[assignable]' => '0',
              'role[permissions_all_trackers][view_issues]' => '0',
              'role[permissions_tracker_ids][view_issues][]' => %w[1 3], 'revision' => form_revision("#{path}/edit")}
    assert_save 302, 'PUT', path, update
    assert_not role.reload.assignable?
    assert_not role.all_roles_managed?
    assert_equal [2], role.managed_role_ids
    assert_save 409, 'PUT', path, update
    matrix = '/roles/permissions'
    change = {"permissions[#{role.id}][]" => %w[view_issues manage_members], 'revision' => form_revision(matrix)}
    assert_save 403, 'POST', matrix, change.merge('permissions[5][]' => ['manage_members'])
    assert_includes role.reload.permissions, :edit_issues
    assert_save 302, 'POST', matrix, change
    assert_includes role.reload.permissions, :manage_members
    assert_not_includes role.permissions, :edit_issues
    assert_save 403, 'DELETE', '/roles/5', 'confirm' => '1', 'revision' => form_revision('/roles/5/edit')
    project = Project.generate!
    member = User.add_to_project(admin, project, role)
    assert_save 422, 'DELETE', path, 'confirm' => '1', 'revision' => form_revision("#{path}/edit")
    member.destroy!
    assert_save 302, 'DELETE', path, 'confirm' => '1', 'revision' => form_revision("#{path}/edit")
    assert_not Role.exists?(role.id)
    assert_not WorkflowRule.exists?(:role_id => role.id)
  ensure
    https!(false)
    project&.reload&.destroy!
    role.destroy! if role && Role.exists?(role.id)
    admin&.destroy!
  end

  test 'direct browser workflow transitions field permissions and reviewed copy persist without REST' do
    with_browser_user do |admin, password|
      with_settings(:rest_api_enabled => '0', :notified_events => [], :webhooks_enabled => '0') do
        admin.update_column(:admin, true)
        @browser_modes = {'WORKFLOW_MODE' => 'edit', 'ROLE_ADMIN_MODE' => 'read'}
        browser_login(admin, password)
        assert browse('/roles').at_css('a[href="/workflows"]')
        assert browse('/workflows').at_css('a[href="/roles"]')
        browse('/trackers/new', :status => 403)
        role = Role.generate!(:permissions => [:view_issues, :edit_issues])
        scope = {'tracker_id' => '1', 'role_id' => role.id.to_s, 'used_statuses_only' => '0'}
        query = URI.encode_www_form(scope)
        edit = "/workflows/edit?#{query}"
        path = '/workflows/update'
        change = browser_fields(edit, path).merge(scope).merge(
          'transitions[1][2][author]' => '1', 'transitions[1][2][assignee]' => '1',
          'transitions[0][2][always]' => '1', 'sudo_password' => password
        )
        browse(path, change, :status => 302)
        browse(path, change, :status => 409)
        rules = WorkflowRule.where(:role_id => role.id, :tracker_id => 1)
        assert_equal [[0, false, false], [1, true, true]], rules.order(:old_status_id).pluck(:old_status_id, :author, :assignee)
        path = '/workflows/update_permissions'
        form = browser_fields("/workflows/permissions?#{query}", path).merge(scope)
        browse(path, form.merge('permissions[2][due_date]' => 'required', 'sudo_password' => password), :status => 302)
        assert_equal ['required'], rules.where(:field_name => 'due_date').pluck(:rule)

        path = '/workflows/duplicate'
        preview = browser_fields('/workflows/copy', path).merge(
          'source_tracker_id' => '1', 'source_role_id' => 'any', 'target_role_ids[]' => [role.id],
          'target_tracker_ids[]' => ['2'], 'preview' => '1'
        )
        page = browse(path, preview)
        target = WorkflowRule.where(:role_id => role.id, :tracker_id => 2)
        assert_not target.exists?
        fields = page.css("form[action='#{path}'] input[type=hidden]").to_h {|input| [input['name'], input['value']]}
        fields['confirm'] = '1'
        fields['sudo_password'] = password
        browse(path, fields.merge('target_tracker_ids[]' => '3'), :status => 409)
        browse(path, fields, :status => 302, :location => '/workflows/copy')
        columns = [:old_status_id, :new_status_id, :author, :assignee, :type, :field_name, :rule]
        assert_equal rules.order(:old_status_id).pluck(*columns), target.order(:old_status_id).pluck(*columns)
      ensure
        role&.destroy!
      end
    end
  end

  test 'direct browser workflow catalog tracks status impact and protects bulk changes' do
    with_browser_user do |admin, password|
      with_settings(:rest_api_enabled => '0', :notified_events => [], :webhooks_enabled => '0',
                    :issue_done_ratio => 'issue_status') do
        admin.update_column(:admin, true)
        @browser_modes = {'WORKFLOW_MODE' => 'edit', 'WORKFLOW_CATALOG_MODE' => 'edit'}
        browser_login(admin, password)
        project = Project.generate!
        sudo = {'sudo_password' => password}
        base = '/trackers'
        attrs = browser_fields("#{base}/new?copy=1", base).merge(sudo).merge(
          'tracker[name]' => 'Local tracker', 'tracker[default_status_id]' => '2',
          'tracker[project_ids][]' => [project.id], 'copy_workflow_from' => '1'
        )
        browse(base, attrs, :status => 302, :location => base)
        tracker = Tracker.find_by!(:name => 'Local tracker')
        assert_equal [project.id], tracker.project_ids
        assert WorkflowRule.exists?(:tracker_id => tracker.id)
        path = "#{base}/#{tracker.id}"
        update = browser_fields("#{path}/edit", path, 'patch').merge(sudo)
        browse(path, update.merge('tracker[private_by_default]' => '1'), :status => 302)
        assert tracker.reload.private_by_default?
        fields = '/trackers/fields'
        change = browser_fields(fields).merge(sudo).merge("trackers[#{tracker.id}][core_fields][]" => %w[due_date start_date])
        original = tracker.fields_bits
        browse(fields, change.merge("trackers[#{tracker.id}][custom_field_ids][]" => ['0']), :status => 400)
        assert_equal original, tracker.reload.fields_bits
        browse(fields, change, :status => 302, :location => fields)
        assert_equal %w[due_date start_date], Tracker.find(tracker.id).core_fields.sort
        assert_nil browse("#{path}/edit").at_css("input[value='delete']")
        @browser_modes['WORKFLOW_DELETE_MODE'] = 'delete'
        delete = browser_fields("#{path}/edit", path, 'delete').merge(sudo).merge('confirm' => '1')
        browse(path, delete, :status => 302, :location => base)
        assert_not WorkflowRule.exists?(:tracker_id => tracker.id)
        assert_not Tracker.exists?(tracker.id)

        base = '/issue_statuses'
        create = browser_fields("#{base}/new", base).merge(sudo).merge('issue_status[name]' => 'Local review')
        browse(base, create, :status => 302, :location => base)
        status = IssueStatus.find_by!(:name => 'Local review')
        path = "#{base}/#{status.id}"
        close = browser_fields("#{path}/edit", path, 'patch').merge(sudo).merge(
          'issue_status[is_closed]' => '1', 'issue_status[default_done_ratio]' => '90'
        )
        issue = Issue.generate!
        issue.update_columns(:status_id => status.id, :closed_on => nil)
        browse(path, close, :status => 409)
        assert_nil issue.reload.closed_on
        browse(path, close.merge(browser_fields("#{path}/edit", path, 'patch')), :status => 302)
        assert_equal issue.created_on, issue.reload.closed_on
        apply = "#{base}/update_issue_done_ratio"
        assert_nil browse(base).at_css("form[action='#{apply}']")
        @browser_modes['WORKFLOW_RATIO_MODE'] = 'apply'
        progress = browser_fields(base, apply).merge(sudo).merge('confirm' => '1')
        version = issue.lock_version
        browse(apply, progress, :status => 302, :location => base)
        assert_equal 90, issue.reload[:done_ratio]
        assert_equal version + 1, issue.lock_version
        removal = browser_fields("#{path}/edit", path, 'delete').merge(sudo).merge('confirm' => '1')
        browse(path, removal, :status => 422)
        issue.destroy!
        browse(path, removal, :status => 302, :location => base)
        assert_not IssueStatus.exists?(status.id)
      ensure
        issue.destroy! if issue && !issue.destroyed?
        status.destroy! if status && IssueStatus.exists?(status.id)
        project&.reload&.destroy!
        tracker.destroy! if tracker && Tracker.exists?(tracker.id)
      end
    end
  end

  test 'direct policy workflows replace conditions and permissions and copy confirmed rules' do
    https!
    @policies = :edit
    admin = User.generate!(:admin => true)
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => admin, :action => 'api').value}
    role = Role.generate!(:permissions => [:view_issues, :edit_issues])
    scope = {'tracker_id' => '1', 'role_id' => role.id.to_s, 'used_statuses_only' => '0'}
    query = URI.encode_www_form(scope)
    edit = "/workflows/edit?#{query}"
    fields = "/workflows/permissions?#{query}"
    clone = {'revision' => form_revision("/roles/new?copy=#{role.id}"), 'copy_workflow_from' => role.id,
             'role[name]' => 'Obsolete copy'}
    change = scope.merge('revision' => form_revision(edit), 'transitions[1][2][author]' => '1',
                         'transitions[1][2][assignee]' => '1', 'transitions[0][2][always]' => '1')
    assert_save 302, 'PATCH', '/workflows/update', change
    assert_save 409, 'PATCH', '/workflows/update', change
    assert_save 409, 'POST', '/roles', clone
    assert_not Role.exists?(:name => 'Obsolete copy')
    rules = WorkflowRule.where(:role_id => role.id, :tracker_id => 1)
    assert_equal [[0, false, false], [1, true, true]], rules.order(:old_status_id).pluck(:old_status_id, :author, :assignee)
    assert_save 302, 'PATCH', '/workflows/update', scope.merge('revision' => form_revision(edit),
                                                               'transitions[1][2][author]' => '0')
    assert_equal [[false, true]], rules.where(:old_status_id => 1).pluck(:author, :assignee)
    %w[required readonly].each do |rule|
      update = scope.merge('revision' => form_revision(fields), 'permissions[2][due_date]' => rule)
      assert_save 302, 'PATCH', '/workflows/update_permissions', update
      assert_equal [rule], rules.where(:field_name => 'due_date').pluck(:rule)
    end
    copy = {'source_tracker_id' => '1', 'source_role_id' => 'any', 'revision' => form_revision('/workflows/copy'),
            'target_role_ids[]' => [role.id], 'target_tracker_ids[]' => ['2']}
    assert_save 422, 'POST', '/workflows/duplicate', copy
    target = WorkflowRule.where(:role_id => role.id, :tracker_id => 2)
    assert_not target.exists?
    assert_save 302, 'POST', '/workflows/duplicate', copy.merge('confirm' => '1')
    columns = [:old_status_id, :new_status_id, :author, :assignee, :type, :field_name, :rule]
    assert_equal rules.order(:old_status_id).pluck(*columns), target.order(:old_status_id).pluck(*columns)
  ensure
    https!(false)
    role&.destroy!
    admin&.destroy!
  end

  test 'direct policy tracker forms copy workflows and persist project links and fields' do
    https!
    @policies = :edit
    admin = User.generate!(:admin => true)
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => admin, :action => 'api').value}
    project = Project.generate!
    attrs = {'tracker[name]' => 'Dispatch', 'tracker[default_status_id]' => '2', 'tracker[project_ids][]' => [project.id],
             'copy_workflow_from' => '1', 'revision' => form_revision('/trackers/new?copy=1')}
    assert_save 302, 'POST', '/trackers', attrs
    tracker = Tracker.find_by!(:name => 'Dispatch')
    assert_equal [project.id], tracker.project_ids
    assert_equal 2, tracker.default_status_id
    assert WorkflowRule.exists?(:tracker_id => tracker.id)
    path = "/trackers/#{tracker.id}"
    assert_save 302, 'PATCH', path, 'revision' => form_revision("#{path}/edit"),
                'tracker[private_by_default]' => '1', 'tracker[is_in_roadmap]' => '0'
    assert tracker.reload.private_by_default?
    assert_not tracker.is_in_roadmap?
    fields = '/trackers/fields'
    original = tracker.fields_bits
    update = {'revision' => form_revision(fields), "trackers[#{tracker.id}][core_fields][]" => %w[due_date start_date]}
    custom = "trackers[#{tracker.id}][custom_field_ids][]"
    # The core fields are written before validating the custom field selection.
    assert_save 400, 'POST', fields, update.merge(custom => ['0'])
    assert_equal original, tracker.reload.fields_bits
    assert_save 302, 'POST', fields, update.merge(custom => ['1'])
    assert_equal %w[due_date start_date], Tracker.find(tracker.id).core_fields.sort
    assert_equal [1], tracker.reload.custom_field_ids
    assert_save 302, 'DELETE', path, 'revision' => form_revision("#{path}/edit"), 'confirm' => '1'
    assert_not Tracker.exists?(tracker.id)
    assert_not WorkflowRule.exists?(:tracker_id => tracker.id)
    assert_not_includes project.reload.tracker_ids, tracker.id
  ensure
    https!(false)
    project&.reload&.destroy!
    tracker.destroy! if tracker && Tracker.exists?(tracker.id)
    admin&.destroy!
  end

  test 'direct policy status changes close issues and require fresh confirmation for progress updates' do
    https!
    @policies = :edit
    admin = User.generate!(:admin => true)
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => admin, :action => 'api').value}
    assert_not IssueStatus.where.not(:default_done_ratio => nil).exists?
    issue = Issue.generate!
    status = nil
    with_settings :issue_done_ratio => 'issue_status' do
      base = '/issue_statuses'
      assert_save 302, 'POST', base, 'revision' => form_revision("#{base}/new"), 'issue_status[name]' => 'Audited'
      status = IssueStatus.find_by!(:name => 'Audited')
      path = "#{base}/#{status.id}"
      issue.update_columns(:status_id => status.id, :closed_on => nil)
      assert_save 302, 'PATCH', path, 'revision' => form_revision("#{path}/edit"),
                  'issue_status[is_closed]' => '1', 'issue_status[default_done_ratio]' => '90'
      assert status.reload.is_closed?
      assert_equal issue.created_on, issue.reload.closed_on
      assert_save 422, 'DELETE', path, 'revision' => form_revision("#{path}/edit"), 'confirm' => '1'
      apply = "#{base}/update_issue_done_ratio"
      params = {'revision' => form_revision(base), 'confirm' => '1'}
      issue.update_column(:done_ratio, 10)
      assert_save 409, 'POST', apply, params
      assert_equal 10, issue.reload[:done_ratio]
      version = issue.lock_version
      assert_save 302, 'POST', apply, params.merge('revision' => form_revision(base))
      assert_equal 90, issue.reload[:done_ratio]
      assert_equal version + 1, issue.lock_version
      issue.destroy!
      assert_save 302, 'DELETE', path, 'revision' => form_revision("#{path}/edit"), 'confirm' => '1'
      assert_not IssueStatus.exists?(status.id)
    end
  ensure
    https!(false)
    issue.destroy! if issue && !issue.destroyed?
    status.destroy! if status && IssueStatus.exists?(status.id)
    admin&.destroy!
  end

  test 'direct settings require live project permissions and confirmed inheritance removal' do
    skip 'Requires the dedicated writer' unless ENV['REDMINE_SERVER_TEST_WRITER']

    https!
    user = User.generate!
    parent = Project.generate!
    child = Project.generate_with_parent!(parent, :inherit_members => true)
    path = "/projects/#{child.identifier}"
    settings = "#{path}/settings"
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    assert_save 403, 'GET', settings
    role = Role.generate!(:permissions => [:edit_project, :manage_members])
    User.add_to_project(user, parent, role)
    app = Doorkeeper::Application.create!(
      :name => 'Project viewer', :redirect_uri => 'http://localhost/callback', :scopes => 'view_project'
    )
    token = Doorkeeper::AccessToken.create!(
      :application_id => app.id, :resource_owner_id => user.id, :scopes => 'view_project', :expires_in => 7200
    )
    bearer = {'Authorization' => "Bearer #{token.plaintext_token}"}
    assert_equal 403, native([settings], bearer).first['status']
    page = native([settings], @headers).first
    assert_equal 200, page['status']
    assert_nil page['revision']
    @settings_write = true
    revision = form_revision("#{settings}?tab=info")
    assert_equal revision, form_revision("#{path}/edit")
    assert_save 403, 'PATCH', path, 'revision' => revision, 'project[is_public]' => '0'
    assert child.reload.is_public?
    data = {'revision' => revision, 'project[inherit_members]' => '0'}
    assert_save 422, 'PATCH', path, data
    assert child.reload.inherit_members?
    assert_save 302, 'PATCH', path, data.merge('confirm' => '1')
    assert_not child.reload.inherit_members?
    assert_not Member.exists?(:project => child, :user_id => user.id)
    assert Member.exists?(:project => parent, :user_id => user.id)
    assert_save 403, 'GET', settings
    assert_save 403, 'PATCH', path, data.merge('confirm' => '1')
  ensure
    https!(false)
    token&.destroy!
    app&.destroy!
    child&.reload&.destroy!
    parent&.reload&.destroy!
    role&.destroy!
    user&.destroy!
  end

  test 'direct settings preserve project fields and reject stale or invalid submissions' do
    skip 'Requires the dedicated writer' unless ENV['REDMINE_SERVER_TEST_WRITER']

    https!
    @settings_write = true
    admin = User.generate!(:admin => true)
    project = Project.generate!
    field = ProjectCustomField.generate!(:field_format => 'string')
    path = "/projects/#{project.id}"
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => admin, :action => 'api').value}
    revision = form_revision("#{path}/settings/info")
    data = {'revision' => revision, '_method' => 'patch', 'tab' => 'info',
            'project[homepage]' => 'https://example.org/', 'project[description]' => 'New notes',
            "project[custom_field_values][#{field.id}]" => 'Ready',
            'project[enabled_module_names][]' => %w[wiki time_tracking]}
    assert_save 422, 'POST', path, data.merge('project[name]' => '')
    assert_not_equal 'New notes', project.reload.description
    assert_save 302, 'POST', path, data
    assert_save 409, 'POST', path, data.merge('project[description]' => 'Stale')
    assert_equal 'New notes', project.reload.description
    assert_equal 'https://example.org/', project.homepage
    assert_equal 'Ready', project.custom_field_value(field.id)
    assert_equal %w[time_tracking wiki], project.enabled_module_names.sort
    assert_save 403, 'GET', "#{path}/settings/issues"
  ensure
    https!(false)
    project&.reload&.destroy!
    field&.destroy!
    admin&.destroy!
  end

  test 'direct settings check issue defaults and save tracker and custom field links' do
    skip 'Requires the dedicated writer' unless ENV['REDMINE_SERVER_TEST_WRITER']

    https!
    @settings_write = true
    admin = User.generate!(:admin => true)
    user = User.generate!
    project = Project.generate!(:tracker_ids => [1])
    User.add_to_project(user, project, [Role.find(1), Role.find(2)])
    version = Version.generate!(:project => project)
    query = IssueQuery.generate!(:project => project, :visibility => Query::VISIBILITY_PUBLIC)
    field = IssueCustomField.generate!(:is_for_all => false, :tracker_ids => [2])
    path = "/projects/#{project.identifier}"
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => admin, :action => 'api').value}
    revision = form_revision("#{path}/settings/issues")
    assert_equal revision, form_revision("#{path}/settings?tab=issues")
    data = {'tab' => 'issues', 'revision' => revision, 'project[tracker_ids][]' => %w[2 3],
            'project[default_version_id]' => version.id.to_s, 'project[default_assigned_to_id]' => user.id.to_s,
            'project[default_issue_query_id]' => query.id.to_s,
            'project[issue_custom_field_ids][]' => [field.id.to_s]}
    assert_save 403, 'PUT', path, data.merge('project[default_assigned_to_id]' => admin.id.to_s)
    assert_equal [1], project.reload.tracker_ids
    assert_nil project.default_version_id
    assert_save 302, 'PUT', path, data
    assert_equal [2, 3], project.reload.tracker_ids.sort
    assert_equal version.id, project.default_version_id
    assert_equal user.id, project.default_assigned_to_id
    assert_equal query.id, project.default_issue_query_id
    assert_includes project.issue_custom_field_ids, field.id
    assert_save 409, 'PUT', path, data
  ensure
    https!(false)
    project&.reload&.destroy!
    field&.destroy!
    user&.destroy!
    admin&.destroy!
  end

  test 'direct release API checks category grants and reassignment locks' do
    skip 'Requires the dedicated writer' unless ENV['REDMINE_SERVER_TEST_WRITER']

    https!
    @releases = :edit
    project = Project.generate!
    user = User.generate!
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    base = "/projects/#{project.identifier}"
    list = "#{base}/issue_categories"
    attrs = {:issue_category => {:name => 'Support', :assigned_to_id => user.id}}
    assert_save 403, 'POST', "#{list}.json", attrs
    role = Role.generate!(:permissions => [:manage_categories])
    User.add_to_project(user, project, role)
    assert_save 403, 'POST', "#{base}/versions.json", :version => {:name => 'Other'}
    xml = "<issue_category><name>Support</name><assigned_to_id>#{user.id}</assigned_to_id></issue_category>"
    assert_save 201, 'POST', "#{list}.xml", xml
    source = project.issue_categories.find_by!(:name => 'Support')
    assert_equal user.id, source.assigned_to_id
    assert_save 422, 'POST', "#{list}.json", attrs
    target = IssueCategory.create!(:project => project, :name => 'Planning')
    path = "/issue_categories/#{source.id}"
    assert_save 422, 'PATCH', "#{path}.json", :issue_category => {:name => target.name}
    assert_save 204, 'PUT', "#{path}.xml", :issue_category => {:name => 'Support', :assigned_to_id => nil}
    assert_nil source.reload.assigned_to_id
    issue = Issue.generate!(:project => project, :category => source)
    lock = issue.lock_version
    assert_save 204, 'DELETE', "#{path}.json?reassign_to_id=#{target.id}"
    assert_equal target.id, issue.reload.category_id
    assert_equal lock + 1, issue.lock_version
    assert_save 404, 'DELETE', "#{path}.json"
    assert_save 204, 'DELETE', "/issue_categories/#{target.id}.xml"
    assert_nil issue.reload.category_id
    assert_equal lock + 2, issue.lock_version
  ensure
    https!(false)
    project&.reload&.destroy!
    user&.destroy!
    role&.destroy!
  end

  test 'direct release API journals lost sharing and protects linked versions' do
    skip 'Requires the dedicated writer' unless ENV['REDMINE_SERVER_TEST_WRITER']

    https!
    @releases = :edit
    Setting.notified_events = []
    admin = User.generate!(:admin => true)
    project = Project.generate!
    other = Project.generate!
    field = VersionCustomField.generate!(:field_format => 'string')
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => admin, :action => 'api').value}
    list = "/projects/#{project.identifier}/versions"
    attrs = {:name => 'Release', :sharing => 'system', :default_project_version => true,
             :custom_fields => [{:id => field.id, :value => 'Testing'}], :due_date => '2028-02-29'}
    assert_save 422, 'POST', "#{list}.xml", :version => attrs.merge(:due_date => '2027-02-29')
    assert_save 201, 'POST', "#{list}.json", :version => attrs
    version = project.versions.find_by!(:name => 'Release')
    assert_equal version.id, project.reload.default_version_id
    assert_equal 'Testing', version.custom_field_value(field.id)
    assert_equal Date.new(2028, 2, 29), version.effective_date
    assert_save 422, 'POST', "#{list}.json", :version => attrs
    path = "/versions/#{version.id}"
    issue = Issue.generate!(:project => other, :fixed_version => version)
    lock = issue.lock_version
    assert_save 422, 'DELETE', "#{path}.xml"
    assert_equal version.id, issue.reload.fixed_version_id
    xml = '<version><sharing>none</sharing><name>Release</name></version>'
    assert_save 204, 'PATCH', "#{path}.xml", xml
    assert_nil issue.reload.fixed_version_id
    assert_equal lock + 1, issue.lock_version
    detail = issue.journals.last.details.find_by!(:prop_key => 'fixed_version_id')
    assert_equal version.id.to_s, detail.old_value
    assert_nil detail.value
    assert_save 204, 'DELETE', "#{path}.json"
    assert_nil project.reload.default_version_id
    assert_not Version.exists?(version.id)
    assert_not CustomValue.exists?(:customized_type => 'Version', :customized_id => version.id)
  ensure
    https!(false)
    other&.reload&.destroy!
    project&.reload&.destroy!
    field&.destroy!
    admin&.destroy!
  end

  test 'direct release forms honor revisions and close only completed versions' do
    skip 'Requires the dedicated writer' unless ENV['REDMINE_SERVER_TEST_WRITER']

    https!
    @releases = :edit
    @grants = :read
    admin = User.generate!(:admin => true)
    project = Project.generate!
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => admin, :action => 'api').value}
    base = "/projects/#{project.identifier}"
    list = "#{base}/versions"
    form = {'version[name]' => 'Past', 'version[effective_date]' => '2000-01-01',
            'revision' => form_revision("#{list}/new")}
    assert_save 302, 'POST', list, form
    past = project.versions.find_by!(:name => 'Past')
    path = "/versions/#{past.id}"
    change = {'revision' => form_revision("#{path}/edit"), 'version[status]' => 'locked'}
    assert_save 302, 'PATCH', path, change
    assert_save 409, 'PATCH', path, change
    assert_equal 'locked', past.reload.status
    busy = Version.generate!(:project => project, :effective_date => Date.yesterday)
    issue = Issue.generate!(:project => project, :fixed_version => busy)
    review = form_revision("#{base}/settings?tab=versions")
    assert_equal review, form_revision("#{base}/settings/versions")
    close = "#{list}/close_completed"
    assert_save 422, 'PUT', close, 'revision' => review
    assert_save 302, 'PUT', close, 'revision' => review, 'confirm' => '1'
    assert_equal 'closed', past.reload.status
    assert_equal 'open', busy.reload.status
    assert_save 302, 'DELETE', path, 'revision' => form_revision("#{path}/edit"), 'confirm' => '1'
    assert_not Version.exists?(past.id)
    cats = "#{base}/issue_categories"
    assert_save 302, 'POST', cats, 'issue_category[name]' => 'Review', 'revision' => form_revision("#{cats}/new")
    category = project.issue_categories.find_by!(:name => 'Review')
    item = "/issue_categories/#{category.id}"
    assert_save 200, 'GET', "#{base}/settings?tab=categories"
    old = form_revision("#{item}/edit")
    issue.update_column(:category_id, category.id)
    assert_save 409, 'DELETE', item, 'confirm' => '1', 'revision' => old
    assert_save 302, 'DELETE', item, 'confirm' => '1', 'revision' => form_revision("#{item}/edit")
    assert_nil issue.reload.category_id
  ensure
    https!(false)
    project&.reload&.destroy!
    admin&.destroy!
  end

  test 'direct release views filter private issues and total visible hours' do
    https!
    @releases = :read
    user = User.generate!
    admin = User.generate!(:admin => true)
    project = Project.generate!(:enabled_module_names => %w[issue_tracking time_tracking], :tracker_ids => [1])
    role = Role.generate!(:permissions => [:view_issues, :view_time_entries], :issues_visibility => 'default')
    User.add_to_project(user, project, role)
    version = Version.generate!(:project => project, :name => 'Roadmap sample')
    visible = Issue.generate!(:project => project, :fixed_version => version, :subject => 'Public task')
    hidden = Issue.generate!(:project => project, :fixed_version => version, :subject => 'Private task', :is_private => true)
    TimeEntry.generate!(:issue => visible, :hours => 1.5)
    TimeEntry.generate!(:issue => hidden, :hours => 2)
    base = "/projects/#{project.identifier}"
    detail = "/versions/#{version.id}"
    paths = ["#{base}/roadmap?with_subprojects=1&tracker_ids=1", detail, "#{detail}.txt"]
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    results = native(paths, @headers)
    results.each do |result|
      assert_equal 200, result['status']
      assert result['public_task']
      assert_not result['private_task']
    end
    assert_equal '1.5', results[1]['spent']
    assert_save 403, 'GET', "#{base}/settings/versions"
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => admin, :action => 'api').value}
    full = native(paths, @headers)
    assert full.all? {|result| result['private_task']}
    assert_equal '3.5', full[1]['spent']
    assert_save 403, 'GET', "#{detail}/edit"
    assert_nil native(["#{base}/settings/versions"], @headers).first['revision']
    assert_save 200, 'POST', "#{detail}/status_by", 'status_by' => 'tracker'
  ensure
    https!(false)
    project&.reload&.destroy!
    user&.destroy!
    admin&.destroy!
    role&.destroy!
  end

  test 'direct release pages render linked Wiki content when enabled' do
    https!
    @releases = :read
    admin = User.generate!(:admin => true)
    version = Version.create!(:project_id => 1, :name => 'Project release', :wiki_page_title => 'CookBook documentation')
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => admin, :action => 'api').value}
    path = "/versions/#{version.id}"
    assert_not native([path], @headers).first['wiki_link']
    @release_wiki = true
    with_settings(:text_formatting => 'none') do
      native([path, '/projects/1/roadmap'], @headers).each do |result|
        assert_equal 200, result['status']
        assert result['wiki_link']
      end
    end
  ensure
    https!(false)
    version&.destroy!
    admin&.destroy!
  end

  test 'direct schedule relations propagate working dates and roll back failed writes' do
    skip 'Requires the dedicated writer' unless ENV['REDMINE_SERVER_TEST_WRITER']

    https!
    @schedule = :edit
    Setting.notified_events = []
    Setting.webhooks_enabled = '0'
    Setting.non_working_week_days = %w[6 7]
    user = User.generate!(:admin => true)
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    project = Project.generate!(:enabled_module_names => %w[issue_tracking gantt calendar], :tracker_ids => [1])
    a, b, c = Array.new(3) do
      Issue.generate!(:project => project, :start_date => '2026-12-18', :due_date => '2026-12-18')
    end
    xml = "<relation><issue_to_id>#{b.id}</issue_to_id><relation_type>follows</relation_type></relation>"
    assert_save 201, 'POST', "/issues/#{c.id}/relations.xml", xml
    assert_equal '2026-12-21', c.reload.start_date.to_s
    path = "/issues/#{a.id}/relations.json"
    attrs = {:relation => {:issue_to_id => b.id, :relation_type => 'precedes', :delay => 1}}
    before = [b, c].map {|issue| [issue.reload.lock_version, issue.journals.count]}
    failed = native([path], @headers, :method => 'POST', :payload => attrs, :fail_render => true).first
    assert_equal 503, failed['status']
    assert_not IssueRelation.exists?(:issue_from_id => a.id)
    assert_equal before, [b, c].map {|issue| [issue.reload.lock_version, issue.journals.count]}
    assert_save 201, 'POST', path, attrs
    relation = IssueRelation.find_by!(:issue_from_id => a.id, :issue_to_id => b.id)
    assert_equal 1, relation.delay
    assert_equal %w[2026-12-22 2026-12-23], [b, c].map {|issue| issue.reload.start_date.to_s}
    [b, c].each_with_index do |issue, index|
      assert_operator issue.lock_version, :>, before[index][0]
      assert_operator issue.journals.count, :>, before[index][1]
    end
    assert_save 422, 'POST', "/issues/#{c.id}/relations.json",
                :relation => {:issue_to_id => a.id, :relation_type => 'precedes'}
    assert_save 204, 'PUT', "/issues/#{a.id}.json", :issue => {:due_date => '2026-12-21'}
    assert_equal %w[2026-12-23 2026-12-24], [b, c].map {|issue| issue.reload.due_date.to_s}
    result = native(["/projects/#{project.id}/issues/gantt?year=2026&month=12"], @headers).first
    assert_equal 200, result['status']
    chart = Nokogiri::HTML(result['listing'])
    assert chart.at_css("tr#issue-#{a.id} a[data-relation='precedes'][href='#issue-#{b.id}']")
    assert_includes chart.at_css("tr#issue-#{c.id}").text, '2026-12-24'
    assert_save 204, 'DELETE', "/relations/#{relation.id}.xml"
    assert_save 404, 'DELETE', "/relations/#{relation.id}.json"
    assert_not IssueRelation.exists?(relation.id)
  ensure
    https!(false)
    project&.reload&.destroy!
    user&.destroy!
  end

  test 'direct schedule charts and calendars respect visibility and save only fresh defaults' do
    skip 'Requires the dedicated writer' unless ENV['REDMINE_SERVER_TEST_WRITER']

    https!
    @schedule = :edit
    user = User.generate!
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    project = Project.generate!(:enabled_module_names => %w[issue_tracking gantt calendar time_tracking], :tracker_ids => [1])
    role = Role.generate!(:permissions => [:view_issues, :view_gantt, :view_calendar, :view_time_entries],
                          :issues_visibility => 'default')
    User.add_to_project(user, project, role)
    version = Version.generate!(:project => project, :effective_date => '2026-12-28')
    visible, hidden = [false, true].map do |private_issue|
      Issue.generate!(:project => project, :is_private => private_issue, :fixed_version => version,
                      :subject => private_issue ? 'Restricted appointment' : 'Open appointment',
                      :start_date => '2026-12-18', :due_date => '2026-12-21')
    end
    TimeEntry.generate!(:issue => visible, :hours => 1.5)
    resource = "/issues/#{visible.id}/relations.json"
    assert_save 403, 'POST', resource, :relation => {:issue_to_id => hidden.id}
    role.add_permission!(:manage_issue_relations)
    assert_save 422, 'POST', resource, :relation => {:issue_to_id => hidden.id}
    assert_not IssueRelation.exists?(:issue_from_id => visible.id)
    base = "/projects/#{project.identifier}/issues"
    period = 'year=2026&month=12'
    options = "#{period}&months=1&zoom=2&draw_selected_columns=1&c[]=spent_hours"
    paths = ["#{base}/gantt?#{options}", "#{base}/calendar?#{period}", "/issues/gantt?#{period}",
             "/issues/calendar?#{period}", "#{base}/gantt.pdf?#{period}", "#{base}/gantt.png?#{period}"]
    results = native(paths, @headers)
    assert_equal [200] * paths.size, results.pluck('status')
    chart, calendar, global_chart, global_calendar = results.first(4).map do |result|
      assert_equal 'private, no-store', result['cache']
      html = result.fetch('listing')
      assert_includes html, '/issues/context_menu'
      assert_not html.include?(hidden.subject)
      Nokogiri::HTML(html)
    end
    [chart, global_chart].each do |page|
      assert page.at_css("tr#issue-#{visible.id} .bar")
      assert_nil page.at_css("tr#issue-#{hidden.id}")
    end
    assert_equal '1.50', chart.at_css("tr#issue-#{visible.id} td[data-column='spent_hours']").text
    [calendar, global_calendar].each do |page|
      assert page.at_css("article[data-issue='#{visible.id}']")
      assert_nil page.at_css("article[data-issue='#{hidden.id}']")
      assert page.at_css(".milestone[data-version='#{version.id}']")
    end
    assert results[4]['signature'].start_with?('25504446')
    assert_equal '89504e470d0a1a0a', results[5]['signature']
    form = chart.at_css('form.defaults')
    payload = form.css('input').to_h {|input| [input['name'], input['value']]}
    assert_save 302, 'POST', form['action'], payload
    assert_save 409, 'POST', form['action'], payload
    assert_equal [1, 2], user.reload.pref.others.values_at(:gantt_months, :gantt_zoom)
    @schedule = :read
    filtered = paths.first(2).map {|path| "#{path}&start_date_min=2026-12-19"}
    readonly, *narrow = native([paths.first] + filtered, @headers)
    assert_equal 200, readonly['status']
    assert_nil Nokogiri::HTML(readonly['listing']).at_css('form.defaults')
    narrow.each do |result|
      assert_equal 200, result['status']
      assert_not result.fetch('listing').include?(visible.subject)
    end
  ensure
    https!(false)
    project&.reload&.destroy!
    user&.destroy!
    role&.destroy!
  end

  test 'direct queries persist issue filters and roles and detach obsolete project defaults' do
    skip 'Requires the dedicated writer' unless ENV['REDMINE_SERVER_TEST_WRITER']

    https!
    @queries = :edit
    admin = User.generate!(:admin => true)
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => admin, :action => 'api').value}
    project = Project.generate!(:enabled_module_names => %w[issue_tracking gantt calendar], :tracker_ids => [1])
    role = Role.generate!(:permissions => [:view_issues, :save_queries], :issues_visibility => 'default')
    member = User.generate!
    User.add_to_project(member, project, role)
    member_headers = {'X-Redmine-API-Key' => Token.create!(:user => member, :action => 'api').value}
    visible = Issue.generate!(:project => project, :subject => 'Matching item')
    hidden = Issue.generate!(:project => project, :subject => 'Matching secret', :is_private => true)
    Issue.generate!(:project => project, :subject => 'Other item')
    scope = "/projects/#{project.identifier}"
    path = "#{scope}/queries"
    attrs = {'query[name]' => 'Matching tasks', 'query[visibility]' => '1', 'query[role_ids][]' => [role.id.to_s],
             'q' => 'Matching', 'status_id' => 'open', 'sort' => 'id:desc', 'c[]' => %w(subject priority)}
    assert_save 200, 'GET', "#{path}/new"
    with_busy_writer {assert_save 503, 'POST', path, attrs}
    assert_not IssueQuery.exists?(:project => project)
    assert_save 302, 'POST', path, attrs
    saved = IssueQuery.find_by!(:project => project)
    assert saved.valid?, saved.errors.full_messages.join(', ')
    assert_equal [role.id], saved.role_ids
    assert_equal %w(subject priority), saved.column_names.map(&:to_s)
    assert_equal ['Matching'], saved.filters.fetch('subject')[:values]
    list = "#{scope}/issues?query_id=#{saved.id}"
    edit = "/queries/#{saved.id}"
    results = native([list, "#{edit}/edit", "#{scope}/issues", "#{scope}/issues.csv?query_id=#{saved.id}&encoding=UTF-8"],
                     member_headers)
    assert_equal [200, 403, 200, 200], results.pluck('status')
    page = Nokogiri::HTML(results.first.fetch('listing'))
    assert_equal ["issue-#{visible.id}"], page.css('tr.ticket').pluck('id')
    assert_nil page.at_css("a[href='#{edit}/edit']")
    assert_includes results[2]['listing'], saved.name
    assert_includes results.last['listing'], visible.subject
    assert_not_includes results.last['listing'], hidden.subject
    revision = form_revision("#{edit}/edit")
    update = attrs.except('query[role_ids][]').merge('revision' => revision, 'query[visibility]' => '2')
    assert_save 302, 'PATCH', edit, update
    assert_empty saved.reload.role_ids
    project.update_column(:default_issue_query_id, saved.id)
    assert_save 409, 'DELETE', edit, 'revision' => revision
    assert_equal saved.id, project.reload.default_issue_query_id
    default_page = native(["#{scope}/issues"], member_headers).first
    assert_equal 200, default_page['status']
    assert_equal ["issue-#{visible.id}"], Nokogiri::HTML(default_page.fetch('listing')).css('tr.ticket').pluck('id')
    update['revision'] = form_revision("#{edit}/edit")
    update['query[visibility]'] = '0'
    assert_save 302, 'PUT', edit, update
    assert_nil project.reload.default_issue_query_id
    denied = native([list, "#{scope}/issues"], member_headers)
    assert_equal [403, 200], denied.pluck('status')
    assert_not_includes denied.last['listing'], saved.name
    assert_save 302, 'DELETE', edit, 'revision' => form_revision("#{edit}/edit")
    assert_not IssueQuery.exists?(saved.id)
  ensure
    https!(false)
    project&.reload&.destroy!
    admin&.destroy!
    member&.destroy!
    role&.destroy!
  end

  test 'direct directory query catalogs follow administrator changes and OAuth scopes' do
    https!
    @queries = :read
    rows = []
    user = User.generate!(:admin => true)
    key = Token.create!(:user => user, :action => 'api')
    headers = {'X-Redmine-API-Key' => key.value}
    [ProjectQuery, ProjectAdminQuery, UserQuery].each do |klass|
      rows << klass.generate!(:name => 'Private search', :visibility => Query::VISIBILITY_PRIVATE)
      rows << klass.generate!(:name => 'Visible & shared', :user => user, :visibility => Query::VISIBILITY_PUBLIC)
    end
    paths = %w[/queries.json?type=ProjectQuery /queries.xml?type=project_queries
               /queries.json?type=ProjectAdminQuery /queries.xml?type=project_admin_query&offset=1
               /queries.json?type=UserQuery&limit=1&page=2 /queries.xml?type=user_queries&nometa=1]
    compare_reads(paths)
    compare_reads(paths, headers)
    application = Doorkeeper::Application.create!(
      :name => 'Query catalog', :redirect_uri => 'http://localhost/callback', :scopes => 'view_project admin'
    )
    %w[view_project admin].each do |scope|
      token = Doorkeeper::AccessToken.create!(
        :application_id => application.id, :resource_owner_id => user.id, :scopes => scope, :expires_in => 7200
      )
      compare_reads(paths, 'Authorization' => "Bearer #{token.plaintext_token}")
    end
    user.update_column(:admin, false)
    compare_reads(paths, headers)
  ensure
    https!(false)
    if application
      Doorkeeper::AccessToken.where(:application_id => application.id).delete_all
      application.destroy!
    end
    rows&.each(&:destroy!)
    key&.destroy!
    user&.destroy!
  end

  test 'direct queries expose global and project reports and exports without mutation controls' do
    https!
    @queries = :read
    user = User.generate!(:admin => true, :language => 'en')
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    base = '/projects/ecookbook'
    paths = %w[/issues /issues.html /issues.pdf /issues.atom /issues/changes.atom /issues.csv?encoding=UTF-8
               /time_entries /time_entries.html /time_entries.csv?encoding=UTF-8 /time_entries.atom
               /time_entries/report?criteria[]=activity /time_entries/report.csv?criteria[]=activity&encoding=UTF-8]
    paths += %w[/issues /issues/report /issues/report/priority.csv /time_entries?group_by=user&limit=1
                /time_entries?from=2080-01-01].map {|suffix| base + suffix}
    results = native(paths, @headers)
    paths.zip(results).each do |path, result|
      assert_equal 200, result['status'], path
      assert_equal 'private, no-store', result['cache'], path
      if path.end_with?('.atom')
        feed = Nokogiri::XML(result['listing']) {|config| config.strict.nonet}
        assert_equal 'feed', feed.root.name
        assert_not_empty feed.css('entry')
      elsif path.include?('.csv')
        assert_operator result['listing'].lines.size, :>, 1, path
      elsif path.end_with?('.pdf')
        assert result['signature'].start_with?('25504446')
      else
        page = Nokogiri::HTML(result['listing'])
        assert_nil page.at_css('button[formaction$="/queries/new"], button[formaction$="/issues/bulk_edit"]'), path
        if path.include?('/time_entries')
          assert_nil page.at_css('a.open-menu, form.batch'), path
        elsif page.at_css('tr.ticket')
          assert page.at_css('a.open-menu'), path
        end
      end
    end
    assert_includes results[-2]['listing'], 'class="group"'
    assert_includes results.last['listing'], 'No time entries'
    assert_save 404, 'GET', '/queries/new'
  ensure
    https!(false)
    user&.destroy!
  end

  test 'direct queries restore Gantt options and calendar filters through Rails' do
    skip 'Requires the dedicated writer' unless ENV['REDMINE_SERVER_TEST_WRITER']

    https!
    @queries = :edit
    user = User.generate!(:admin => true)
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    project = Project.generate!(:enabled_module_names => %w[issue_tracking gantt calendar], :tracker_ids => [1])
    task = Issue.generate!(:project => project, :start_date => '2026-12-18', :due_date => '2026-12-21')
    other = Issue.generate!(:project => project, :start_date => '2026-12-11', :due_date => '2026-12-12')
    path = "/projects/#{project.id}/queries"
    %w[gantt calendar].each do |view|
      attrs = {'query[name]' => "Selected #{view}", view => '1', 'status_id' => '*', 'start_date_min' => '2026-12-15'}
      if view == 'gantt'
        attrs.merge!('draw_relations' => '0', 'draw_progress_line' => '1', 'draw_selected_columns' => '1',
                     'c[]' => %w(status priority))
      end
      assert_save 200, 'GET', "#{path}/new?#{view}=1"
      response = native([path], @headers, :method => 'POST', :payload => attrs).first
      assert_equal 302, response['status']
      query = IssueQuery.find_by!(:project => project, :name => attrs['query[name]'])
      assert query.valid?, query.errors.full_messages.join(', ')
      assert_equal ['2026-12-15'], query.filters.fetch('start_date')[:values]
      url = "/projects/#{project.id}/issues/#{view}?query_id=#{query.id}"
      assert_equal url, response['location']
      result = native(["#{url}&year=2026&month=12"], @headers).first
      assert_equal 200, result['status']
      page = Nokogiri::HTML(result.fetch('listing'))
      link = "/queries/#{query.id}/edit?#{view}=1"
      assert page.at_css("a[href='#{link}']")
      if view == 'gantt'
        assert_not query.draw_relations
        assert query.draw_progress_line
        assert_equal %w(status priority), page.css("#issue-#{task.id} td[data-column]").pluck('data-column')
        assert_nil page.at_css("#issue-#{other.id}")
        update = attrs.merge('revision' => form_revision(link), 'sort' => 'id:desc', 'draw_relations' => '1')
        assert_save 302, 'POST', "/queries/#{query.id}", update
        assert query.reload.draw_relations
      else
        assert page.at_css("article[data-issue='#{task.id}']")
        assert_nil page.at_css("article[data-issue='#{other.id}']")
      end
    end
  ensure
    https!(false)
    project&.reload&.destroy!
    user&.destroy!
  end

  test 'direct queries round trip global spent time filters and grouped totals' do
    skip 'Requires the dedicated writer' unless ENV['REDMINE_SERVER_TEST_WRITER']

    https!
    @queries = :edit
    user = User.generate!(:admin => true, :language => 'en')
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    project = Project.generate!(:enabled_module_names => %w[issue_tracking time_tracking], :tracker_ids => [1])
    issue = Issue.generate!(:project => project)
    entries = [1.5, 2.25].map do |hours|
      TimeEntry.generate!(:issue => issue, :hours => hours, :spent_on => '2026-12-18')
    end
    TimeEntry.generate!(:issue => issue, :hours => 5, :spent_on => '2026-12-19')
    attrs = {'query[name]' => 'Daily effort', 'type' => 'TimeEntryQuery', 'issue_id' => issue.id.to_s,
             'from' => '2026-12-18', 'to' => '2026-12-18', 'sort' => 'hours:desc',
             'group_by' => 'issue', 'c[]' => %w(issue hours comments)}
    assert_save 200, 'GET', '/queries/new?type=TimeEntryQuery'
    assert_save 302, 'POST', '/queries', attrs
    saved = TimeEntryQuery.find_by!(:user => user, :name => 'Daily effort')
    assert saved.valid?, saved.errors.full_messages.join(', ')
    assert_nil saved.project_id
    assert_equal 'issue', saved.group_by
    assert_equal %w(issue hours comments), saved.column_names.map(&:to_s)
    Setting.timespan_format = 'minutes'
    filter = "query_id=#{saved.id}"
    paths = ["/time_entries?#{filter}", "/time_entries/report.csv?criteria[]=issue&#{filter}&encoding=UTF-8",
             "/time_entries.csv?#{filter}&encoding=UTF-8", "/time_entries.atom?#{filter}"]
    results = native(paths, @headers)
    assert_equal [200] * paths.size, results.pluck('status')
    page = Nokogiri::HTML(results.first.fetch('listing'))
    assert_equal entries.reverse.map {|entry| "time-entry-#{entry.id}"}, page.css('tr.time-entry').pluck('id')
    assert_includes page.at_css('tr.group').text, '3:45'
    assert_includes results[1]['listing'], '3.75'
    assert_equal 3, results[2]['listing'].lines.size
    assert_equal 2, Nokogiri::XML(results[3]['listing']).css('entry').size
    path = "/queries/#{saved.id}"
    assert_save 302, 'POST', path, '_method' => 'delete', 'revision' => form_revision("#{path}/edit")
    assert_not TimeEntryQuery.exists?(saved.id)
  ensure
    https!(false)
    saved.destroy! if saved && TimeEntryQuery.exists?(saved.id)
    project&.reload&.destroy!
    user&.destroy!
  end

  test 'direct agile boards and backlogs match Rails card order and sprint filters' do
    https!
    log_user('jsmith', 'jsmith')
    sprint = ProjectSprint.create!(:project_id => 1, :name => 'Server sprint',
                                   :starts_on => Date.current, :ends_on => Date.current + 7)
    IssueSprintAssignment.create!(:issue_id => 1, :project_sprint => sprint)
    key = Token.create!(:user => User.find(2), :action => 'api')
    base = '/projects/ecookbook/issues'
    paths = ['board', 'board?sprint=unassigned', "board?sprint=#{sprint.id}", 'backlog'].map {|part| "#{base}/#{part}"}
    results = native(paths, {'X-Redmine-API-Key' => key.value})
    paths.zip(results).each do |path, result|
      get path
      assert_response :success
      assert_equal 200, result['status'], path
      assert_equal 'private, no-store', result['cache']
      page = Nokogiri::HTML(result.fetch('listing'))
      assert_nil page.at_css('form[method="post"], a[href$="/edit"]')
      if path.end_with?('/backlog')
        links = css_select('a.scrum-backlog-issue-link')
      else
        links = css_select('.issue-board-card a')
        columns = css_select('.issue-board-column').map {|node| node['aria-labelledby'].split('-').last}
        assert_equal columns, page.css('.lane').pluck('data-status')
      end
      assert_equal links.map {|a| a['href'].split('/').last}, page.css('li[data-issue]').pluck('data-issue'), path
    end
  ensure
    https!(false)
    sprint&.destroy!
    key&.destroy!
  end

  test 'direct agile sprint lifecycle protects revisions and records atomic history' do
    skip 'Requires the dedicated writer' unless ENV['REDMINE_SERVER_TEST_WRITER']

    https!
    @agile = :plan
    user = User.generate!(:admin => true)
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    project = Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1])
    base = "/projects/#{project.id}/issues"
    path = "#{base}/sprints"
    fields = {'project_sprint[name]' => 'Release plan', 'project_sprint[starts_on]' => '2027-01-02',
              'project_sprint[ends_on]' => '2027-01-09'}
    assert_save 200, 'GET', "#{path}/new"
    assert_save 422, 'POST', path, fields.merge('project_sprint[ends_on]' => '2027-01-01')
    with_busy_writer {assert_save 503, 'POST', path, fields}
    assert_not ProjectSprint.exists?(:project => project)
    assert_save 302, 'POST', path, fields
    assert_save 422, 'POST', path, fields.merge('project_sprint[name]' => 'RELEASE PLAN')
    sprint = ProjectSprint.find_by!(:project => project)
    assert_equal 'planned', sprint.state
    assert_equal Date.new(2027, 1, 9), sprint.ends_on
    url = "#{path}/#{sprint.id}"
    stale = form_revision("#{url}/edit")
    edit = fields.merge('_method' => 'patch', 'revision' => stale, 'project_sprint[name]' => 'Revised plan')
    assert_save 302, 'POST', url, edit
    assert_save 409, 'POST', url, edit
    assert_equal 'Revised plan', sprint.reload.name
    revision = form_revision(url)
    params = {'_method' => 'patch', 'revision' => revision}
    failed = native(["#{url}/start"], @headers, :method => 'POST', :payload => params, :fail_event => true)
    assert_equal 503, failed.first['status']
    assert_equal 'planned', sprint.reload.state
    assert_equal revision, form_revision(url)
    assert_save 302, 'POST', "#{url}/start", params
    assert_save 409, 'PATCH', "#{url}/start", 'revision' => form_revision(url)
    assert_equal 'active', sprint.reload.state
    assert_save 302, 'PATCH', "#{url}/close", 'revision' => form_revision(url)
    assert_equal 'closed', sprint.reload.state
    assert_save 403, 'GET', "#{url}/edit"
    assert_save 302, 'PATCH', "#{url}/reopen", 'revision' => form_revision(url)
    assert_equal 'active', sprint.reload.state
    events = sprint.project_sprint_events.order(:id).to_a
    assert_equal %w[created edited started closed reopened], events.map(&:event_type)
    assert events.all? {|event| event.actor_id == user.id && event.actor_login == user.login}
    assert_equal ['Release plan', 'Revised plan'], events[1].recorded_changes['name']
    assert_equal ['closed', 'active'], events.last.recorded_changes['state']
    history = Nokogiri::HTML(native([url], @headers).first.fetch('listing'))
    assert_equal events.reverse.map {|event| event.event_type.capitalize}, history.css('ol h3').map(&:text)
    assert_includes history.text, 'Release plan → Revised plan'
  ensure
    https!(false)
    project&.reload&.destroy!
    user&.destroy!
  end

  test 'direct agile assignments enforce membership and sprint scope and reject stale changes' do
    skip 'Requires the dedicated writer' unless ENV['REDMINE_SERVER_TEST_WRITER']

    https!
    @agile = :plan
    project = Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1])
    role = Role.generate!(:permissions => [:view_issues], :issues_visibility => 'default')
    user = User.generate!
    User.add_to_project(user, project, role)
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    issue = Issue.generate!(:project => project, :subject => 'Public card')
    hidden = Issue.generate!(:project => project, :subject => 'Private card', :is_private => true)
    states = %w[planned active closed planned]
    first, second, closed, foreign = [project, project, project, Project.find(1)].each_with_index.map do |owner, index|
      ProjectSprint.create!(:project => owner, :name => "Delivery #{index}", :starts_on => Date.current,
                            :ends_on => Date.current + 7, :state => states[index])
    end
    base = "/projects/#{project.id}/issues"
    path = "#{base}/#{issue.id}/sprint"
    attrs = {'project_sprint_id' => first.id.to_s}
    assert_save 403, 'PATCH', path, attrs
    role.add_permission!(:edit_issues)
    assert_save 403, 'GET', "#{base}/board/limits"
    assert_save 403, 'GET', "#{base}/sprints/#{first.id}"
    assert_save 404, 'PATCH', "#{base}/#{hidden.id}/sprint", attrs
    assert_save 404, 'PATCH', path, 'project_sprint_id' => foreign.id.to_s
    assert_save 403, 'PATCH', path, 'project_sprint_id' => closed.id.to_s
    assert_save 404, 'GET', "#{base}/board?sprint=#{foreign.id}"
    assert_save 404, 'GET', "/issues/#{issue.id}/edit"
    backlog = issue_page("#{base}/backlog")
    assert_nil backlog.at_css("li[data-issue='#{hidden.id}']")
    assert_nil backlog.at_css("option[value='#{closed.id}']")
    token = backlog.at_css("form[action='#{path}'] input[name=revision]")['value']
    form = attrs.merge('_method' => 'patch', 'revision' => token)
    assert_save 302, 'POST', path, form
    assert_save 409, 'POST', path, form
    assignment = IssueSprintAssignment.find_by!(:issue => issue)
    assert_equal first.id, assignment.project_sprint_id
    assert_save 302, 'PATCH', path, 'project_sprint_id' => second.id.to_s
    assert_equal second.id, assignment.reload.project_sprint_id
    board = issue_page("#{base}/board?sprint=#{second.id}")
    assert_equal [issue.id.to_s], board.css('li.card').pluck('data-issue')
    assert_nil board.at_css("a[href='/issues/#{issue.id}/edit']")
    second.update!(:state => 'closed')
    assert_save 403, 'PATCH', path, 'project_sprint_id' => ''
    second.update!(:state => 'active')
    assert_save 302, 'PATCH', path, 'project_sprint_id' => ''
    assert_not IssueSprintAssignment.exists?(:issue => issue)
  ensure
    https!(false)
    foreign&.destroy!
    project&.reload&.destroy!
    user&.destroy!
    role&.destroy!
  end

  test 'direct agile WIP includes hidden work across card edits and ordinary REST updates' do
    skip 'Requires the dedicated writer' unless ENV['REDMINE_SERVER_TEST_WRITER']

    https!
    @agile = :edit
    Setting.notified_events = []
    Setting.webhooks_enabled = '0'
    Setting.text_formatting = 'none'
    project = Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1])
    role = Role.generate!(:permissions => [:view_issues, :edit_issues, :edit_project], :issues_visibility => 'default')
    WorkflowTransition.create!(:role => role, :tracker_id => 1, :old_status_id => 1, :new_status_id => 2)
    user = User.generate!
    User.add_to_project(user, project, role)
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    task = Issue.generate!(:project => project, :status_id => 1, :tracker_id => 1, :subject => 'Board task')
    hidden = Issue.generate!(:project => project, :status_id => 2, :is_private => true, :subject => 'Hidden item')
    base = "/projects/#{project.id}/issues"
    limits = "#{base}/board/limits"
    target = "#{limits}/2"
    assert_save 422, 'PATCH', target, 'maximum_issues' => '10001'
    token = issue_page(limits).at_css("form[action='#{target}'] input[name=revision]")['value']
    form = {'maximum_issues' => '1', '_method' => 'patch', 'revision' => token}
    assert_save 302, 'POST', target, form
    assert_save 409, 'POST', target, form
    limit = IssueBoardLimit.find_by!(:project => project, :issue_status_id => 2)
    assert_equal 1, limit.maximum_issues
    list = issue_page(base)
    assert list.at_css("a[href='#{base}/board']")
    assert list.at_css("a[href='#{base}/backlog']")
    assert list.at_css('form.batch[action="/issues/context_menu"]')
    board = issue_page("#{base}/board")
    assert_nil board.at_css("li[data-issue='#{hidden.id}']")
    assert_includes board.at_css('.lane[data-status="2"]').text, 'Project WIP · 0 / 1'
    edit = "/issues/#{task.id}/edit"
    assert board.at_css("a[href='#{edit}']")
    move = "#{base}/board/#{task.id}/status"
    card = issue_page("#{base}/board?move=#{task.id}").at_css("form[action='#{move}']")
    assert_equal ['2'], card.css('select[name=status_id] option').pluck('value')
    change = card.css('input').to_h {|input| [input['name'], input['value']]}.merge('status_id' => '2')
    assert_save 422, 'POST', move, change
    editor = issue_page(edit)
    assert_equal %w[1 2], editor.css('#issue_status_id option').pluck('value')
    lock = editor.at_css('#issue_lock_version')['value']
    assert_equal task.lock_version.to_s, lock
    assert_save 200, 'POST', "/issues/preview?issue_id=#{task.id}", :text => 'Preview this change'
    assert_save 403, 'POST', edit, :issue => {:status_id => 5, :lock_version => lock}
    attrs = {:issue => {:status_id => 2, :lock_version => lock}}
    assert_save 422, 'POST', edit, attrs
    assert_save 422, 'PATCH', "/issues/#{task.id}.json", attrs
    assert_equal 1, task.reload.status_id
    assert_equal lock, task.lock_version.to_s
    assert_save 302, 'PATCH', target, 'maximum_issues' => '2'
    assert_equal 2, limit.reload.maximum_issues
    assert_save 204, 'POST', edit, attrs
    assert_save 409, 'POST', edit, attrs
    assert_equal 2, task.reload.status_id
    assert_equal lock.to_i + 1, task.lock_version
    assert task.journals.last.details.exists?(:property => 'attr', :prop_key => 'status_id', :value => '2')
    assert issue_page("#{base}/board").at_css(".lane[data-status='2'] li[data-issue='#{task.id}']")
    assert_save 409, 'POST', move, change
    assert_save 302, 'PATCH', target, 'maximum_issues' => ''
    other = Issue.generate!(:project => project, :status_id => 1, :tracker_id => 1)
    move = "#{base}/board/#{other.id}/status"
    card = issue_page("#{base}/board?move=#{other.id}").at_css("form[action='#{move}']")
    change = card.css('input').to_h {|input| [input['name'], input['value']]}.merge('status_id' => '2')
    assert_save 303, 'POST', move, change
    assert_equal 2, other.reload.status_id
    assert other.journals.last.details.exists?(:property => 'attr', :prop_key => 'status_id', :value => '2')
    assert_not IssueBoardLimit.exists?(limit.id)
  ensure
    https!(false)
    project&.reload&.destroy!
    user&.destroy!
    role&.destroy!
  end

  test 'direct browser search matches Rails results and issue suggestions' do
    with_browser_user do |user, password|
      user.update_column(:admin, true)
      @browser_modes = {'PROJECT_MODE' => 'read', 'SEARCH_MODE' => 'read', 'ISSUE_MODE' => 'read'}
      browser_login(user, password)
      log_user(user.login, password)
      paths = %w[/search?q=recipe /projects/ecookbook/search?q=recipe&issues=1 /search?q=recipe&open_issues=1]
      paths.each do |path|
        get path
        assert_response :success
        expected = css_select('#search-results dt a').map {|link| link.text.strip}
        assert_not_empty expected
        assert_equal expected, browse(path).css('#search-results article h3').map {|node| node.text.strip}, path
      end
      %w[/issues/auto_complete?term=ReCiPe&project_id=ecookbook&status=o
         /issues/auto_complete?project_id=subproject1&scope=hierarchy&status=c&issue_id=13
         /issues/auto_complete?project_id=ecookbook&scope=all&q=%2313].each do |path|
        get path
        assert_response :success
        assert_equal response.parsed_body, JSON.parse(browse(path, :raw => true)), path
      end
    end
  end

  test 'direct browser search rechecks visibility, counts, pagination and shortcuts' do
    role = nil
    with_project_browser('SEARCH_MODE' => 'read', 'ISSUE_MODE' => 'read') do |user, project, base|
      role = Role.generate!(:permissions => [:view_issues], :issues_visibility => 'default')
      project.update_column(:is_public, false)
      User.add_to_project(user, project, role)
      user.update_column(:admin, false)
      first = Issue.generate!(:project => project, :tracker_id => 1, :subject => 'Lantern 100%_done')
      second = Issue.generate!(:project => project, :tracker_id => 1, :subject => 'Lantern 100xYdone')
      hidden = Issue.generate!(:project => project, :tracker_id => 1, :subject => 'Lantern private', :is_private => true)
      Journal.create!(:journalized => first, :user => user, :notes => 'ConfidentialNote', :private_notes => true)
      path = "#{base}/search?q=Lantern&issues=1"
      with_settings(:search_results_per_page => '1') do
        page = browse(path)
        assert_includes page.text, 'Results (2)'
        assert_includes page.text, second.subject
        assert_not_includes page.text, hidden.subject
        assert_includes browse("#{path}&page=2").text, first.subject
        assert_not browse("#{path}&page=3").at_css('article')
      end
      scope = '/search?q=Lantern&scope=my_projects'
      assert_includes browse(scope).text, 'Results (2)'
      assert_includes browse('/search?q=ConfidentialNote').text, 'Results (0)'
      role.add_permission!(:view_private_notes)
      assert_includes browse('/search?q=ConfidentialNote').text, first.subject
      assert_includes browse("#{base}/search?q=100%25_done").text, 'Results (1)'
      Attachment.generate!(:container => first, :filename => 'lanternarchive.txt')
      Attachment.generate!(:container => hidden, :filename => 'lanternarchive.png')
      files = browse('/search?q=lanternarchive&attachments=only')
      assert_includes files.text, 'Results (1)'
      assert_includes files.text, first.subject
      list = browse(path).at_css("a[href*='set_filter=1']")
      assert list
      assert_includes browse(list['href']).text, first.subject
      shortcut = "/search?q=%23#{first.id}"
      browse(shortcut, :status => 302, :location => "/issues/#{first.id}")
      suggestions = "/issues/auto_complete.json?project_id=#{project.id}&term=lantern&status=o"
      assert_equal [second.id, first.id], JSON.parse(browse(suggestions, :raw => true)).pluck('id')
      project.members.find_by!(:user_id => user.id).destroy!
      assert_includes browse(scope).text, 'Results (0)'
      browse(path, :status => 403)
      browse(suggestions, :status => 403)
      assert_not_includes browse(shortcut).text, first.subject
    end
  ensure
    role&.destroy!
  end

  test 'direct repository lifecycle registers approved Git and removes only its history' do
    skip 'Requires repository lifecycle writer' unless ENV['REDMINE_SERVER_TEST_LIFECYCLE_WRITER']

    with_project_browser('REPOSITORY_ADMIN_MODE' => 'edit') do |_user, project, base|
      project.enable_module!(:repository)
      Dir.mktmpdir('repository-lifecycle-') do |directory|
        @lifecycle_root = directory
        @mirror_root = File.join(directory, 'mirrors')
        @registry = File.join(directory, 'registry')
        Dir.mkdir(@mirror_root, 0o700)
        Dir.mkdir(File.join(directory, 'locks'), 0o700)
        mirror = File.join(@mirror_root, 'approved.git')
        fixture_git(directory, 'init', '--bare', '--initial-branch=main', mirror)
        File.write(@registry, JSON.generate(:version => 1, :repositories => {}), :perm => 0o600)
        File.write(File.join(directory, 'projects'), JSON.generate(:version => 1, :repositories => {project.id => mirror}),
                   :perm => 0o600)
        path = "#{base}/repositories"
        tab = "#{base}/settings/repositories"
        with_settings(:enabled_scm => ['Git']) do
          assert browse(tab).at_css("a[href='#{path}/new']")
          fields = browser_fields("#{path}/new", path)
          data = fields.merge('repository[identifier]' => 'approved', 'repository[is_default]' => '0', 'repository[scm]' => 'Git')
          browse(path, data.except('authenticity_token'), :status => 403)
          browse(path, data, :status => 302, :location => tab)
          browse(path, data, :status => 409)
        end
        repo = project.repositories.reload.sole
        assert_instance_of Repository::Git, repo
        assert_equal mirror, repo.url
        assert repo.is_default?
        assert_not repo.git_host_reference_only?
        target = "/repositories/#{repo.id}"
        issue = Issue.generate!(:project => project, :tracker_id => 1)
        first = Changeset.generate!(:repository => repo)
        change = Changeset.generate!(:repository => repo)
        change.parents << first
        change.filechanges.create!(:action => 'M', :path => 'example.txt')
        change.issues << issue
        fields = browser_fields("#{target}/delete", target, 'delete').merge('confirm' => '1')
        browse(target, fields, :origin => 'https://other.example.org', :status => 403)
        change.update_column(:comments, 'Updated')
        browse(target, fields, :status => 409)
        assert_equal 2, repo.changesets.count
        fields = browser_fields("#{target}/delete", target, 'delete').merge('confirm' => '1')
        browse(target, fields, :status => 302, :location => tab)
        assert_not Repository.exists?(repo.id)
        assert_not Changeset.exists?(:repository_id => repo.id)
        assert_not Change.exists?(:changeset_id => change.id)
        assert_empty issue.reload.changesets
        assert_empty first.children.reload
        assert File.directory?(mirror)
      ensure
        @lifecycle_root = @registry = @mirror_root = nil
      end
    end
  end

  test 'direct repository administration updates default and committer mappings visible to Rails' do
    role = nil
    modes = {'REPOSITORY_ADMIN_MODE' => 'edit', 'MEMBERSHIP_MODE' => 'read', 'PROJECT_SETTINGS_MODE' => 'read'}
    with_project_browser(modes) do |user, project, base|
      project.enable_module!(:repository)
      tab = "#{base}/settings/repositories"
      assert_includes browse(tab).text, 'No repositories configured'
      other = Repository::Subversion.create!(:project => project, :identifier => 'svn', :url => 'file:///private/svn')
      repo = Repository::Git.create!(:project => project, :identifier => '', :url => '/private/local.git')
      path = "/repositories/#{repo.id}"
      assert browse(base).at_css("a[href='#{tab}']")
      listing = browse("#{base}/settings?tab=repositories")
      assert_not_includes listing.text, '/private'
      assert listing.at_css("a[href='#{path}/committers']")
      edit = browser_fields("#{path}/edit", path, 'put')
      edit['repository[is_default]'] = '1'
      edit['repository[identifier]'] = 'svn'
      browse(path, edit, :status => 422)
      assert other.reload.is_default?
      edit['repository[identifier]'] = 'primary'
      browse(path, edit, :status => 302, :location => tab)
      assert_not other.reload.is_default?
      assert repo.reload.is_default?
      assert_equal 'primary', repo.identifier
      assert_equal '/private/local.git', repo.url
      browse(path, edit, :status => 409)

      committers = "#{path}/committers"
      assert_includes browse(committers).text, 'No committers found'
      author = 'Unmapped <scm@example.invalid>'
      changes = Array.new(2) {Changeset.generate!(:repository => repo, :committer => author)}
      separate = Changeset.generate!(:repository => other, :committer => author)
      role = Role.generate!(:permissions => [:manage_repository])
      User.add_to_project(user, project, role)
      user.update_column(:admin, false)
      field = "committers[#{changes.first.id}]"
      data = browser_fields(committers, "#{committers}?page=1").merge(field => user.id.to_s)
      browse(committers, data, :origin => 'https://other.example.org', :status => 403)
      browse(committers, data, :status => 302, :location => tab)
      assert_equal [user.id, user.id], changes.map {|change| change.reload.user_id}
      assert_nil separate.reload.user_id
      # Rails memoizes committer lookups on the instance used to create the fixtures.
      assert_equal user, Repository.find(repo.id).find_committer_user(author)
      browse(committers, data, :status => 409)
      reset = browser_fields(committers, "#{committers}?page=1").merge(field => '')
      browse(committers, reset, :status => 302, :location => tab)
      assert_equal [nil, nil], changes.map {|change| change.reload.user_id}
      assert_nil Repository.find(repo.id).find_committer_user(author)
      role.remove_permission!(:manage_repository)
      browse(committers, data, :status => 403)
      browse(tab, :status => 403)
    end
  ensure
    role&.destroy!
  end

  test 'direct browser Subversion reads stop at the imported revision' do
    with_project_browser({}) do |_user, project, base|
      Dir.mktmpdir('server-svn-') do |directory|
        @mirror_root = File.join(directory, 'mirrors')
        @registry = File.join(directory, 'registry')
        Dir.mkdir(@mirror_root, 0o700)
        source = File.join(@mirror_root, 'sample')
        url = "file://#{source}"
        input = File.join(directory, 'plan.txt')
        File.write(input, "Approved\n")
        [
          ['/usr/bin/svnadmin', 'create', source],
          ['/usr/bin/svn', 'import', input, "#{url}/plan.txt", '-m', 'Approved'],
          ['/usr/bin/svn', 'mkdir', "#{url}/future", '-m', 'Future']
        ].each do |command|
          _, error, status = Open3.capture3({'HOME' => directory, 'PATH' => '/usr/bin:/bin'}, *command, :unsetenv_others => true)
          assert status.success?, error
        end
        project.enable_module!(:repository)
        repo = Repository::Subversion.create!(:project => project, :identifier => 'sample', :url => url, :root_url => url)
        change = Changeset.generate!(:repository => repo, :revision => '1', :scmid => nil, :comments => 'Approved')
        change.filechanges.create!(:action => 'A', :path => '/plan.txt')
        File.write(@registry, JSON.generate(:version => 1, :repositories => {repo.id => source}), :perm => 0o600)
        @browser_modes['REPOSITORY_MODE'] = 'read'
        path = "#{base}/repository"
        target = "#{path}/#{repo.id}/revisions/1"
        tree = browse(path)
        assert tree.at_css("a[href='#{target}/entry/plan.txt']")
        assert_not_includes tree.text, 'future'
        assert_includes browse(target).text, 'Approved'
        assert_equal "Approved\n", browse("#{target}/raw/plan.txt", :raw => true)
        assert_includes browse("#{target}/annotate/plan.txt").text, 'Approved'
        assert_includes browse("#{target}/diff.diff", :raw => true), '+Approved'
        browse("#{path}/sample/revisions/2", :status => 404)
        assert_equal ['1'], repo.changesets.reload.pluck(:revision)
      ensure
        @registry = @mirror_root = nil
      end
    end
  end

  test 'direct browser repository fetch imports trusted local changes under separate grants' do
    role = nil
    skip 'Requires trusted import role' unless ENV['REDMINE_SERVER_TEST_EFFECTS_WRITER']

    with_project_browser({}) do |user, project, base|
      with_history(project) do |repo, change, ahead|
        @browser_modes['REPOSITORY_MODE'] = 'read'
        @fetch_root = File.dirname(@registry)
        FileUtils.cp(@registry, File.join(@fetch_root, 'trusted'))
        Dir.mkdir(File.join(@fetch_root, 'locks'), 0o700)
        root = "#{base}/repository"
        target = "#{root}/#{repo.id}"
        endpoint = "#{target}/fetch_changesets"
        with_settings(:autofetch_changesets => '0') do
          assert_not browse(root).at_css("form[action='#{endpoint}']")
          repo.update_column(:git_host_reference_only, false)
          form = browser_fields(root, endpoint)
          browse(endpoint, form, :origin => 'https://other.example.org', :status => 403)
          role = Role.generate!(:permissions => [:browse_repository, :view_changesets])
          User.add_to_project(user, project, role)
          user.update_column(:admin, false)
          browse(endpoint, form, :status => 403)
          assert_not browse(root).at_css("form[action='#{endpoint}']")
          assert_equal change.scmid, repo.reload.git_host_checkpoint_sha
          role.add_permission!(:manage_repository)
          browse(endpoint, form, :status => 302, :location => target)
          assert_equal ahead, repo.reload.git_host_checkpoint_sha
          assert_equal [change.id], repo.changesets.find_by!(:scmid => ahead).parent_ids
          browse(endpoint, form, :status => 409)
        end
        with_settings(:autofetch_changesets => '1') do
          tree = fixture_git(repo.url, 'mktree')
          tip = fixture_git(repo.url, 'commit-tree', tree, '-p', ahead, '-m', 'Automatic')
          fixture_git(repo.url, 'update-ref', 'refs/heads/main', tip, ahead)
          assert_equal "Unpublished\n", browse("#{target}/raw/plan.txt", :raw => true)
          assert_equal ahead, repo.reload.git_host_checkpoint_sha
          role.remove_permission!(:manage_repository)
          assert_includes browse("#{root}/sample").text, tip.first(12)
          assert_equal tip, repo.reload.git_host_checkpoint_sha
          assert_equal 4, repo.changesets.count
        end
      ensure
        @fetch_root = nil
      end
    end
  ensure
    role&.destroy!
  end

  test 'direct Git history serves the imported checkpoint and registered search links' do
    modes = {'SEARCH_MODE' => 'read', 'ISSUE_MODE' => 'read'}
    with_project_browser(modes) do |_user, project, base|
      with_history(project) do |repo, change, ahead|
        @browser_modes['REPOSITORY_MODE'] = 'read'
        root = "#{base}/repository"
        history = "#{root}/#{repo.id}"
        revision = "#{history}/revisions/#{change.scmid}"
        assert browse(base).at_css("a[href='#{root}']")
        assert browse(root).at_css("a[href='#{revision}/entry/plan.txt']")
        assert_includes browse("#{root}/sample/revisions").text, 'Initial'
        assert_includes browse("#{revision}/entry/plan.txt").text, 'Checkpoint'
        assert_equal "Checkpoint\n", browse("#{history}/raw/plan.txt", :raw => true)
        assert_includes browse("#{revision}/diff.diff", :raw => true), '+Checkpoint'
        assert_includes browse("#{revision}/annotate/plan.txt").text, 'Checkpoint'
        assert_includes browse("#{history}/changes/plan.txt").text, 'Initial'
        assert_includes browse("#{history}/statistics").text, 'Commits per month'
        graph = JSON.parse(browse("#{history}/graph.json?graph=commits_per_author", :raw => true))
        assert_equal 2, graph.fetch('commits').sum
        assert_equal 1, graph.fetch('changes').sum
        assert_not browse(revision).at_css("form[action='#{revision}/issues']")
        browse("#{history}/revisions/#{ahead}", :status => 404)
        browse("#{root}/9223372036854775808", :status => 404)
        search = "#{base}/search?q=Checkpoint&changesets=1"
        assert browse(search).at_css("a[href='#{revision}']")
        File.write(@registry, JSON.generate(:version => 1, :repositories => {}))
        assert_not browse(search).at_css("a[href='#{revision}']")
        browse(root, :status => 404)
      end
    end
  end

  test 'direct Git history verifies form freshness and live project grants for issue links' do
    role = nil
    with_project_browser('ISSUE_MODE' => 'read') do |user, project, base|
      with_history(project) do |repo, change, _ahead|
        @browser_modes['REPOSITORY_MODE'] = 'read+links'
        role = Role.generate!(:permissions => [:view_issues, :view_changesets, :manage_related_issues])
        User.add_to_project(user, project, role)
        user.update_column(:admin, false)
        issue = Issue.generate!(:project => project, :tracker_id => 1)
        revision = "#{base}/repository/#{repo.id}/revisions/#{change.scmid}"
        link = "#{revision}/issues"
        browse("#{revision}/raw/plan.txt", :status => 403)
        data = browser_fields(revision, link).merge('issue_id' => issue.id.to_s)
        browse(link, data.except('authenticity_token'), :status => 403)
        browse(link, data, :origin => 'https://other.example.org', :status => 403)
        assert_empty change.reload.issue_ids
        browse(link, data, :status => 302, :location => revision)
        assert_equal [issue.id], change.reload.issue_ids
        browse(link, data, :status => 409)
        assert browse("/issues/#{issue.id}").at_css("a[href='/projects/#{project.id}/repository/#{repo.id}/revisions/#{change.scmid}']")
        remove = "#{link}/#{issue.id}"
        fields = browser_fields(revision, remove, 'delete')
        role.remove_permission!(:manage_related_issues)
        browse(remove, fields, :status => 403)
        assert_equal [issue.id], change.reload.issue_ids
        role.add_permission!(:manage_related_issues)
        browse(remove, fields, :status => 302)
        assert_empty change.reload.issue_ids
      end
    end
  ensure
    role&.destroy!
  end

  test 'direct Git history uses separate header credentials and rejects insufficient OAuth scopes' do
    skip 'Requires the dedicated writer' unless ENV['REDMINE_SERVER_TEST_WRITER']

    project = Project.generate!
    admin = User.generate!(:admin => true)
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => admin, :action => 'api').value}
    app = Doorkeeper::Application.create!(
      :name => 'History viewer', :redirect_uri => 'http://localhost/callback', :scopes => 'view_project'
    )
    token = Doorkeeper::AccessToken.create!(
      :application_id => app.id, :resource_owner_id => admin.id, :scopes => 'view_project', :expires_in => 7200
    )
    bearer = {'Authorization' => "Bearer #{token.plaintext_token}"}
    with_history(project) do |repo, change, _ahead|
      root = "/projects/#{project.id}/repository"
      issue = Issue.generate!(:project => project, :tracker_id => 1)
      link = "#{root}/#{repo.id}/revisions/#{change.scmid}/issues"
      assert_save 200, 'GET', root
      assert_equal 403, native([root], bearer).first['status']
      assert_save 404, 'POST', "#{link}.json", 'issue_id' => issue.id.to_s
      @repository_write = true
      payload = {'issue_id' => issue.id.to_s}
      denied = native(["#{link}.json"], bearer, :method => 'POST', :payload => payload)
      assert_equal 403, denied.first['status']
      assert_empty change.reload.issue_ids
      assert_save 204, 'POST', "#{link}.json", payload
      assert_equal [issue.id], change.reload.issue_ids
      assert_save 422, 'POST', "#{link}.json", payload
      assert_save 204, 'DELETE', "#{link}/#{issue.id}.xml"
      assert_empty change.reload.issue_ids
    end
  ensure
    token&.destroy!
    app&.destroy!
    project&.reload&.destroy!
    admin&.destroy!
  end

  test 'direct content browser edits public news and checks stale comments and reactions' do
    with_project_browser('NEWS_MODE' => 'edit', 'CONTENT_REACTION_MODE' => 'edit') do |user, project, base|
      project.update_column(:is_public, true)
      list = "#{base}/news"
      data = browser_fields("#{list}/new", list).merge(
        'news[title]' => 'Launch', 'news[description]' => 'Published', 'news[summary]' => 'Today'
      )
      browse(list, data, :origin => 'https://other.example', :status => 403)
      assert_empty project.news
      browse(list, data, :status => 302)
      article = project.news.reload.sole
      assert_equal user, article.author
      assert article.watched_by?(user)
      path = "/news/#{article.id}"
      comment = "#{path}/comments?form=1"
      reply = browser_fields(path, comment).merge('comment[comments]' => 'Confirmed')
      browse(comment, reply, :status => 302, :location => path)
      browse(comment, reply, :status => 409)
      assert_equal 1, article.reload.comments_count
      reaction = "#{path}/comments/#{article.comments.sole.id}/reaction"
      browse(reaction, browser_fields(reaction), :status => 302)
      assert Reaction.exists?(:reactable => article.comments.sole, :user => user)
      data = browser_fields("#{path}/edit", path).merge('news[title]' => 'Release')
      browse(path, data, :status => 302)
      assert_equal 'Release', article.reload.title
      assert_includes browse('/news.atom', :raw => true), 'Release'
      cookie = @browser_cookie
      @browser_cookie = nil
      assert_includes browse(path).text, 'Confirmed'
      assert_includes browse(list).text, 'Release'
      @browser_cookie = cookie
      fields = browser_fields(path, comment).merge('comment[comments]' => 'Denied')
      project.disable_module!(:news)
      browse(comment, fields, :status => 403)
      assert_equal 1, article.reload.comments_count
    end
  end

  test 'direct content browser manages document fields and bound files' do
    skip 'Requires bound storage' unless ENV['REDMINE_SERVER_TEST_FILES']

    @browser_files = ENV.fetch('REDMINE_SERVER_TEST_FILES')
    modes = {'PROJECT_MODE' => 'read', 'DOCUMENT_MODE' => 'edit+files'}
    with_browser_workspace('/projects', %w[documents], modes) do |_user, project|
      list = "/projects/#{project.identifier}/documents"
      data = browser_fields("#{list}/new", list).merge(
        'document[title]' => 'Guide', 'document[category_id]' => '1', 'document[description]' => 'Instructions'
      )
      browse(list, data, :status => 302)
      doc = project.documents.reload.sole
      assert_includes browse(list).text, 'Guide'
      path = "/documents/#{doc.id}"
      data = browser_fields("#{path}/edit", path).merge('document[title]' => 'Manual', 'document[category_id]' => '2')
      browse(path, data, :status => 302)
      assert_equal ['Manual', 2], [doc.reload.title, doc.category_id]
      upload = "#{path}/add_attachment?form=1"
      data = browser_fields(path, upload).merge('batch' => [['guide.txt', 'Contents']])
      browse(upload, data, :status => 302)
      file = doc.attachments.reload.sole
      assert_equal 'Contents', File.binread(stored_path(file))
      assert_includes browse(path).text, 'guide.txt'
      data = browser_fields(path, path, 'delete').merge('confirm' => '1')
      @browser_modes['DOCUMENT_MODE'] = 'edit'
      browse(path, data, :status => 403)
      @browser_modes['DOCUMENT_MODE'] = 'edit+files'
      browse(path, data, :status => 302)
      assert_not Document.exists?(doc.id)
      assert_not File.exist?(stored_path(file))
    end
  end

  test 'direct content browser keeps forum counters and watches consistent across moves and deletion' do
    modes = {'PROJECT_MODE' => 'read', 'FORUM_MODE' => 'edit', 'CONTENT_REACTION_MODE' => 'edit'}
    with_browser_workspace('/projects', %w[boards], modes) do |user, project|
      list = "/projects/#{project.identifier}/boards"
      %w[General Planning].each do |name|
        form = browser_fields("#{list}/new", list).merge('board[name]' => name, 'board[description]' => 'Team')
        browse(list, form, :status => 302)
      end
      source, target = project.boards.reload.order(:id).to_a
      assert_includes browse("/projects/#{project.identifier}/settings?tab=boards").text, 'Planning'
      board = "#{list}/#{source.id}"
      browse("#{board}/watch", browser_fields(board, "#{board}/watch").merge('watch' => '1'), :status => 302)
      assert source.watched_by?(user)
      create = "/boards/#{source.id}/topics/new"
      attrs = {'message[subject]' => 'Agenda', 'message[content]' => 'Draft', 'message[sticky]' => '1'}
      browse(create, browser_fields(create).merge(attrs), :status => 302)
      topic = source.messages.reload.sole
      assert topic.watched_by?(user)
      assert_equal 1, topic.sticky
      path = "/boards/#{source.id}/topics/#{topic.id}"
      replies = "#{path}/replies"
      form = browser_fields(path, replies).merge('reply[subject]' => 'Details', 'reply[content]' => 'Review')
      browse(replies, form, :status => 302)
      browse(replies, form, :status => 409)
      reply = topic.reload.last_reply
      assert_equal [1, 2, reply.id], [source.reload.topics_count, source.messages_count, source.last_message_id]
      assert_equal 1, topic.replies_count
      reaction = "#{path}/reaction"
      browse(reaction, browser_fields(reaction), :status => 302)
      edit = "#{path}/edit"
      attrs['message[board_id]'] = target.id.to_s
      attrs['message[locked]'] = '1'
      browse(edit, browser_fields(edit).merge(attrs), :status => 302)
      assert_equal [0, 0, nil], [source.reload.topics_count, source.messages_count, source.last_message_id]
      assert_equal [1, 2, reply.id], [target.reload.topics_count, target.messages_count, target.last_message_id]
      assert_equal target.id, reply.reload.board_id
      assert topic.reload.locked?
      path = "/boards/#{target.id}/topics/#{topic.id}"
      assert_nil browse(path).at_css("form[action='#{path}/replies']")
      destroy = "#{path}/destroy"
      browse(destroy, browser_fields(path, destroy).merge('confirm' => '1'), :status => 302)
      assert_equal [0, 0, nil], [target.reload.topics_count, target.messages_count, target.last_message_id]
      assert_not Message.exists?(reply.id)
      assert_not Reaction.exists?(:reactable => topic)
    end
  end

  test 'direct content API manages news comments and document fields with staged attachments' do
    enable_files
    user = User.generate!(:language => 'en', :admin => true)
    project = Project.generate!(:enabled_module_names => %w[news documents])
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    @selection_modes = %w[NEWS NEWS_WRITE NEWS_COMMENT DOCUMENT DOCUMENT_WRITE DOCUMENT_ATTACHMENT]
    base = "/projects/#{project.id}"
    assert_save 204, 'POST', "#{base}/news.json", :news => {:title => 'News', :description => 'Body'}
    article = project.news.reload.sole
    path = "/news/#{article.id}"
    assert_save 204, 'PATCH', "#{path}.json", :news => {:summary => 'Changed'}
    assert_save 302, 'POST', "#{path}/comments", :comment => {:comments => 'Read'}
    assert_equal ['Changed', 1], [article.reload.summary, article.comments_count]
    assert_save 302, 'DELETE', "#{path}/comments/#{article.comments.sole.id}"
    assert_equal 0, article.reload.comments_count
    assert_save 204, 'DELETE', "#{path}.xml"
    assert_empty project.news.reload

    field = DocumentCustomField.create!(:name => 'Audience', :field_format => 'string')
    attrs = {:title => 'Guide', :category_id => 2, :custom_fields => [{:id => field.id, :value => 'Reviewers'}]}
    assert_save 201, 'POST', "#{base}/documents.json", :document => attrs
    doc = project.documents.reload.sole
    assert_equal 'Reviewers', doc.custom_field_value(field)
    path = "/documents/#{doc.id}"
    file = stage_file(user, 'review.txt', 'For review')
    uploads = {:attachments => {'1' => {:token => file.token, :filename => file.filename}}}
    assert_save 302, 'POST', "#{path}/add_attachment", uploads
    assert_equal doc, file.reload.container
    assert_save 400, 'POST', "#{path}/add_attachment", uploads
    assert_save 204, 'PATCH', "#{path}.json", :document => {:title => 'Reviewed'}
    assert_equal 'Reviewed', doc.reload.title
    assert_save 204, 'DELETE', "#{path}.json"
    assert_not File.exist?(stored_path(file))
  ensure
    https!(false)
    project&.reload&.destroy!
    field&.destroy!
    user&.destroy!
  end

  test 'direct content notices and webhooks roll back and recheck recipient permissions' do
    skip 'Requires a separate worker' unless ENV['REDMINE_SERVER_TEST_WORKER']

    enable_files
    user = User.generate!(:language => 'en', :admin => true, :mail_notification => 'none')
    reader = User.generate!(:language => 'en', :mail_notification => 'all')
    project = Project.generate!(:enabled_module_names => %w[news documents], :is_public => false)
    role = Role.generate!(:permissions => [:view_news, :view_documents, :use_webhooks])
    User.add_to_project(reader, project, role)
    hook = Webhook.new(:user => reader, :events => %w[news.created], :active => true, :url => 'https://receiver.example/news')
    hook.save!(:validate => false)
    hook.projects << project
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    @selection_modes = %w[NEWS NEWS_WRITE NEWS_COMMENT DOCUMENT DOCUMENT_WRITE DOCUMENT_ATTACHMENT]
    path = "/projects/#{project.id}/news.json"
    data = {:news => {:title => 'Update', :description => 'Launch'}}
    with_settings(:notified_events => %w[news_added news_comment_added document_added],
                  :protocol => 'https', :host_name => 'redmine.example', :webhooks_enabled => '1') do
      result = native([path], @headers, :fail_event => true, :method => 'POST', :payload => data)
      assert_equal 503, result.first['status']
      assert_empty project.news.reload
      assert_equal 0, queued('python_content_notifications', 'project_id', project.id, reader.id)
      assert_save 204, 'POST', path, data
      assert_equal 1, queued('python_content_notifications', 'project_id', project.id, reader.id)
      assert_equal [true, 'sent', 1, 1], native([], {}, :method => 'CONTENT_EVENTS')
      article = project.news.reload.sole
      assert_save 302, 'POST', "/news/#{article.id}/comments", :comment => {:comments => 'Read'}
      assert_equal [true, 'empty', 1, 0], native([], {}, :method => 'CONTENT_EVENTS')
      assert_save 201, 'POST', "/projects/#{project.id}/documents.json", :document => {:title => 'Guide', :category_id => 1}
      assert_equal [true, 'empty', 1, 0], native([], {}, :method => 'CONTENT_EVENTS')
      doc = project.documents.reload.sole
      file = stage_file(user, 'review.txt', 'Read this')
      uploads = {:attachments => {'1' => {:token => file.token, :filename => file.filename}}}
      assert_save 302, 'POST', "/documents/#{doc.id}/add_attachment", uploads
      assert_equal [true, 'empty', 1, 0], native([], {}, :method => 'CONTENT_EVENTS')
      assert_save 204, 'DELETE', "/documents/#{doc.id}.json"
      assert_not File.exist?(stored_path(file))
      assert_save 204, 'POST', path, data
      project.members.find_by!(:user_id => reader.id).destroy!
      assert_equal [false, 'skipped', 0, 0], native([], {}, :method => 'CONTENT_EVENTS')
      assert_equal 0, queued('python_content_notifications', 'project_id', project.id, reader.id)
    end
  ensure
    https!(false)
    hook&.destroy!
    project&.reload&.destroy!
    role&.destroy!
    reader&.destroy!
    user&.destroy!
  end

  test 'direct content forum delivery checks watchers and file access' do
    skip 'Requires a separate worker and storage' unless ENV['REDMINE_SERVER_TEST_WORKER'] && ENV['REDMINE_SERVER_TEST_FILES']

    @browser_files = ENV.fetch('REDMINE_SERVER_TEST_FILES')
    modes = {'PROJECT_MODE' => 'read', 'FORUM_MODE' => 'edit+files'}
    with_browser_workspace('/projects', %w[boards], modes) do |actor, project|
      actor.update_column(:mail_notification, 'none')
      project.update_column(:is_public, false)
      reader = User.generate!(:language => 'en', :mail_notification => 'all')
      role = Role.generate!(:permissions => [:view_messages])
      User.add_to_project(reader, project, role)
      board = project.boards.create!(:name => 'Release', :description => 'Status')
      path = "/boards/#{board.id}/topics/new"
      with_settings(:notified_events => %w[message_posted], :protocol => 'https', :host_name => 'redmine.example') do
        data = browser_fields(path).merge('message[subject]' => 'Agenda', 'message[content]' => 'Draft',
                                          'batch' => [['agenda.txt', 'Draft']])
        browse(path, data, :status => 302)
        topic = board.messages.reload.sole
        file = topic.attachments.sole
        assert_equal 'Draft', File.binread(stored_path(file))
        assert_equal 1, queued('python_forum_notifications', 'record_id', topic.id, reader.id)
        with_settings(:rest_api_enabled => '1') do
          assert_equal [true, 'empty', 1, 0], native([], {}, :method => 'FORUM_EVENTS')
        end
        path = "/boards/#{board.id}/topics/#{topic.id}"
        replies = "#{path}/replies"
        form = browser_fields(path, replies).merge('reply[subject]' => 'Update', 'reply[content]' => 'Ready')
        browse(replies, form, :status => 302)
        project.members.find_by!(:user_id => reader.id).destroy!
        with_settings(:rest_api_enabled => '1') do
          assert_equal [false, 'empty', 0, 0], native([], {}, :method => 'FORUM_EVENTS')
        end
        destroy = "#{path}/destroy"
        browse(destroy, browser_fields(path, destroy).merge('confirm' => '1'), :status => 302)
        assert_not File.exist?(stored_path(file))
      end
    ensure
      reader&.destroy!
      role&.destroy!
    end
  end

  test 'direct browser Wiki reads Rails revisions and restores compressed server edits' do
    with_project_browser('WIKI_MODE' => 'edit', 'WIKI_ADMIN_MODE' => 'manage', 'SEARCH_MODE' => 'read') do |user, project, base|
      with_settings(:wiki_compression => 'gzip', :text_formatting => 'common_mark') do
        root = "#{base}/wiki"
        path = "#{root}/Wiki"
        page = project.wiki.pages.create!(:title => 'Wiki', :content => WikiContent.new(:text => 'Initial', :author => user))
        assert_includes browse(root).text, 'Initial'
        assert_includes browse("#{root}/date_index").text, 'Wiki'
        assert_equal 'Initial', browse("#{path}/1.txt", :raw => true)
        complete = "/wiki_pages/auto_complete.json?project_id=#{project.id}&q=wik"
        assert_equal [page.id], JSON.parse(browse(complete, :raw => true)).pluck('id')
        form = browse("#{path}/edit").at_css('#wiki_form')
        text = "Initial\n\n**Updated**\n\n{{recent_pages}}"
        payload = {:wiki_page => {:page_id => page.id, :version => 1, :text => text, :comments => 'Revision two'}}
        preview = browse("#{path}/preview", {:text => text}, :csrf => form['data-preview-token'])
        assert_equal 'Updated', preview.at_css('strong').text
        browse("#{path}/edit", payload, :csrf => form['data-preview-token'], :status => 403)
        browse("#{path}/edit", payload, :csrf => form['data-save-token'], :origin => 'https://other.example', :status => 403)
        browse("#{path}/edit", payload, :csrf => form['data-save-token'], :status => 204)
        browse("#{path}/edit", payload, :csrf => form['data-save-token'], :status => 409)
        assert_equal text, page.content.reload.text
        revision = page.content.versions.find_by!(:version => 2)
        assert_equal 'gzip', revision.compression
        assert_equal text, revision.text
        assert_includes browse("#{path}/history").text, 'Revision two'
        assert_includes browse("#{path}/2/diff").text, 'Updated'
        assert_includes browse("#{path}/2/annotate").text, 'Updated'
        assert_includes browse("#{path}.html", :raw => true), '<strong>Updated</strong>'
        draft = browse("#{path}/edit?version=1")
        assert_equal '2', draft.at_css('#wiki_form')['data-version']
        assert_equal 'Initial', draft.at_css('#content_text').text.strip
        remove = "#{path}/2/delete"
        browse(remove, browser_fields(remove).merge('confirm' => '1'), :status => 302, :location => "#{path}/history")
        assert_equal 'Initial', page.content.reload.text
        assert_equal 1, page.content.version
        assert_equal [1], page.content.versions.reload.pluck(:version)
      end
    end
  end

  test 'direct browser Wiki creates pages, checks protection and revokes editor access' do
    role = nil
    with_project_browser('WIKI_MODE' => 'edit', 'WIKI_ADMIN_MODE' => 'manage') do |user, project, base|
      root = "#{base}/wiki"
      path = "#{root}/Team_notes"
      create = "#{root}/new"
      browse(create, browser_fields(create).merge('title' => 'Team notes'), :status => 302, :location => "#{path}/edit")
      form = browse("#{path}/edit").at_css('#wiki_form')
      data = {:wiki_page => {:text => 'First', :page_id => 0, :version => 0}}
      browse("#{path}/edit", data, :csrf => form['data-save-token'], :status => 201)
      page = project.wiki.pages.find_by!(:title => 'Team_notes')
      subscription = "/watchers/watch?object_type=wiki_page&object_id=#{page.id}"
      browse(subscription, browser_fields(subscription), :status => 302)
      assert page.watched_by?(user)
      protect = "#{path}/protect"
      fields = browser_fields(protect)
      browse(protect, fields, :status => 302)
      browse(protect, fields, :status => 409)
      assert page.reload.protected?
      role = Role.generate!(:permissions => [:view_wiki_pages, :edit_wiki_pages])
      User.add_to_project(user, project, role)
      user.update_column(:admin, false)
      assert_includes browse(path).text, 'First'
      browse("#{path}/edit", :status => 403)
      browse(protect, fields, :status => 403)
      page.update_column(:protected, false)
      editor = browse("#{path}/edit").at_css('#wiki_form')
      project.disable_module!(:wiki)
      attrs = {:wiki_page => {:page_id => page.id, :version => 1, :text => 'Denied'}}
      browse("#{path}/edit", attrs, :csrf => editor['data-save-token'], :status => 403)
      assert_equal 'First', page.content.reload.text
    end
  ensure
    role&.destroy!
  end

  test 'direct browser Wiki moves a branch, retains redirects and deletes descendants' do
    target = nil
    with_project_browser('WIKI_MODE' => 'edit', 'WIKI_ADMIN_MODE' => 'manage') do |user, project, base|
      target = Project.generate!(:enabled_module_names => %w[wiki])
      parent = project.wiki.pages.create!(:title => 'Parent', :content => WikiContent.new(:text => 'Base', :author => user))
      child = project.wiki.pages.create!(:title => 'Child', :parent => parent,
                                         :content => WikiContent.new(:text => 'Leaf', :author => user))
      path = "#{base}/wiki/Parent"
      rename = "#{path}/rename"
      attrs = {'wiki_id' => target.wiki.id.to_s, 'title' => 'New guide', 'parent_id' => '',
               'redirect_existing_links' => '1', 'is_start_page' => '1'}
      dest = "/projects/#{target.identifier}/wiki/New_guide"
      fields = browser_fields("#{rename}?wiki_id=#{target.wiki.id}", rename).merge(attrs)
      browse(rename, fields, :status => 422)
      browse(rename, fields.merge('confirm' => '1'), :status => 302, :location => dest)
      assert_equal target.wiki.id, child.reload.wiki_id
      assert_equal parent.id, child.parent_id
      assert_equal 'New_guide', target.wiki.reload.start_page
      browse(path, :status => 302)
      assert_includes browse(dest).text, 'Base'
      remove = "#{dest}/delete"
      browse(remove, browser_fields(remove).merge('confirm' => '1', 'todo' => 'destroy'), :status => 302)
      assert_not WikiPage.exists?(parent.id)
      assert_not WikiPage.exists?(child.id)
      assert_not WikiContentVersion.exists?(:page_id => [parent.id, child.id])
    end
  ensure
    target&.reload&.destroy!
  end

  test 'direct browser Wiki attaches multipart files without editing content' do
    skip 'Requires a bound test directory' unless ENV['REDMINE_SERVER_TEST_FILES']

    @browser_files = ENV.fetch('REDMINE_SERVER_TEST_FILES')
    with_project_browser('WIKI_MODE' => 'edit+files') do |user, project, base|
      path = "#{base}/wiki/Manual"
      page = project.wiki.pages.create!(:title => 'Manual', :content => WikiContent.new(:text => 'Guide', :author => user))
      action = "#{path}/add_attachment"
      assert browse(path).at_css("a[href='#{action}']")
      batch = [['first.txt', 'Notes'], ['second.txt', 'More']]
      fields = browser_fields(action).merge('batch' => batch, 'description' => ' Manual ')
      browse(action, fields, :origin => 'https://other.example.com', :status => 403)
      browse(action, fields, :status => 302, :location => path)
      browse(action, fields, :status => 409)
      assert_equal ['Guide', 1], [page.content.reload.text, page.content.version]
      files = page.attachments.reload.sort_by(&:id)
      assert_equal batch, files.map {|file| [file.filename, File.binread(stored_path(file))]}
      files.each do |file|
        assert_equal [user.id, 'Manual'], [file.author_id, file.description]
        assert_equal File.binread(stored_path(file)), browse("/attachments/download/#{file.id}", :raw => true)
      end
      @browser_modes['WIKI_ADMIN_MODE'] = 'manage'
      remove = "#{path}/delete"
      browse(remove, browser_fields(remove).merge('confirm' => '1'), :status => 302)
      files.each {|file| assert_not File.exist?(stored_path(file))}
    end
  end

  test 'direct browser Wiki binds staged uploads and checks file access before removing pages' do
    skip 'Requires a bound test directory' unless ENV['REDMINE_SERVER_TEST_FILES']

    @browser_files = ENV.fetch('REDMINE_SERVER_TEST_FILES')
    with_project_browser('WIKI_MODE' => 'edit+files', 'WIKI_ADMIN_MODE' => 'manage') do |user, project, base|
      path = "#{base}/wiki/Manual"
      page = project.wiki.pages.create!(:title => 'Manual', :content => WikiContent.new(:text => 'Guide', :author => user))
      form = browse("#{path}/edit").at_css('#wiki_form')
      url = "#{path}/uploads?filename=notes.txt"
      browse(url, 'Notes', :csrf => form['data-save-token'], :status => 403)
      result = browse(url, 'Notes', :csrf => form['data-upload-token'], :status => 201, :raw => true)
      upload = JSON.parse(result).fetch('upload')
      file = Attachment.find(upload['id'])
      assert_nil file.container
      attrs = {:page_id => page.id, :version => 1, :text => 'Attached', :uploads => [{:token => upload['token']}]}
      browse("#{path}/edit", {:wiki_page => attrs}, :csrf => form['data-save-token'], :status => 204)
      assert_equal page, file.reload.container
      link = "/attachments/download/#{file.id}"
      assert_equal 'Notes', browse(link, :raw => true)
      assert_includes browse(path).text, 'notes.txt'
      @browser_modes['WIKI_MODE'] = 'edit'
      remove = "#{path}/delete"
      assert_includes browse(remove).text, 'Enable Wiki file editing'
      assert File.exist?(stored_path(file))
      @browser_modes['WIKI_MODE'] = 'edit+files'
      browse(remove, browser_fields(remove).merge('confirm' => '1'), :status => 302)
      assert_not File.exist?(stored_path(file))
      assert_not Attachment.exists?(file.id)
    end
  end

  test 'direct Wiki API writes enforce scope, version checks and separate action grants' do
    skip 'Requires the dedicated writer' unless ENV['REDMINE_SERVER_TEST_WRITER']

    https!
    user = User.generate!(:language => 'en', :admin => true)
    project = Project.generate!(:enabled_module_names => %w[wiki])
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    app = Doorkeeper::Application.create!(
      :name => 'Wiki reader', :redirect_uri => 'http://localhost/callback', :scopes => 'view_project'
    )
    token = Doorkeeper::AccessToken.create!(
      :application_id => app.id, :resource_owner_id => user.id, :scopes => 'view_project', :expires_in => 7200
    )
    @selection_modes = %w[WIKI WIKI_WRITE]
    path = "/projects/#{project.id}/wiki/Handbook"
    create = {:wiki_page => {:text => 'First version'}}
    with_settings(:notified_events => [], :webhooks_enabled => '0') do
      denied = native(["#{path}.json"], {'Authorization' => "Bearer #{token.plaintext_token}"}, :method => 'PUT', :payload => create)
      assert_equal 403, denied.first['status']
      assert_empty project.wiki.pages
      assert_save 201, 'PUT', "#{path}.json", create
      page = project.wiki.pages.reload.sole
      assert_save 204, 'PATCH', "#{path}.json", :wiki_page => {:text => 'Next version', :version => 1}
      assert_save 409, 'PUT', "#{path}.json", :wiki_page => {:text => 'Lost update', :version => 1}
      assert_save 200, 'GET', "#{path}/history.json"
      assert_save 200, 'GET', "#{path}/2/annotate.xml"
      assert_save 200, 'GET', "#{path}/edit.json"
      assert_save 405, 'DELETE', "#{path}/2.json"
      @selection_modes << 'WIKI_ACTION'
      assert_save 302, 'POST', "#{path}/protect", 'protected' => '1'
      assert page.reload.protected?
      assert_save 302, 'DELETE', "#{path}/2.json"
      assert_equal 'First version', page.content.reload.text
      assert_save 204, 'DELETE', "#{path}.json"
      assert_not WikiPage.exists?(page.id)
    end
  ensure
    https!(false)
    token&.destroy!
    app&.destroy!
    project&.reload&.destroy!
    user&.destroy!
  end

  test 'direct Wiki notifications and webhooks follow committed changes and current visibility' do
    skip 'Requires a separate worker' unless ENV['REDMINE_SERVER_TEST_WORKER']

    https!
    user = User.generate!(:language => 'en', :admin => true)
    reader = User.generate!(:language => 'en', :mail_notification => 'all')
    project = Project.generate!(:enabled_module_names => %w[wiki], :is_public => false)
    role = Role.generate!(:permissions => [:view_wiki_pages, :use_webhooks])
    User.add_to_project(reader, project, role)
    hook = Webhook.new(:user => reader, :events => %w[wiki_page.created wiki_page.updated],
                       :active => true, :url => 'https://receiver.example/wiki')
    hook.save!(:validate => false)
    hook.projects << project
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    @selection_modes = %w[WIKI WIKI_WRITE]
    path = "/projects/#{project.identifier}/wiki/Handbook.json"
    data = {:wiki_page => {:text => 'Draft'}}
    with_settings(:notified_events => %w[wiki_content_added wiki_content_updated],
                  :protocol => 'https', :host_name => 'redmine.example', :webhooks_enabled => '1') do
      failure = native([path], @headers, :fail_event => true, :method => 'PUT', :payload => data)
      assert_equal 503, failure.first['status']
      assert_empty project.wiki.pages.reload
      assert_equal 0, queued('python_wiki_notifications', 'project_id', project.id, reader.id)
      assert_save 201, 'PUT', path, data
      assert_equal 1, queued('python_wiki_notifications', 'project_id', project.id, reader.id)
      assert_equal 1, queued('python_webhook_deliveries', 'webhook_id', hook.id, reader.id)
      assert_equal [true, 'sent', 1, 1], native([], {}, :method => 'WIKI_EVENTS')
      assert_save 204, 'PATCH', path, :wiki_page => {:text => 'Private', :version => 1}
      assert_equal 1, queued('python_wiki_notifications', 'project_id', project.id, reader.id)
      assert_equal 1, queued('python_webhook_deliveries', 'webhook_id', hook.id, reader.id)
      project.members.find_by!(:user_id => reader.id).destroy!
      assert_equal [false, 'skipped', 0, 0], native([], {}, :method => 'WIKI_EVENTS')
      assert_equal 0, queued('python_wiki_notifications', 'project_id', project.id, reader.id)
      assert_equal 0, queued('python_webhook_deliveries', 'webhook_id', hook.id, reader.id)
    end
  ensure
    https!(false)
    hook&.destroy!
    project&.reload&.destroy!
    role&.destroy!
    reader&.destroy!
    user&.destroy!
  end

  test 'direct browser attachment forms preserve shared data and enforce revisions across containers' do
    with_file_browser do |_user, project, path|
      version = Version.generate!(:project => project)
      @browser_modes['ATTACHMENT_MODE'] = 'edit+delete'
      data = "Same contents #{project.id}"
      fields = browser_fields("#{path}/new", path).merge('upload' => ['files[]', 'notes.txt', data])
      browse(path, fields, :status => 302)
      browse(path, fields.merge('version_id' => version.id.to_s), :status => 302)
      first = project.attachments.reload.sole
      second = version.attachments.reload.sole
      disk = stored_path(first)
      assert_equal disk, stored_path(second)
      group = "/attachments/projects/#{project.id}"
      edit = "#{group}/edit"
      release = "/attachments/versions/#{version.id}/edit"
      list = browse(path)
      assert list.at_css("a[href='#{edit}']")
      assert list.at_css("a[href='#{release}']")
      action = "/attachments/#{first.id}"
      assert browse(edit).at_css("a[href='#{action}']")
      assert_equal data, browse(action).at_css('pre code').text
      assert_equal 0, first.reload.downloads
      remove = browser_fields(edit, action).merge('confirm' => '1')
      attrs = browser_fields(edit, group).merge("attachments[#{first.id}][filename]" => 'manual.txt',
                                                "attachments[#{first.id}][description]" => 'Review <draft>')
      browse(group, attrs.except('authenticity_token'), :status => 403)
      browse(group, attrs, :status => 302, :location => edit)
      browse(group, attrs, :status => 409)
      browse(action, remove, :status => 409)
      assert_equal 'manual.txt', first.reload.filename
      assert_equal 'Review <draft>', first.description
      assert_equal 'notes.txt', second.reload.filename
      assert_equal({'manual.txt' => data}, JSON.parse(browse("#{group}/download", :raw => true)))
      remove = browser_fields(edit, action).merge('confirm' => '1')
      @browser_modes['PROJECT_FILE_MODE'] = 'read'
      @browser_modes['ATTACHMENT_MODE'] = 'read'
      assert_nil browse(edit).at_css("form[action='#{group}']")
      browse(action, remove, :status => 403)
      @browser_modes['PROJECT_FILE_MODE'] = 'edit'
      @browser_modes['ATTACHMENT_MODE'] = 'edit+delete'
      browse(action, remove, :status => 302, :location => "/projects/#{project.id}/files")
      assert_not Attachment.exists?(first.id)
      assert_equal data, File.binread(disk)
      action = "/attachments/#{second.id}"
      browse(action, browser_fields(release, action).merge('confirm' => '1'), :status => 302)
      assert_not Attachment.exists?(second.id)
      assert_not File.exist?(disk)
    end
  end

  test 'direct browser project files share storage with release files and count downloads in read mode' do
    with_file_browser do |user, project, path|
      version = Version.generate!(:project => project)
      release = "/versions/#{version.id}"
      assert browse(release).at_css("a[href='/projects/#{project.id}/files/new?version_id=#{version.id}']")
      content = "Release notes #{project.id}"
      fields = browser_fields("#{path}/new", path)
      upload = fields.merge('upload' => ['files[]', 'guide.txt', content], 'description' => 'Stable <release>')
      browse(path, upload, :status => 302, :location => path)
      first = project.attachments.reload.sole
      assert_equal user, first.author
      assert_equal 'Stable <release>', first.description
      browse(path, fields.merge('version_id' => version.id.to_s, 'upload' => ['files[]', 'release.txt', content]),
             :status => 302, :location => path)
      second = version.attachments.reload.sole
      assert_equal stored_path(first), stored_path(second)
      assert_equal content, File.binread(stored_path(first))
      assert_includes browse(release).text, 'release.txt'
      remove = "#{path}/#{first.id}/delete"
      delete = browser_fields(path, remove).merge('confirm' => '1')
      @browser_modes['PROJECT_FILE_MODE'] = 'read'
      list = browse("#{path}?sort=size:desc")
      assert_equal %w[guide.txt release.txt], list.css('article.file h3').map(&:text)
      assert_includes list.text, 'Stable <release>'
      assert_nil list.at_css("a[href='#{path}/new']")
      assert_nil list.at_css("form[action='#{remove}']")
      browse("#{path}/new", :status => 403)
      browse(path, upload, :status => 403)
      browse(remove, delete, :status => 403)
      browse('/attachments/download/4', :status => 403)
      list.css('article.file a[download]').each do |link|
        assert_equal content, browse(link['href'], :raw => true)
      end
      assert_equal [1, 1], [first.reload.downloads, second.reload.downloads]
      @browser_modes['PROJECT_FILE_MODE'] = 'edit'
      browse(remove, delete.merge('authenticity_token' => fields['authenticity_token']), :status => 403)
      browse(remove, delete, :status => 302, :location => path)
      assert_not Attachment.exists?(first.id)
      assert_equal content, File.binread(stored_path(second))
      remove = "#{path}/#{second.id}/delete"
      delete = browser_fields(path, remove).merge('confirm' => '1')
      second.update_column(:description, 'Changed after rendering')
      browse(remove, delete, :status => 409)
      assert File.exist?(stored_path(second))
      browse(remove, browser_fields(path, remove).merge('confirm' => '1'), :status => 302)
      assert_not Attachment.exists?(second.id)
      assert_not File.exist?(stored_path(second))
    end
  end

  test 'direct browser project files recheck versions, privileges, storage and upload tokens' do
    role = nil
    with_file_browser do |user, project, path|
      data = {'upload' => ['files[]', 'release.txt', "Release #{project.id}"]}
      stale = browser_fields("#{path}/new", path)
      version = Version.generate!(:project => project)
      browse(path, stale.merge(data), :status => 409)
      fields = browser_fields("#{path}/new?version_id=#{version.id}", path).merge(data)
      browse(path, fields.merge('version_id' => (version.id + 1).to_s), :status => 400)
      browse(path, fields.except('authenticity_token'), :status => 403)
      browse(path, fields, :origin => 'https://other.example', :status => 403)
      with_busy_writer {browse(path, fields, :status => 503)}
      Dir.mktmpdir do |unbound|
        @browser_files = unbound
        browse(path, fields, :status => 503)
      end
      @browser_files = ENV.fetch('REDMINE_SERVER_TEST_FILES')
      role = Role.generate!(:permissions => [:view_files])
      User.add_to_project(user, project, role)
      user.update_column(:admin, false)
      assert_nil browse(path).at_css("a[href='#{path}/new']")
      browse(path, fields, :status => 403)
      project.disable_module!(:files)
      browse(path, :status => 403)
      assert_not Attachment.exists?(:author => user)
    end
  ensure
    role&.destroy!
  end

  test 'direct browser project files roll back all blobs on notice failure and queue one notice on retry' do
    reader = role = nil
    with_file_browser do |_user, project, path|
      reader = User.generate!(:language => 'en', :mail_notification => 'all')
      role = Role.generate!(:permissions => [:view_files])
      User.add_to_project(reader, project, role)
      with_settings(:notified_events => ['file_added'], :protocol => 'https', :host_name => 'redmine.example') do
        data = browser_fields("#{path}/new", path).merge(
          'batch' => [['z.txt', "Last #{project.id}"], ['a.txt', "First #{project.id}"]]
        )
        files = -> {Dir.glob(File.join(@browser_files, '**', '*')).select {|file| File.file?(file)}}
        before = files.call
        result = native([path], {'Cookie' => @browser_cookie, 'Origin' => 'https://www.example.com'},
                        :method => 'BROWSER', :payload => data, :fail_event => true)
        assert_equal 503, result['status']
        assert_equal before, files.call
        assert_empty project.attachments.reload
        assert_equal 0, queued('python_file_notifications', 'project_id', project.id, reader.id)
        browse(path, data, :status => 302)
        assert_equal %w[a.txt z.txt], browse(path).css('article.file h3').map(&:text)
        assert_equal 1, queued('python_file_notifications', 'project_id', project.id, reader.id)
        assert_equal ['disabled'], native([], {}, :method => 'FILE_MAIL')
        assert_equal 1, queued('python_file_notifications', 'project_id', project.id, reader.id)
        with_settings(:rest_api_enabled => '1') do
          assert_equal [true], native([], {}, :method => 'FILE_MAIL')
        end
        assert_equal 0, queued('python_file_notifications', 'project_id', project.id, reader.id)
        project.attachments.reload.each do |file|
          remove = "#{path}/#{file.id}/delete"
          browse(remove, browser_fields(path, remove).merge('confirm' => '1'), :status => 302)
        end
        assert_equal before, files.call
      end
    end
  ensure
    reader&.destroy!
    role&.destroy!
  end

  test 'direct project file forms use header credentials independently of browser sessions' do
    enable_files
    user = User.generate!(:language => 'en', :admin => true)
    project = Project.generate!(:enabled_module_names => %w[files])
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    app = Doorkeeper::Application.create!(
      :name => 'File viewer', :redirect_uri => 'http://localhost/callback', :scopes => 'view_project'
    )
    token = Doorkeeper::AccessToken.create!(
      :application_id => app.id, :resource_owner_id => user.id, :scopes => 'view_project', :expires_in => 7200
    )
    path = "/projects/#{project.identifier}/files"
    assert_equal 403, native([path], {'Authorization' => "Bearer #{token.plaintext_token}"}).first['status']
    data = {'revision' => form_revision("#{path}/new"), 'upload' => ['files[]', 'notes.txt', "Notes #{project.id}"]}
    assert_save 302, 'POST', path, data
    file = project.attachments.reload.sole
    assert_equal "Notes #{project.id}", File.binread(stored_path(file))
    assert_save 302, 'POST', "#{path}/#{file.id}/delete", 'confirm' => '1', 'revision' => form_revision(path)
    assert_not File.exist?(stored_path(file))
  ensure
    https!(false)
    token&.destroy!
    app&.destroy!
    project&.reload&.destroy!
    user&.destroy!
  end

  test 'direct browser projects keep read-only tabs separate from edits' do
    modes = {'PROJECT_SETTINGS_MODE' => 'read', 'MEMBERSHIP_MODE' => 'read', 'ROADMAP_MODE' => 'read'}
    with_project_browser(modes) do |user, project, base|
      token = Token.find_by!(:user => user, :action => 'session')
      token.update_columns(:created_on => 3.minutes.ago, :updated_on => 2.minutes.ago)
      before = token.updated_on
      assert_includes browse('/projects?query_id=11').text, 'Projects as list'
      assert_operator token.reload.updated_on, :>, before
      overview = browse(base)
      %w[settings settings/members settings/versions settings/categories roadmap].each do |suffix|
        assert overview.at_css("a[href='#{base}/#{suffix}']"), suffix
      end
      %w[info issues members versions categories].each do |tab|
        page = browse("#{base}/settings?tab=#{tab}")
        assert_nil page.at_css("form[method='post'][action='#{base}']"), tab
      end
      browse('/projects/new', :status => 403)
      browse("#{base}/memberships/new", :status => 403)
      browse("#{base}/versions/new", :status => 403)
      browse("#{base}/bookmark", {'revision' => 'old'}, :status => 403)
      browse(base, {'_method' => 'patch', 'project[name]' => 'Denied'}, :status => 403)
      assert_not_equal 'Denied', project.reload.name
      token.destroy!
      browse(base, :status => 302, :location => '/login')
    end
  end

  test 'direct browser projects filter private data, export and persist preferences' do
    with_project_browser('PROJECT_MODE' => 'read+preferences') do |user, project, base|
      project.update_column(:is_public, false)
      user.update_column(:admin, false)
      assert_not_includes browse('/projects').text, project.name
      assert_not_includes browse('/projects.csv', :raw => true), project.name
      browse(base, :status => 403)
      User.add_to_project(user, project, Role.find(1))
      assert_includes browse('/projects?is_public=0&display_type=list&c[]=name&c[]=last_activity_date').text, project.name
      assert_includes browse('/projects.atom', :raw => true), project.name
      assert_includes browse("/projects/#{project.id}").text, project.name
      bookmark = "#{base}/bookmark"
      fields = browser_fields(base, bookmark)
      browse(bookmark, fields, :origin => 'https://other.example.org', :status => 403)
      browse(bookmark, fields, :status => 302, :location => base)
      assert_equal project.id.to_s, user.pref.reload[:bookmarked_project_ids]
      browse(bookmark, fields, :status => 409)
      assert_includes browse('/projects?id=bookmarks').text, project.name
      activity = "#{base}/activity"
      data = browser_fields(activity).merge('show_issues' => '1')
      browse(activity, data, :status => 302)
      assert_equal ['issues'], user.pref.reload.activity_scope
      browse(bookmark, browser_fields(base, bookmark, 'delete'), :status => 302)
      assert_not_includes browse('/projects?id=bookmarks').text, project.name
      project.members.find_by!(:user_id => user.id).destroy!
      browse(activity, :status => 403)
    end
  end

  test 'direct browser projects show scoped activity with issue, journal, time and Wiki events' do
    with_project_browser('ISSUE_MODE' => 'read') do |user, project, base|
      issue = Issue.generate!(:project => project, :tracker_id => 1, :subject => 'Project activity')
      note = Journal.create!(:journalized => issue, :user => user, :notes => 'Status change')
      note.details.create!(:property => 'attr', :prop_key => 'status_id', :value => issue.status_id.to_s)
      TimeEntry.create!(:project => project, :user => user, :author => user, :issue => issue, :hours => 2,
                        :activity_id => 9, :spent_on => Date.today, :comments => 'Work recorded')
      page = project.wiki.pages.create!(:title => 'Planning', :content => WikiContent.new(:text => 'Plan', :author => user))
      assert page.content.versions.exists?
      activity = "#{base}/activity"
      filters = '?show_issues=1&show_time_entries=1&show_wiki_edits=1'
      labels = ['Project activity', 'Status change', 'Work recorded', 'Planning']
      [browse(activity + filters).text, browse("#{activity}.atom#{filters}", :raw => true)].each do |body|
        labels.each {|label| assert_includes body, label}
      end
      assert_includes browse('/activity').text, issue.subject
      assert_includes browse(base).text, 'Spent time'
      assert_includes browse('/projects?display_type=list&c[]=name&c[]=last_activity_date').text, project.name
    end
  end

  test 'direct browser projects create children and require live settings permissions' do
    with_project_browser('PROJECT_MODE' => 'read+create', 'PROJECT_SETTINGS_MODE' => 'edit') do |user, project, _base|
      path = '/projects'
      new_child = "#{path}/new?parent_id=#{project.id}"
      data = browser_fields(new_child, path).merge(
        'project[identifier]' => 'session-child', 'project[name]' => 'Session child', 'project[is_public]' => '0',
        'project[parent_id]' => project.id.to_s, 'project[enabled_module_names][]' => %w[issue_tracking wiki]
      )
      browse(path, data.except('authenticity_token'), :status => 403)
      browse(path, data.merge('project[name]' => ''), :status => 422)
      assert_not Project.exists?(:identifier => 'session-child')
      child_path = "#{path}/session-child"
      browse(path, data, :status => 302, :location => "#{child_path}/settings")
      child = Project.find_by!(:identifier => 'session-child')
      assert_equal project, child.parent
      assert_not child.is_public?
      assert_equal %w[issue_tracking wiki], child.enabled_module_names.sort
      assert child.wiki
      settings = "#{child_path}/settings"
      form = browser_fields("#{settings}?tab=info", child_path).merge('tab' => 'info', 'project[description]' => 'Changed')
      with_busy_writer {browse(child_path, form, :status => 503)}
      browse(child_path, form, :status => 302)
      browse(child_path, form, :status => 409)
      assert_equal 'Changed', child.reload.description
      trackers = browser_fields("#{settings}/issues", child_path).merge('tab' => 'issues', 'project[tracker_ids][]' => %w[1 2])
      browse(child_path, trackers, :status => 302)
      assert_equal [1, 2], child.reload.tracker_ids.sort
      current = browser_fields(settings, child_path).merge('tab' => 'info', 'project[description]' => 'Denied')
      user.update_column(:admin, false)
      browse(child_path, current, :status => 403)
      assert_equal 'Changed', child.reload.description
    ensure
      child&.reload&.destroy!
    end
  end

  test 'direct browser project deletion reviews and schedules before the local worker runs' do
    skip 'Requires a separate project worker' unless ENV['REDMINE_SERVER_TEST_WORKER']

    with_browser_user do |user, password|
      with_settings(:rest_api_enabled => '0', :notified_events => [], :webhooks_enabled => '0') do
        user.update_column(:admin, true)
        project = Project.generate!
        parent = Project.generate!
        child = Project.generate_with_parent!(parent)
        @browser_modes = {'PROJECT_MODE' => 'read', 'PROJECT_ADMIN_MODE' => 'edit', 'PROJECT_DELETE_MODE' => 'schedule'}
        browser_login(user, password)
        path = "/projects/#{project.identifier}/destroy"
        form = browser_fields(path).merge('sudo_password' => password, 'confirm' => project.identifier)
        browse(path, form.except('authenticity_token'), :status => 403)
        browse(path, form.merge('sudo_password' => 'wrong'), :status => 403)
        assert project.reload.active?
        browse(path, form, :status => 302, :location => '/admin/projects')
        assert_equal 10, project.reload.status

        bulk = '/projects/bulk_destroy'
        review = browser_fields('/admin/projects', bulk).merge('ids[]' => [parent.id, child.id])
        page = browse(bulk, review)
        assert_includes page.text, child.name
        fields = page.css('form input[type=hidden]').to_h {|input| [input['name'], input['value']]}
        assert_equal parent.id.to_s, fields['ids[]']
        data = fields.merge('confirm' => 'Yes', 'sudo_password' => password)
        browse(bulk, data.merge('authenticity_token' => review['authenticity_token']), :status => 403)
        browse(bulk, data, :status => 302, :location => '/admin/projects')
        assert_equal [10, 10], [parent.reload.status, child.reload.status]
        user.update_column(:admin, false)
        assert_equal ['denied'], native([], {}, :method => 'PROJECT_LOCAL_JOB')
        user.update_column(:admin, true)
        2.times {assert_equal ['completed'], native([], {}, :method => 'PROJECT_LOCAL_JOB')}
        assert_not Project.exists?(:id => [project.id, parent.id, child.id])
        assert_equal [true, true, false, 2], native([], {}, :method => 'PROJECT_LOCAL_MAIL')
      ensure
        [child, parent, project].compact.each {|row| Project.find_by(:id => row.id)&.destroy!}
      end
    end
  end

  test 'direct browser projects apply status changes to the reviewed tree' do
    with_project_browser('PROJECT_ADMIN_MODE' => 'read') do |user, project, base|
      child = Project.generate_with_parent!(project)
      list = '/admin/projects?set_filter=1&f%5B%5D='
      close = "#{base}/close"
      assert browse('/projects').at_css("a[href='/admin/projects']")
      assert_nil browse(list).at_css("form[action='#{close}']")
      @browser_modes['PROJECT_ADMIN_MODE'] = 'edit'
      form = browser_fields(base, close)
      browse(close, form, :origin => 'https://other.example.com', :status => 403)
      browse("#{base}/archive", form, :status => 403)
      child.update_column(:name, 'Changed child')
      browse(close, form, :status => 409)
      assert child.reload.active?
      %w[close reopen archive unarchive].zip([[5, 5], [1, 1], [9, 9], [1, 9]]).each do |action, expected|
        target = "#{base}/#{action}"
        back = %w[close reopen].include?(action) ? base : list
        data = browser_fields(back, target)
        browse(target, data, :status => 302, :location => back)
        assert_equal expected, [project.reload.status, child.reload.status]
        browse(target, data, :status => 409)
      end
      form = browser_fields(base, close)
      user.update_column(:admin, false)
      browse(list, :status => 403)
      browse(close, form, :status => 403)
      assert project.reload.active?
    ensure
      child&.reload&.destroy!
    end
  end

  test 'direct browser projects copy selected Wiki pages with a fresh administrator session' do
    modes = {'PROJECT_MODE' => 'read+create', 'PROJECT_ADMIN_MODE' => 'edit'}
    with_project_browser(modes) do |user, project, base|
      path = "#{base}/copy"
      assert browse('/admin/projects').at_css("a[href='#{path}']")
      attrs = {'project[name]' => 'Session copy', 'project[identifier]' => 'session-copy', 'only[]' => %w[wiki]}
      form = browser_fields(path).merge(attrs)
      browse(path, form.except('authenticity_token'), :status => 403)
      project.wiki.pages.create!(:title => 'Manual', :content => WikiContent.new(:text => 'Start', :author => user))
      browse(path, form, :status => 409)
      assert_not Project.exists?(:identifier => 'session-copy')
      data = browser_fields(path).merge(attrs)
      with_busy_writer {browse(path, data, :status => 503)}
      browse(path, data, :status => 302, :location => '/admin/projects')
      copy = Project.find_by!(:identifier => 'session-copy')
      assert_equal 'Start', copy.wiki.pages.sole.content.text
      assert_not_equal project.wiki.id, copy.wiki.id
      data = browser_fields(path).merge(attrs)
      user.update_column(:admin, false)
      browse(path, data, :status => 403)
    ensure
      copy&.reload&.destroy!
    end
  end

  test 'direct browser projects update memberships and propagate role changes' do
    with_project_browser('MEMBERSHIP_MODE' => 'edit') do |_user, project, base|
      child = Project.generate_with_parent!(project, :inherit_members => true)
      path = "#{base}/memberships"
      browse("#{base}/settings?tab=members")
      form = browser_fields("#{path}/new", path).merge('membership[user_ids][]' => ['2'], 'membership[role_ids][]' => ['2'])
      browse(path, form, :status => 302)
      member = project.members.find_by!(:user_id => 2)
      url = "/memberships/#{member.id}"
      assert_includes browse("#{path}.csv", :raw => true), User.find(2).lastname
      edit = browser_fields("#{url}/edit", url, 'put').merge('membership[role_ids][]' => %w[2 3])
      browse(url, edit, :status => 302)
      browse(url, edit, :status => 409)
      assert_equal [2, 3], child.members.find_by!(:user_id => 2).role_ids.sort
      remove = browser_fields("#{url}/edit", url, 'delete').merge('confirm' => '1')
      browse(url, remove, :status => 302)
      assert_not Member.exists?(:project_id => [project.id, child.id], :user_id => 2)
    ensure
      child&.reload&.destroy!
    end
  end

  test 'direct browser release time links retain issue filters across reports and exports' do
    with_project_browser('ROADMAP_MODE' => 'read', 'ISSUE_MODE' => 'read', 'TIME_MODE' => 'read') do |user, project|
      release = Version.generate!(:project => project)
      parent = Issue.generate!(:project => project)
      issue = Issue.generate!(:project => project, :fixed_version => release, :estimated_hours => 3, :parent => parent)
      entry = TimeEntry.generate!(:user => user, :issue => issue, :hours => 1.75)
      TimeEntry.generate!(:user => user, :issue => parent, :hours => 2)
      page = browse("/versions/#{release.id}")
      link = page.at_css("a[href^='/time_entries?']")
      assert_equal '1.75 h spent', link.text
      listing = browse(link['href'])
      assert_equal ["time-entry-#{entry.id}"], listing.css('tr.time-entry').pluck('id')
      assert_equal [release.id.to_s], listing.css('input[name="issue.fixed_version_id"]').pluck('value')
      filter = "issue.fixed_version_id=#{release.id}&issue.parent_id=~#{parent.id}"
      report = browse("/time_entries/report?criteria[]=issue&#{filter}")
      assert_equal [release.id.to_s], report.css('input[name="issue.fixed_version_id"]').pluck('value')
      assert_includes browse("/time_entries/report.csv?criteria[]=issue&#{filter}&encoding=UTF-8").text, '1.75'
      assert_equal 2, browse("/time_entries.csv?#{filter}&encoding=UTF-8").text.lines.size
      assert_equal 1, browse("/time_entries.atom?#{filter}").css('entry').size
      estimate = page.at_css("a[href*='estimated_remaining_hours']")
      assert_equal ["/issues/#{issue.id}"], browse(estimate['href']).css('a.subject').pluck('href')
    end
  end

  test 'direct browser draft watchers search members and recheck membership on create and copy' do
    team = []
    role = Role.generate!(:permissions => [:view_issues])
    with_issue_browser('ISSUE_WRITE_MODE' => 'create') do |_user, project, base|
      22.times do |index|
        team << User.generate!(:firstname => 'Member', :lastname => "Draft#{index}")
        User.add_to_project(team.last, project, role)
      end
      member = team.last
      form = browse("#{base}/new?watcher_q=Member&watcher_page=2")
      assert_includes form.at_css('fieldset:has(#watcher-search)').text, member.name
      attrs = {:subject => 'Selected draft member', :tracker_id => 1, :watcher_user_ids => [member.id]}
      browse(base, {:issue => attrs}, :status => 201, :csrf => issue_editor_token(form))
      source = project.issues.find_by!(:subject => attrs[:subject])
      assert source.watched_by?(member)

      path = "#{base}/#{source.id}/copy"
      form = browse("#{path}?watcher_q=Member+Draft0")
      assert_includes form.css('input[checked]').pluck('value'), member.id.to_s
      assert_includes form.css('input[type="checkbox"]').pluck('value'), team.first.id.to_s
      attrs = {:subject => 'Copied draft', :lock_version => source.lock_version, :watcher_user_ids => [team.first.id]}
      data = {:issue => attrs, :copy_from => source.id}
      browse(base, data, :status => 201, :csrf => issue_editor_token(form))
      copy = project.issues.find_by!(:subject => attrs[:subject])
      assert copy.watched_by?(team.first)
      assert_not copy.watched_by?(member)

      form = browse("#{base}/new?watcher_q=Draft0")
      project.members.find_by!(:user_id => team.first.id).destroy!
      attrs = {:subject => 'Revoked membership', :watcher_user_ids => [team.first.id]}
      browse(base, {:issue => attrs}, :status => 403, :csrf => issue_editor_token(form))
      assert_not project.issues.exists?(:subject => attrs[:subject])
    end
  ensure
    team.each(&:destroy!)
    role&.destroy!
  end

  test 'direct browser roadmap matches Rails release progress and creates a version issue' do
    modes = {'ROADMAP_MODE' => 'read', 'ISSUE_MODE' => 'read', 'ISSUE_WRITE_MODE' => 'create'}
    with_project_browser(modes) do |user, project, base|
      release = Version.generate!(:project => project, :name => 'Test release')
      planned = Issue.generate!(:project => project, :fixed_version => release, :estimated_hours => 1, :status_id => 1)
      done = Issue.generate!(:project => project, :fixed_version => release, :estimated_hours => 3, :status_id => 5)
      report = browse("/versions/#{release.id}")
      User.current = user
      visible = release.visible_fixed_issues
      assert_includes report.text, "#{visible.completed_percent.round}% complete"
      assert_includes report.text, "#{visible.closed_percent.round}% closed by weight"
      summary = browse("#{base}/roadmap").at_css("#version-#{release.id}")
      counts = summary.css('.counts a').index_by(&:text)
      assert_equal ['2 total', '1 open', '1 closed'], counts.keys
      {'1 open' => planned, '1 closed' => done}.each do |label, issue|
        page = browse(counts[label]['href'])
        assert_equal ["/issues/#{issue.id}"], page.css('a.subject').pluck('href')
      end
      group = report.at_css('.by-project a')
      assert_equal 2, browse(group['href']).css('a.subject').size
      link = report.at_css("a[href*='/issues/new?']")['href']
      form = browse(link)
      target = form.at_css('#issue_fixed_version_id option[selected]')['value']
      assert_equal release.id.to_s, target
      attrs = {:subject => 'New release work', :tracker_id => 1, :fixed_version_id => target}
      browse("/projects/#{project.id}/issues", {:issue => attrs}, :status => 201, :csrf => issue_editor_token(form))
      assert_equal release.id, project.issues.find_by!(:subject => attrs[:subject]).fixed_version_id
      release.update!(:status => 'locked')
      assert_nil browse("/versions/#{release.id}").at_css("a[href*='/issues/new?']")
      browse(link, :status => 403)
    ensure
      User.current = nil
    end
  end

  test 'direct browser projects manage versions and categories from release pages' do
    with_project_browser('ROADMAP_MODE' => 'edit') do |_user, project, base|
      list = "#{base}/versions"
      data = browser_fields("#{list}/new", list).merge('version[name]' => 'Milestone')
      browse(list, data, :status => 302)
      version = project.versions.find_by!(:name => 'Milestone')
      path = "/versions/#{version.id}"
      assert_includes browse("#{base}/roadmap").text, version.name
      assert_includes browse(path).text, version.name
      edit = browser_fields("#{path}/edit", path, 'patch').merge('version[effective_date]' => '2000-01-01')
      browse(path, edit, :status => 302)
      browse(path, edit, :status => 409)
      close = "#{list}/close_completed"
      bulk = browser_fields("#{base}/settings?tab=versions", close).merge('confirm' => '1')
      browse(close, bulk, :status => 302)
      assert_equal 'closed', version.reload.status
      browse(path, browser_fields("#{path}/edit", path, 'delete').merge('confirm' => '1'), :status => 302)
      assert_not Version.exists?(version.id)
      categories = "#{base}/issue_categories"
      create = browser_fields("#{categories}/new", categories).merge('issue_category[name]' => 'Draft')
      browse(categories, create, :status => 302)
      category = project.issue_categories.find_by!(:name => 'Draft')
      item = "/issue_categories/#{category.id}"
      change = browser_fields("#{item}/edit", item, 'patch').merge('issue_category[name]' => 'Ready')
      browse(item, change, :status => 302)
      assert_equal 'Ready', category.reload.name
      browse(item, browser_fields("#{item}/edit", item, 'delete').merge('confirm' => '1'), :status => 302)
      assert_not IssueCategory.exists?(category.id)
    end
  end

  test 'direct browser issues restrict private history and recheck note access' do
    role = nil
    with_issue_browser('JOURNAL_MODE' => 'edit', 'REACTION_MODE' => 'edit', 'ISSUE_WRITE_MODE' => 'update') do |user, project, base|
      role = Role.generate!(:permissions => [:view_issues, :add_issue_notes], :issues_visibility => 'default')
      User.add_to_project(user, project, role)
      user.update_column(:admin, false)
      issue = Issue.generate!(:project => project, :tracker_id => 1, :subject => 'Public issue')
      hidden = Issue.generate!(:project => project, :tracker_id => 1, :is_private => true, :subject => 'Hidden issue')
      note = Journal.create!(:journalized => issue, :user => User.find(2), :notes => 'Private entry', :private_notes => true)
      detail = "/issues/#{issue.id}"
      path = "/journals/#{note.id}"
      change = note.details.create!(:property => 'attr', :prop_key => 'description', :old_value => 'Before', :value => 'After')
      diff = "#{path}/diff?detail_id=#{change.id}"
      quote = "#{detail}/quoted?journal_id=#{note.id}"
      assert_includes browse(base).text, issue.subject
      assert_not_includes browse("#{base}.csv").text, hidden.subject
      browse("/issues/#{hidden.id}", :status => 403)
      assert_not_includes browse(detail).text, note.notes
      browse(quote, :status => 404)
      browse(diff, :status => 404)
      role.add_permission!(:view_private_notes)
      role.add_permission!(:set_notes_private)
      role.add_permission!(:edit_issue_notes)
      assert_includes browse(detail).text, note.notes
      assert_includes browse(quote).text, note.notes
      assert_includes browse(diff).text, 'Before'
      reply = "#{detail}/quoted/reply?journal_id=#{note.id}"
      browse(reply, browser_fields(quote, reply).merge('notes' => 'Private reply'), :status => 302)
      assert issue.journals.find_by!(:notes => 'Private reply').private_notes?
      data = browser_fields("#{path}/edit", path).merge('journal[notes]' => 'Updated note', 'journal[private_notes]' => '0')
      browse(path, data, :status => 302)
      assert_not note.reload.private_notes?
      assert_equal 'Updated note', note.notes
      browse(path, data, :status => 409)
      reaction = "#{detail}/journals/#{note.id}/reaction"
      like = browser_fields(reaction)
      browse(reaction, like, :status => 302)
      assert Reaction.exists?(:reactable => note, :user => user)
      assert browse(detail).at_css("a[href='#{reaction}']")
      browse(reaction, like, :status => 409)
      browse(reaction, browser_fields(reaction), :status => 302)
      assert_not Reaction.exists?(:reactable => note, :user => user)
    end
  ensure
    role&.destroy!
  end

  test 'direct browser issues create, copy and update with inline time and session validation' do
    with_issue_browser('ISSUE_WRITE_MODE' => 'create+update') do |user, project, base|
      @browser_time = 'edit'
      page = browse("#{base}/new")
      save = issue_editor_token(page)
      attrs = {:issue => {:subject => 'Browser report', :tracker_id => 1}}
      browse(base, attrs, :status => 403, :csrf => issue_editor_token(page, 'preview'))
      browse(base, attrs, :status => 403, :csrf => save, :origin => 'https://other.example.net')
      browse("/issues/preview?project_id=#{project.id}", {:text => 'Preview'}, :csrf => issue_editor_token(page, 'preview'))
      token = Token.find_by!(:user => user, :action => 'session')
      token.update_columns(:created_on => 3.minutes.ago, :updated_on => 2.minutes.ago)
      before = token.updated_on
      browse(base, attrs, :status => 201, :csrf => save)
      assert_operator token.reload.updated_on, :>, before
      issue = project.issues.find_by!(:subject => 'Browser report')
      assert_equal user.id, issue.author_id
      edit = "/issues/#{issue.id}/edit"
      update = issue_editor_token(browse(edit))
      change = {:issue => {:subject => 'Work started', :lock_version => issue.lock_version},
                :time_entry => {:hours => '30m', :activity_id => '9'}}
      browse(edit, change.merge(:time_entry => {:hours => '-1'}), :status => 422, :csrf => update)
      assert_equal 'Browser report', issue.reload.subject
      browse(edit, change, :status => 204, :csrf => update)
      browse(edit, change, :status => 409, :csrf => update)
      assert_equal 'Work started', issue.reload.subject
      assert_equal [0.5], issue.time_entries.pluck(:hours)
      copy = browse("#{base}/#{issue.id}/copy")
      payload = {:copy_from => issue.id.to_s, :issue => {:subject => 'Copy', :lock_version => issue.lock_version}}
      browse(base, payload, :status => 201, :csrf => issue_editor_token(copy))
      assert project.issues.exists?(:subject => 'Copy')
      token.destroy!
      browse(edit, change, :status => 401, :csrf => update)
    end
  end

  test 'direct browser issues handle schedules, saved filters and sprint capacity' do
    modes = {'ISSUE_MODE' => 'read+schedule', 'GANTT_PREFERENCE_MODE' => 'edit', 'QUERY_MODE' => 'edit', 'AGILE_MODE' => 'edit'}
    with_issue_browser(modes) do |user, project, base|
      issue = Issue.generate!(:project => project, :tracker_id => 1, :status_id => 1, :subject => 'Planned delivery')
      browse("#{base}/report")
      browse("#{base}/calendar")
      gantt = "#{base}/gantt"
      defaults = browser_fields("#{gantt}?months=1&zoom=2", "#{gantt}/preferences")
      browse("#{gantt}/preferences", defaults, :status => 302)
      browse("#{gantt}/preferences", defaults, :status => 409)
      assert_includes browse(gantt).text, 'Saved defaults'
      query = browser_fields('/queries/new', '/queries').merge('query[name]' => 'Browser schedule', 'status_id' => '*')
      browse('/queries', query, :status => 302)
      saved = IssueQuery.find_by!(:user => user, :name => 'Browser schedule')
      assert_includes browse("#{base}?query_id=#{saved.id}").text, issue.subject
      path = "#{base}/sprints"
      fields = browser_fields("#{path}/new", path)
      fields['project_sprint[name]'] = 'Browser sprint'
      fields['project_sprint[starts_on]'] = '2027-01-01'
      fields['project_sprint[ends_on]'] = '2027-01-14'
      browse(path, fields, :status => 302)
      sprint = ProjectSprint.find_by!(:project => project)
      url = "#{path}/#{sprint.id}"
      changes = fields.merge(browser_fields("#{url}/edit", url)).merge('project_sprint[name]' => 'First sprint')
      browse(url, changes, :status => 302)
      assert_equal 'First sprint', sprint.reload.name
      start = "#{url}/start"
      browse(start, browser_fields(url, start), :status => 302)
      assert_equal 'active', sprint.reload.state
      assign = "#{base}/#{issue.id}/sprint"
      data = browser_fields("#{base}/backlog", assign).merge('project_sprint_id' => sprint.id.to_s)
      browse(assign, data, :status => 302)
      browse(assign, data, :status => 409)
      assert_equal sprint.id, IssueSprintAssignment.find_by!(:issue => issue).project_sprint_id
      limits = "#{base}/board/limits"
      limit = "#{limits}/1"
      capacity = browser_fields(limits, limit).merge('maximum_issues' => '2')
      browse(limit, capacity, :status => 302)
      browse(limit, capacity, :status => 409)
      board = browse("#{base}/board?sprint=#{sprint.id}")
      assert_includes board.text, 'Project WIP · 1 / 2'
      assert_includes board.text, issue.subject
    ensure
      saved&.destroy!
    end
  end

  test 'direct browser issues manage links and watchers and validate bulk selection and deletion' do
    modes = {'ISSUE_WRITE_MODE' => 'create+update', 'ISSUE_ACTIONS' => 'menu+watch+delete',
             'RELATION_MODE' => 'edit', 'WATCHER_MODE' => 'edit'}
    with_issue_browser(modes) do |user, project, _base|
      user.pref.auto_watch_on = []
      user.pref.save!
      first, second = Array.new(2) {Issue.generate!(:project => project, :tracker_id => 1)}
      relations = "/issues/#{first.id}/relations"
      data = browser_fields(relations).merge('relation[issue_to_id]' => second.id.to_s,
                                             'relation[relation_type]' => 'relates', 'relation[delay]' => '')
      browse(relations, data, :status => 302)
      relation = IssueRelation.find_by!(:issue_from => first, :issue_to => second)
      unlink = "/relations/#{relation.id}"
      browse(unlink, browser_fields(relations, unlink).merge('issue_id' => first.id.to_s), :status => 302)
      assert_not IssueRelation.exists?(relation.id)
      watchers = "/issues/#{first.id}/watchers"
      me = "#{watchers}/me"
      browse(me, browser_fields(watchers, me), :status => 302)
      browse(me, browser_fields(watchers, me), :status => 302)
      target = "object_type=issue&object_id=#{first.id}"
      subscription = "/watchers/watch?#{target}"
      browse(subscription, browser_fields(subscription), :status => 302)
      assert first.watched_by?(user)
      browse(subscription, browser_fields(subscription), :status => 302)
      assert_not first.reload.watched_by?(user)
      browse("/watchers/new?#{target}")
      ids = [first.id, second.id]
      selection = ids.to_query('ids')
      watch = '/issues/context_menu/watchers'
      fields = browser_fields("/issues/context_menu?#{selection}", watch).merge('ids[]' => ids, 'action' => 'watch')
      browse(watch, fields.merge('ids[]' => [first.id]), :status => 403)
      browse(watch, fields, :status => 302)
      assert_equal 2, Watcher.where(:watchable_type => 'Issue', :watchable_id => ids, :user => user).count
      edit = "/issues/bulk_edit?#{selection}"
      save = '/issues/bulk_update'
      changes = selection_fields(browse(edit)).merge(browser_fields(edit, save)).merge('notes' => 'Batch comment')
      with_busy_writer {browse(save, changes, :status => 503)}
      browse(save, changes, :status => 302)
      browse(save, changes, :status => 409)
      assert_equal 2, Journal.where(:journalized_type => 'Issue', :journalized_id => ids, :notes => 'Batch comment').count
      copy = "#{edit}&copy=1"
      copies = selection_fields(browse(copy)).merge(browser_fields(copy, save)).merge('copy' => '1')
      browse(save, copies, :status => 302)
      assert_equal 4, project.issues.count
      remove = '/issues/bulk_delete'
      confirm = browser_fields("#{remove}?#{selection}", remove).merge('ids[]' => ids, 'confirm' => '1', 'todo' => 'destroy')
      browse(remove, confirm, :status => 302)
      assert_not Issue.exists?(:id => ids)
      assert_equal 2, project.issues.count
    end
  end

  test 'direct browser issues bind staged uploads to the current writer and remove the last copy' do
    skip 'Requires a bound test directory' unless ENV['REDMINE_SERVER_TEST_FILES']

    @browser_files = ENV.fetch('REDMINE_SERVER_TEST_FILES')
    with_issue_browser('ISSUE_WRITE_MODE' => 'create+update', 'ISSUE_FILE_MODE' => 'read+write') do |user, project, base|
      page = browse("#{base}/new")
      path = "#{base}/uploads?filename=readme.txt"
      browse(path, 'File contents', :status => 403, :csrf => issue_editor_token(page))
      response = browse(path, 'File contents', :status => 201, :csrf => issue_editor_token(page, 'upload'), :raw => true)
      upload = JSON.parse(response).fetch('upload')
      file = Attachment.find(upload.fetch('id'))
      assert_equal user.id, file.author_id
      assert_nil file.container_id
      link = "/attachments/download/#{file.id}"
      assert_equal 'File contents', browse(link, :raw => true)
      attrs = {:subject => 'Attachment test', :tracker_id => 1, :uploads => [{:token => upload.fetch('token')}]}
      browse(base, {:issue => attrs}, :status => 201, :csrf => issue_editor_token(page))
      issue = project.issues.find_by!(:subject => 'Attachment test')
      assert_equal issue, file.reload.container
      detail = "/issues/#{issue.id}"
      assert browse(detail).at_css("a[href='#{link}/readme.txt']")
      @browser_modes['ISSUE_FILE_MODE'] = 'read'
      edit = "#{detail}/edit"
      removal = {:issue => {:lock_version => issue.lock_version, :deleted_attachment_ids => [file.id]}}
      browse(edit, removal, :status => 403, :csrf => issue_editor_token(browse(edit)))
      assert_equal 'File contents', browse(link, :raw => true)
      @browser_modes['ISSUE_FILE_MODE'] = 'read+write'
      browse(edit, removal, :status => 204, :csrf => issue_editor_token(browse(edit)))
      assert_not Attachment.exists?(file.id)
      assert_not File.exist?(File.join(@browser_files, file.disk_directory, file.disk_filename))
      browse(link, :status => 404)
    end
  end

  test 'direct issue pages match Rails history and offer private exports' do
    https!
    log_user('jsmith', 'jsmith')
    key = Token.create!(:user => User.find(2), :action => 'api')
    @headers = {'X-Redmine-API-Key' => key.value}
    Setting.text_formatting = 'none'
    targets = %w[/issues/1 /issues/1.html /issues/1.atom /issues/1.pdf]
    results = native(targets, @headers)
    results.each_with_index do |result, index|
      assert_equal 200, result['status'], targets[index]
      assert_equal 'private, no-store', result['cache']
    end
    assert_equal [200, 200], native([targets.first, targets[2]], @headers, :method => 'HEAD').pluck('status')
    get targets.first
    assert_response :success
    page = Nokogiri::HTML(results.first.fetch('listing'))
    assert_equal Issue.find(1).subject, page.at_css('h1').text
    assert_equal css_select('#history [id^="change-"]').pluck('id'), page.css('#history article').pluck('id')
    assert_not_empty page.css('#history article')
    assert_equal results.first['digest'], results[1]['digest']
    assert page.at_css('a[href="/issues/1.atom"]')
    assert page.at_css('a[href="/issues/1.pdf"]')
    assert_nil page.at_css('a[href$="/edit"], a[href$="/copy"], a[href$="/new"]')
    get targets[2]
    assert_response :success
    entries = [response.body, results[2].fetch('listing')].map do |body|
      Nokogiri::XML(body).remove_namespaces!.xpath('/feed/entry').map do |item|
        [item.at_xpath('title').text, item.at_xpath('author/name').text, URI.parse(item.at_xpath('link/@href').text).request_uri]
      end
    end
    assert_not_empty entries.first
    assert_equal entries.first, entries.last
    assert_equal 'application/pdf', results.last.fetch('media').split(';').first
    assert results.last.fetch('signature').start_with?('25504446')
    targets.each do |path|
      assert_save 400, 'GET', "#{path}?unexpected=yes"
    end
  ensure
    https!(false)
    key&.destroy!
  end

  test 'direct issue pages enforce private notes and subtask visibility' do
    https!
    Setting.text_formatting = 'none'
    project = Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1])
    role = Role.generate!(:permissions => [:view_issues], :issues_visibility => 'default')
    user = User.generate!(:language => 'en')
    User.add_to_project(user, project, role)
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    parent = Issue.generate!(:project => project, :tracker_id => 1, :subject => 'Project overview')
    child = Issue.generate!(:project => project, :parent_issue_id => parent.id, :subject => 'Visible work')
    hidden = Issue.generate!(:project => project, :parent_issue_id => parent.id, :subject => 'Hidden work', :is_private => true)
    note = Journal.create!(:journalized => parent, :user => User.find(2), :notes => 'Visible update')
    private_note = Journal.create!(:journalized => parent, :user => User.find(2), :notes => 'Restricted update',
                                   :private_notes => true)
    path = "/issues/#{parent.id}"
    targets = [path, "#{path}.atom", "#{path}.pdf"]
    html, atom, pdf = native(targets, @headers)
    assert_equal [200, 200, 200], [html['status'], atom['status'], pdf['status']]
    page = Nokogiri::HTML(html.fetch('listing'))
    assert page.at_css("a[href='/issues/#{child.id}']")
    assert page.at_css("#change-#{note.id}")
    assert_nil page.at_css("#change-#{private_note.id}")
    assert_not_includes page.text, hidden.subject
    [html, atom, pdf].each do |result|
      assert_includes result.fetch('listing'), note.notes
      assert_not_includes result.fetch('listing'), private_note.notes
    end
    ['', '.html', '.atom', '.pdf'].each do |suffix|
      assert_save 403, 'GET', "/issues/#{hidden.id}#{suffix}"
    end
    role.add_permission!(:view_private_notes)
    native(targets, @headers).each do |result|
      assert_includes result.fetch('listing'), private_note.notes
      assert_not_includes result.fetch('listing'), hidden.subject
    end
  ensure
    https!(false)
    project&.reload&.destroy!
    user&.destroy!
    role&.destroy!
  end

  test 'direct issue pages create subtasks and copy only current visible issues' do
    skip 'Requires the dedicated writer' unless ENV['REDMINE_SERVER_TEST_WRITER']

    https!
    @issue_forms = true
    Setting.notified_events = []
    Setting.webhooks_enabled = '0'
    Setting.text_formatting = 'none'
    Setting.link_copied_issue = 'ask'
    project = Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1])
    role = Role.generate!(:permissions => [:view_issues], :issues_visibility => 'default')
    user = User.generate!(:language => 'en')
    User.add_to_project(user, project, role)
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    base = "/projects/#{project.id}/issues"
    attrs = {:subject => 'New server issue', :tracker_id => '1'}
    assert_save 403, 'GET', "#{base}/new"
    assert_save 403, 'POST', base, :issue => attrs
    assert_empty project.issues.reload
    role.add_permission!(:add_issues)
    role.add_permission!(:view_members)
    role.add_permission!(:add_issue_watchers)
    page = issue_page("#{base}/new")
    assert page.at_css('#issue-form')
    assert page.at_css('#issue_subject')
    assert_save 200, 'POST', "/issues/preview?project_id=#{project.id}", :text => 'Preview'
    assert_save 201, 'POST', base, :issue => attrs
    source = project.issues.find_by!(:subject => attrs[:subject])
    assert_equal user.id, source.author_id
    detail = "/issues/#{source.id}"
    assert issue_page(detail).at_css("a[href='#{base}/new']")
    assert_nil issue_page(detail).at_css("a[href='#{base}/#{source.id}/copy']")
    assert_save 403, 'GET', "#{base}/#{source.id}/copy"
    role.add_permission!(:copy_issues)
    role.add_permission!(:manage_subtasks)
    child_form = issue_page("#{base}/new?issue%5Bparent_issue_id%5D=#{source.id}")
    assert_equal source.id.to_s, child_form.at_css('#issue_parent_issue_id')['value']
    child = attrs.merge(:subject => 'New child', :parent_issue_id => source.id.to_s, :project_id => project.id)
    assert_save 201, 'POST', '/issues', :issue => child
    assert_equal [child[:subject]], source.reload.children.pluck(:subject)
    url = "#{base}/#{source.id}/copy"
    assert issue_page(detail).at_css("a[href='#{url}']")
    copy_form = issue_page(url)
    assert_equal source.subject, copy_form.at_css('#issue_subject')['value']
    lock = copy_form.at_css('#issue_lock_version')['value']
    assert_equal source.lock_version.to_s, lock
    copy = {:copy_from => source.id.to_s, :link_copy => '1', :issue => {:subject => 'Copied server issue', :lock_version => lock}}
    source.update!(:subject => 'Changed before save', :is_private => true)
    assert_save 409, 'POST', base, copy
    assert_not project.issues.exists?(:subject => 'Copied server issue')
    copy[:issue][:lock_version] = source.reload.lock_version.to_s
    assert_save 201, 'POST', base, copy
    target = project.issues.find_by!(:subject => 'Copied server issue')
    assert target.is_private?
    assert_equal [source.tracker_id, source.status_id, user.id], [target.tracker_id, target.status_id, target.author_id]
    assert IssueRelation.exists?(:issue_from => source, :issue_to => target, :relation_type => 'copied_to')
    hidden = Issue.generate!(:project => project, :is_private => true)
    assert_save 404, 'GET', "#{base}/#{hidden.id}/copy"
  ensure
    https!(false)
    project&.reload&.destroy!
    user&.destroy!
    role&.destroy!
  end

  test 'direct selection compares review fields with Rails and separates edit and copy grants' do
    skip 'Requires the dedicated writer' unless ENV['REDMINE_SERVER_TEST_WRITER']

    https!
    log_user('jsmith', 'jsmith')
    key = Token.create!(:user => User.find(2), :action => 'api')
    @headers = {'X-Redmine-API-Key' => key.value}
    query = 'ids[]=2&ids[]=1'
    path = "/issues/bulk_edit?#{query}"
    menu = "/issues/context_menu?#{query}&back_url=/issues"
    @selection_modes = []
    actions = issue_page(menu)
    assert actions.at_css('#issue-actions')
    assert_nil actions.at_css('#issue-actions form, a.delete, a[href*="bulk_edit"]')
    assert_save 404, 'GET', path
    assert_save 404, 'GET', "/issues/bulk_delete?#{query}"
    assert_save 400, 'GET', '/issues/context_menu?ids[]=1&ids[]=1'
    @selection_modes = %w[ISSUE_UPDATE]
    assert_save 403, 'GET', "#{path}&copy=1"
    review = issue_page(path)
    get path
    assert_response :success
    %w[priority_id status_id].each do |field|
      selector = "select[name='issue[#{field}]'] option"
      expected = css_select(selector).pluck('value').compact_blank.sort
      assert_not_empty expected
      assert_equal expected, review.css(selector).pluck('value').compact_blank.sort
    end
    assert issue_page(menu).at_css('a[href^="/issues/bulk_edit"]')
    @selection_modes = %w[ISSUE_WRITE]
    assert_save 403, 'GET', path
    assert_save 200, 'GET', "#{path}&copy=1"
    assert_save 405, 'GET', '/issues/bulk_update'
  ensure
    https!(false)
    key&.destroy!
  end

  test 'direct selection rechecks permissions and locks before applying the remaining board capacity' do
    skip 'Requires the dedicated writer' unless ENV['REDMINE_SERVER_TEST_WRITER']

    https!
    @selection_modes = %w[ISSUE_UPDATE ISSUE_DELETE]
    Setting.notified_events = []
    Setting.webhooks_enabled = '0'
    project = Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1])
    role = Role.generate!(:permissions => [:view_issues, :edit_issues, :add_issue_notes], :issues_visibility => 'default')
    WorkflowTransition.create!(:role => role, :tracker_id => 1, :old_status_id => 1, :new_status_id => 2)
    user = User.generate!
    User.add_to_project(user, project, role)
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    first, second = Array.new(2) {Issue.generate!(:project => project, :tracker_id => 1, :status_id => 1)}
    hidden = Issue.generate!(:project => project, :tracker_id => 1, :status_id => 2, :is_private => true)
    IssueBoardLimit.create!(:project => project, :issue_status_id => 2, :maximum_issues => 2)
    query = "ids[]=#{second.id}&ids[]=#{first.id}"
    path = '/issues/bulk_update'
    review = "/issues/bulk_edit?#{query}"
    actions = issue_page("/issues/context_menu?#{query}&back_url=/issues")
    assert_nil actions.at_css('a.delete')
    assert actions.at_css("form[action='#{path}'] button[name='issue[status_id]'][value='2']")
    assert_save 403, 'GET', "/issues/bulk_delete?#{query}"
    assert_save 403, 'GET', "#{review}&ids[]=#{hidden.id}"
    assert_save 200, 'POST', '/issues/context_menu', 'ids[]' => [first.id, second.id], 'back_url' => '/issues'
    assert_save 403, 'GET', "/issues/context_menu?#{query}&ids[]=#{hidden.id}"
    attrs = selection_fields(issue_page(review)).merge('issue[status_id]' => '2', 'notes' => 'Review complete')
    assert_save 400, 'POST', path, attrs.except("lock_versions[#{first.id}]")
    assert_save 409, 'PATCH', path, attrs.merge("lock_versions[#{second.id}]" => '9999')
    with_busy_writer {assert_save 503, 'POST', path, attrs}
    role.remove_permission!(:edit_issues)
    assert_save 403, 'POST', path, attrs
    assert_equal [1, 1], [first.reload.status_id, second.reload.status_id]
    role.add_permission!(:edit_issues)
    result = native([path], @headers, :method => 'POST', :payload => attrs).first
    assert_equal 422, result['status']
    assert_includes result.fetch('listing'), 'Saved 1 of 2 issues'
    assert_equal [2, 1], [first.reload.status_id, second.reload.status_id]
    assert_equal 'Review complete', first.journals.last.notes
    assert first.journals.last.details.exists?(:prop_key => 'status_id', :value => '2')
    assert_not second.journals.exists?(:notes => 'Review complete')
    assert_save 409, 'POST', path, attrs
    update = selection_fields(issue_page(review)).merge('issue[priority_id]' => '7')
    assert_save 302, 'PATCH', path, update
    assert_equal [7, 7], [first.reload.priority_id, second.reload.priority_id]
  ensure
    https!(false)
    project&.reload&.destroy!
    user&.destroy!
    role&.destroy!
  end

  test 'direct selection applies watcher permissions to each issue and keeps REST changes idempotent' do
    skip 'Requires the dedicated writer' unless ENV['REDMINE_SERVER_TEST_WRITER']

    https!
    @selection_modes = %w[WATCHER]
    project = Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1])
    role = Role.generate!(:permissions => [:view_issues, :view_members], :issues_visibility => 'default')
    user, other = Array.new(2) {User.generate!}
    [user, other].each {|member| User.add_to_project(member, project, role)}
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    tasks = Array.new(2) {Issue.generate!(:project => project, :tracker_id => 1)}
    ids = tasks.map(&:id)
    hidden = Issue.generate!(:project => project, :tracker_id => 1, :is_private => true)
    watchers = Watcher.where(:watchable_type => 'Issue', :watchable_id => ids)
    path = '/issues/context_menu/watchers'
    menu = "/issues/context_menu?ids[]=#{ids.first}&ids[]=#{ids.last}"
    review = issue_page(menu)
    assert review.at_css("form[action='#{path}'] button[value='watch']")
    assert_nil review.at_css("button[value='add']")
    watch = {'ids[]' => ids, 'action' => 'watch'}
    assert_save 403, 'POST', path, watch.merge('ids[]' => ids + [hidden.id])
    assert_not watchers.exists?(:user_id => user.id)
    2.times {assert_save 303, 'POST', path, watch}
    assert_equal ids, watchers.where(:user => user).order(:watchable_id).pluck(:watchable_id)
    assert issue_page(menu).at_css("button[value='unwatch']")
    assert_save 303, 'POST', path, watch.merge('action' => 'unwatch')
    assert_not watchers.exists?(:user_id => user.id)
    add = watch.merge('action' => 'add', 'user_id' => other.id)
    assert_save 403, 'POST', path, add
    rest = "/issues/#{ids.first}/watchers"
    assert_save 403, 'POST', "#{rest}.json", :user_id => other.id
    role.add_permission!(:add_issue_watchers)
    assert_save 303, 'POST', path, add
    assert_save 204, 'POST', "#{rest}.json", :user_id => other.id
    assert_equal 2, watchers.where(:user => other).count
    remove = "#{rest}/#{other.id}.xml"
    assert_save 403, 'DELETE', remove
    role.add_permission!(:delete_issue_watchers)
    assert_save 204, 'DELETE', remove
    assert_equal [ids.last], watchers.where(:user => other).pluck(:watchable_id)
  ensure
    https!(false)
    project&.reload&.destroy!
    user&.destroy!
    other&.destroy!
    role&.destroy!
  end

  test 'direct selection keeps valid copies when one source uses a locked version' do
    skip 'Requires the dedicated writer' unless ENV['REDMINE_SERVER_TEST_WRITER']

    https!
    @selection_modes = %w[ISSUE_WRITE]
    Setting.notified_events = []
    Setting.webhooks_enabled = '0'
    user = User.generate!(:admin => true)
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    project = Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1])
    version = Version.create!(:project => project, :name => 'Previous milestone')
    first = Issue.generate!(:project => project, :tracker_id => 1, :subject => 'Available')
    second = Issue.generate!(:project => project, :tracker_id => 1, :subject => 'Locked', :fixed_version => version)
    version.update!(:status => 'locked')
    review = "/issues/bulk_edit?ids[]=#{first.id}&ids[]=#{second.id}&copy=1"
    attrs = selection_fields(issue_page(review)).merge('copy' => '1')
    path = '/issues/bulk_update'
    stale = attrs.merge("lock_versions[#{second.id}]" => '9999')
    assert_save 409, 'POST', path, stale
    assert_equal 2, project.issues.count
    result = native([path], @headers, :method => 'POST', :payload => attrs).first
    assert_equal 422, result['status']
    assert_includes result.fetch('listing'), "ids%5B%5D=#{second.id}&amp;copy=1"
    assert_equal [first.subject], project.issues.where.not(:id => [first.id, second.id]).pluck(:subject)
  ensure
    https!(false)
    project&.reload&.destroy!
    user&.destroy!
  end

  test 'direct selection copies a tree once and deletes shared files only after the final review' do
    enable_files
    @selection_modes = %w[ISSUE_WRITE ISSUE_UPDATE ISSUE_DELETE]
    Setting.webhooks_enabled = '0'
    Setting.copy_attachments_on_issue_copy = 'ask'
    Setting.link_copied_issue = 'ask'
    user = User.generate!(:admin => true)
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => user, :action => 'api').value}
    project = Project.generate!(:enabled_module_names => %w[issue_tracking time_tracking], :tracker_ids => [1])
    parent = Issue.generate!(:project => project, :tracker_id => 1, :subject => 'Root task')
    child = Issue.generate!(:project => project, :tracker_id => 1, :parent_issue_id => parent.id, :subject => 'Nested work')
    file = stage_file(user, 'shared.txt', 'Shared document')
    assert_save 204, 'PATCH', "/issues/#{parent.id}.json", :issue => {:uploads => [{:token => file.token}]}
    shared = stored_path(file.reload)
    query = "ids[]=#{child.id}&ids[]=#{parent.id}"
    page = issue_page("/projects/#{project.id}/issues")
    assert_equal %w[menu edit copy delete], page.css('form.batch button[data-action]').pluck('data-action')
    actions = issue_page("/issues/context_menu?ids[]=#{child.id}&back_url=/issues")
    assert actions.at_css("a.delete[href^='/issues/bulk_delete']")
    assert actions.at_css("form[action='/issues/#{child.id}/time_entries.json']")
    edit = "/issues/bulk_edit?#{query}&copy=1"
    attrs = selection_fields(issue_page(edit)).merge(
      'copy' => '1', 'copy_subtasks' => '1', 'copy_attachments' => '1', 'link_copy' => '1', 'follow' => '1'
    )
    path = '/issues/bulk_update'
    @files = nil
    assert_save 503, 'POST', path, attrs
    assert_equal 2, project.issues.count
    @files = ENV.fetch('REDMINE_SERVER_TEST_FILES')
    result = native([path], @headers, :method => 'POST', :payload => attrs).first
    assert_equal 302, result['status']
    assert_equal 4, project.issues.count
    duplicate = project.issues.where.not(:id => parent.id).find_by!(:subject => parent.subject)
    assert_equal "/issues/#{duplicate.id}", result['location']
    assert_equal [child.subject], duplicate.children.pluck(:subject)
    assert_equal file.disk_filename, duplicate.attachments.first.disk_filename
    assert IssueRelation.exists?(:issue_from => parent, :issue_to => duplicate, :relation_type => 'copied_to')
    delete = '/issues/bulk_delete'
    review = "#{delete}?#{query}"
    confirm = {'ids[]' => [child.id, parent.id], 'todo' => 'destroy', 'confirm' => '1'}
    assert_save 409, 'POST', delete, confirm
    confirm['revision'] = form_revision(review)
    assert_save 400, 'POST', delete, confirm.except('confirm')
    time = TimeEntry.generate!(:issue => child, :project => project, :hours => 2)
    assert_save 409, 'POST', delete, confirm
    assert_equal 4, project.issues.count
    transfer = confirm.merge('todo' => 'reassign', 'revision' => form_revision(review), 'reassign_to_id' => child.id)
    assert_save 422, 'POST', delete, transfer
    assert_equal child.id, time.reload.issue_id
    transfer['reassign_to_id'] = duplicate.id
    @files = nil
    assert_save 503, 'POST', delete, transfer
    assert_equal child.id, time.reload.issue_id
    assert Attachment.exists?(file.id)
    @files = ENV.fetch('REDMINE_SERVER_TEST_FILES')
    assert_save 302, 'POST', delete, transfer
    assert_equal duplicate.id, time.reload.issue_id
    assert_equal 2, project.issues.count
    assert_not Attachment.exists?(file.id)
    assert_equal 'Shared document', File.binread(shared)
    revision = form_revision("#{delete}?ids[]=#{duplicate.id}")
    assert_save 302, 'POST', delete, confirm.merge('revision' => revision, 'ids[]' => [duplicate.id])
    assert_empty project.issues.reload
    assert_not TimeEntry.exists?(time.id)
    assert_not File.exist?(shared)
  ensure
    https!(false)
    project&.reload&.destroy!
    user&.destroy!
  end

  private

  def browse(path, data=nil, status: 200, location: nil, origin: 'https://www.example.com', csrf: nil, raw: false)
    headers = {}
    headers['X-CSRF-Token'] = csrf if csrf
    headers['Cookie'] = @browser_cookie if @browser_cookie
    headers['Origin'] = origin if data
    result = native([path], headers, :method => 'BROWSER', :payload => data)
    assert_equal status, result['status'], path.partition('?').first
    assert_equal location, result['location'] if location
    assert_includes result['cache'], 'no-store'
    if result['cookie']
      assert result['protected']
      @browser_cookie = result['cookie'].end_with?('=') ? nil : result['cookie']
    end
    raw ? result['html'] : Nokogiri::HTML(result['html'])
  end

  def with_clean_preferences(names)
    original = Setting.where(:name => names).map(&:attributes)
    Setting.where(:name => names).delete_all
    Setting.clear_cache
    yield
  ensure
    Setting.where(:name => names).delete_all
    Setting.insert_all!(original) if original.any?
    Setting.clear_cache
  end

  def preference_fields(path, password)
    form = browse(path).at_css("form[action='#{path}']")
    fields = {'sudo_password' => password}
    form.css('input[name]').each do |input|
      next if input['type'] == 'password' || (input['type'] == 'checkbox' && !input['checked'])

      key = input['name']
      if key.end_with?('[]')
        (fields[key] ||= []) << input['value']
      else
        fields[key] = input['value']
      end
    end
    form.css('select').each {|select| fields[select['name']] = select.at_css('option[selected]')['value']}
    # Nokogiri's HTML4 parser retains the first line feed that browsers drop.
    form.css('textarea').each {|area| fields[area['name']] = area.text.delete_prefix("\n")}
    fields
  end

  def browser_fields(path, action=path, method=nil)
    form = browse(path).css("form[method='post'][action='#{action}']").find do |candidate|
      !method || candidate.at_css("input[name='_method'][value='#{method}']")
    end
    assert form, action
    fields = form.css('input[type=hidden]').to_h {|input| [input['name'], input['value']]}
    assert fields.key?('authenticity_token')
    fields.slice('authenticity_token', 'revision', '_method', 'notify', 'type', 'view')
  end

  def browser_login(user, password, target='/my/account')
    fields = browser_fields('/login').merge('username' => user.login.upcase, 'password' => password)
    challenge = @browser_cookie
    browse('/login', fields, :status => 302, :location => target)
    assert @browser_cookie && @browser_cookie != challenge
  end

  def fixture_git(directory, *, input: '', committed: nil)
    env = {'PATH' => '/usr/bin:/bin', 'HOME' => directory, 'GIT_CONFIG_NOSYSTEM' => '1'}
    env['GIT_COMMITTER_DATE'] = committed.iso8601 if committed
    output, error, status = Open3.capture3(
      env, '/usr/bin/git', '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid', *,
      :chdir => directory, :unsetenv_others => true, :stdin_data => input
    )
    assert status.success?, error
    output.strip
  end

  def check_git_push(connection)
    repo = connection.repository
    issue = Issue.generate!(:project => connection.project, :tracker_id => 1)
    status = issue.status_id
    Dir.mktmpdir('push-') do |directory|
      root = File.join(directory, 'mirrors')
      Dir.mkdir(root, 0o700)
      Dir.mkdir(File.join(directory, 'locks'), 0o700)
      mirror = File.join(root, 'project.git')
      fixture_git(directory, 'init', '--bare', '--initial-branch=main', mirror)
      File.write(File.join(directory, 'registry'), JSON.generate(:version => 1, :repositories => {repo.id => mirror}), :perm => 0o600)
      repo.update_columns(:url => mirror, :root_url => connection.provider == 'github' ? nil : '')
      blob = fixture_git(mirror, 'hash-object', '-w', '--stdin', :input => "hello\n")
      tree = fixture_git(mirror, 'mktree', :input => "100644 blob #{blob}\tplan.txt\n")
      base = fixture_git(mirror, 'commit-tree', tree, '-m', 'Initial')
      left = fixture_git(mirror, 'commit-tree', tree, '-p', base, '-m', "Left refs ##{issue.id}, ##{issue.id}, #1")
      right = fixture_git(mirror, 'commit-tree', tree, '-p', base, '-m', 'Right')
      head = fixture_git(mirror, 'commit-tree', tree, '-p', left, '-p', right, '-m', 'Merge')
      fixture_git(mirror, 'update-ref', 'refs/heads/main', head)
      run = lambda do |action, value|
        native([], {}, :method => 'GIT_PUSH', :payload => [directory, connection.id, repo.id, action, value])
      end
      request = ['SIGNED_PUSH', @git_delivery, [SecureRandom.uuid, base, head]]
      assert_equal [202, 200], gateway(request, request).map(&:first)
      delivery = connection.deliveries.sole
      assert_equal head, delivery.after_sha
      delivery.update_column(:attempt_count, 11)
      assert_equal 1, run.call('interrupt', delivery.id)['failed']
      assert_equal ['failed', 12, 'import_failed'], delivery.reload.attributes.values_at(*%w[sync_status attempt_count last_error_code])
      assert_empty repo.changesets
      assert_nil repo.reload.git_host_checkpoint_sha
      retry_result, replay, summary = run.call('retry', delivery.id)
      assert_equal %w[pending skipped], [retry_result['status'], replay['status']]
      assert_equal 1, summary['completed']
      assert_equal ['completed', 0, nil], delivery.reload.attributes.values_at(*%w[sync_status attempt_count last_error_code])
      assert_equal head, repo.reload.git_host_checkpoint_sha
      assert_equal [head], repo.extra_info['heads']
      assert_equal 4, repo.changesets.count
      assert_equal [left, right].sort, repo.changesets.find_by!(:scmid => head).parents.pluck(:scmid).sort
      assert_equal [issue.id], repo.changesets.find_by!(:scmid => left).issues.pluck(:id)
      assert_equal [['A', 'plan.txt']], repo.changesets.find_by!(:scmid => base).filechanges.pluck(:action, :path)
      assert_equal status, issue.reload.status_id

      target = fixture_git(mirror, 'commit-tree', tree, '-p', head, '-m', "Recovered refs ##{issue.id}")
      fixture_git(mirror, 'update-ref', 'refs/heads/main', target, head)
      assert_equal %w[completed completed], run.call('recover', target)
      audit = GitHostRecoveryRun.where(:git_host_connection_id => connection.id).sole
      assert_predicate audit, :valid?
      assert_equal [head, target, 1, 1], audit.attributes.values_at(*%w[old_sha target_sha changeset_count issue_link_count])
      assert_equal target, repo.reload.git_host_checkpoint_sha
      assert_equal 5, repo.changesets.count
      assert_equal [issue.id], repo.changesets.find_by!(:scmid => target).issues.pluck(:id)
      assert_equal 1, connection.deliveries.count
      stale = ['SIGNED_PUSH', @git_delivery, [SecureRandom.uuid, base, left]]
      assert_equal 202, gateway(stale).sole.first
      assert_equal 1, run.call('target', connection.deliveries.find_by!(:after_sha => left).id)['completed']
      assert_equal target, repo.reload.git_host_checkpoint_sha
      assert_equal 5, repo.changesets.count

      latest = fixture_git(mirror, 'commit-tree', tree, '-p', target, '-m', 'Signed after recovery')
      connection.update_column(:provider_instance, 'gitlab.com') if connection.provider == 'gitlab'
      request = ['SCHEDULED_PUSH', @git_delivery, [SecureRandom.uuid, target, latest]]
      assert_equal [202, 200], gateway(request, request).map(&:first)
      completed, empty = run.call('schedule', latest)
      assert_equal 1, completed['completed']
      assert_equal 1, empty['empty']
      assert_equal latest, repo.reload.git_host_checkpoint_sha
      assert_equal 6, repo.changesets.count
      assert_equal 'completed', connection.deliveries.find_by!(:after_sha => latest).sync_status
      assert_empty connection.push_head_applications
    end
  end

  def with_history(project)
    Dir.mktmpdir('server-git-') do |directory|
      @mirror_root = File.join(directory, 'mirrors')
      @registry = File.join(directory, 'registry')
      Dir.mkdir(@mirror_root, 0o700)
      mirror = File.join(@mirror_root, 'sample.git')
      fixture_git(directory, 'init', '--bare', '--initial-branch=main', mirror)
      previous = []
      revisions = %w[Initial Checkpoint Unpublished].map do |name|
        blob = fixture_git(mirror, 'hash-object', '-w', '--stdin', :input => "#{name}\n")
        tree = fixture_git(mirror, 'mktree', :input => "100644 blob #{blob}\tplan.txt\n")
        commit = fixture_git(mirror, 'commit-tree', tree, *previous, '-m', name)
        previous = ['-p', commit]
        commit
      end
      fixture_git(mirror, 'update-ref', 'refs/heads/main', revisions.last)
      project.enable_module!(:repository)
      repo = Repository::Git.create!(:project => project, :identifier => 'sample', :url => mirror)
      repo.update_columns(:is_default => true, :git_host_reference_only => true,
                          :git_host_checkpoint_sha => revisions[1], :git_host_checkpoint_ref => 'refs/heads/main')
      File.write(@registry, JSON.generate(:version => 1, :repositories => {repo.id => mirror}), :perm => 0o600)
      initial, change = revisions.take(2).zip(%w[Initial Checkpoint]).map do |sha, name|
        Changeset.generate!(:repository => repo, :revision => sha, :scmid => sha, :comments => name, :committer => 'Fixture')
      end
      change.parents << initial
      change.filechanges.create!(:action => 'M', :path => 'plan.txt')
      yield repo, change, revisions.last
    ensure
      @registry = @mirror_root = nil
    end
  end

  def with_file_browser
    skip 'Requires a bound test directory' unless ENV['REDMINE_SERVER_TEST_FILES']

    @browser_files = ENV.fetch('REDMINE_SERVER_TEST_FILES')
    modes = {'PROJECT_MODE' => 'read', 'PROJECT_FILE_MODE' => 'edit', 'ROADMAP_MODE' => 'read'}
    with_browser_workspace('/projects', %w[issue_tracking files], modes) do |user, project|
      yield user, project, "/projects/#{project.identifier}/files"
    end
  end

  def with_project_browser(modes)
    modules = %w[issue_tracking time_tracking wiki news]
    with_browser_workspace('/projects', modules, {'PROJECT_MODE' => 'read'}.merge(modes)) do |user, project|
      yield user, project, "/projects/#{project.identifier}"
    end
  end

  def with_issue_browser(modes={})
    modules = %w[issue_tracking time_tracking calendar gantt]
    with_browser_workspace('/issues', modules, {'ISSUE_MODE' => 'read'}.merge(modes)) do |user, project|
      yield user, project, "/projects/#{project.id}/issues"
    end
  end

  def with_browser_workspace(path, modules, modes)
    with_browser_user do |user, password|
      with_settings(:rest_api_enabled => '0', :notified_events => [], :webhooks_enabled => '0', :reactions_enabled => '1') do
        user.update_column(:admin, true)
        project = Project.generate!(:enabled_module_names => modules, :tracker_ids => [1])
        @browser_modes = modes
        browse(path, :status => 302, :location => '/login')
        browser_login(user, password)
        yield user, project, password
      ensure
        project&.reload&.destroy!
      end
    end
  end

  def issue_editor_token(page, action='save')
    token = page.at_css('#issue-form')["data-#{action}-token"]
    assert token.present?
    token
  end

  def with_time_browser
    with_browser_user do |user, password|
      with_settings(:rest_api_enabled => '0') do
        user.update_column(:admin, true)
        project = Project.generate!(:enabled_module_names => %w[issue_tracking time_tracking], :tracker_ids => [1])
        @browser_time = 'edit'
        browse('/time_entries', :status => 302, :location => '/login')
        browser_login(user, password)
        yield user, project, password
      ensure
        project&.reload&.destroy!
      end
    end
  end

  def with_browser_user
    skip 'Requires the dedicated writer' unless ENV['REDMINE_SERVER_TEST_WRITER']
    password = SecureRandom.hex(18) + 'Az!'
    user = User.generate!(:language => 'en', :password => password, :password_confirmation => password)
    with_settings(:twofa => '0', :text_formatting => 'none') do
      yield user, password
    end
  ensure
    user&.destroy!
  end

  def browser_csv(admin, path, csv, mapping, project, password=nil)
    fields = browser_fields("#{path}/imports/new", '/imports')
    fields['project_id'] = project.id.to_s if project
    fields['upload'] = ['file', 'rows.csv', csv]
    browse('/imports', fields.except('authenticity_token'), :status => 403)
    browse('/imports', fields, :status => 302)
    record = Import.where(:user_id => admin.id, :type => fields.fetch('type')).order(:id).last!
    base = "/imports/#{record.filename}"
    options = {'encoding' => 'UTF-8', 'separator' => ';', 'wrapper' => '"', 'date_format' => '%Y-%m-%d'}
    settings = options.transform_keys {|key| "import_settings[#{key}]"}
    browse("#{base}/settings", browser_fields("#{base}/settings").merge(settings, 'next' => '1'), :status => 302)
    columns = mapping.transform_keys {|key| "import_settings[mapping][#{key}]"}
    browse("#{base}/mapping", browser_fields("#{base}/mapping").merge(columns, 'next' => '1'), :status => 302)
    run = "#{base}/run"
    submit = browser_fields(run).merge('next' => '1')
    if password
      assert_not_includes browse(run).text, 'browsercsv'
      browse(run, submit.merge('sudo_password' => 'wrong'), :status => 403)
      assert_empty record.items
      submit['sudo_password'] = password
    end
    browse(run, submit, :status => 302, :location => base)
    assert_includes browse(base).text, '1 saved, 0 failed'
    assert_not record.reload.settings.key?('data')
    record.items.sole.obj_id
  ensure
    record&.destroy!
  end

  def stage_csv(kind, csv, project=nil)
    upload = {'type' => kind, 'upload' => ['file', 'rows.csv', csv]}
    upload['project_id'] = project.id.to_s if project
    response = native(['/imports'], @headers, :method => 'POST', :payload => upload).first
    assert_equal 302, response['status']
    location = response.fetch('location')
    assert_match(%r{\A/imports/[a-f0-9]{40,56}/settings\z}, location)
    Import.find_by!(:filename => location.split('/')[2])
  end

  def csv_params(path, action='next')
    revision = issue_page(path).at_css('input[name=revision]')['value']
    assert_match(/\A[a-f0-9]{32}\z/, revision)
    {'revision' => revision, action => '1'}
  end

  def map_csv(record, mapping)
    path = "/imports/#{record.filename}"
    options = {'encoding' => 'UTF-8', 'separator' => ';', 'wrapper' => '"', 'date_format' => '%Y-%m-%d'}
    settings = options.transform_keys {|key| "import_settings[#{key}]"}
    assert_save 302, 'POST', "#{path}/settings", csv_params("#{path}/settings").merge(settings)
    fields = mapping.transform_keys {|key| "import_settings[mapping][#{key}]"}
    assert_save 302, 'POST', "#{path}/mapping", csv_params("#{path}/mapping").merge(fields)
    "#{path}/run"
  end

  def selection_fields(page)
    locks = page.css('form[action="/issues/bulk_update"] input[name^="lock_versions"]').to_h do |input|
      [input['name'], input['value']]
    end
    assert_not_empty locks
    locks.merge('ids[]' => page.css('form[action="/issues/bulk_update"] input[name="ids[]"]').pluck('value'))
  end

  def issue_page(path)
    result = native([path], @headers).first
    assert_equal 200, result['status'], path
    assert_equal 'private, no-store', result['cache']
    Nokogiri::HTML(result.fetch('listing'))
  end

  def git_link_fields(path)
    form = browse(path).at_css("form[action='#{path}']")
    form.css('input[type=hidden]').to_h {|input| [input['name'], input['value']]}
  end

  def record_git_snapshot(connection)
    event = connection.change_request_events.sole
    # The Rails test clock is frozen before the live gateway records the delivery.
    now = event.latest_signal_at
    run = connection.provider_snapshot_runs.create!(
      :repository => connection.repository, :run_id => SecureRandom.uuid, :binding_sha256 => 'a' * 64,
      :page_sha256 => 'b' * 64, :db_identity_sha256 => Redmine::GitHost::DbIdentity.sha256(connection),
      :after_number => 0, :has_more => false, :item_count => 1, :recorded_at => now
    )
    run.snapshots.create!(
      :git_host_connection_id => connection.id, :number => 7, :provider_state => 'open', :fetched_at => now,
      :journal_status => 'observed', :journal_state => 'open', :journal_event_at => event.event_at, :comparison => 'same'
    )
  end

  def assert_discovery_history(run_id)
    path = "#{@git_target}/change_requests/discovery_runs"
    @browser_modes = {'PROJECT_MODE' => 'read', 'GIT_HOST_MODE' => 'read'}
    with_settings(:rest_api_enabled => '0') do
      with_browser_user do |user, password|
        user.update_column(:admin, true)
        browser_login(user, password)
        browse("#{path}/open", :status => 404)
        @git_evidence = true
        assert browse("#{path}/open").at_css("a[href='#{path}/#{run_id}']")
        assert_includes browse("#{path}/merged").text, 'No discovery runs match this filter'
        items = browse("#{path}/#{run_id}").css('ol.history li')
        assert_equal ['Request #7', 'Request #8'], items.css('h2').map(&:text)
        assert_equal ['Not compared', 'No event'], items.css('.outcome').map(&:text)
      end
    end
  ensure
    @browser_modes = @git_evidence = nil
  end

  def with_git_gateway(provider)
    skip 'Requires a dedicated writer' unless ENV['REDMINE_SERVER_TEST_WRITER']

    https!
    admin = User.generate!(:language => 'en', :admin => true)
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => admin, :action => 'api').value}
    @selection_modes = %w[PROJECT]
    @git_provider = provider
    @git_secret = case provider
                  when 'gitlab' then "whsec_#{Base64.strict_encode64(SecureRandom.random_bytes(32))}"
                  when 'azure_devops' then "fixture:#{SecureRandom.hex(24)}"
                  else SecureRandom.hex(24)
                  end
    project = Project.generate!(:enabled_module_names => %w[issue_tracking repository], :tracker_ids => [1], :is_public => false)
    repo = Repository::Git.create!(:project => project, :identifier => 'gateway', :url => '/tmp/gateway.git')
    @git_index = "/projects/#{project.identifier}/git_host_connections"
    result = gateway(['CREATE', @git_index, repo.id]).sole
    assert_equal 201, result.first, provider
    connection = GitHostConnection.find_by!(:id => result.last.fetch('id'), :repository_id => repo.id)
    assert connection.secret == @git_secret
    assert repo.reload.git_host_reference_only
    @git_target = "#{@git_index}/#{connection.id}"
    @git_delivery = result.last.fetch('delivery_path')
    yield admin, connection
  ensure
    https!(false)
    if repo
      GitHostConnection.where(:repository_id => repo.id).each do |item|
        item.push_head_apply_policy&.destroy!
        item.destroy!
      end
    end
    project&.reload&.destroy!
    admin&.destroy!
  end

  def gateway(*requests, fail_event: false)
    key = Rails.application.key_generator.generate_key('redmine-git-host-secret-v1', 32)
    data = {:key => Base64.strict_encode64(key), :requests => requests, :provider => @git_provider, :secret => @git_secret}
    native([], @headers, :method => 'GIT_HOST', :payload => data, :fail_event => fail_event)
  end

  def with_project_admin
    skip 'Requires the dedicated writer' unless ENV['REDMINE_SERVER_TEST_WRITER']

    https!
    admin = User.generate!(:admin => true, :language => 'en')
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => admin, :action => 'api').value}
    @selection_modes = %w[PROJECT_ADMIN PROJECT_WRITE]
    yield admin
  ensure
    https!(false)
    admin&.destroy!
  end

  def project_copy_state(project)
    {
      :modules => project.enabled_module_names.sort,
      :trackers => project.tracker_ids.sort,
      :members => project.memberships.order(:user_id).map {|m| [m.user_id, m.mail_notification, m.role_ids.sort]},
      :versions => project.versions.order(:name).pluck(:name, :status, :sharing),
      :categories => project.issue_categories.order(:name).pluck(:name, :assigned_to_id),
      :issues => project.issues.order(:subject).map do |issue|
        [issue.subject, issue.author_id, issue.tracker_id, issue.status_id, issue.is_private,
         issue.parent&.subject, issue.fixed_version&.name, issue.category&.name, issue.watcher_user_ids.sort]
      end,
      :queries => project.queries.order(:name).map {|q| [q.name, q.type, q.visibility, q.role_ids.sort]},
      :documents => project.documents.order(:title).pluck(:title, :category_id),
      :boards => project.boards.order(:name).map {|b| [b.name, b.parent&.name, b.messages_count]},
      :wiki => project.wiki.pages.order(:title).map do |page|
        [page.title, page.parent&.title, page.protected, page.content.text, page.content.version]
      end,
      :files => project.attachments.order(:filename).pluck(:filename, :disk_filename, :downloads)
    }
  end

  def with_field_admin
    skip 'Requires the dedicated writer' unless ENV['REDMINE_SERVER_TEST_WRITER']

    https!
    admin = User.generate!(:admin => true, :language => 'en')
    @headers = {'X-Redmine-API-Key' => Token.create!(:user => admin, :action => 'api').value}
    @selection_modes = %w[FIELD_ADMIN FIELD_ADMIN_WRITE]
    yield admin
  ensure
    https!(false)
    admin&.destroy!
  end

  def form_revision(path)
    result = native([path], @headers).first
    assert_equal 200, result['status'], path
    assert_equal 'private, no-store', result['cache']
    assert_match(/\A[a-f0-9]{64}\z/, result['revision'])
    result['revision']
  end

  def enable_files
    skip 'Requires a bound test directory and writer' unless ENV['REDMINE_SERVER_TEST_WRITER'] && ENV['REDMINE_SERVER_TEST_FILES']

    https!
    @time = true
    Setting.notified_events = []
    @files = ENV.fetch('REDMINE_SERVER_TEST_FILES')
  end

  def stored_path(file)
    File.join(@browser_files || @files, file.disk_directory, file.disk_filename)
  end

  def stage_file(user, name, data)
    assert_save 201, 'POST', "/uploads.json?filename=#{name}", data
    file = Attachment.find_by!(:author => user, :filename => name)
    assert_nil file.container_id
    assert_equal data, File.binread(stored_path(file))
    file
  end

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

  def native(paths, headers={}, fail_render: false, fail_event: false, method: 'GET', payload: nil)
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
    if @time
      %w[TIME_ENTRY TIME_ENTRY_WRITE].each {|mode| settings["REDMINE_PYTHON_CORE_#{mode}_MODE"] = 'oauth+api-key'}
    end
    if @files
      settings['REDMINE_PYTHON_CORE_FILES'] = @files
      %w[ATTACHMENT ATTACHMENT_WRITE DOWNLOAD FILE FILE_WRITE].each do |mode|
        settings["REDMINE_PYTHON_CORE_#{mode}_MODE"] = 'oauth+api-key'
      end
    end
    if @remove
      %w[PROJECT_DELETE ISSUE_DELETE].each {|mode| settings["REDMINE_PYTHON_CORE_#{mode}_MODE"] = 'oauth+api-key'}
    end
    if @issue_forms
      settings['REDMINE_PYTHON_CORE_ISSUE_WRITE_MODE'] = 'oauth+api-key'
      settings['REDMINE_PYTHON_CORE_DB_WRITER'] = ENV.fetch('REDMINE_SERVER_TEST_WRITER')
    end
    if @agile
      settings['REDMINE_PYTHON_CORE_AGILE_WRITE_MODE'] = 'oauth+api-key'
      settings['REDMINE_PYTHON_CORE_DB_WRITER'] = ENV.fetch('REDMINE_SERVER_TEST_WRITER')
      settings['REDMINE_PYTHON_CORE_ISSUE_UPDATE_MODE'] = 'oauth+api-key' if @agile == :edit
    end
    if @queries
      modes = %w[QUERY TIME_ENTRY]
      modes << 'QUERY_WRITE' if @queries == :edit
      modes.each {|mode| settings["REDMINE_PYTHON_CORE_#{mode}_MODE"] = 'oauth+api-key'}
      settings['REDMINE_PYTHON_CORE_DB_WRITER'] = ENV.fetch('REDMINE_SERVER_TEST_WRITER') if @queries == :edit
    end
    if @schedule
      modes = %w[RELATION]
      modes += %w[RELATION_WRITE PREFERENCE_WRITE] if @schedule == :edit
      modes.each {|mode| settings["REDMINE_PYTHON_CORE_#{mode}_MODE"] = 'oauth+api-key'}
      settings['REDMINE_PYTHON_CORE_DB_WRITER'] = ENV.fetch('REDMINE_SERVER_TEST_WRITER') if @schedule == :edit
    end
    if @releases
      modes = %w[CATEGORY VERSION ROADMAP]
      modes << 'WIKI' if @release_wiki
      modes += %w[CATEGORY_WRITE VERSION_WRITE ROADMAP_WRITE] if @releases == :edit
      modes.each {|mode| settings["REDMINE_PYTHON_CORE_#{mode}_MODE"] = 'oauth+api-key'}
      settings['REDMINE_PYTHON_CORE_DB_WRITER'] = ENV.fetch('REDMINE_SERVER_TEST_WRITER') if @releases == :edit
    end
    if @policies
      modes = %w[ROLE WORKFLOW]
      modes += %w[ROLE_WRITE WORKFLOW_WRITE] if @policies == :edit
      modes.each {|mode| settings["REDMINE_PYTHON_CORE_#{mode}_MODE"] = 'oauth+api-key'}
    end
    if @grants
      modes = %w[GROUP MEMBERSHIP]
      modes += %w[GROUP_WRITE MEMBERSHIP_WRITE] unless @grants == :read
      modes.each do |mode|
        settings["REDMINE_PYTHON_CORE_#{mode}_MODE"] = 'oauth+api-key'
      end
    end
    settings['REDMINE_PYTHON_CORE_USER_BULK_MODE'] = 'oauth+api-key' if @bulk
    if @accounts
      %w[USER_WRITE USER_DELETE ACCOUNT PROFILE USER_INDEX].each do |mode|
        settings["REDMINE_PYTHON_CORE_#{mode}_MODE"] = 'oauth+api-key'
      end
    end
    if @personal
      settings['REDMINE_PYTHON_CORE_ACCOUNT_MODE'] = 'oauth+api-key'
      settings['REDMINE_PYTHON_CORE_ACCOUNT_WRITE_MODE'] = 'api-key'
      settings['REDMINE_PYTHON_CORE_ACCOUNT_EMAIL_MODE'] = 'api-key' if @personal == :email
    end
    settings['REDMINE_PYTHON_CORE_USER_IMPORT_KEY_FILE'] = @import_key if @import_key
    if @selection_modes
      @selection_modes.each {|mode| settings["REDMINE_PYTHON_CORE_#{mode}_MODE"] = 'oauth+api-key'}
      settings['REDMINE_PYTHON_CORE_DB_WRITER'] = ENV.fetch('REDMINE_SERVER_TEST_WRITER') if @selection_modes.any?
    end
    if @registry
      settings['REDMINE_GIT_SYNC_REGISTRY'] = @registry
      settings['REDMINE_GIT_SYNC_MIRROR_ROOT'] = @mirror_root
      if method != 'BROWSER'
        settings['REDMINE_PYTHON_CORE_REPOSITORY_MODE'] = 'oauth+api-key'
        settings['REDMINE_PYTHON_CORE_REPOSITORY_WRITE_MODE'] = 'oauth+api-key' if @repository_write
      end
    end
    if method == 'BROWSER'
      settings['REDMINE_PYTHON_CORE_DB_WRITER'] = ENV.fetch('REDMINE_SERVER_TEST_WRITER')
      settings['REDMINE_PYTHON_CORE_BROWSER_MODE'] = 'local'
      settings['REDMINE_PYTHON_CORE_BROWSER_DASHBOARD_MODE'] = 'edit'
      settings['REDMINE_PYTHON_CORE_BROWSER_TIME_MODE'] = @browser_time if @browser_time
      settings['REDMINE_PYTHON_CORE_BROWSER_QUERY_MODE'] = 'edit' if @browser_queries
      settings['REDMINE_PYTHON_CORE_FILES'] = @browser_files if @browser_files
      settings['REDMINE_PYTHON_CORE_TWOFA_KEY_FILE'] = @twofa_key if @twofa_key
      if @lifecycle_root
        settings['REDMINE_PYTHON_CORE_REPOSITORY_GIT_PROJECTS'] = File.join(@lifecycle_root, 'projects')
        settings['REDMINE_PYTHON_CORE_REPOSITORY_DELETE_MODE'] = 'confirm'
        settings['REDMINE_PYTHON_CORE_REPOSITORY_DB_WRITER'] = ENV.fetch('REDMINE_SERVER_TEST_LIFECYCLE_WRITER')
        settings['REDMINE_GIT_SYNC_REPOSITORY_LOCK_DIR'] = File.join(@lifecycle_root, 'locks')
      end
      if @fetch_root
        settings['REDMINE_PYTHON_CORE_FETCH_REGISTRY'] = File.join(@fetch_root, 'trusted')
        settings['REDMINE_PYTHON_CORE_FETCH_DB_WRITER'] = ENV.fetch('REDMINE_SERVER_TEST_EFFECTS_WRITER')
        settings['REDMINE_GIT_SYNC_REPOSITORY_LOCK_DIR'] = File.join(@fetch_root, 'locks')
      end
      if @git_browser
        settings['REDMINE_GIT_HOST_SECRET_KEY_FILE'] = File.join(@git_browser, 'key')
        settings['REDMINE_GIT_SYNC_REPOSITORY_LOCK_DIR'] = File.join(@git_browser, 'locks')
      end
      settings['REDMINE_GIT_HOST_RECONCILIATION_EVIDENCE'] = '1' if @git_browser || @git_evidence
      @browser_modes&.each {|key, value| settings["REDMINE_PYTHON_CORE_BROWSER_#{key}"] = value}
    end
    writing = !@issue_forms && !@selection_modes && !%w[GET HEAD BROWSER].include?(method) &&
              !paths.first.to_s.end_with?('/status_by') && @agile != :plan
    if writing || @repository_write || @settings_write || @time || @grants == true || @accounts || @personal || @policies == :edit
      settings['REDMINE_PYTHON_CORE_DB_WRITER'] = ENV.fetch('REDMINE_SERVER_TEST_WRITER')
      %w[PROJECT_WRITE ISSUE_WRITE ISSUE_UPDATE].each do |mode|
        settings["REDMINE_PYTHON_CORE_#{mode}_MODE"] = 'oauth+api-key'
      end
    end
    if method.start_with?('PROJECT_') || %w[USER_MAIL USER_LOCAL_MAIL WIKI_EVENTS CONTENT_EVENTS FORUM_EVENTS].include?(method)
      settings['REDMINE_PYTHON_CORE_DB_WRITER'] = ENV.fetch('REDMINE_SERVER_TEST_WORKER')
    end
    if method == 'INCOMING'
      settings['REDMINE_PYTHON_CORE_DB_USER'] = ENV.fetch('REDMINE_SERVER_TEST_INCOMING_READER')
      settings['REDMINE_PYTHON_CORE_DB_WRITER'] = ENV.fetch('REDMINE_SERVER_TEST_INCOMING_WRITER')
    end
    if method == 'EFFECTS'
      settings['REDMINE_PYTHON_CORE_DB_USER'] = ENV.fetch('REDMINE_SERVER_TEST_EFFECTS_READER')
      settings['REDMINE_PYTHON_CORE_DB_WRITER'] = ENV.fetch('REDMINE_SERVER_TEST_EFFECTS_WRITER')
    end
    if method == 'SYS'
      settings['REDMINE_PYTHON_CORE_DB_USER'] = ENV.fetch('REDMINE_SERVER_TEST_SYS_READER')
      settings['REDMINE_PYTHON_CORE_DB_WRITER'] = ENV.fetch('REDMINE_SERVER_TEST_SYS_WRITER')
    end
    output, error, status = Open3.capture3(
      settings, ENV.fetch('REDMINE_SERVER_TEST_PYTHON'), '-I', '-B', '-c', script, Rails.root.join('tools').to_s,
      :stdin_data => JSON.generate([paths, headers, fail_render, fail_event, method, payload])
    )
    assert status.success?, error.lines.last
    JSON.parse(output)
  end

  def script
    <<~PYTHON
      import asyncio, hashlib, json, re, sys
      import httpx
      sys.path.insert(0, sys.argv[1])
      from python_core import create_app

      async def run():
          paths, headers, fail_render, fail_event, method, payload = json.load(sys.stdin)
          if method == "INCOMING":
              from email.message import EmailMessage
              from pathlib import Path
              from python_core_server import configured_database
              from python_core_incoming import Incoming
              key, project, sender, root, *issue = payload
              service = Incoming(configured_database(), "relay.example", Path(root))
              async with httpx.AsyncClient(transport=httpx.ASGITransport(app=service),
                                           base_url="https://relay.example") as client:
                  message = EmailMessage()
                  message["From"] = sender
                  message["Subject"] = "[#%s]" % issue[0] if issue else "Incoming"
                  message.set_content("Follow up" if issue else "First")
                  results = []
                  if not issue:
                      message.add_attachment("Report", filename="report.txt")
                      results.append((await client.post("/mail_handler", data={"key": "invalid"})).status_code)
                  data = {"key": key, "issue[project]": project, "no_notification": "1", "email": message.as_string()}
                  results.append((await client.post("/mail_handler", data=data)).status_code)
                  print(json.dumps(results))
              return
          if method in ("SYS", "EFFECTS"):
              import os
              from pathlib import Path
              sys.path.insert(0, str(Path(sys.argv[1]).parent))
              from python_core_server import configured_database
              from python_core_sys import RepositoryService, worker
              directory, pid, *target, key = payload
              base = Path(directory)
              root = worker.MirrorRoot(base / "mirrors", worker_uid=os.geteuid() + 1)
              registry = base / "registry"
              options = {"repositories": registry, "trusted_repositories": registry} if method == "EFFECTS" else {}
              service = RepositoryService(configured_database(), "sys.example", root, registry, base / "locks", **options)
              async with httpx.AsyncClient(transport=httpx.ASGITransport(app=service), base_url="https://sys.example",
                                           headers={"X-Redmine-Sys-API-Key": key}) as client:
                  if method == "EFFECTS":
                      results = [(await client.post("/sys/fetch_changesets", data={"id": pid})).status_code for _ in range(2)]
                      print(json.dumps(results))
                      return
                  identifier, = target
                  url = f"/sys/projects/{pid}/repository.json"
                  data = {"vendor": "Git", "repository": {"url": str(base / "mirrors/sample.git")}}
                  results = [(await client.post(url, json=data)).status_code for _ in range(2)]
                  results.extend([(await client.get("/sys/fetch_changesets", params={"id": identifier})).status_code,
                                  (await client.post("/sys/fetch_changesets", json={"id": pid})).status_code])
                  listing = await client.get("/sys/projects.json")
                  print(json.dumps([results, next(p.get("repository") for p in listing.json() if p["id"] == pid)]))
              return
          if method == "GIT_AUDIT":
              from pathlib import Path
              sys.path.insert(0, str(Path(sys.argv[1]).parent))
              from python_tests.git_audit_server import exercise
              print(json.dumps(exercise(*payload)))
              return
          if method == "GIT_PUSH":
              from pathlib import Path
              sys.path.insert(0, str(Path(sys.argv[1]).parent))
              from python_tests.git_push_server import exercise
              print(json.dumps(exercise(*payload)))
              return
          if method == "GIT_REFRESH":
              from pathlib import Path
              sys.path.insert(0, str(Path(sys.argv[1]).parent))
              from python_tests.git_refresh_server import exercise
              print(json.dumps(exercise(*payload)))
              return
          if method == "GIT_HOST":
              from pathlib import Path
              sys.path.insert(0, str(Path(sys.argv[1]).parent))
              from python_tests.git_host_server import requests
              print(json.dumps(await requests(headers, payload, fail_event)))
              return
          if any(re.fullmatch(r"/issues/[0-9]+[.]pdf", path) for path in paths):
              import python_core_issue_pdf
              from unittest.mock import Mock
              render = Mock(wraps=python_core_issue_pdf._render)
              python_core_issue_pdf._render = render
          if fail_event:
              from python_core_server import Writer
              execute = Writer.execute

              def interrupt(self, sql, args=()):
                  if sql.lstrip().startswith(("INSERT INTO project_sprint_events", "UPDATE imports SET settings=",
                                              "INSERT INTO python_file_notifications", "INSERT INTO python_wiki_notifications",
                                              "INSERT INTO python_content_notifications", "INSERT INTO python_forum_notifications")):
                      raise ValueError("Simulated write failure")
                  return execute(self, sql, args)

              Writer.execute = interrupt
          if fail_render:
              import python_catalog
              python_catalog.MAX_BODY = 1
          app = create_app()
          if app.registry:
              import os
              from functools import partial
              from python_core_repository_git import worker
              # The isolated fixture has one OS user. Simulate only the separate worker UID.
              worker.MirrorRoot = partial(worker.MirrorRoot, worker_uid=os.geteuid() + 1)
          if method in ("PROJECT_JOB", "PROJECT_RETRY", "PROJECT_LOCAL_JOB"):
              from python_core_project_jobs import DeletionFailed, retry_failed, run_next
              from python_core_projects import ProjectUnavailable
              try:
                  if method == "PROJECT_RETRY":
                      retry_failed(app.database, payload, app.files)
                      result = "queued"
                  else:
                      local = method == "PROJECT_LOCAL_JOB"
                      result = "completed" if run_next(app.database, app.files, local=local) else "empty"
              except ProjectUnavailable:
                  result = "denied"
              except DeletionFailed:
                  result = "failed"
              except ValueError as error:
                  if str(error) != "Scheduled project content changed":
                      raise
                  result = "changed"
              print(json.dumps([result]))
              return
          if method in ("USER_MAIL", "USER_LOCAL_MAIL"):
              from unittest.mock import patch
              from python_core_user_mail import local_queue, queue
              mailer = local_queue if method == "USER_LOCAL_MAIL" else queue
              with patch("smtplib.SMTP") as relay:
                  while mailer.deliver_next(app.database, 1234):
                      pass
                  print(json.dumps([str(call.args[0]["To"]) for call in relay.return_value.send_message.call_args_list]))
              return
          if method in ("PROJECT_MAIL", "PROJECT_LOCAL_MAIL"):
              from unittest.mock import patch
              from python_core_project_mail import deliver_next
              with patch("smtplib.SMTP") as relay:
                  local = method == "PROJECT_LOCAL_MAIL"
                  outcomes = [deliver_next(app.database, 1234, local=local) for _ in range(3)]
                  print(json.dumps([*outcomes, relay.return_value.send_message.call_count]))
              return
          if method == "DEFER_DELETE":
              import python_core_storage
              def unavailable(*args):
                  raise OSError("Simulated cleanup interruption")
              python_core_storage.clean_one = unavailable
              method = "DELETE"
          if method == "CLEAN":
              from python_core_storage import clean_one
              print(json.dumps([clean_one(app.database, app.files) for _ in range(2)]))
              return
          if method in ("WORKERS", "CREATION_MAIL", "MENTION_MAIL", "FILE_MAIL", "DELETE_EVENTS", "WIKI_EVENTS",
                        "CONTENT_EVENTS", "FORUM_EVENTS", "ATTACHMENT_EVENTS"):
              from unittest.mock import patch
              from python_core_issue_mail import queue, updates
              from python_core_webhooks import deliver_next
              with patch("smtplib.SMTP") as relay, patch("python_core_webhook_http.post", return_value="sent") as post:
                  if method in ("WIKI_EVENTS", "CONTENT_EVENTS", "FORUM_EVENTS"):
                      if method == "WIKI_EVENTS":
                          from python_core_wiki_mail import queue as notices
                      elif method == "CONTENT_EVENTS":
                          from python_core_content_mail import queue as notices
                      else:
                          from python_core_forum_mail import queue as notices
                      notice = notices.deliver_next(app.database, 1234)
                      hook = deliver_next(app.database, None)
                      print(json.dumps([notice, hook, relay.return_value.send_message.call_count, post.call_count]))
                      return
                  if method == "ATTACHMENT_EVENTS":
                      assert [deliver_next(app.database, None) for _ in range(4)] == ["sent"] * 3 + ["empty"]
                      print(json.dumps([len(json.loads(call.args[2])["data"]["journal"]["details"])
                                        for call in post.call_args_list]))
                      return
                  if method == "DELETE_EVENTS":
                      outcomes = [deliver_next(app.database, None) for _ in range(3)]
                      print(json.dumps([*outcomes, post.call_count]))
                      return
                  if method == "FILE_MAIL":
                      import python_core_file_mail
                      from python_catalog import ApiDisabled
                      try:
                          print(json.dumps([python_core_file_mail.deliver_next(app.database, 1234)]))
                      except ApiDisabled:
                          assert not relay.called
                          print(json.dumps(["disabled"]))
                          return
                      assert relay.return_value.send_message.call_count == 1
                      return
                  if method == "MENTION_MAIL":
                      for notices in (queue, updates):
                          while notices.deliver_next(app.database, 1234):
                              pass
                      print(json.dumps([str(call.args[0]["To"]) for call in relay.return_value.send_message.call_args_list]))
                      return
                  if method == "CREATION_MAIL":
                      sent = queue.deliver_next(app.database, 1234)
                      assert relay.return_value.send_message.call_count == 1
                      mail = relay.return_value.send_message.call_args.args[0]
                      print(json.dumps([sent, mail.get_body(("html",)).get_content(),
                                        mail["Message-ID"], mail["References"]]))
                      return
                  sent = updates.deliver_next(app.database, 1234)
                  assert relay.return_value.send_message.call_count == 1
                  outcomes = [deliver_next(app.database, None) for _ in range(2)]
                  mail = relay.return_value.send_message.call_args.args[0]
                  print(json.dumps([sent, *outcomes, post.call_count, mail.get_body(("plain",)).get_content(),
                                    mail.get_body(("html",)).get_content(), mail["Message-ID"], mail["References"]]))
                  return
          if method == "BROWSER":
              async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                           base_url="https://www.example.com") as client:
                  request = "GET" if payload is None else "POST"
                  if "X-CSRF-Token" in headers:
                      if isinstance(payload, str):
                          headers["Content-Type"] = "application/octet-stream"
                          response = await client.post(paths[0], headers=headers, content=payload.encode())
                      else:
                          response = await client.post(paths[0], headers=headers, json=payload)
                  else:
                      files = None
                      if payload and "batch" in payload:
                          files = [("files[]", (name, content.encode(), "text/plain")) for name, content in payload.pop("batch")]
                      elif payload and "upload" in payload:
                          field, name, content = payload.pop("upload")
                          files = {field: (name, content.encode(), "text/plain")}
                      response = await client.request(request, paths[0], headers=headers, data=payload, files=files)
                  cookie = response.headers.get("set-cookie")
                  flags = ("Secure", "HttpOnly", "Path=/", "SameSite=Strict")
                  if response.headers.get("content-type") == "application/zip" and paths[0].startswith("/attachments/"):
                      import io, zipfile
                      with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
                          content = json.dumps({name: archive.read(name).decode() for name in archive.namelist()})
                  else:
                      content = response.text
                  print(json.dumps(dict(status=response.status_code, html=content,
                                        location=response.headers.get("location"), cache=response.headers.get("cache-control"),
                                        cookie=cookie.split(";", 1)[0] if cookie else None,
                                        protected=bool(cookie and all(x in cookie for x in flags)))))
              return
          results = []
          async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                       base_url=("https" if headers else "http") + "://www.example.com") as client:
              for path in paths:
                  route = path.partition("?")[0]
                  form = (route.startswith(("/versions/", "/issue_categories/", "/users", "/groups", "/memberships",
                                            "/projects/", "/queries", "/my/account", "/custom_fields", "/enumerations",
                                            "/roles", "/workflows", "/trackers", "/issue_statuses"))
                          and not route.endswith((".json", ".xml", ".csv")))
                  selection = route in ("/issues/context_menu", "/issues/context_menu/watchers",
                                        "/issues/bulk_edit", "/issues/bulk_update", "/issues/bulk_delete")
                  time_form = re.fullmatch(r"(?:/(?:projects|issues)/[^/]+)?/time_entries(?:/[^.]+)?", route)
                  csv_form = route.startswith("/imports") or route.endswith("/imports/new")
                  form = form or selection or time_form or csv_form or route == "/admin/projects"
                  if form and payload is not None and not re.fullmatch(r"/projects/[^/]+/issues(?:/new)?", route):
                      incoming = {"Origin": "https://www.example.com", **headers}
                      data, files = payload, None
                      if (time_form or csv_form or route.endswith("/files")) and "upload" in payload:
                          data = payload.copy()
                          field, name, content = data.pop("upload")
                          files = {field: (name, content.encode(), "text/csv" if csv_form else "text/plain")}
                      response = await client.request(method, path, headers=incoming, data=data, files=files)
                  elif route.endswith(".xml") and isinstance(payload, str):
                      incoming = {**headers, "Content-Type": "application/xml"}
                      response = await client.request(method, path, headers=incoming, content=payload.encode())
                  elif path.startswith("/uploads."):
                      incoming = {**headers, "Content-Type": "application/octet-stream"}
                      response = await client.post(path, headers=incoming, content=payload.encode())
                  else:
                      response = await client.request(method, path, headers=headers, json=payload)
                  if path == "/trackers.json" and not headers and response.status_code == 200:
                      head = await client.head(path)
                      assert head.status_code == 200 and not head.content
                      assert head.headers["content-length"] == str(len(response.content))
                      check = await client.get(path, headers={"If-None-Match": response.headers["etag"]})
                      assert check.status_code == 304 and not check.content
                  results.append(dict(status=response.status_code, media=response.headers.get("content-type"),
                                      cache=response.headers.get("cache-control"), location=response.headers.get("location"),
                                      digest=hashlib.sha256(response.content).hexdigest()))
                  if response.status_code == 200 and re.fullmatch(
                          r"(?:/projects/[^/]+)?/(?:issues|time_entries)(?:/report(?:/[^/]+)?|/changes|/gantt|/calendar)?"
                          r"(?:[.](?:html|atom|csv|pdf|png))?|/issues/[0-9]+(?:[.](?:html|atom|pdf))?", route):
                      if route.endswith((".pdf", ".png")):
                          results[-1]["signature"] = response.content[:8].hex()
                          if re.fullmatch(r"/issues/[0-9]+[.]pdf", path):
                              # Check the private notes passed to the real PDF renderer.
                              results[-1]["listing"] = json.dumps(render.call_args.args[0])
                      else:
                          results[-1]["listing"] = response.text
                  if response.status_code == 200 and re.fullmatch(
                          r"/projects/[^/]+/issues/(?:board(?:/limits)?|backlog|sprints/[^/]+)|/issues/(?:[0-9]+/edit|preview)"
                          r"|(?:/projects/[^/]+)?/issues/(?:new|[0-9]+/copy)",
                          route):
                      results[-1]["listing"] = response.text
                  if (selection or time_form or csv_form) and response.status_code in (200, 422):
                      results[-1]["listing"] = response.text
                  if form and response.status_code == 200:
                      if route == "/admin/projects" or route.endswith(("/settings/activities", "/copy")):
                          results[-1]["listing"] = response.text
                      if "/roadmap" in route or route.startswith("/versions/"):
                          spent = re.search(r'<p>(?:<a href="[^"]+">)?([0-9.]+) h spent(?:</a>)?</p>', response.text)
                          results[-1].update(public_task="Public task" in response.text,
                                             private_task="Private task" in response.text,
                                             wiki_link="Wiki · CookBook documentation" in response.text,
                                             spent=spent[1] if spent else None)
                      for field in ("revision", "review"):
                          token = re.search('name="' + field + '" value="([a-f0-9]{64})"', response.text)
                          results[-1][field] = token[1] if token else None
                      results[-1]["rows"] = re.findall('id="((?:group|member)-[0-9]+)"', response.text)
          print(json.dumps(results))

      asyncio.run(run())
    PYTHON
  end
end
