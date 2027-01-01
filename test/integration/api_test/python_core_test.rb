# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require_relative 'python_reminder_comparison'
require 'open3'

class Redmine::ApiTest::PythonCoreTest < Redmine::ApiTest::Base
  include ActiveJob::TestHelper
  include PythonReminderComparison
  self.use_transactional_tests = false

  CATALOG = %w[
    /issue_statuses /trackers /enumerations/issue_priorities
    /enumerations/document_categories /enumerations/time_entry_activities
  ].freeze

  def setup
    super
    skip 'Native catalog currently uses SQLite' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    @previous_login = Setting.login_required
    Setting.login_required = '0'
    User.anonymous
  end

  def teardown
    Setting.login_required = @previous_login if @previous_login
    super
  end

  def queue_adapter_for_test
    prefixes = %w[test_project_writes_ test_project_deletion_ test_file_writes_ test_content_notices_ test_content_webhooks_
                  test_relation_callbacks_ test_issue_creation_ test_issue_attachment_ test_issue_updates_ test_issue_deletion_
                  test_time_entry_webhooks_ test_version_callbacks_ test_wiki_writes_]
    ActiveJob::QueueAdapters::TestAdapter.new if name.start_with?(*prefixes)
  end

  PROJECT_STATE = [
    'SELECT id,name,identifier,description,homepage,parent_id,lft,rgt,status,is_public,inherit_members,' \
    'default_version_id,default_assigned_to_id,default_issue_query_id FROM projects ORDER BY id',
    'SELECT project_id,name FROM enabled_modules ORDER BY 1,2',
    'SELECT project_id,tracker_id FROM projects_trackers ORDER BY 1,2',
    'SELECT project_id,custom_field_id FROM custom_fields_projects ORDER BY 1,2',
    'SELECT project_id,start_page FROM wikis ORDER BY 1,2',
    "SELECT customized_id,custom_field_id,value FROM custom_values WHERE customized_type='Project' ORDER BY 1,2,3",
    'SELECT m.project_id,m.user_id,r.role_id,source.project_id,source.user_id FROM members m ' \
    'JOIN member_roles r ON r.member_id=m.id LEFT JOIN member_roles origin ON origin.id=r.inherited_from ' \
    'LEFT JOIN members source ON source.id=origin.member_id ORDER BY 1,2,3,4,5',
    'SELECT id,fixed_version_id,lock_version FROM issues ORDER BY id',
    'SELECT j.journalized_id,j.user_id,d.old_value,d.value FROM journal_details d ' \
    "JOIN journals j ON j.id=d.journal_id WHERE d.prop_key='fixed_version_id' ORDER BY d.id"
  ].freeze

  TIME_STATE = [
    'SELECT id,datetime(created_on),datetime(updated_on) FROM time_entries ORDER BY id',
    "SELECT id,customized_id,custom_field_id,value FROM custom_values WHERE customized_type='TimeEntry' ORDER BY id",
    "SELECT id,container_type,container_id FROM attachments WHERE container_type='CustomValue' ORDER BY id"
  ].freeze

  ISSUE_STATE = [
    'SELECT id,project_id,author_id,tracker_id,status_id,priority_id,subject,description,assigned_to_id,category_id,' \
    'fixed_version_id,estimated_hours,done_ratio,start_date,due_date,is_private,root_id,lft,rgt,parent_id,lock_version,' \
    'datetime(created_on),datetime(updated_on),datetime(closed_on) FROM issues ORDER BY id',
    "SELECT customized_id,custom_field_id,value FROM custom_values WHERE customized_type='Issue' ORDER BY 1,2,3",
    "SELECT watchable_id,user_id FROM watchers WHERE watchable_type='Issue' ORDER BY 1,2",
    "SELECT id,journalized_id,user_id,notes,private_notes,datetime(created_on),datetime(updated_on) FROM journals " \
    "WHERE journalized_type='Issue' ORDER BY id",
    'SELECT journal_id,property,prop_key,old_value,value FROM journal_details ORDER BY id',
    'SELECT id,issue_id,project_id,user_id,author_id,activity_id,hours,comments,spent_on,tyear,tmonth,tweek,' \
    'datetime(created_on),datetime(updated_on) FROM time_entries ORDER BY id',
    "SELECT customized_id,custom_field_id,value FROM custom_values WHERE customized_type='TimeEntry' ORDER BY 1,2,3",
    'SELECT changeset_id,issue_id FROM changesets_issues ORDER BY 1,2',
    "SELECT reactable_type,reactable_id,user_id FROM reactions WHERE reactable_type IN ('Issue','Journal') ORDER BY id",
    'SELECT id,issue_from_id,issue_to_id,relation_type,delay FROM issue_relations ORDER BY id',
    "SELECT id,container_id,filename,description,content_type,disk_filename,disk_directory,digest,downloads," \
    "author_id,datetime(created_on) " \
    "FROM attachments WHERE container_type='Issue' ORDER BY id",
    'SELECT issue_id,project_sprint_id FROM issue_sprint_assignments ORDER BY issue_id',
    'SELECT id,issue_id,project_id,active,version,last_move_version FROM git_host_change_request_issue_links ORDER BY id'
  ].freeze

  WIKI_STATE = [
    'SELECT id,start_page FROM wikis ORDER BY id',
    'SELECT id,wiki_id,title,protected,parent_id,datetime(created_on) FROM wiki_pages ORDER BY id',
    'SELECT id,page_id,author_id,text,comments,version,datetime(updated_on) FROM wiki_contents ORDER BY id',
    'SELECT wiki_content_id,page_id,author_id,hex(data),compression,comments,version,datetime(updated_on) ' \
    'FROM wiki_content_versions ORDER BY id',
    'SELECT wiki_id,title,redirects_to_wiki_id,redirects_to FROM wiki_redirects ORDER BY id',
    "SELECT watchable_id,user_id FROM watchers WHERE watchable_type='WikiPage' ORDER BY id",
    "SELECT id,container_id,filename,description,content_type FROM attachments WHERE container_type='WikiPage' ORDER BY id"
  ].freeze

  VERSION_STATE = (ISSUE_STATE + [
    'SELECT id,project_id,name,description,status,effective_date,sharing,wiki_page_title,' \
    'datetime(created_on),datetime(updated_on) FROM versions ORDER BY id',
    "SELECT customized_id,custom_field_id,value FROM custom_values WHERE customized_type='Version' ORDER BY 1,2,3",
    'SELECT id,parent_id,lft,rgt,default_version_id FROM projects ORDER BY id'
  ]).freeze

  test 'issue deletion removes nested dependencies and preserves unrelated records' do
    https!
    user = User.generate!(:language => 'en')
    role = Role.generate!(:permissions => [:view_issues, :delete_issues], :issues_visibility => 'default')
    role.set_permission_trackers :delete_issues, [1]
    role.save!
    project = Project.generate!(:enabled_module_names => %w[issue_tracking time_tracking], :tracker_ids => [1, 2])
    User.add_to_project(user, project, role)
    token = Token.create!(:user => user, :action => 'api')
    sprint = ProjectSprint.create!(:project => project, :name => 'Work', :starts_on => Date.current,
                                   :ends_on => Date.current + 7)
    Rails.logger.silence do
      with_settings(:notified_events => [], :webhooks_enabled => '0', :parent_issue_done_ratio => 'derived') do
        attrs = {:project => project, :tracker_id => 1, :author => user, :status_id => 1}
        parent = Issue.generate!(attrs.dup)
        branch = Issue.generate!(attrs.merge(:parent_issue_id => parent.id))
        child = Issue.generate!(attrs.merge(:tracker_id => 2, :parent_issue_id => branch.id, :done_ratio => 75))
        sibling = Issue.generate!(attrs.merge(:parent_issue_id => parent.id, :done_ratio => 15))
        IssueRelation.create!(:issue_from => child, :issue_to => sibling, :relation_type => 'relates')
        IssueSprintAssignment.create!(:issue => child, :project_sprint => sprint)
        child.add_watcher(user)
        child.init_journal(user, 'Work')
        child.update!(:subject => 'Revised')
        entry = TimeEntry.generate!(:issue => child, :custom_field_values => {10 => '1'})
        Issue.where(:project => project).update_all(:updated_on => 1.hour.ago)
        steps = [
          [:delete, "/issues/#{child.id}.json", nil, 403],
          [:delete, "/issues/#{branch.id}.xml", nil, 204],
          [:delete, "/issues/#{branch.id}.json", nil, 404]
        ]
        assert_issue_changes(steps, {'X-Redmine-API-Key' => token.value})
        assert_not TimeEntry.exists?(entry.id)
        assert_equal [sibling.id], parent.reload.children.ids
        assert_equal 15, parent.done_ratio
        assert_equal branch.id.to_s, parent.journals.last.details.first.old_value
      end
    end
  ensure
    https!(false)
    token&.destroy!
    project&.reload&.destroy!
    role&.destroy!
    user&.destroy!
  end

  test 'issue deletion keeps or reassigns time for entire branches' do
    https!
    user = User.generate!(:language => 'en', :admin => true)
    project = Project.generate!(:enabled_module_names => %w[issue_tracking time_tracking], :tracker_ids => [1])
    token = Token.create!(:user => user, :action => 'api')
    remote = Project.generate!(:enabled_module_names => %w[issue_tracking time_tracking], :tracker_ids => [1])
    Rails.logger.silence do
      with_settings(:notified_events => [], :webhooks_enabled => '0', :timelog_required_fields => [],
                    :cross_project_subtasks => 'system') do
        attrs = {:project => project, :tracker_id => 1, :author => user, :status_id => 1}
        source, target, other = Array.new(3) {Issue.generate!(attrs.dup)}
        nested = Issue.generate!(attrs.merge(:project => remote, :parent_issue_id => source.id))
        entries = [source, nested, other].map {|issue| TimeEntry.generate!(:issue => issue, :hours => 1)}
        with_settings(:timelog_required_fields => ['issue_id']) do
          steps = [
            [:delete, "/issues/#{source.id}.json?todo=nullify", nil, 406],
            [:delete, "/issues/#{source.id}.json?todo=reassign&reassign_to_id=#{nested.id}", nil, 406],
            [:delete, "/issues/#{source.id}.json?todo=reassign&reassign_to_id=999999", nil, 406]
          ]
          assert_issue_changes(steps, {'X-Redmine-API-Key' => token.value})
        end
        steps = [
          [:delete, "/issues/#{source.id}.json?todo=reassign&reassign_to_id=#{target.id}", nil, 204],
          [:delete, "/issues/#{other.id}.xml?todo=nullify", nil, 204]
        ]
        assert_issue_changes(steps, {'X-Redmine-API-Key' => token.value})
        assert_equal [target.id, target.id, nil], entries.map {|entry| entry.reload.issue_id}
        assert_equal [project.id], entries.map(&:project_id).uniq
      end
    end
  ensure
    https!(false)
    token&.destroy!
    remote&.reload&.destroy!
    project&.reload&.destroy!
    user&.destroy!
  end

  test 'issue deletion in bulk handles selected descendants, siblings and shared logged time' do
    https!
    user = User.generate!(:language => 'en', :admin => true)
    project = Project.generate!(:enabled_module_names => %w[issue_tracking time_tracking], :tracker_ids => [1])
    token = Token.create!(:user => user, :action => 'api')
    with_settings(:notified_events => [], :webhooks_enabled => '0', :timelog_required_fields => []) do
      attrs = {:project => project, :tracker_id => 1, :author => user, :status_id => 1}
      parent = Issue.generate!(attrs.dup)
      first, last, keep = Array.new(3) {Issue.generate!(attrs.merge(:parent_issue_id => parent.id))}
      nested = Issue.generate!(attrs.merge(:parent_issue_id => first.id))
      extra = Issue.generate!(attrs.dup)
      entries = [first, nested, last, extra].map {|issue| TimeEntry.generate!(:issue => issue, :hours => 2)}
      Issue.where(:project => project).update_all(:updated_on => 1.hour.ago)
      selection = [last, nested, first].map {|issue| "ids[]=#{issue.id}"}.join('&')
      steps = [
        [:delete, "/issues.json?#{selection}&todo=reassign&reassign_to_id=#{nested.id}", nil, 406],
        [:delete, "/issues.json?#{selection}&todo=reassign&reassign_to_id=#{keep.id}", nil, 204],
        [:delete, "/issues.xml?ids[]=#{extra.id}&ids[]=#{keep.id}&todo=nullify", nil, 204]
      ]
      assert_issue_changes(steps, {'X-Redmine-API-Key' => token.value})
      assert_empty parent.reload.children
      assert_equal [nil] * 4, entries.map {|entry| entry.reload.issue_id}
    end
  ensure
    https!(false)
    token&.destroy!
    project&.reload&.destroy!
    user&.destroy!
  end

  test 'issue deletion compares parent mail and subscriber events with Rails' do
    https!
    user = User.generate!(:language => 'en', :admin => true)
    user.pref.update!(:no_self_notified => '1')
    reader = User.generate!(:language => 'en', :mail_notification => 'all')
    project = Project.generate!(:enabled_module_names => %w[issue_tracking time_tracking], :tracker_ids => [1])
    role = Role.generate!(:permissions => [:view_issues, :view_time_entries, :use_webhooks], :time_entries_visibility => 'all')
    User.add_to_project(reader, project, role)
    token = Token.create!(:user => user, :action => 'api')
    hook = Webhook.new(:user => reader, :events => %w[issue.deleted issue.updated time_entry.deleted], :active => true,
                       :url => 'https://receiver.example/deletions')
    hook.save!(:validate => false)
    hook.projects << project
    Rails.logger.silence do
      with_settings(:notified_events => %w[issue_updated], :webhooks_enabled => '1',
                    :protocol => 'https', :host_name => 'redmine.example') do
        attrs = {:project => project, :tracker_id => 1, :author => user, :status_id => 1}
        parent = Issue.generate!(attrs.merge(:subject => 'Remaining'))
        branch = Issue.generate!(attrs.merge(:parent_issue_id => parent.id, :subject => 'Branch'))
        leaf = Issue.generate!(attrs.merge(:parent_issue_id => branch.id, :subject => 'Leaf', :estimated_hours => 2,
                                           :start_date => '2026-12-05', :done_ratio => 80))
        [leaf, branch, branch].each do |issue|
          TimeEntry.generate!(:issue => issue, :user => user, :project => project, :hours => 1, :activity_id => 9)
        end
        Issue.generate!(attrs.merge(:parent_issue_id => branch.id, :subject => 'Second', :estimated_hours => 1,
                                    :start_date => '2026-12-06', :done_ratio => 20))
        Issue.where(:project => project).update_all(:updated_on => 1.hour.ago)
        clear_enqueued_jobs
        before = ActionMailer::Base.deliveries.size
        steps = [[:delete, "/issues/#{branch.id}.json", nil, 204]]
        assert_resource_writes(steps, {'X-Redmine-API-Key' => token.value}, :issue, []) do |path, result|
          jobs = enqueued_jobs.select {|job| job[:job] == WebhookJob}
          assert_equal jobs.pluck(:args), result.fetch('hooks'), path
          assert_equal 3, jobs.count {|job| JSON.parse(job[:args].last)['type'] == 'issue.deleted'}
          assert_equal 3, jobs.count {|job| JSON.parse(job[:args].last)['type'] == 'time_entry.deleted'}
          perform_enqueued_jobs(:only => Mailer::DeliveryJob)
          messages = ActionMailer::Base.deliveries.drop(before)
          assert_equal messages.map {|mail| [mail.to.first, mail.subject]}, result.fetch('notification_mail')
          assert_equal [reader.mail], messages.flat_map(&:to)
        end
        first, second = Array.new(2) {Issue.generate!(attrs.dup)}
        child = Issue.generate!(attrs.merge(:parent_issue_id => first.id))
        TimeEntry.generate!(:issue => second, :user => user, :project => project, :hours => 1, :activity_id => 9)
        clear_enqueued_jobs
        selection = [first, child, second].map {|issue| "ids[]=#{issue.id}"}.join('&')
        steps = [[:delete, "/issues.json?#{selection}", nil, 204]]
        assert_resource_writes(steps, {'X-Redmine-API-Key' => token.value}, :issue, []) do |path, result|
          jobs = enqueued_jobs.select {|job| job[:job] == WebhookJob}
          assert_equal jobs.pluck(:args), result.fetch('hooks'), path
          assert_equal 3, jobs.count {|job| JSON.parse(job[:args].last)['type'] == 'issue.deleted'}
          assert_equal 1, jobs.count {|job| JSON.parse(job[:args].last)['type'] == 'time_entry.deleted'}
        end
      end
    end
  ensure
    https!(false)
    hook&.destroy!
    token&.destroy!
    project&.reload&.destroy!
    role&.destroy!
    reader&.destroy!
    user&.destroy!
  end

  test 'issue attachment fields follow tracker and project scope across moves' do
    https!
    set_tmp_attachments_directory
    user = User.generate!(:language => 'en')
    role = Role.generate!(:permissions => [:view_issues, :add_issues, :edit_issues])
    source, target = Array.new(2) {Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1, 2])}
    [source, target].each {|project| User.add_to_project(user, project, role)}
    token = Token.create!(:user => user, :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    local = IssueCustomField.generate!(:project_ids => [source.id], :tracker_ids => [1],
                                       :is_for_all => false, :field_format => 'attachment')
    shared = IssueCustomField.generate!(:project_ids => [source.id, target.id], :tracker_ids => [1, 2],
                                        :is_for_all => false, :field_format => 'attachment')
    issue = Issue.generate!(:project => source, :tracker_id => 1, :author => user)
    child = Issue.generate!(:project => source, :tracker_id => 1, :author => user, :parent_issue_id => issue.id)
    files = []
    seed = %w[original.txt retained.txt child.txt].map do |name|
      data = SecureRandom.hex(16)
      upload = mock_file_with_options(:original_filename => name, :content_type => 'text/plain',
                                      :content => data, :size => data.bytesize)
      files << Attachment.create!(:author => user, :file => upload)
      [files.last.id, data]
    end
    issue.reload.custom_field_values = {local.id => {:token => files.first.token}, shared.id => {:token => files.second.token}}
    issue.save!
    child.reload.custom_field_values = {local.id => {:token => files.last.token}}
    child.save!
    owners = files.map {|file| file.reload.container_id}
    assert_equal 3, owners.compact.uniq.size
    path = "/issues/#{issue.id}"
    steps = [
      [:patch, "#{path}.json", {:tracker_id => 2}, 204],
      [:put, "#{path}.xml", {:project_id => target.id}, 204],
      [:patch, "#{path}.json", {:project_id => source.id, :tracker_id => 1}, 204]
    ]
    state = ISSUE_STATE + [
      "SELECT id,customized_id,custom_field_id,value FROM custom_values WHERE custom_field_id IN (#{local.id},#{shared.id}) ORDER BY id",
      "SELECT id,container_type,container_id FROM attachments WHERE id IN (#{files.map(&:id).join(',')}) ORDER BY id"
    ]
    with_settings(:notified_events => [], :webhooks_enabled => '0') do
      assert_resource_writes(steps, headers, :issue, [], :seed => seed, :callback_state => state) do |url, result|
        state.zip(result.fetch('stored_state')).each do |sql, rows|
          assert_equal ActiveRecord::Base.connection.select_rows(sql), rows, "#{url} #{sql}"
        end
        assert_equal seed.map {|_, data| Digest::SHA256.hexdigest(data)}.sort, result.fetch('disk_digests')
        assert_equal url.end_with?('.xml') ? target.id : source.id, child.reload.project_id
      end
    end
    assert_equal owners, files.map {|file| file.reload.container_id}
    assert_nil files.first.container
    assert_nil files.last.container
    assert_not files.first.visible?(user)
    assert_not files.last.visible?(user)
    assert_equal issue, files.second.container.customized
    assert_equal files.second.id.to_s, issue.reload.custom_field_value(shared)
    assert_nil issue.custom_field_value(local)
    assert_nil child.reload.custom_field_value(local)
    files.zip(seed).each {|file, (_, data)| assert_equal data, File.binread(file.diskfile)}
  ensure
    https!(false)
    token&.destroy!
    source&.reload&.destroy!
    target&.reload&.destroy!
    local&.destroy!
    shared&.destroy!
    Attachment.where(:id => files.map(&:id)).destroy_all if files
    role&.destroy!
    user&.destroy!
  end

  test 'issue updates move between projects and remap fields and dependent rows' do
    https!
    user = User.generate!(:language => 'en')
    role = Role.generate!(:permissions => [:view_issues, :add_issues, :edit_issues, :add_issue_notes])
    source = Project.generate!(:enabled_module_names => %w[issue_tracking time_tracking], :tracker_ids => [1])
    target = Project.generate!(:enabled_module_names => %w[issue_tracking time_tracking], :tracker_ids => [2])
    [source, target].each {|project| User.add_to_project(user, project, role)}
    token = Token.create!(:user => user, :action => 'api')
    from = IssueCategory.create!(:project => source, :name => 'Interface')
    to = IssueCategory.create!(:project => target, :name => from.name)
    version = Version.generate!(:project => source)
    old_field = IssueCustomField.generate!(:project_ids => [source.id], :tracker_ids => [1], :default_value => 'old')
    new_field = IssueCustomField.generate!(:project_ids => [target.id], :tracker_ids => [2], :default_value => 'new')
    sprint = ProjectSprint.create!(:project => source, :name => 'First', :starts_on => Date.current,
                                   :ends_on => Date.current + 7)
    Rails.logger.silence do
      with_settings(:notified_events => [], :webhooks_enabled => '0', :cross_project_issue_relations => '0') do
        issue = Issue.generate!(:project => source, :author => user, :tracker_id => 1, :status_id => 1,
                                :category => from, :fixed_version => version)
        other = Issue.generate!(:project => source, :tracker_id => 1, :status_id => 1)
        IssueRelation.create!(:issue_from => issue, :issue_to => other, :relation_type => 'relates')
        entry = TimeEntry.generate!(:issue => issue)
        IssueSprintAssignment.create!(:issue => issue, :project_sprint => sprint)
        issue.update_columns(:updated_on => 1.hour.ago)
        path = "/issues/#{issue.id}.json"
        steps = [
          [:put, path, {:project_id => target.identifier, :category_id => from.id, :notes => 'Move'}, 204],
          [:patch, path, {:project_id => source.id, :lock_version => issue.lock_version}, 422]
        ]
        assert_issue_changes(steps, {'X-Redmine-API-Key' => token.value})
        assert_equal target, issue.reload.project
        assert_equal 2, issue.tracker_id
        assert_equal to, issue.category
        assert_nil issue.fixed_version
        assert_equal 'new', issue.custom_field_value(new_field)
        assert_equal target, entry.reload.project
        assert_empty issue.relations
        assert_not IssueSprintAssignment.exists?(:issue_id => issue.id)
      end
    end
  ensure
    https!(false)
    token&.destroy!
    old_field&.destroy!
    new_field&.destroy!
    source&.reload&.destroy!
    target&.reload&.destroy!
    role&.destroy!
    user&.destroy!
  end

  test 'issue updates transfer a branch and reject a disabled grandchild tracker' do
    https!
    user = User.generate!(:language => 'en')
    role = Role.generate!(:permissions => [:view_issues, :add_issues, :edit_issues])
    source, target = Array.new(2) do
      Project.generate!(:enabled_module_names => %w[issue_tracking time_tracking], :tracker_ids => [1, 2])
    end
    limited = Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1])
    [source, target, limited].each {|project| User.add_to_project(user, project, role)}
    token = Token.create!(:user => user, :action => 'api')
    from = IssueCategory.create!(:project => source, :name => 'Tests')
    to = IssueCategory.create!(:project => target, :name => from.name)
    version = Version.generate!(:project => source)
    field = IssueCustomField.generate!(:project_ids => [target.id], :tracker_ids => [2], :default_value => 'new')
    Rails.logger.silence do
      with_settings(:notified_events => [], :webhooks_enabled => '0', :cross_project_subtasks => 'disabled') do
        attrs = {:project => source, :author => user, :tracker_id => 1, :status_id => 1}
        root = Issue.generate!(attrs.dup)
        branch = Issue.generate!(attrs.merge(:parent_issue_id => root.id))
        child = Issue.generate!(attrs.merge(:parent_issue_id => branch.id, :category => from))
        leaf = Issue.generate!(attrs.merge(:parent_issue_id => child.id, :tracker_id => 2, :fixed_version => version,
                                          :done_ratio => 65, :start_date => '2026-10-01'))
        entry = TimeEntry.generate!(:issue => leaf)
        Issue.where(:project => source).update_all(:updated_on => 1.hour.ago)
        path = "/issues/#{branch.id}"
        limit = IssueBoardLimit.create!(:project => limited, :issue_status_id => 1, :maximum_issues => 2)
        assert_issue_changes([[:put, "#{path}.xml", {:project_id => limited.id}, 422]], {'X-Redmine-API-Key' => token.value})
        limit.update!(:project => target)
        assert_issue_changes([[:put, "#{path}.xml", {:project_id => target.id}, 422]], {'X-Redmine-API-Key' => token.value})
        limit.destroy!
        steps = [
          [:patch, "#{path}.json", {:project_id => limited.id}, 422],
          [:put, "#{path}.xml", {:project_id => target.identifier}, 204],
          [:patch, "#{path}.json", {:tracker_id => 2}, 204]
        ]
        assert_issue_changes(steps, {'X-Redmine-API-Key' => token.value})
        assert_empty root.reload.children
        assert_nil branch.reload.parent_id
        assert_equal target, child.reload.project
        assert_equal to, child.category
        assert_equal target, entry.reload.project
        assert_equal branch.id, leaf.reload.root_id
        assert_nil leaf.fixed_version
        assert_equal 'new', leaf.custom_field_value(field)
      end
    end
  ensure
    https!(false)
    token&.destroy!
    field&.destroy!
    limited&.reload&.destroy!
    target&.reload&.destroy!
    source&.reload&.destroy!
    role&.destroy!
    user&.destroy!
  end

  test 'issue updates preserve valid parent links and skip other project branches' do
    https!
    user = User.generate!(:language => 'en', :admin => true)
    source, target, other = Array.new(3) do
      Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1])
    end
    token = Token.create!(:user => user, :action => 'api')
    Rails.logger.silence do
      with_settings(:notified_events => [], :webhooks_enabled => '0', :cross_project_subtasks => 'system') do
        attrs = {:project => source, :author => user, :tracker_id => 1, :status_id => 1}
        root = Issue.generate!(attrs.dup)
        branch = Issue.generate!(attrs.merge(:parent_issue_id => root.id))
        child = Issue.generate!(attrs.merge(:parent_issue_id => branch.id))
        external = Issue.generate!(attrs.merge(:parent_issue_id => branch.id, :project => other))
        leaf = Issue.generate!(attrs.merge(:parent_issue_id => external.id))
        path = "/issues/#{branch.id}.json"
        assert_issue_changes([[:patch, path, {:project_id => target.id}, 204]], {'X-Redmine-API-Key' => token.value})
        assert_equal root.id, branch.reload.parent_id
        assert_equal target, child.reload.project
        assert_equal other, external.reload.project
        assert_equal source, leaf.reload.project
      end
    end
  ensure
    https!(false)
    token&.destroy!
    target&.reload&.destroy!
    other&.reload&.destroy!
    source&.reload&.destroy!
    user&.destroy!
  end

  test 'issue updates enforce destination limits and tracker workflow on moves' do
    https!
    user = User.generate!(:language => 'en')
    role = Role.generate!(:permissions => [:view_issues, :add_issues, :edit_issues])
    tracker = Tracker.create!(:name => 'Transfer', :default_status_id => 2)
    tracker.core_fields = Tracker::CORE_FIELDS - %w[priority_id done_ratio description]
    tracker.save!
    source = Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1, tracker.id])
    target = Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1, tracker.id])
    [source, target].each {|project| User.add_to_project(user, project, role)}
    token = Token.create!(:user => user, :action => 'api')
    WorkflowTransition.create!(:role_id => role.id, :tracker_id => tracker.id, :old_status_id => 2,
                               :new_status_id => 3, :author => true)
    Rails.logger.silence do
      with_settings(:notified_events => [], :webhooks_enabled => '0', :cross_project_issue_relations => '1') do
        issue = Issue.generate!(:project => source, :author => user, :tracker_id => 1, :status_id => 1,
                                :priority_id => 5, :done_ratio => 40, :description => 'Source')
        other = Issue.generate!(:project => source, :tracker_id => 1, :status_id => 1)
        IssueRelation.create!(:issue_from => other, :issue_to => issue, :relation_type => 'relates')
        Issue.generate!(:project => target, :tracker_id => 1, :status_id => 1, :is_private => true)
        IssueBoardLimit.create!(:project => target, :issue_status_id => 1, :maximum_issues => 1)
        issue.update_columns(:updated_on => 1.hour.ago)
        path = "/issues/#{issue.id}.xml"
        steps = [
          [:patch, path, {:project_id => target.id}, 422],
          [:put, path, {:tracker_id => tracker.id}, 204],
          [:patch, path, {:tracker_id => 1}, 204],
          [:put, path, {:project_id => target.id, :tracker_id => tracker.id, :status_id => 3}, 204]
        ]
        assert_issue_changes(steps, {'X-Redmine-API-Key' => token.value})
        assert_equal target, issue.reload.project
        assert_equal tracker, issue.tracker
        assert_equal IssuePriority.default, issue.priority
        assert_equal 0, issue.done_ratio
        assert_nil issue.description
        assert_equal 3, issue.status_id
        assert_equal 1, issue.relations.size
      end
    end
  ensure
    https!(false)
    token&.destroy!
    source&.reload&.destroy!
    target&.reload&.destroy!
    tracker&.destroy!
    role&.destroy!
    user&.destroy!
  end

  test 'issue updates recheck edit permissions when moving to a project with creation only' do
    https!
    user = User.generate!(:language => 'en')
    editor = Role.generate!(:permissions => [:view_issues, :edit_issues])
    reporter = Role.generate!(:permissions => [:view_issues, :add_issues])
    source = Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1])
    target = Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1])
    User.add_to_project(user, source, editor)
    User.add_to_project(user, target, reporter)
    token = Token.create!(:user => user, :action => 'api')
    Rails.logger.silence do
      with_settings(:notified_events => [], :webhooks_enabled => '0') do
        issue = Issue.generate!(:project => source, :author => user, :tracker_id => 1, :subject => 'Original')
        issue.update_columns(:updated_on => 1.hour.ago)
        attrs = {:project_id => target.id, :subject => 'Changed', :notes => 'Comment'}
        assert_issue_changes([[:patch, "/issues/#{issue.id}.json", attrs, 204]], {'X-Redmine-API-Key' => token.value})
        assert_equal target, issue.reload.project
        assert_equal 'Original', issue.subject
        assert_empty issue.journals.pluck(:notes).compact_blank
      end
    end
  ensure
    https!(false)
    token&.destroy!
    source&.reload&.destroy!
    target&.reload&.destroy!
    editor&.destroy!
    reporter&.destroy!
    user&.destroy!
  end

  test 'issue attachment fields match Rails on create, replace and clear' do
    https!
    set_tmp_attachments_directory
    user = User.generate!(:language => 'en')
    project = Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1])
    role = Role.generate!(:permissions => [:view_issues, :add_issues, :edit_issues])
    User.add_to_project(user, project, role)
    token = Token.create!(:user => user, :action => 'api')
    field = IssueCustomField.generate!(:project_ids => [project.id], :tracker_ids => [1],
                                       :field_format => 'attachment', :extensions_allowed => '.txt, pdf')
    issue = Issue.generate!(:project => project, :author => user, :tracker_id => 1)
    issue.update_column(:updated_on, 1.hour.ago)
    files = []
    seed = %w[created.txt initial.pdf rejected.png replacement.txt].map do |filename|
      content = SecureRandom.hex(16)
      upload = mock_file_with_options(:original_filename => filename, :content_type => 'text/plain',
                                      :content => content, :size => content.bytesize)
      files << Attachment.create!(:author => user, :file => upload)
      [files.last.id, content]
    end
    headers = {'X-Redmine-API-Key' => token.value}
    path = "/issues/#{issue.id}.json"
    attrs = files.map {|file| {:custom_field_values => {field.id.to_s => {:token => file.token}}}}
    steps = [
      [:post, "/projects/#{project.identifier}/issues.json", attrs.first.merge(:tracker_id => 1, :subject => 'New'), 201],
      [:patch, path, attrs.second, 204],
      [:put, path, attrs.third, 422],
      [:put, path, attrs.last, 204],
      [:put, path, {:custom_field_values => {field.id.to_s => {:blank => ''}}}, 204]
    ]
    state = ISSUE_STATE + [
      "SELECT id,customized_id,value FROM custom_values WHERE custom_field_id=#{field.id} ORDER BY id",
      "SELECT id,container_type,container_id,description FROM attachments WHERE id IN (#{files.map(&:id).join(',')}) ORDER BY id"
    ]
    with_settings(:notified_events => [], :webhooks_enabled => '0') do
      assert_resource_writes(steps, headers, :issue, [], :seed => seed, :callback_state => state) do |target, result|
        state.zip(result.fetch('stored_state')).each do |sql, rows|
          assert_equal ActiveRecord::Base.connection.select_rows(sql), rows, "#{target} #{sql}"
        end
        remaining = files.filter_map {|file| Digest::SHA256.file(file.diskfile).hexdigest if File.exist?(file.diskfile)}
        assert_equal remaining.sort, result.fetch('disk_digests')
      end
    end
    assert_equal [files.first.id, files.third.id], Attachment.where(:id => files.map(&:id)).order(:id).pluck(:id)
    assert_nil files.third.reload.container_type
    assert_equal 'CustomValue', files.first.reload.container_type
  ensure
    https!(false)
    token&.destroy!
    project&.reload&.destroy!
    field&.destroy!
    Attachment.where(:id => files.map(&:id)).destroy_all if files
    user&.destroy!
    role&.destroy!
  end

  test 'issue updates match Rails locks, transitions, journal details and private notes' do
    https!
    user = User.generate!(:language => 'en')
    user.pref.update!(:auto_watch_on => %w[issue_contributed_to])
    project = Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1])
    role = Role.generate!(:permissions => [:view_issues, :edit_own_issues, :edit_issues, :add_issue_notes,
                                           :set_notes_private, :add_issue_watchers, :set_own_issues_private])
    User.add_to_project(user, project, role)
    token = Token.create!(:user => user, :action => 'api')
    field = IssueCustomField.generate!(:project_ids => [project.id], :tracker_ids => [1], :default_value => 'stable')
    WorkflowTransition.create!(:role_id => role.id, :tracker_id => 1, :old_status_id => 1,
                               :new_status_id => 5, :author => true)
    WorkflowTransition.create!(:role_id => role.id, :tracker_id => 1, :old_status_id => 5, :new_status_id => 1)
    Rails.logger.silence do
      with_settings(:notified_events => [], :webhooks_enabled => '0') do
        issue = Issue.generate!(:project => project, :author => user, :tracker_id => 1, :status_id => 1)
        issue.update_columns(:updated_on => 1.hour.ago)
        path = "/issues/#{issue.id}.json"
        attrs = {:subject => 'Review', :description => "One\nTwo", :notes => 'Internal', :private_notes => true,
                 :assigned_to_id => 'me', :estimated_hours => '1:30', :is_private => true,
                 :custom_fields => [{:id => field.id, :value => 'beta'}], :lock_version => issue.lock_version}
        steps = [
          [:put, path, {:subject => ''}, 422],
          [:patch, path, attrs, 204],
          [:put, path, {:subject => 'Conflict', :lock_version => issue.lock_version}, 422],
          [:put, "/issues/#{issue.id}.xml", {:status_id => 5, :done_ratio => 100, :notes => 'Done'}, 204],
          [:patch, path, {:status_id => 1, :assigned_to_id => nil}, 204],
          [:put, path, {:custom_field_values => {field.id.to_s => 'final'}}, 204],
          [:patch, path, {:custom_field_values => {field.id.to_s => 'final'}}, 204],
          [:put, path, {:status_id => 2}, 204]
        ]
        assert_issue_changes(steps, {'X-Redmine-API-Key' => token.value})
        assert_equal 1, issue.reload.status_id
        assert_equal 'final', issue.custom_field_value(field)
        assert_equal ['Internal'], issue.journals.where(:private_notes => true).pluck(:notes)
      end
    end
  ensure
    https!(false)
    token&.destroy!
    field&.destroy!
    project&.reload&.destroy!
    role&.destroy!
    user&.destroy!
  end

  test 'issue updates log time with Rails OAuth comment permissions and WIP rejection' do
    https!
    user = User.generate!(:language => 'en')
    project = Project.generate!(:enabled_module_names => %w[issue_tracking time_tracking], :tracker_ids => [1, 2])
    role = Role.generate!(:permissions => [:view_issues, :edit_issues, :add_issue_notes, :log_time])
    User.add_to_project(user, project, role)
    application = Doorkeeper::Application.create!(
      :name => 'Update Issue', :redirect_uri => 'http://localhost/callback',
      :scopes => 'view_issues edit_issues add_issue_notes log_time'
    )
    WorkflowTransition.create!(:role_id => role.id, :tracker_id => 1, :old_status_id => 1, :new_status_id => 2)
    Rails.logger.silence do
      with_settings(:notified_events => [], :webhooks_enabled => '0') do
        issue = Issue.generate!(:project => project, :tracker_id => 1, :status_id => 1)
        Issue.generate!(:project => project, :tracker_id => 1, :status_id => 2, :is_private => true)
        IssueBoardLimit.create!(:project => project, :issue_status_id => 2, :maximum_issues => 1)
        path = "/issues/#{issue.id}.json"
        issue.update_columns(:updated_on => 1.hour.ago)
        %w[view_issues add_issue_notes edit_issues].each do |scope|
          token = Doorkeeper::AccessToken.create!(
            :application_id => application.id, :resource_owner_id => user.id,
            :scopes => ['view_issues', scope].uniq.join(' '), :expires_in => 7200
          )
          attrs = {:subject => 'Changed', :notes => 'Comment', :private_notes => true, :tracker_id => 2}
          steps = [
            [:put, path, attrs, scope == 'view_issues' ? 403 : 204, {:hours => 1, :activity_id => 9}],
            [:patch, path, {:status_id => 2}, {'view_issues' => 403, 'add_issue_notes' => 204, 'edit_issues' => 422}.fetch(scope)]
          ]
          assert_issue_changes(steps, {'Authorization' => "Bearer #{token.plaintext_token}"})
        end
        assert_empty issue.time_entries
        token = Doorkeeper::AccessToken.create!(
          :application_id => application.id, :resource_owner_id => user.id,
          :scopes => 'view_issues add_issue_notes log_time', :expires_in => 7200
        )
        steps = [[:patch, path, {:subject => 'Ignored', :notes => 'Logged'}, 204, {:hours => 1, :activity_id => 9}]]
        assert_issue_changes(steps, {'Authorization' => "Bearer #{token.plaintext_token}"})
        assert_equal [user.id], issue.time_entries.reload.pluck(:user_id)
        assert_equal %w[Comment Logged], issue.journals.order(:id).pluck(:notes).compact_blank
        assert_equal 'Changed', issue.reload.subject
        assert_equal 1, issue.tracker_id
      end
    end
  ensure
    https!(false)
    if application
      Doorkeeper::AccessToken.where(:application_id => application.id).delete_all
      application.destroy!
    end
    project&.reload&.destroy!
    role&.destroy!
    user&.destroy!
  end

  test 'issue updates schedule chains and validate the latest predecessor date' do
    https!
    user = User.generate!(:language => 'en', :admin => true)
    project = Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1])
    token = Token.create!(:user => user, :action => 'api')
    Rails.logger.silence do
      with_settings(:notified_events => [], :webhooks_enabled => '0', :non_working_week_days => %w[6 7],
                    :date_format => '%d %B %Y') do
        attrs = {:project => project, :author => user, :tracker_id => 1, :status_id => 1}
        first = Issue.generate!(attrs.merge(:due_date => '2026-12-15'))
        other = Issue.generate!(attrs.merge(:due_date => '2026-12-16'))
        middle = Issue.generate!(attrs.merge(:start_date => '2026-12-17', :due_date => '2026-12-21'))
        last = Issue.generate!(attrs.dup)
        IssueRelation.create!(:issue_from => first, :issue_to => middle, :relation_type => 'precedes', :delay => 1)
        IssueRelation.create!(:issue_from => other, :issue_to => middle, :relation_type => 'precedes')
        IssueRelation.create!(:issue_from => middle, :issue_to => last, :relation_type => 'precedes')
        Issue.where(:project => project).update_all(:updated_on => 1.hour.ago)
        path = "/issues/#{first.id}.json"
        steps = [
          [:patch, path, {:due_date => '2026-12-18', :notes => 'Delay'}, 204],
          [:put, "/issues/#{middle.id}.xml", {:start_date => '2026-12-21'}, 422],
          [:patch, path, {:due_date => '2026-12-14'}, 204],
          [:put, "/issues/#{middle.id}.json", {:start_date => '2026-12-16'}, 422],
          [:patch, path, {:due_date => nil, :start_date => '2026-12-17'}, 204]
        ]
        assert_issue_changes(steps, {'X-Redmine-API-Key' => token.value})
        assert_equal Date.new(2026, 12, 21), middle.reload.start_date
        assert_equal Date.new(2026, 12, 23), middle.due_date
        assert_equal Date.new(2026, 12, 24), last.reload.start_date
      end
    end
  ensure
    https!(false)
    token&.destroy!
    project&.reload&.destroy!
    user&.destroy!
  end

  test 'issue updates propagate through derived parent dates and check new child constraints' do
    https!
    user = User.generate!(:language => 'en', :admin => true)
    project = Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1])
    token = Token.create!(:user => user, :action => 'api')
    Rails.logger.silence do
      with_settings(:notified_events => [], :webhooks_enabled => '0', :non_working_week_days => %w[6 7],
                    :date_format => '', :parent_issue_dates => 'derived') do
        attrs = {:project => project, :author => user, :tracker_id => 1, :status_id => 1}
        first = Issue.generate!(attrs.merge(:due_date => '2026-12-16'))
        parent = Issue.generate!(attrs.dup)
        child = Issue.generate!(attrs.merge(:parent_issue_id => parent.id, :start_date => '2026-12-17',
                                            :due_date => '2026-12-18'))
        later = Issue.generate!(attrs.merge(:parent_issue_id => parent.id, :start_date => '2026-12-23',
                                            :due_date => '2026-12-24'))
        last = Issue.generate!(attrs.dup)
        IssueRelation.create!(:issue_from => first, :issue_to => parent.reload, :relation_type => 'precedes')
        IssueRelation.create!(:issue_from => parent, :issue_to => last, :relation_type => 'precedes')
        Issue.where(:project => project).update_all(:updated_on => 1.hour.ago)
        data = {:project_id => project.id, :subject => 'Early', :parent_issue_id => parent.id, :start_date => '2026-12-20'}
        steps = [
          [:patch, "/issues/#{first.id}.xml", {:due_date => '2026-12-18'}, 204],
          [:post, '/issues.json', data, 422],
          [:put, "/issues/#{child.id}.xml", {:start_date => '2026-12-19'}, 422],
          [:patch, "/issues/#{child.id}.json", {:due_date => '2026-12-25'}, 204]
        ]
        assert_issue_changes(steps, {'X-Redmine-API-Key' => token.value})
        assert_equal Date.new(2026, 12, 21), child.reload.start_date
        assert_equal Date.new(2026, 12, 23), later.reload.start_date
        assert_equal child.due_date, parent.reload.due_date
        assert_equal Date.new(2026, 12, 28), last.reload.start_date
      end
    end
  ensure
    https!(false)
    token&.destroy!
    project&.reload&.destroy!
    user&.destroy!
  end

  test 'issue updates respect disabled dates and preserve converging dependency history' do
    https!
    user = User.generate!(:language => 'en', :admin => true)
    tracker = Tracker.create!(:name => 'Start only', :default_status_id => 1)
    tracker.core_fields = Tracker::CORE_FIELDS - %w[due_date]
    tracker.save!
    project = Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1, tracker.id])
    token = Token.create!(:user => user, :action => 'api')
    Rails.logger.silence do
      with_settings(:notified_events => [], :webhooks_enabled => '0', :non_working_week_days => %w[6 7]) do
        attrs = {:project => project, :author => user, :tracker_id => 1, :status_id => 1}
        first = Issue.generate!(attrs.dup)
        short = Issue.generate!(attrs.merge(:tracker_id => tracker.id))
        long = Issue.generate!(attrs.dup)
        last = Issue.generate!(attrs.dup)
        [[first, short, 0], [first, long, 2], [short, last, 0], [long, last, 0]].each do |from, to, delay|
          IssueRelation.create!(:issue_from => from, :issue_to => to, :relation_type => 'precedes', :delay => delay)
        end
        Issue.where(:project => project).update_all(:updated_on => 1.hour.ago)
        path = "/issues/#{first.id}.json"
        steps = [
          [:patch, path, {:due_date => '2026-12-18'}, 204],
          [:patch, path, {:due_date => '2026-12-17'}, 204]
        ]
        assert_issue_changes(steps, {'X-Redmine-API-Key' => token.value})
        assert_nil short.reload.due_date
        assert_equal Date.new(2026, 12, 18), short.start_date
        assert_equal Date.new(2026, 12, 23), last.reload.start_date
      end
    end
  ensure
    https!(false)
    token&.destroy!
    project&.reload&.destroy!
    tracker&.destroy!
    user&.destroy!
  end

  test 'issue updates close converging duplicates once and preserve private notes and parent progress' do
    https!
    user = User.generate!(:language => 'en')
    project = Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1, 2])
    role = Role.generate!(:permissions => [:view_issues, :edit_issues, :add_issue_notes, :set_notes_private])
    User.add_to_project(user, project, role)
    token = Token.create!(:user => user, :action => 'api')
    WorkflowTransition.create!(:role_id => role.id, :tracker_id => 1, :old_status_id => 1, :new_status_id => 5)
    Rails.logger.silence do
      with_settings(:notified_events => [], :webhooks_enabled => '0', :close_duplicate_issues => '1',
                    :parent_issue_done_ratio => 'derived', :issue_done_ratio => 'issue_field') do
        attrs = {:project => project, :author => user, :tracker_id => 1, :status_id => 1}
        original, parent, untouched = Array.new(3) {Issue.generate!(attrs.dup)}
        middle = Issue.generate!(attrs.merge(:tracker_id => 2))
        last = Issue.generate!(attrs.merge(:parent_issue_id => parent.id, :done_ratio => 35))
        closed = Issue.generate!(attrs.merge(:status_id => 6))
        [[middle, original], [last, middle], [last, original], [closed, original], [untouched, closed]].each do |from, to|
          IssueRelation.create!(:issue_from => from, :issue_to => to, :relation_type => 'duplicates')
        end
        Issue.where(:project => project).update_all(:updated_on => 1.hour.ago)
        path = "/issues/#{original.id}.json"
        data = {:status_id => 5, :notes => 'Internal', :private_notes => true}
        headers = {'X-Redmine-API-Key' => token.value}
        assert_issue_changes([[:patch, path, data, 204]], headers)
        assert_equal 100, parent.reload.done_ratio
        [original, middle, last].each do |issue|
          assert_equal 5, issue.reload.status_id
          assert_equal ['Internal'], issue.journals.where(:private_notes => true).pluck(:notes)
        end
        assert_equal 6, closed.reload.status_id
        assert_equal 1, untouched.reload.status_id
      end
    end
  ensure
    https!(false)
    token&.destroy!
    project&.reload&.destroy!
    role&.destroy!
    user&.destroy!
  end

  test 'issue updates handle WIP limits before and after saving duplicates' do
    https!
    user = User.generate!(:language => 'en', :admin => true)
    project, other = Array.new(2) {Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1])}
    token = Token.create!(:user => user, :action => 'api')
    Rails.logger.silence do
      with_settings(:notified_events => [], :webhooks_enabled => '0', :close_duplicate_issues => '1',
                    :cross_project_issue_relations => '1') do
        attrs = {:project => project, :author => user, :tracker_id => 1, :status_id => 1}
        original, local = Array.new(2) {Issue.generate!(attrs.dup)}
        remote = Issue.generate!(attrs.merge(:project => other))
        Issue.generate!(attrs.merge(:project => other, :status_id => 5))
        [local, remote].each do |duplicate|
          IssueRelation.create!(:issue_from => duplicate, :issue_to => original, :relation_type => 'duplicates')
        end
        IssueBoardLimit.create!(:project => other, :issue_status_id => 5, :maximum_issues => 1)
        limit = IssueBoardLimit.create!(:project => project, :issue_status_id => 5, :maximum_issues => 1)
        headers = {'X-Redmine-API-Key' => token.value}
        path = "/issues/#{original.id}.xml"
        assert_issue_changes([[:put, path, {:status_id => 5}, 422]], headers)
        assert_not local.reload.closed?
        limit.update!(:maximum_issues => 2)
        assert_issue_changes([[:put, path, {:status_id => 5}, 204]], headers)
        assert local.reload.closed?
        assert_not remote.reload.closed?
      end
    end
  ensure
    https!(false)
    token&.destroy!
    project&.reload&.destroy!
    other&.reload&.destroy!
    user&.destroy!
  end

  test 'issue updates log time with defaults, custom values and validation rollback' do
    https!
    user = User.generate!(:language => 'en')
    project = Project.generate!(:enabled_module_names => %w[issue_tracking time_tracking], :tracker_ids => [1])
    role = Role.generate!(:permissions => [:view_issues, :edit_issues, :add_issue_notes, :log_time],
                          :default_time_entry_activity_id => 11)
    User.add_to_project(user, project, role)
    field = TimeEntryCustomField.generate!(:visible => false, :role_ids => [role.id])
    token = Token.create!(:user => user, :action => 'api')
    Rails.logger.silence do
      with_settings(:notified_events => [], :webhooks_enabled => '0', :timelog_accept_0_hours => '0',
                    :timelog_max_hours_per_day => '4', :timelog_accept_future_dates => '0') do
        issue = Issue.generate!(:project => project, :tracker_id => 1, :status_id => 1)
        issue.update_columns(:updated_on => 1.hour.ago)
        path = "/issues/#{issue.id}.json"
        xml = "/issues/#{issue.id}.xml"
        time = {:hours => '1:30', :comments => 'Review & ship', :spent_on => '2021-01-01',
                :custom_fields => [{:id => field.id, :value => 'Cost'}]}
        steps = [
          [:patch, path, {:subject => 'Revised', :notes => 'Ready'}, 204, time],
          [:put, xml, {:subject => 'Blank'}, 204, {:hours => ' ', :comments => ''}],
          [:patch, path, {:notes => 'Rejected'}, 422, {:comments => 'No hours'}],
          [:put, xml, {:notes => 'Rejected'}, 422, {:hours => 0}],
          [:patch, path, {:notes => 'Rejected'}, 422, time.merge(:hours => 3)],
          [:patch, path, {:notes => 'Rejected'}, 422, time.merge(:spent_on => '2099-01-01')],
          [:patch, path, {:notes => 'Rejected'}, 422, time.merge(:activity_id => 9999)],
          [:patch, path, {:notes => 'Rejected'}, 422, time.merge(:user_id => 2)],
          [:put, path, {:subject => ''}, 422, time],
          [:put, path, {:subject => ''}, 422, {:hours => -1}],
          [:put, path, {:subject => 'Stale', :lock_version => 0}, 422, time],
          [:put, xml, nil, 204, {:hours => '25m', :activity_id => 9}]
        ]
        assert_issue_changes(steps, {'X-Redmine-API-Key' => token.value})
        assert_equal [11, 9], issue.time_entries.order(:id).pluck(:activity_id)
        assert_equal ['Ready'], issue.journals.pluck(:notes).compact_blank
      end
    end
  ensure
    https!(false)
    token&.destroy!
    project&.reload&.destroy!
    field&.destroy!
    role&.destroy!
    user&.destroy!
  end

  test 'issue updates log time across moves and closing with ordered webhook snapshots' do
    https!
    user = User.generate!(:language => 'en', :admin => true)
    project = Project.generate!(:enabled_module_names => %w[issue_tracking time_tracking], :tracker_ids => [1])
    other = Project.generate!(:enabled_module_names => %w[issue_tracking time_tracking], :tracker_ids => [1])
    token = Token.create!(:user => user, :action => 'api')
    hook = Webhook.new(:user => user, :events => %w[time_entry.created issue.updated],
                       :active => true, :url => 'https://receiver.example/log')
    hook.save!(:validate => false)
    hook.projects << project << other
    Rails.logger.silence do
      with_settings(:notified_events => [], :webhooks_enabled => '1', :timelog_accept_closed_issues => '0') do
        issue = Issue.generate!(:project => project, :tracker_id => 1, :status_id => 1)
        issue.update_columns(:updated_on => 1.hour.ago)
        path = "/issues/#{issue.id}.json"
        time = {:hours => '25m', :activity_id => 9, :comments => 'Worked'}
        clear_enqueued_jobs
        steps = [
          [:patch, path, {:subject => 'First'}, 204, time],
          [:patch, path, nil, 204, time],
          [:put, path, {:status_id => 5}, 204, time],
          [:put, path, {:notes => 'Already closed'}, 422, time],
          [:put, path, {:status_id => 1}, 204, time],
          [:patch, path, {:project_id => other.id}, 204, time]
        ]
        assert_resource_writes(steps, {'X-Redmine-API-Key' => token.value}, :issue, []) do |target, result|
          ISSUE_STATE.zip(result.fetch('stored_state')).each do |sql, rows|
            assert_equal ActiveRecord::Base.connection.select_rows(sql), rows, sql
          end
          jobs = enqueued_jobs.select {|job| job[:job] == WebhookJob}
          assert_equal jobs.pluck(:args), result.fetch('hooks'), target
        end
        assert_equal [other.id] * 5, issue.time_entries.pluck(:project_id)
        assert_equal 10, enqueued_jobs.count {|job| job[:job] == WebhookJob}
      end
    end
  ensure
    https!(false)
    hook&.destroy!
    token&.destroy!
    other&.reload&.destroy!
    project&.reload&.destroy!
    user&.destroy!
  end

  test 'issue updates match Rails mention recipients across descriptions and journal notes' do
    https!
    actor = User.generate!(:language => 'en', :admin => true)
    actor.pref.update!(:no_self_notified => '1')
    reader = User.generate!(:language => 'en', :login => 'mention-reader@example.test', :mail_notification => 'only_my_events')
    project = Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1])
    role = Role.generate!(:permissions => [:view_issues])
    User.add_to_project(reader, project, role)
    headers = {'X-Redmine-API-Key' => Token.create!(:user => actor, :action => 'api').value}
    with_settings(:notified_events => %w[issue_added issue_updated], :webhooks_enabled => '0',
                  :text_formatting => 'common_mark', :protocol => 'https', :host_name => 'redmine.example') do
      issue = Issue.generate!(:project => project, :author => actor, :tracker_id => 1, :status_id => 1)
      path = "/issues/#{issue.id}.json"
      mention = "@#{reader.login}"
      text = "確認#{mention}、お願いします"
      attrs = {:project_id => project.id, :subject => 'Mention', :description => text}
      steps = [
        [:post, '/issues.json', attrs, 201],
        [:patch, path, {:description => "(#{mention}),"}, 204],
        [:patch, path, {:description => text}, 204],
        [:patch, path, {:notes => "~~~\n#{mention}\n~~~"}, 204],
        [:patch, path, {:notes => text, :private_notes => true}, 204],
        [:patch, path, {:notes => "#{text} #{mention}."}, 204]
      ]
      clear_enqueued_jobs
      before = ActionMailer::Base.deliveries.size
      recipients = []
      assert_resource_writes(steps, headers, :issue, []) do |target, result|
        perform_enqueued_jobs(:only => Mailer::DeliveryJob)
        messages = ActionMailer::Base.deliveries.drop(before)
        before += messages.size
        recipients << messages.flat_map(&:to)
        assert_equal recipients.last, result.fetch('notification_mail').map(&:first), target
      end
      assert_equal [[reader.mail], [reader.mail], [], [], [], [reader.mail]], recipients
    end
  ensure
    https!(false)
    project&.reload&.destroy!
    reader&.destroy!
    actor&.destroy!
    role&.destroy!
  end

  test 'issue updates compare journal mail and webhook arguments with Rails' do
    https!
    user = User.generate!(:language => 'en', :admin => true)
    user.pref.update!(:no_self_notified => '1')
    reader = User.generate!(:language => 'en', :mail_notification => 'all')
    project = Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1])
    role = Role.generate!(:permissions => [:view_issues, :use_webhooks])
    User.add_to_project(reader, project, role)
    token = Token.create!(:user => user, :action => 'api')
    hook = Webhook.new(:user => reader, :events => %w[issue.updated], :active => true, :url => 'https://receiver.example/edit')
    hook.save!(:validate => false)
    hook.projects << project
    destination = Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1])
    User.add_to_project(reader, destination, role)
    hook.projects << destination
    Rails.logger.silence do
      with_settings(:notified_events => %w[issue_updated], :webhooks_enabled => '1', :plain_text_mail => '0',
                    :protocol => 'https', :host_name => 'redmine.example') do
        issue = Issue.generate!(:project => project, :author => user, :tracker_id => 1, :status_id => 1)
        Issue.generate!(:project => project, :author => user, :tracker_id => 1, :parent_issue_id => issue.id)
        predecessor = Issue.generate!(:project => project, :author => user, :tracker_id => 1, :status_id => 1)
        successor = Issue.generate!(:project => project, :author => user, :tracker_id => 1, :status_id => 1)
        IssueRelation.create!(:issue_from => predecessor, :issue_to => successor, :relation_type => 'precedes')
        duplicate = Issue.generate!(:project => project, :author => user, :tracker_id => 1, :status_id => 1)
        IssueRelation.create!(:issue_from => duplicate, :issue_to => predecessor, :relation_type => 'duplicates')
        nested = Issue.generate!(:project => project, :author => user, :tracker_id => 1, :status_id => 1)
        IssueRelation.create!(:issue_from => nested, :issue_to => duplicate, :relation_type => 'duplicates')
        Issue.where(:project => project).update_all(:updated_on => 1.hour.ago)
        path = "/issues/#{issue.id}.json"
        clear_enqueued_jobs
        steps = [
          [:patch, path, {:subject => 'Update & review', :notes => 'Ready'}, 204],
          [:put, path, {:subject => 'Revised', :notes => 'Hidden', :private_notes => true}, 204],
          [:put, path, {:subject => ''}, 422],
          [:patch, path, {:project_id => destination.id}, 204],
          [:patch, "/issues/#{predecessor.id}.json", {:due_date => '2026-12-18'}, 204],
          [:put, "/issues/#{predecessor.id}.json", {:status_id => 5, :notes => 'Closed'}, 204]
        ]
        before = ActionMailer::Base.deliveries.size
        assert_resource_writes(steps, {'X-Redmine-API-Key' => token.value}, :issue, []) do |target, result|
          jobs = enqueued_jobs.select {|job| job[:job] == WebhookJob}
          assert_equal jobs.pluck(:args), result.fetch('hooks'), target
          perform_enqueued_jobs(:only => Mailer::DeliveryJob)
          messages = ActionMailer::Base.deliveries.drop(before)
          before += messages.size
          assert_equal messages.map {|mail| [mail.to.first, mail.subject]}, result.fetch('notification_mail')
          assert_issue_mail_changes(messages, result)
          if response.status == 204
            expected = target == path ? 1 : 2
            expected = 3 if predecessor.reload.closed?
            assert_equal [reader.mail] * expected, messages.flat_map(&:to)
          end
        end
        assert_equal 9, enqueued_jobs.count {|job| job[:job] == WebhookJob}
      end
    end
  ensure
    https!(false)
    hook&.destroy!
    token&.destroy!
    destination&.reload&.destroy!
    project&.reload&.destroy!
    role&.destroy!
    reader&.destroy!
    user&.destroy!
  end

  test 'issue creation validates parents and rolls up subtask values' do
    https!
    user = User.generate!(:language => 'en')
    role = Role.generate!(:permissions => [:view_issues, :add_issues, :edit_issues, :manage_subtasks])
    project = Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1])
    User.add_to_project(user, project, role)
    token = Token.create!(:user => user, :action => 'api')
    Rails.logger.silence do
      with_settings(:notified_events => [], :webhooks_enabled => '0', :parent_issue_done_ratio => 'derived',
                    :parent_issue_dates => 'derived', :parent_issue_priority => 'derived') do
        parent = Issue.generate!(:project => project, :author => user, :tracker_id => 1, :status_id => 1)
        closed = Issue.generate!(:project => project, :author => user, :tracker_id => 1, :status_id => 5)
        parent.update_columns(:updated_on => 1.hour.ago)
        attrs = {:project_id => project.id, :subject => 'Child', :parent_issue_id => "##{parent.id}",
                 :start_date => '2026-10-07', :due_date => '2026-10-15', :estimated_hours => 3, :done_ratio => 60}
        steps = [
          [:post, '/issues.json', attrs.merge(:parent_issue_id => 999_999), 422],
          [:post, '/issues.xml', attrs.merge(:parent_issue_id => closed.id), 422],
          [:post, '/issues.json', attrs, 201],
          [:post, '/issues.xml', attrs.merge(:priority_id => 5, :estimated_hours => 1, :done_ratio => 10), 201]
        ]
        assert_issue_changes(steps, {'X-Redmine-API-Key' => token.value})
        assert_equal 2, parent.reload.children.count
        assert_equal 47, parent.done_ratio
        assert_equal 5, parent.priority_id
        assert_equal Date.new(2026, 10, 7), parent.start_date
      end
    end
  ensure
    https!(false)
    token&.destroy!
    project&.reload&.destroy!
    role&.destroy!
    user&.destroy!
  end

  test 'issue updates move subtrees in sibling order and journal both parents' do
    https!
    user = User.generate!(:language => 'en')
    role = Role.generate!(:permissions => [:view_issues, :edit_issues, :manage_subtasks, :add_issue_notes])
    project = Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1])
    User.add_to_project(user, project, role)
    token = Token.create!(:user => user, :action => 'api')
    Rails.logger.silence do
      with_settings(:notified_events => [], :webhooks_enabled => '0', :parent_issue_done_ratio => 'derived',
                    :parent_issue_dates => 'derived', :parent_issue_priority => 'derived') do
        attrs = {:project => project, :author => user, :tracker_id => 1, :status_id => 1}
        root = Issue.generate!(attrs.dup)
        branch = Issue.generate!(attrs.merge(:parent_issue_id => root.id))
        leaf = Issue.generate!(attrs.merge(:parent_issue_id => branch.id, :estimated_hours => 3, :done_ratio => 20))
        sibling = Issue.generate!(attrs.merge(:parent_issue_id => root.id, :estimated_hours => 2, :done_ratio => 70))
        target = Issue.generate!(attrs.dup)
        IssueRelation.create!(:issue_from => target, :issue_to => leaf, :relation_type => 'relates')
        Issue.where(:project => project).update_all(:updated_on => 1.hour.ago)
        path = "/issues/#{branch.id}.json"
        steps = [
          [:put, path, {:parent_issue_id => leaf.id}, 422],
          [:patch, "/issues/#{leaf.id}.xml", {:done_ratio => 50, :due_date => '2026-12-15', :priority_id => 5}, 204],
          [:put, path, {:parent_issue_id => target.id, :notes => 'Reparent'}, 204],
          [:patch, path, {:parent_issue_id => "##{root.id}"}, 204],
          [:put, path, {:parent_issue_id => sibling.id}, 204],
          [:patch, "/issues/#{leaf.id}.json", {:parent_issue_id => root.id}, 204],
          [:put, "/issues/#{leaf.id}.xml", {:parent_issue_id => branch.id}, 204],
          [:patch, path, {:parent_issue_id => nil}, 204]
        ]
        assert_issue_changes(steps, {'X-Redmine-API-Key' => token.value})
        assert_nil branch.reload.parent_id
        assert_equal branch.id, leaf.reload.root_id
        assert_equal [sibling.id], root.reload.children.pluck(:id)
        assert_empty target.reload.relations
      end
    end
  ensure
    https!(false)
    token&.destroy!
    project&.reload&.destroy!
    role&.destroy!
    user&.destroy!
  end

  test 'issue attachment fields reset on copies and accept a new upload independently of ordinary files' do
    https!
    set_tmp_attachments_directory
    user = User.generate!(:language => 'en')
    role = Role.generate!(:permissions => [:view_issues, :add_issues, :copy_issues])
    source, target = Array.new(2) {Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1])}
    [source, target].each {|project| User.add_to_project(user, project, role)}
    token = Token.create!(:user => user, :action => 'api')
    field = IssueCustomField.generate!(:project_ids => [source.id, target.id], :tracker_ids => [1],
                                       :field_format => 'attachment')
    original = Issue.generate!(:project => source, :tracker_id => 1, :author => user)
    files = []
    seed = %w[source.txt document.txt fresh.txt].map do |name|
      data = SecureRandom.hex(16)
      upload = mock_file_with_options(:original_filename => name, :content_type => 'text/plain',
                                      :content => data, :size => data.bytesize)
      files << Attachment.create!(:author => user, :file => upload)
      [files.last.id, data]
    end
    original.custom_field_values = {field.id.to_s => {:token => files.first.token}}
    original.save!
    original.attachments << files.second
    Issue.generate!(:parent_issue_id => original.id, :project => source, :tracker_id => 1, :author => user)
    headers = {'X-Redmine-API-Key' => token.value}
    path = "/projects/#{source.id}/issues.json?copy_from=#{original.id}"
    xml = "/projects/#{target.id}/issues.xml?copy_from=#{original.id}"
    assign = lambda {|value| {:custom_field_values => {field.id.to_s => value}}}
    steps = [
      [:post, "#{path}&copy_subtasks=1&copy_attachments=1&include=attachments", {:subject => 'Tree'}, 201],
      [:post, xml, {:subject => 'Other project'}, 201],
      [:post, path, assign.call(files.first.id.to_s), 201],
      [:post, path, assign.call(:id => files.first.id.to_s), 422],
      [:post, xml, assign.call(:token => files.last.token), 201]
    ]
    state = ISSUE_STATE + [
      "SELECT id,customized_id,value FROM custom_values WHERE custom_field_id=#{field.id} ORDER BY id",
      "SELECT id,container_type,container_id FROM attachments WHERE id IN (#{files.map(&:id).join(',')}) ORDER BY id"
    ]
    created = []
    with_settings(:notified_events => [], :webhooks_enabled => '0', :copy_attachments_on_issue_copy => 'ask',
                  :link_copied_issue => 'no') do
      assert_resource_writes(steps, headers, :issue, created, :seed => seed, :callback_state => state) do |url, result|
        state.zip(result.fetch('stored_state')).each do |sql, rows|
          assert_equal ActiveRecord::Base.connection.select_rows(sql), rows, "#{url} #{sql}"
        end
        assert_equal seed.map {|_, data| Digest::SHA256.hexdigest(data)}.sort, result.fetch('disk_digests')
      end
      assert_equal ['document.txt'], Issue.find(created.first).attachments.pluck(:filename)
      assert_equal [''] * 3, created.first(3).map {|id| Issue.find(id).custom_field_value(field)}
      assert_equal original, files.first.reload.container.customized
      assert_equal created.last, files.last.reload.container.customized_id
      field.update_column(:is_required, true)
      invalid = assign.call(:id => files.first.id.to_s)
      assert_issue_changes([[:post, path, {}, 422], [:post, path, invalid, 422]], headers)
    end
  ensure
    https!(false)
    token&.destroy!
    source&.reload&.destroy!
    target&.reload&.destroy!
    field&.destroy!
    Attachment.where(:id => files.map(&:id)).destroy_all if files
    role&.destroy!
    user&.destroy!
  end

  test 'issue creation copies attachments, watchers, fields and linked visible branches' do
    https!
    set_tmp_attachments_directory
    user = User.generate!(:language => 'en')
    reader = User.generate!
    project = Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1])
    role = Role.generate!(:permissions => [:view_issues, :add_issues, :copy_issues, :view_issue_watchers, :add_issue_watchers],
                          :issues_visibility => 'default')
    [user, reader].each {|account| User.add_to_project(account, project, role)}
    token = Token.create!(:user => user, :action => 'api')
    field = IssueCustomField.generate!(:project_ids => [project.id], :tracker_ids => [1], :default_value => 'default')
    Rails.logger.silence do
      with_settings(:notified_events => [], :webhooks_enabled => '0', :link_copied_issue => 'ask',
                    :copy_attachments_on_issue_copy => 'ask', :default_issue_start_date_to_creation_date => '0') do
        attrs = {:project => project, :author => reader, :tracker_id => 1, :status_id => 1}
        original = Issue.generate!(attrs.merge(:subject => 'Template', :description => 'Shared', :estimated_hours => 3))
        original.custom_field_values = {field.id.to_s => 'copied'}
        original.save!
        original.add_watcher(reader)
        child = Issue.generate!(attrs.merge(:parent_issue_id => original.id, :subject => 'Visible'))
        Issue.generate!(attrs.merge(:parent_issue_id => child.id, :subject => 'Nested', :done_ratio => 25, :estimated_hours => 4))
        hidden = Issue.generate!(attrs.merge(:parent_issue_id => original.id, :is_private => true))
        Issue.generate!(attrs.merge(:parent_issue_id => hidden.id, :subject => 'Excluded'))
        file = mock_file_with_options(:original_filename => 'manual.txt', :content_type => 'text/plain', :content => 'Manual')
        attachment = Attachment.create!(:author => reader, :file => file, :container => original)
        attachment.update_column(:downloads, 7)
        Setting.default_issue_start_date_to_creation_date = '1'
        path = "/issues.json?copy_from=#{original.id}"
        data = {:project_id => project.id}
        steps = [
          [:post, path, data.merge(:subject => ''), 422],
          [:post, path, data.merge(:custom_field_values => {field.id.to_s => 'edited'}), 201],
          [:post, "/projects/#{project.id}#{path}&link_copy=1&copy_subtasks=1&copy_attachments=1&include=watchers,attachments",
           data.merge(:subject => 'Copy'), 201]
        ]
        assert_issue_changes(steps, {'X-Redmine-API-Key' => token.value})
        copy = project.issues.find_by!(:subject => 'Copy')
        assert_equal ['Visible', 'Nested'], copy.descendants.reorder(:lft).pluck(:subject)
        assert_equal 'copied', copy.custom_field_value(field)
        assert_includes copy.watcher_user_ids, reader.id
        assert_equal 3, IssueRelation.where(:issue_to => [copy] + copy.descendants.to_a, :relation_type => 'copied_to').count
        assert_equal [attachment.disk_filename, 0], copy.attachments.pick(:disk_filename, :downloads)
      end
    end
  ensure
    https!(false)
    token&.destroy!
    field&.destroy!
    project&.reload&.destroy!
    role&.destroy!
    reader&.destroy!
    user&.destroy!
  end

  test 'issue creation copies across projects with category remapping and board limits' do
    https!
    user = User.generate!(:language => 'en')
    role = Role.generate!(:permissions => [:view_issues, :add_issues, :copy_issues])
    source, target = Array.new(2) {Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1])}
    [source, target].each {|project| User.add_to_project(user, project, role)}
    token = Token.create!(:user => user, :action => 'api')
    Rails.logger.silence do
      with_settings(:notified_events => [], :webhooks_enabled => '0', :link_copied_issue => 'yes',
                    :cross_project_issue_relations => '0') do
        default = Version.generate!(:project => target)
        target.update!(:default_version_id => default.id)
        category = IssueCategory.create!(:project => source, :name => 'Backend')
        mapped = IssueCategory.create!(:project => target, :name => category.name)
        version = Version.generate!(:project => source)
        attrs = {:project => source, :tracker_id => 1, :author => user, :status_id => 5}
        original = Issue.generate!(attrs.merge(:category => category, :fixed_version => version))
        Issue.generate!(attrs.merge(:parent_issue_id => original.id))
        IssueBoardLimit.create!(:project => target, :issue_status => Tracker.find(1).default_status, :maximum_issues => 1)
        path = "/projects/#{target.identifier}/issues.xml?copy_from=#{original.id}&copy_subtasks=1"
        assert_issue_changes([[:post, path, {}, 201], [:post, path, {}, 422]], {'X-Redmine-API-Key' => token.value})
        assert_equal [[mapped.id, default.id]], target.issues.pluck(:category_id, :fixed_version_id)
        assert_empty target.issues.first.relations
      end
    end
  ensure
    https!(false)
    token&.destroy!
    source&.reload&.destroy!
    target&.reload&.destroy!
    role&.destroy!
    user&.destroy!
  end

  test 'issue creation matches Rails defaults, fields, watchers and WIP rejection' do
    https!
    user = User.generate!(:language => 'en')
    user.pref.update!(:auto_watch_on => %w[issue_created])
    project = Project.generate!(:enabled_module_names => %w[issue_tracking time_tracking], :tracker_ids => [1])
    role = Role.generate!(:permissions => [:view_issues, :add_issues, :add_issue_watchers, :set_own_issues_private])
    User.add_to_project(user, project, role)
    token = Token.create!(:user => user, :action => 'api')
    field = IssueCustomField.generate!(:project_ids => [project.id], :tracker_ids => [1], :default_value => 'stable')
    version = Version.create!(:project => project, :name => 'Next')
    project.update!(:default_version_id => version.id)
    IssueBoardLimit.create!(:project => project, :issue_status => Tracker.find(1).default_status, :maximum_issues => 2)
    Rails.logger.silence do
      with_settings(:notified_events => [], :webhooks_enabled => '0',
                    :default_issue_start_date_to_creation_date => '1', :default_issue_due_date_offset => '3') do
        path = "/projects/#{project.identifier}/issues.json"
        attrs = {:subject => 'Release & review', :description => "One\nTwo", :tracker_id => 2, :status_id => 5,
                 :author_id => 1, :assigned_to_id => 'me', :estimated_hours => '1:30', :is_private => true,
                 :custom_fields => [{:id => field.id, :value => 'beta'}]}
        steps = [
          [:post, '/issues.json', {:subject => 'Missing project', :project_id => 999_999}, 422],
          [:post, path, {:subject => ''}, 422],
          [:post, path, {:subject => 'Invalid', :start_date => '2025-01-03', :due_date => '2025-01-01'}, 422],
          [:post, path, attrs, 201],
          [:post, '/issues.xml', {:project_id => project.id, :subject => 'Default'}, 201],
          [:post, path, {:subject => 'Full'}, 422]
        ]
        assert_issue_changes(steps, {'X-Redmine-API-Key' => token.value})
      end
    end
  ensure
    https!(false)
    token&.destroy!
    field&.destroy!
    project&.reload&.destroy!
    role&.destroy!
    user&.destroy!
  end

  test 'issue creation compares admin mail and webhook payloads with Rails' do
    https!
    user = User.generate!(:language => 'en', :admin => true)
    user.pref.update!(:no_self_notified => '1')
    reader = User.generate!(:language => 'en', :mail_notification => 'all')
    project = Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1])
    role = Role.generate!(:permissions => [:view_issues, :use_webhooks])
    User.add_to_project(reader, project, role)
    token = Token.create!(:user => user, :action => 'api')
    hook = Webhook.new(:user => reader, :events => %w[issue.created], :active => true, :url => 'https://receiver.example/new')
    hook.save!(:validate => false)
    hook.projects << project
    Rails.logger.silence do
      with_settings(:notified_events => %w[issue_added], :webhooks_enabled => '1', :plain_text_mail => '0',
                    :protocol => 'https', :host_name => 'redmine.example', :mail_from => 'Team <tracker@notify.example>') do
        clear_enqueued_jobs
        attrs = {:project_id => project.id, :subject => 'Release & review', :description => 'New issue',
                 :watcher_user_ids => [reader.id], :done_ratio => 40}
        steps = [[:post, '/issues.json', attrs, 201], [:post, '/issues.json', attrs.merge(:subject => ''), 422]]
        # Mail may run inline during POST or through the test queue.
        before = ActionMailer::Base.deliveries.size
        assert_resource_writes(steps, {'X-Redmine-API-Key' => token.value}, :issue, []) do |path, result|
          jobs = enqueued_jobs.select {|job| job[:job] == WebhookJob}
          assert_equal jobs.pluck(:args), result.fetch('hooks'), path
          assert_equal 1, jobs.size
          perform_enqueued_jobs(:only => Mailer::DeliveryJob)
          messages = ActionMailer::Base.deliveries.drop(before)
          before += messages.size
          assert_equal messages.map {|mail| [mail.to.first, mail.subject]}, result.fetch('notification_mail')
          assert_issue_mail_summaries(messages, result)
          assert_equal [reader.mail], messages.flat_map(&:to) if response.status == 201
        end

        parent = project.issues.first
        hook.update_column(:events, %w[issue.created issue.updated])
        clear_enqueued_jobs
        with_settings(:notified_events => %w[issue_added issue_updated]) do
          child = attrs.merge(:parent_issue_id => parent.id, :subject => 'Subtask', :done_ratio => 25)
          steps = [[:post, '/issues.json', child, 201]]
          assert_resource_writes(steps, {'X-Redmine-API-Key' => token.value}, :issue, []) do |path, result|
            jobs = enqueued_jobs.select {|job| job[:job] == WebhookJob}
            assert_equal jobs.pluck(:args), result.fetch('hooks'), path
            perform_enqueued_jobs(:only => Mailer::DeliveryJob)
            messages = ActionMailer::Base.deliveries.drop(before)
            assert_equal messages.map {|mail| [mail.to.first, mail.subject]}, result.fetch('notification_mail')
            assert_issue_mail_summaries(messages, result)
            assert_equal [reader.mail, reader.mail], messages.flat_map(&:to)
          end
          clear_enqueued_jobs
          before = ActionMailer::Base.deliveries.size
          path = "/projects/#{project.id}/issues.json?copy_from=#{parent.id}&link_copy=1&copy_subtasks=1"
          steps = [[:post, path, {:subject => 'Linked copy', :done_ratio => 80}, 201]]
          assert_resource_writes(steps, {'X-Redmine-API-Key' => token.value}, :issue, []) do |target, result|
            jobs = enqueued_jobs.select {|job| job[:job] == WebhookJob}
            assert_equal jobs.pluck(:args), result.fetch('hooks'), target
            perform_enqueued_jobs(:only => Mailer::DeliveryJob)
            messages = ActionMailer::Base.deliveries.drop(before)
            # The Python harness drains update mail before the independent creation queue.
            assert_equal [reader.mail] * 5, messages.flat_map(&:to)
            updates, additions = messages.partition {|mail| !mail.subject.include?('] (New) ')}
            assert_equal 2, additions.size
            assert_equal (updates + additions).map {|mail| [mail.to.first, mail.subject]}, result.fetch('notification_mail')
            assert_issue_mail_summaries(updates + additions, result)
          end
        end
      end
    end
  ensure
    https!(false)
    hook&.destroy!
    token&.destroy!
    project&.reload&.destroy!
    role&.destroy!
    reader&.destroy!
    user&.destroy!
  end

  test 'issue creation requires the OAuth write scope and honors workflow rules' do
    https!
    user = User.generate!(:language => 'en')
    project = Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1])
    role = Role.generate!(:permissions => [:view_issues, :add_issues])
    User.add_to_project(user, project, role)
    WorkflowTransition.create!(:role_id => role.id, :tracker_id => 1, :old_status_id => 0, :new_status_id => 5)
    WorkflowPermission.create!(:role_id => role.id, :tracker_id => 1, :old_status_id => 5,
                               :field_name => 'description', :rule => 'required')
    application = Doorkeeper::Application.create!(
      :name => 'Create Issue', :redirect_uri => 'http://localhost/callback', :scopes => 'view_issues add_issues'
    )
    Rails.logger.silence do
      with_settings(:notified_events => [], :webhooks_enabled => '0') do
        %w[view_issues add_issues].each do |scope|
          token = Doorkeeper::AccessToken.create!(
            :application_id => application.id, :resource_owner_id => user.id, :scopes => scope, :expires_in => 7200
          )
          attrs = {:subject => 'Workflow', :project_id => project.id}
          steps = [
            [:post, '/issues.json', attrs, scope == 'add_issues' ? 422 : 403],
            [:post, '/issues.json', attrs.merge(:description => 'Required'), scope == 'add_issues' ? 201 : 403]
          ]
          assert_issue_changes(steps, {'Authorization' => "Bearer #{token.plaintext_token}"})
        end
      end
    end
  ensure
    https!(false)
    if application
      Doorkeeper::AccessToken.where(:application_id => application.id).delete_all
      application.destroy!
    end
    project&.reload&.destroy!
    role&.destroy!
    user&.destroy!
  end

  CONTENT_STATE = [
    'SELECT id,project_id,author_id,title,summary,description,comments_count FROM news ORDER BY id',
    'SELECT id,project_id,category_id,title,description FROM documents ORDER BY id',
    "SELECT customized_id,custom_field_id,value FROM custom_values WHERE customized_type='Document' ORDER BY 1,2,3",
    "SELECT watchable_id,user_id FROM watchers WHERE watchable_type='News' ORDER BY 1,2",
    "SELECT id,commented_id,author_id,content,datetime(created_on),datetime(updated_on) FROM comments " \
    "WHERE commented_type='News' ORDER BY id",
    "SELECT reactable_type,reactable_id,user_id FROM reactions ORDER BY 1,2,3",
    'SELECT id,container_type,container_id,filename,content_type,description FROM attachments ORDER BY id'
  ].freeze

  test 'content webhooks match Rails news job arguments after each commit' do
    user = User.generate!(:language => 'en')
    project = Project.generate!(:enabled_module_names => %w[news])
    role = Role.generate!(:permissions => [:manage_news, :view_news, :use_webhooks])
    User.add_to_project(user, project, role)
    token = Token.create!(:user => user, :action => 'api')
    events = %w[news.created news.updated news.deleted]
    hook = Webhook.new(:user => user, :events => events, :active => true, :url => 'https://receiver.example/news')
    # Bypass DNS validation for the offline fixture. No jobs are performed.
    hook.save!(:validate => false)
    hook.projects << project
    Rails.logger.silence do
      with_settings(:notified_events => [], :webhooks_enabled => '1') do
        id = ActiveRecord::Base.connection.select_value("SELECT seq FROM sqlite_sequence WHERE name='news'").to_i + 1
        steps = [
          [:post, "/projects/#{project.id}/news.json", {:title => 'Release & 公開', :description => '<ready>'}, 204],
          [:patch, "/news/#{id}.xml", {:title => ''}, 422],
          [:patch, "/news/#{id}.json", {:summary => 'Details'}, 204],
          [:put, "/news/#{id}.xml", {:summary => 'Details'}, 204],
          [:delete, "/news/#{id}.json", nil, 204]
        ]
        assert_resource_writes(steps, {'X-Redmine-API-Key' => token.value}, :news, []) do |path, result|
          jobs = enqueued_jobs.select {|job| job[:job] == WebhookJob}
          assert_equal jobs.pluck(:args), result.fetch('hooks'), path
          CONTENT_STATE.zip(result.fetch('stored_state')).each do |sql, rows|
            assert_equal ActiveRecord::Base.connection.select_rows(sql), rows, path
          end
        end
        jobs = enqueued_jobs.select {|job| job[:job] == WebhookJob}
        assert_equal events, jobs.map {|job| JSON.parse(job[:args].last)['type']}.uniq
        assert_equal [hook.id], jobs.map {|job| job[:args].first}.uniq
      end
    end
  ensure
    hook&.destroy!
    token&.destroy!
    project&.reload&.destroy!
    role&.destroy!
    user&.destroy!
  end

  test 'content notices for news comments match browser redirects, counters, reactions and mail' do
    https!
    password = SecureRandom.base64(24)
    writer = User.generate!(:language => 'en', :password => password, :password_confirmation => password)
    writer.pref.update!(:no_self_notified => '1')
    author = User.generate!(:language => 'en', :mail_notification => 'only_my_events')
    role = Role.generate!(:permissions => [:view_news, :manage_news, :comment_news])
    project = Project.generate!(:enabled_module_names => %w[news])
    [writer, author].each {|member| User.add_to_project(member, project, role)}
    token = Token.create!(:user => writer, :action => 'api')
    Rails.logger.silence do
      with_settings(:notified_events => %w[news_comment_added], :webhooks_enabled => '1', :plain_text_mail => '0',
                    :protocol => 'https', :host_name => 'redmine.example') do
        news = News.create!(:project => project, :author => author, :title => 'Report', :description => 'Release')
        old = Comment.create!(:commented => news, :author => writer, :comments => 'Previous comment')
        Reaction.create!(:reactable => old, :user => author)
        clear_enqueued_jobs
        log_user(writer.login, password)
        assert_comment_notices(news, old, {'X-Redmine-API-Key' => token.value})
      end
    end
  ensure
    https!(false)
    token&.destroy!
    project&.reload&.destroy!
    role&.destroy!
    author&.destroy!
    writer&.destroy!
  end

  test 'content notices match Rails creation mail and the document attachment action' do
    https!
    set_tmp_attachments_directory
    password = SecureRandom.base64(24)
    user = User.generate!(:language => 'en', :password => password, :password_confirmation => password)
    user.pref.update!(:no_self_notified => '1')
    reader = User.generate!(:language => 'en', :mail_notification => 'all')
    subscriber = User.generate!(:language => 'en', :mail_notification => 'only_my_events')
    role = Role.generate!(:permissions => [:view_news, :manage_news, :view_documents, :add_documents, :edit_documents])
    project = Project.generate!(:enabled_module_names => %w[news documents])
    [user, reader, subscriber].each {|member| User.add_to_project(member, project, role)}
    project.enabled_module('news').add_watcher(reader)
    token = Token.create!(:user => user, :action => 'api')
    Rails.logger.silence do
      with_settings(:notified_events => %w[news_added document_added], :webhooks_enabled => '0', :plain_text_mail => '0',
                    :protocol => 'https', :host_name => 'redmine.example') do
        assert_content_notices({'X-Redmine-API-Key' => token.value}, user, password, project)
      end
    end
  ensure
    https!(false)
    Attachment.where(:author => user).destroy_all if user
    set_fixtures_attachments_directory
    token&.destroy!
    project&.reload&.destroy!
    role&.destroy!
    subscriber&.destroy!
    reader&.destroy!
    user&.destroy!
  end

  test 'file writes match Rails project and version metadata and notifications' do
    https!
    set_tmp_attachments_directory
    user = User.generate!(:language => 'en', :mail_notification => 'all')
    user.pref.update!(:no_self_notified => '1')
    reader = User.generate!(:language => 'en', :mail_notification => 'all')
    role = Role.generate!(:permissions => [:view_files, :manage_files])
    project = Project.generate!(:enabled_module_names => %w[files])
    User.add_to_project(user, project, role)
    User.add_to_project(reader, project, role)
    version = Version.generate!(:project => project)
    token = Token.create!(:user => user, :action => 'api')
    Rails.logger.silence do
      with_settings(:notified_events => ['file_added'], :plain_text_mail => '0', :protocol => 'https',
                    :host_name => 'redmine.example') do
        assert_file_writes({'X-Redmine-API-Key' => token.value}, user, reader, project, version)
      end
    end
  ensure
    https!(false)
    Attachment.where(:author => user).destroy_all if user
    set_fixtures_attachments_directory
    token&.destroy!
    project&.reload&.destroy!
    role&.destroy!
    reader&.destroy!
    user&.destroy!
  end

  test 'offline data copy preserves Rails records and supports authenticated attachment downloads' do
    previous = Attachment.storage_path
    attachment = nil
    user = User.generate!
    role = Role.generate!(:permissions => [:view_files, :view_issues, :edit_issues, :add_issue_notes])
    project = Project.generate!(:is_public => false, :enabled_module_names => %w[files issue_tracking], :tracker_ids => [1])
    User.add_to_project(user, project, role)
    issue = Issue.generate!(:project => project, :author => user, :subject => 'Original', :tracker_id => 1)
    token = Token.create!(:user => user, :action => 'api')
    Dir.mktmpdir do |directory|
      root = Pathname.new(directory).realpath
      input = root.join('input')
      input.mkdir(0o700)
      Attachment.storage_path = input.to_s
      payload = (0...256).to_a.pack('C*')
      file = mock_file_with_options(:original_filename => '移行.pdf', :size => payload.bytesize, :content => payload)
      attachment = Attachment.create!(:author => user, :container => project, :file => file)
      original = attachment.reload.downloads
      data = with_settings(:notified_events => [], :rest_api_enabled => '1') do
        run_data_copy(root, attachment, token, issue)
      end
      assert_equal 1, data['files']
      assert_equal 1, data['attachments']
      assert_equal 256, data['bytes']
      assert_equal attachment.digest, data['download']
      assert_equal original, attachment.reload.downloads
      assert_equal 'Original', issue.reload.subject
      assert_equal 2, data.dig('exported', 'attachments')
      assert_equal 'rails', data.dig('exported', 'format')
      assert_equal 1, data.dig('exported', 'expired_challenges')
      Attachment.storage_path = root.join('returned', 'files').to_s
      SQLite3::Database.open(root.join('returned', 'redmine.sqlite3').to_s, :readonly => true) do |db|
        db.results_as_hash = true
        record = db.get_first_row("SELECT * FROM attachments WHERE id=#{attachment.id}")
        restored = Attachment.instantiate(record)
        assert_equal original + 1, restored.downloads
        assert_equal attachment.filename, restored.filename
        assert_equal attachment.digest, Digest::SHA256.file(restored.diskfile).hexdigest
        updated = Issue.instantiate(db.get_first_row('SELECT * FROM issues WHERE id=?', [issue.id]))
        assert_equal 'Edited in Python', updated.subject
        assert_equal issue.lock_version + 1, updated.lock_version
        journal = Journal.instantiate(
          db.get_first_row("SELECT * FROM journals WHERE journalized_type='Issue' AND journalized_id=? ORDER BY id DESC", [issue.id])
        )
        assert_equal 'Return trial', journal.notes
        assert_equal user.id, journal.user_id
        added = Attachment.instantiate(db.get_first_row('SELECT * FROM attachments WHERE id=?', [data['upload']]))
        assert_equal ['Issue', issue.id, 'return.txt'], [added.container_type, added.container_id, added.filename]
        assert_equal 'New attachment', File.binread(added.diskfile)
        assert_equal added.digest, Digest::SHA256.file(added.diskfile).hexdigest
        assert_nil db.get_first_value("SELECT 1 FROM sqlite_schema WHERE name GLOB 'python_*'")
      end
      assert_return_rehearsal(root, issue, token, data.fetch('upload'))
      assert_equal 'Original', issue.reload.subject
    ensure
      Attachment.storage_path = input.to_s
      attachment&.destroy!
    end
  ensure
    Attachment.storage_path = previous
    token&.destroy!
    project&.reload&.destroy!
    role&.destroy!
    user&.destroy!
  end

  test 'attachment downloads match Rails bytes headers and download counters' do
    https!
    set_tmp_attachments_directory
    user = User.generate!
    role = Role.generate!(:permissions => [:view_files])
    project = Project.generate!(:enabled_module_names => %w[files])
    User.add_to_project(user, project, role)
    version = Version.generate!(:project => project)
    token = Token.create!(:user => user, :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    Rails.logger.silence do
      [[project, 'café 1.txt'], [version, 'file.pdf'], [nil, 'draft.js']].each do |container, name|
        file = mock_file_with_options(:original_filename => name, :content_type => 'application/octet-stream',
                                      :content => (0...32).to_a.pack('C*'))
        attachment = Attachment.create!(:author => user, :file => file, :container => container)
        assert_download_parity(headers, attachment)
      end
    end
  ensure
    https!(false)
    Attachment.where(:author => user).destroy_all if user
    set_fixtures_attachments_directory
    token&.destroy!
    project&.reload&.destroy!
    role&.destroy!
    user&.destroy!
  end

  test 'browser issue attachments match Rails uploads and authenticated transfers' do
    https!
    set_tmp_attachments_directory
    user = User.find(2)
    token = Token.create!(:user => user, :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    content = "Browser\u0000file"
    sql = "SELECT author_id,filename,filesize,digest,content_type FROM attachments WHERE filename='browser.txt'"
    edit = '/issues/1/edit'
    result = browser_form_changes([[edit, "#{edit}/uploads?filename=browser.txt", content]], [sql]).first
    post '/uploads.json?filename=browser.txt', :params => content,
         :headers => headers.merge('CONTENT_TYPE' => 'application/octet-stream')
    assert_response :created
    assert_equal 201, result['status']
    assert_equal Digest::SHA256.hexdigest(response.body), result['digest']
    assert_equal ActiveRecord::Base.connection.select_rows(sql), result['stored_state'].first
    assert_equal [Digest::SHA256.hexdigest(content)], result['disk_digests']
    attachment = Attachment.find(response.parsed_body.fetch('upload').fetch('id'))
    attachment.update!(:container => Issue.find(1))
    assert_download_parity(headers, attachment, :browser => true)
  ensure
    https!(false)
    attachment&.destroy!
    set_fixtures_attachments_directory
    token&.destroy!
  end

  test 'issue attachment batches match Rails removal callbacks and private note splitting' do
    https!
    set_tmp_attachments_directory
    user = User.generate!(:language => 'en', :admin => true)
    user.pref.update!(:no_self_notified => '1')
    reader = User.generate!(:language => 'en', :mail_notification => 'all')
    project = Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1])
    role = Role.generate!(:permissions => [:view_issues, :use_webhooks])
    User.add_to_project(reader, project, role)
    token = Token.create!(:user => user, :action => 'api')
    hook = Webhook.new(:user => reader, :events => %w[issue.updated], :active => true, :url => 'https://receiver.example/file')
    hook.save!(:validate => false)
    hook.projects << project
    Rails.logger.silence do
      with_settings(:notified_events => %w[issue_updated], :webhooks_enabled => '1', :plain_text_mail => '0',
                    :protocol => 'https', :host_name => 'redmine.example') do
        headers = {'X-Redmine-API-Key' => token.value}
        %w[remove single notes private mixed mixed_private add].each do |mode|
          reader.update_column(:language, mode.start_with?('mixed') ? 'ja' : 'en')
          issue = Issue.generate!(:project => project, :author => user, :tracker_id => 1, :subject => 'Initial')
          seed = []
          files = Array.new(5) do |index|
            data = SecureRandom.hex(16)
            input = mock_file_with_options(:original_filename => "doc#{index}.txt", :content_type => 'text/plain',
                                           :content => data, :size => data.bytesize)
            file = Attachment.create!(:author => user, :file => input, :container => (issue if index < 3))
            seed << [file.id, data]
            file
          end
          files[1].update_column(:created_on, 2.hours.ago)
          issue.update_column(:updated_on, 1.hour.ago)
          attrs = {}
          attrs[:deleted_attachment_ids] = files.take(mode == 'single' ? 1 : 3).reverse.map(&:id) unless mode == 'add'
          if mode.start_with?('mixed') || mode == 'add'
            attrs[:uploads] = files.last(2).reverse.map {|file| {:token => file.token}}
          end
          attrs[:notes] = 'Note' if mode == 'notes' || mode.end_with?('private')
          attrs[:private_notes] = true if mode.end_with?('private')
          if mode.start_with?('mixed')
            attrs.merge!(:subject => 'Changed & <review>', :description => 'New description', :estimated_hours => 1.5)
          end
          clear_enqueued_jobs
          before = ActionMailer::Base.deliveries.size
          steps = [[:patch, "/issues/#{issue.id}.json", attrs, 204]]
          assert_resource_writes(steps, headers, :issue, [], :seed => seed) do |_, result|
            ISSUE_STATE.zip(result.fetch('stored_state')).each do |sql, rows|
              assert_equal ActiveRecord::Base.connection.select_rows(sql), rows, "#{mode} #{sql}"
            end
            digests = files.filter_map {|file| Digest::SHA256.file(file.diskfile).hexdigest if File.exist?(file.diskfile)}
            assert_equal digests.sort, result.fetch('disk_digests'), mode
            jobs = enqueued_jobs.select {|job| job[:job] == WebhookJob}
            assert_equal jobs.pluck(:args), result.fetch('hooks'), mode
            perform_enqueued_jobs(:only => Mailer::DeliveryJob)
            messages = ActionMailer::Base.deliveries.drop(before)
            assert_equal messages.map {|mail| [mail.to.first, mail.subject]}, result.fetch('notification_mail'), mode
            assert_issue_mail_changes(messages, result)
          end
          Attachment.where(:id => files.map(&:id), :container_id => nil).destroy_all
        end
      end
    end
  ensure
    https!(false)
    hook&.destroy!
    token&.destroy!
    project&.reload&.destroy!
    set_fixtures_attachments_directory
    role&.destroy!
    reader&.destroy!
    user&.destroy!
  end

  test 'issue attachment changes compare journals notifications and file removal with Rails' do
    https!
    set_tmp_attachments_directory
    user = User.generate!(:language => 'en', :admin => true)
    user.pref.update!(:no_self_notified => '1')
    reader = User.generate!(:language => 'en', :mail_notification => 'all')
    project = Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1])
    role = Role.generate!(:permissions => [:view_issues, :use_webhooks])
    User.add_to_project(reader, project, role)
    token = Token.create!(:user => user, :action => 'api')
    hook = Webhook.new(:user => reader, :events => %w[issue.updated], :active => true, :url => 'https://receiver.example/file')
    hook.save!(:validate => false)
    hook.projects << project
    Rails.logger.silence do
      with_settings(:notified_events => %w[issue_updated], :webhooks_enabled => '1') do
        issue = Issue.generate!(:project => project, :author => user, :tracker_id => 1, :status_id => 1)
        content = SecureRandom.hex(32)
        file = mock_file_with_options(:original_filename => 'draft.txt', :content_type => 'text/plain',
                                      :content => content, :size => content.bytesize)
        attachment = Attachment.create!(:author => user, :file => file, :container => issue)
        issue.update_column(:updated_on, 1.hour.ago)
        path = "/attachments/#{attachment.id}.json"
        steps = [
          [:patch, path, {:filename => 'final.txt', :description => 'Revised'}, 204],
          [:put, "/attachments/#{attachment.id}.xml", {:description => 'Ready'}, 204],
          [:delete, path, nil, 204]
        ]
        clear_enqueued_jobs
        before = ActionMailer::Base.deliveries.size
        headers = {'X-Redmine-API-Key' => token.value}
        assert_resource_writes(steps, headers, :attachment, [], :seed => [attachment.id, content]) do |target, result|
          ISSUE_STATE.zip(result.fetch('stored_state')).each do |sql, rows|
            assert_equal ActiveRecord::Base.connection.select_rows(sql), rows, "#{target} #{sql}"
          end
          removed = request.delete?
          digests = File.exist?(attachment.diskfile) ? [Digest::SHA256.file(attachment.diskfile).hexdigest] : []
          assert_equal removed ? [] : [Digest::SHA256.hexdigest(content)], digests
          assert_equal digests, result.fetch('disk_digests')
          jobs = enqueued_jobs.select {|job| job[:job] == WebhookJob}
          assert_equal removed ? 1 : 0, jobs.size
          assert_equal jobs.pluck(:args), result.fetch('hooks')
          perform_enqueued_jobs(:only => Mailer::DeliveryJob)
          messages = ActionMailer::Base.deliveries.drop(before)
          assert_equal removed ? [reader.mail] : [], messages.flat_map(&:to)
          assert_equal messages.map {|mail| [mail.to.first, mail.subject]}, result.fetch('notification_mail')
        end
      end
    end
  ensure
    https!(false)
    hook&.destroy!
    token&.destroy!
    project&.reload&.destroy!
    set_fixtures_attachments_directory
    role&.destroy!
    reader&.destroy!
    user&.destroy!
  end

  test 'binary uploads and attachment writes match Rails metadata and shared disk files' do
    https!
    set_tmp_attachments_directory
    user = User.generate!(:language => 'en')
    role = Role.generate!(:permissions => [:add_documents])
    project = Project.generate!(:enabled_module_names => %w[documents])
    User.add_to_project(user, project, role)
    token = nil
    Rails.logger.silence do
      token = Token.create!(:user => user, :action => 'api')
      headers = {'X-Redmine-API-Key' => token.value}
      with_settings(:attachment_max_size => '8', :attachment_extensions_denied => 'exe') do
        assert_binary_lifecycle(headers, user)
      end
    end
  ensure
    https!(false)
    Attachment.where(:author => user).destroy_all if user
    set_fixtures_attachments_directory
    token&.destroy!
    project&.reload&.destroy!
    role&.destroy!
    user&.destroy!
  end

  test 'content writes match Rails news watchers, comments, document fields and staged attachments' do
    https!
    admin = User.generate!(:admin => true, :language => 'en')
    project = Project.generate!(:enabled_module_names => %w[news documents])
    token = attachment = field = reaction = nil
    Rails.logger.silence do
      token = Token.create!(:user => admin, :action => 'api')
      headers = {'X-Redmine-API-Key' => token.value}
      with_settings(:notified_events => [], :webhooks_enabled => '0') do
        news = News.create!(:project => project, :author => admin, :title => 'Before', :description => 'Body')
        comment = Comment.create!(:commented => news, :author => admin, :content => 'Keep until deletion')
        reaction = Reaction.create!(:reactable => comment, :user => admin)
        Reaction.create!(:reactable => news, :user => admin)
        upload = json_upload('Document attachment', headers)
        attachment = Attachment.find_by_token(upload)
        files = [{:token => upload, :filename => 'notes.txt', :content_type => 'text/plain', :description => ' Test '}]
        assert_content_parity(
          [
            [:post, "/projects/#{project.identifier}/news.json", {:title => '', :description => ''}, 422],
            [:post, "/news.xml?project_id=#{project.id}", {:title => 'New', :description => 'Text', :author_id => 1}, 204],
            [:patch, "/news/#{news.id}.json", {:summary => 'Details', :project_id => 1}, 204],
            [:put, "/news/#{news.id}.xml", {:title => 'x' * 61}, 422],
            [:delete, "/news/#{news.id}.xml", nil, 204]
          ], headers, :news
        )
        field = DocumentCustomField.create!(:name => 'Audience', :field_format => 'string')
        doc = Document.create!(:project => project, :title => 'Original', :category_id => 1)
        path = "/projects/#{project.id}/documents"
        attrs = {:title => 'Guide', :category_id => 2, :custom_fields => [{:id => field.id, :value => 'Users'}]}
        assert_content_parity(
          [
            [:post, "#{path}.json", {:title => '', :category_id => 999_999}, 422],
            [:post, "#{path}.json", attrs.merge(:uploads => ['invalid']), 400],
            [:post, "#{path}.xml?include=attachments", attrs.merge(:uploads => files), 201],
            [:post, "#{path}.json", attrs, 201],
            [:patch, "/documents/#{doc.id}.xml", attrs, 204],
            [:put, "/documents/#{doc.id}.json", {:uploads => files}, 422],
            [:delete, "/documents/#{doc.id}.json", nil, 204]
          ], headers, :document
        )
      end
    end
  ensure
    https!(false)
    token&.destroy!
    attachment&.reload&.destroy!
    reaction&.destroy!
    project&.reload&.destroy!
    field&.destroy!
    admin&.destroy!
  end

  test 'content OAuth writes require the corresponding permission and scope' do
    https!
    user = User.generate!(:language => 'en')
    role = Role.generate!(:permissions => [:manage_news, :add_documents])
    project = Project.generate!(:enabled_module_names => %w[news documents])
    User.add_to_project(user, project, role)
    application = nil
    Rails.logger.silence do
      application = Doorkeeper::Application.create!(
        :name => 'Content Test', :redirect_uri => 'http://localhost/callback', :scopes => 'manage_news add_documents'
      )
      with_settings(:notified_events => [], :webhooks_enabled => '0') do
        %w[manage_news add_documents].each do |scope|
          token = Doorkeeper::AccessToken.create!(
            :application_id => application.id, :resource_owner_id => user.id, :scopes => scope, :expires_in => 7200
          )
          headers = {'Authorization' => "Bearer #{token.plaintext_token}"}
          path = "/projects/#{project.identifier}"
          attrs = {:title => 'Report', :description => 'Body'}
          assert_content_parity([[:post, "#{path}/news.json", attrs, scope == 'manage_news' ? 204 : 403]], headers, :news)
          doc = attrs.merge(:category_id => 1)
          status = scope == 'add_documents' ? 201 : 403
          assert_content_parity([[:post, "#{path}/documents.json", doc, status]], headers, :document)
        end
      end
    end
  ensure
    https!(false)
    if application
      Doorkeeper::AccessToken.where(:application_id => application.id).delete_all
      application.destroy!
    end
    project&.reload&.destroy!
    role&.destroy!
    user&.destroy!
  end

  test 'project writes match Rails validation, defaults, reparenting, actions and scheduled removal' do
    https!
    admin = User.generate!(:admin => true, :language => 'en')
    parent = Project.generate!
    User.add_to_project(User.find(2), parent, Role.find(2))
    token = nil
    root = '/projects/api-root'
    child = '/projects/api-child'
    ids = []
    Rails.logger.silence do
      token = Token.create!(:user => admin, :action => 'api')
      headers = {'X-Redmine-API-Key' => token.value}
      assert_project_parity(
        [
          [:post, '/projects.json', {}, 422],
          [:post, '/projects.xml', {:name => 'Reserved', :identifier => 'new'}, 422],
          [:post, '/projects.json', {:name => 'Invalid', :identifier => '123'}, 422],
          [:post, '/projects.json', {:name => 'Root', :identifier => 'api-root'}, 201],
          [:post, '/projects.xml', {:name => 'Duplicate', :identifier => 'api-root'}, 422],
          [:post, '/projects.xml', {:name => 'Child', :identifier => 'api-child', :parent_id => parent.id,
                                    :is_public => false, :inherit_members => true, :tracker_ids => [1],
                                    :enabled_module_names => %w[issue_tracking]}, 201],
          [:patch, "#{child}.json", {:name => 'Updated', :identifier => 'ignored', :status => 9,
                                     :description => 'Test & verify', :enabled_module_names => %w[wiki]}, 204],
          [:put, "#{child}.xml", {:name => ''}, 422]
        ], headers, ids
      )
      assert_project_parity(
        [
          [:patch, "#{child}.json", {:parent_id => ids.first}, 204],
          [:put, "#{root}.xml", {:parent_id => ids.last}, 422],
          [:put, "#{root}/close.xml", nil, 204],
          [:post, "#{child}/archive.json", nil, 204],
          [:put, "#{child}/unarchive.xml", nil, 204],
          [:put, "#{root}/reopen.xml", nil, 204],
          [:put, "#{root}/archive.json", nil, 204],
          [:put, "#{child}/unarchive.json", nil, 204],
          [:delete, "#{root}.xml", nil, 204]
        ], headers, ids
      )
      assert_enqueued_with(:job => DestroyProjectJob, :args => ->(args) {args.first == ids.first})
    end
  ensure
    https!(false)
    token&.destroy!
    ids&.reverse_each {|id| Project.find_by(:id => id)&.destroy!}
    parent&.reload&.destroy!
    admin&.destroy!
  end

  test 'project deletion removes custom value files and preserves shared bytes like Rails' do
    https!
    set_tmp_attachments_directory
    admin = User.generate!(:admin => true, :language => 'en')
    project = Project.generate!
    other = Project.generate!
    issue = Issue.generate!(:project => project)
    field = ProjectCustomField.generate!(:field_format => 'attachment')
    issue_field = IssueCustomField.generate!(:field_format => 'attachment', :project_ids => [project.id],
                                             :tracker_ids => [issue.tracker_id])
    token = Token.create!(:user => admin, :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    seed = [[project, field], [issue, issue_field]].map do |owner, definition|
      content = SecureRandom.hex(16)
      upload = mock_file_with_options(:original_filename => 'field.txt', :content_type => 'text/plain',
                                      :content => content, :size => content.bytesize)
      attachment = Attachment.create!(:author => admin, :file => upload)
      value = CustomValue.create!(:customized => owner, :custom_field => definition, :value => attachment.id.to_s)
      assert_equal value, attachment.reload.container
      [attachment.id, content]
    end
    shared = Attachment.find(seed.last.first).copy(:container => nil)
    shared.save!
    CustomValue.create!(:customized => other, :custom_field => field, :value => shared.id.to_s)
    unique_path = Attachment.find(seed.first.first).diskfile
    path = "/projects/#{project.id}.json"
    queries = PROJECT_STATE + ['SELECT id,container_type,container_id FROM attachments ORDER BY id',
                               'SELECT id,customized_type,customized_id,value FROM custom_values ORDER BY id']
    with_settings(:notified_events => []) do
      result = native_responses([path], :auth_headers => headers, :writes => [['DELETE', nil]],
                                :stored_state => queries, :run_deletion => true, :seed => seed).first
      assert_equal 204, result.fetch('status')
      perform_enqueued_jobs :only => [DestroyProjectJob, Mailer::DeliveryJob] do
        delete path, :headers => headers
        assert_response :no_content
      end
      assert_nil Project.find_by(:id => project.id)
      assert_not File.exist?(unique_path)
      assert_equal seed.last.last, File.binread(shared.reload.diskfile)
      assert_equal [Digest::SHA256.file(shared.diskfile).hexdigest], result.fetch('disk_digests')
      queries.zip(result.fetch('stored_state')).each do |sql, rows|
        assert_equal ActiveRecord::Base.connection.select_rows(sql), rows, sql
      end
    end
  ensure
    https!(false)
    token&.destroy!
    Project.find_by(:id => project.id)&.destroy! if project
    other&.reload&.destroy!
    issue_field&.destroy!
    field&.destroy!
    admin&.destroy!
  end

  test 'project deletion matches Rails for populated subtrees and security notices' do
    https!
    admin = User.generate!(:admin => true, :language => 'en')
    parent = Project.generate!
    child = Project.generate_with_parent!(parent)
    other = Project.generate!
    version = Version.generate!(:project => child, :sharing => 'system')
    other.update_column(:default_version_id, version.id)
    issue = Issue.generate!(:project => other)
    issue.update_column(:fixed_version_id, version.id)
    token = hook = nil
    Rails.logger.silence do
      token = Token.create!(:user => admin, :action => 'api')
      headers = {'X-Redmine-API-Key' => token.value}
      with_settings(:notified_events => [], :webhooks_enabled => '1', :plain_text_mail => '0') do
        populate_project_for_deletion(child, admin)
        events = %w[issue.deleted issue.updated news.deleted version.deleted time_entry.deleted wiki_page.deleted]
        hook = Webhook.new(:user => admin, :events => events, :active => true, :url => 'https://receiver.example/projects')
        hook.save!(:validate => false)
        hook.projects << [child, other]
        assert_includes Webhook.hooks_for('news.deleted', child.news.first), hook
        path = "/projects/#{parent.id}.json"
        tables = %w[
          projects members member_roles issue_categories queries queries_roles issues issue_relations time_entries
          enumerations versions journal_details journals watchers custom_values news comments documents boards messages
          repositories changesets changes changesets_issues wikis wiki_pages wiki_contents wiki_content_versions
        ]
        queries = PROJECT_STATE + tables.map {|table| "SELECT rowid FROM #{table} ORDER BY rowid"}
        queries << 'SELECT project_id,webhook_id FROM projects_webhooks ORDER BY 1,2'
        result = native_responses([path], :auth_headers => headers, :writes => [['DELETE', nil]],
                                  :stored_state => queries, :run_deletion => true).first
        assert_equal 204, result.fetch('status')
        assert_empty result.fetch('hooks')
        assert_no_enqueued_jobs :only => WebhookJob do
          perform_enqueued_jobs :only => [DestroyProjectJob, Mailer::DeliveryJob] do
            delete path, :headers => headers
            assert_response :no_content
          end
        end
        assert_equal [other.id], hook.reload.project_ids
        assert_nil Project.find_by(:id => child.id)
        assert_nil issue.reload.fixed_version_id
        assert_nil other.reload.default_version_id
        queries.zip(result.fetch('stored_state')).each do |sql, rows|
          assert_equal ActiveRecord::Base.connection.select_rows(sql), rows, sql
        end
        mail = ActionMailer::Base.deliveries.last
        assert_equal mail.to, [result.fetch('recipient')]
        assert_equal mail.subject, result.fetch('subject')
        assert_equal mail.text_part.decoded.lines.first.strip, result.fetch('notice')
      end
    end
  ensure
    https!(false)
    hook&.destroy!
    token&.destroy!
    Project.find_by(:id => parent.id)&.destroy! if parent
    other&.reload&.destroy!
    admin&.destroy!
  end

  test 'project deletion rejection matches Rails rollback and failure notice' do
    https!
    admin = User.generate!(:admin => true, :language => 'en')
    token = Token.create!(:user => admin, :action => 'api')
    project = Project.generate!
    other = Project.generate!
    version = Version.generate!(:project => project, :sharing => 'system')
    other.update_column(:default_version_id, version.id)
    # Block nullification on the surviving project in both test databases.
    connection = Project.connection
    connection.execute(
      "CREATE UNIQUE INDEX reject_version_removal ON projects(1) " \
      "WHERE id=1 OR (id=#{other.id} AND default_version_id IS NULL)"
    )
    with_settings(:notified_events => [], :plain_text_mail => '0') do
      path = "/projects/#{project.id}.json"
      headers = {'X-Redmine-API-Key' => token.value}
      result = native_responses([path], :auth_headers => headers, :writes => [['DELETE', nil]],
                                :stored_state => PROJECT_STATE, :run_deletion => true).first
      assert_equal 204, result.fetch('status')
      assert result.fetch('deletion_failed')
      assert_difference 'ActionMailer::Base.deliveries.size', 1 do
        perform_enqueued_jobs :only => [DestroyProjectJob, Mailer::DeliveryJob] do
          delete path, :headers => headers
          assert_response :no_content
        end
      end
      assert project.reload.scheduled_for_deletion?
      assert_equal version.id, other.reload.default_version_id
      PROJECT_STATE.zip(result.fetch('stored_state')).each do |sql, rows|
        assert_equal connection.select_rows(sql), rows, sql
      end
      mail = ActionMailer::Base.deliveries.last
      assert_equal [result.fetch('recipient')], mail.to
      assert_equal result.fetch('subject'), mail.subject
      assert_equal result.fetch('notice'), mail.text_part.decoded.lines.first.strip
      assert_includes result.fetch('notice'), project.name
    end
  ensure
    connection&.execute('DROP INDEX IF EXISTS reject_version_removal')
    https!(false)
    token&.destroy!
    project&.reload&.destroy!
    other&.reload&.destroy!
    admin&.destroy!
  end

  test 'project lifecycle journals a version removed by a move' do
    https!
    admin = User.generate!(:admin => true, :language => 'en')
    parent = Project.generate!
    child = Project.generate_with_parent!(parent)
    version = Version.create!(:project => parent, :name => 'Shared', :sharing => 'descendants')
    issue = Issue.generate!(:project => child)
    issue.update_column(:fixed_version_id, version.id)
    token = nil
    Rails.logger.silence do
      token = Token.create!(:user => admin, :action => 'api')
      headers = {'X-Redmine-API-Key' => token.value}
      with_settings(:notified_events => []) do
        assert_project_parity([[:patch, "/projects/#{child.id}.json", {:parent_id => nil}, 204]], headers, [])
      end
      assert_nil issue.reload.fixed_version_id
    end
  ensure
    https!(false)
    token&.destroy!
    child&.reload&.destroy!
    parent&.reload&.destroy!
    admin&.destroy!
  end

  test 'project OAuth grants respect scope and default creator membership' do
    https!
    user = User.generate!(:language => 'en')
    role = Role.generate!(:permissions => [:add_project, :edit_project, :select_project_publicity])
    project = Project.generate!
    User.add_to_project(user, project, role)
    ids = []
    application = nil
    Rails.logger.silence do
      application = Doorkeeper::Application.create!(
        :name => 'Project Test', :redirect_uri => 'http://localhost/callback', :scopes => 'view_project add_project'
      )
      with_settings(:new_project_user_role_id => role.id.to_s) do
        %w[view_project add_project].each do |scope|
          token = Doorkeeper::AccessToken.create!(
            :application_id => application.id, :resource_owner_id => user.id, :scopes => scope, :expires_in => 7200
          )
          headers = {'Authorization' => "Bearer #{token.plaintext_token}"}
          attrs = {:name => 'Created', :identifier => 'api-user', :is_public => false}
          assert_project_parity([[:post, '/projects.json', attrs, scope == 'add_project' ? 201 : 403]], headers, ids)
        end
      end
      assert_equal [role.id], Member.find_by!(:project_id => ids.first, :user => user).role_ids
    end
  ensure
    https!(false)
    if application
      Doorkeeper::AccessToken.where(:application_id => application.id).delete_all
      application.destroy!
    end
    ids&.each {|id| Project.find_by(:id => id)&.destroy!}
    project&.reload&.destroy!
    role&.destroy!
    user&.destroy!
  end

  test 'native project copy matches Rails selections and stored associations' do
    log_user('admin', 'admin')
    token = Token.create!(:user => User.find(1), :action => 'api')
    source = Project.find(1)
    path = '/projects/ecookbook/copy'
    fields = {'name' => 'Project clone', 'identifier' => 'project-clone', 'description' => source.description,
              'homepage' => source.homepage, 'is_public' => '1', 'inherit_members' => '0',
              'enabled_module_names' => source.enabled_module_names, 'tracker_ids' => source.tracker_ids.sort.map(&:to_s),
              'issue_custom_field_ids' => source.issue_custom_field_ids.sort.map(&:to_s)}
    values = fields.to_h {|k, v| ["project[#{k}]#{'[]' if v.is_a?(Array)}", v]}
    fields['custom_field_values'] = {'3' => 'Stable'}
    values['project[custom_field_values][3]'] = 'Stable'
    groups = %w[members versions issue_categories issues queries documents boards wiki]
    state = PROJECT_STATE + [
      'SELECT project_id,name,description,status,sharing,wiki_page_title,effective_date FROM versions ORDER BY 1,2',
      'SELECT project_id,name,assigned_to_id FROM issue_categories ORDER BY 1,2',
      'SELECT project_id,name,description,topics_count,messages_count,last_message_id FROM boards ORDER BY 1,2',
      'SELECT project_id,category_id,title,description FROM documents ORDER BY 1,3',
      'SELECT project_id,name,type,user_id,visibility,group_by,description FROM queries ORDER BY 1,2',
      'SELECT q.project_id,q.name,r.role_id FROM queries q JOIN queries_roles r ON r.query_id=q.id ORDER BY 1,2,3',
      'SELECT w.project_id,p.title,parent.title,p.protected,c.text,c.comments,c.author_id,c.version ' \
        'FROM wiki_pages p JOIN wikis w ON w.id=p.wiki_id JOIN wiki_contents c ON c.page_id=p.id ' \
        'LEFT JOIN wiki_pages parent ON parent.id=p.parent_id ORDER BY 1,2',
      'SELECT w.project_id,p.title,v.version,v.author_id,hex(v.data),v.compression FROM wiki_content_versions v ' \
        'JOIN wiki_pages p ON p.id=v.page_id JOIN wikis w ON w.id=p.wiki_id ORDER BY 1,2,3',
      'SELECT i.project_id,i.subject,i.tracker_id,i.author_id,i.status_id,i.assigned_to_id,i.is_private,' \
        'i.start_date,i.due_date,i.priority_id,i.done_ratio,i.estimated_hours,p.subject,c.name,v.name,i.lft,i.rgt ' \
        'FROM issues i LEFT JOIN issues p ON p.id=i.parent_id LEFT JOIN issue_categories c ON c.id=i.category_id ' \
        'LEFT JOIN versions v ON v.id=i.fixed_version_id ORDER BY i.id',
      "SELECT customized_id,custom_field_id,value FROM custom_values WHERE customized_type='Issue' ORDER BY 1,2,3",
      'SELECT issue_from_id,issue_to_id,relation_type,delay FROM issue_relations ORDER BY 1,2,3',
      'SELECT container_type,filename,disk_filename,disk_directory,digest,downloads,author_id FROM attachments ' \
        'ORDER BY 1,2,3,4,5,6,7'
    ]
    [groups, %w[members versions issue_categories], ['']].each do |selection|
      data = values.merge('only[]' => selection)
      menu, result = native_responses([path, path], :auth_headers => {'X-Redmine-API-Key' => token.value},
                                      :writes => [['GET', nil], ['POST', data]], :stored_state => state)
      assert_equal 200, menu['status']
      assert_equal 302, result['status'], selection.inspect
      groups.each {|name| assert_includes menu.fetch('directory_body'), "name=\"only[]\" value=\"#{name}\" checked"}
      Project.transaction do
        post path, :params => {:project => fields, :only => selection}
        assert_response :redirect
        assert_equal URI(response.location).path, result['headers']['location']
        state.zip(result.fetch('stored_state')).each do |sql, rows|
          assert_equal Project.connection.select_rows(sql), rows, sql
        end
        raise ActiveRecord::Rollback
      end
    end
  ensure
    token&.destroy!
    User.current = nil
  end

  test 'native project copy requires opt in before enqueuing issue wiki and document notifications' do
    token = Token.create!(:user => User.find(1), :action => 'api')
    path = '/projects/ecookbook/copy'
    counts = %w[issue wiki content].map {|kind| "SELECT count(*) FROM python_#{kind}_notifications"}
    with_settings(:notified_events => %w[issue_added wiki_content_added document_added]) do
      [false, true].each do |notify|
        data = {'project[name]' => 'Clone', 'project[identifier]' => 'clone'}
        data['notifications'] = '1' if notify
        results = native_responses([path, path], :auth_headers => {'X-Redmine-API-Key' => token.value},
                                   :writes => [['GET', nil], ['POST', data]], :stored_state => counts)
        assert_equal [200, 302], results.pluck('status')
        counts.zip(results.last.fetch('stored_state')).each do |sql, rows|
          assert_equal notify, rows.first.first.positive?, sql
        end
      end
    end
  ensure
    token&.destroy!
    User.current = nil
  end

  test 'native management lists and jump results match Rails projects' do
    log_user('admin', 'admin')
    token = Token.create!(:user => User.find(1), :action => 'api')
    archived = Project.find(2)
    previous = archived.status
    archived.update_column(:status, Project::STATUS_ARCHIVED)
    paths = %w[/admin/projects?set_filter=1&sort=name /admin/projects?set_filter=1&f%5B%5D=&sort=name
               /admin/projects?set_filter=1&status=9
               /projects/autocomplete.js?q=cook /projects/autocomplete.js?q=nonexistent]
    results = native_responses(paths, :auth_headers => {'X-Redmine-API-Key' => token.value})
    paths.zip(results).each do |path, result|
      get path, :xhr => path.include?('autocomplete.js')
      assert_response :success, path
      assert_equal response.status, result['status'], path
      body = result.fetch('directory_body')
      if path.start_with?('/admin')
        ids = response.parsed_body.css('table.projects tbody tr[id]').map {|row| row['id'].delete_prefix('project-')}
        expected = ids.map {|id| Project.find(id).name}
        assert_not_empty expected
        assert_equal expected, Nokogiri::HTML(body).css('table tbody td:first-child').map {|cell| cell.children.first.text}
      else
        assert_includes body, 'project-jump'
        assert_includes response.body, 'project-jump'
        Project.pluck(:name).each do |name|
          assert_equal response.body.include?(name), body.include?(name), name
        end
        assert_equal response.body.include?('No data to display'), body.include?('No data to display')
      end
    end
  ensure
    archived&.update_column(:status, previous)
    token&.destroy!
    User.current = nil
  end

  test 'native lifecycle member status changes match Rails' do
    log_user('jsmith', 'jsmith')
    token = Token.create!(:user => User.find(2), :action => 'api')
    changes = %w[/projects/ecookbook/close /projects/ecookbook/reopen]
    paths = changes.flat_map {|target| ['/projects/ecookbook', target]}
    writes = changes.flat_map {|_| [['GET', nil], ['POST', {}]]}
    results = native_responses(paths, :auth_headers => {'X-Redmine-API-Key' => token.value},
                               :writes => writes, :stored_state => PROJECT_STATE)
    Project.transaction do
      changes.zip(results.each_slice(2)).each do |path, (menu, result)|
        assert_equal 200, menu['status']
        post path
        assert_response :redirect
        assert_equal response.status, result['status']
        assert_equal URI(response.location).path, result['headers']['location']
        PROJECT_STATE.zip(result.fetch('stored_state')).each do |sql, rows|
          assert_equal Project.connection.select_rows(sql), rows, sql
        end
      end
      raise ActiveRecord::Rollback
    end
  ensure
    token&.destroy!
    User.current = nil
  end

  test 'project deletion forms and batch worker match Rails' do
    log_user('admin', 'admin')
    token = Token.create!(:user => User.find(1), :action => 'api')
    parent = Project.generate!
    child = Project.generate_with_parent!(parent)
    other = Project.generate!
    ids = [parent.id, other.id]
    with_settings(:webhooks_enabled => '0') do
      [false, true].each do |bulk|
        path = bulk ? '/projects/bulk_destroy' : "/projects/#{parent.id}"
        preview = bulk ? path : "#{path}/destroy"
        selection = bulk ? {'ids[]' => ids} : {}
        confirmation = bulk ? 'Yes' : parent.identifier
        submit = selection.merge('confirm' => confirmation, 'sudo_password' => 'admin')
        writes = [bulk ? ['DELETE', selection] : ['GET', nil], ['DELETE', submit]]
        menu, result = native_responses([preview, path], :auth_headers => {'X-Redmine-API-Key' => token.value},
                                        :writes => writes, :stored_state => PROJECT_STATE, :run_deletion => true)
        assert_equal 200, menu['status']
        assert_includes menu.fetch('directory_body'), child.identifier
        assert_equal 302, result['status']
        Project.transaction do
          perform_enqueued_jobs do
            delete path, :params => {:confirm => confirmation, :ids => ids, :sudo_password => 'admin'}
            assert_response :redirect
          end
          assert_equal URI(response.location).path, result['headers']['location']
          assert_nil Project.find_by(:id => child.id)
          assert_equal !bulk, Project.exists?(other.id)
          PROJECT_STATE.zip(result.fetch('stored_state')).each do |sql, rows|
            assert_equal Project.connection.select_rows(sql), rows, sql
          end
          raise ActiveRecord::Rollback
        end
      end
    end
  ensure
    token&.destroy!
    Project.find_by(:id => parent.id)&.destroy! if parent
    Project.find_by(:id => other.id)&.destroy! if other
    User.current = nil
  end

  test 'native management status changes match Rails project hierarchy' do
    log_user('admin', 'admin')
    token = Token.create!(:user => User.find(1), :action => 'api')
    changes = %w[close reopen archive unarchive].map {|action| "/projects/ecookbook/#{action}"}
    paths = changes.flat_map {|target| ['/admin/projects?set_filter=1&f%5B%5D=', target]}
    writes = changes.flat_map {|_| [['GET', nil], ['POST', {}]]}
    results = native_responses(paths, :auth_headers => {'X-Redmine-API-Key' => token.value},
                               :writes => writes, :stored_state => PROJECT_STATE)
    Project.transaction do
      changes.zip(results.each_slice(2)).each do |path, (menu, result)|
        assert_equal 200, menu['status'], path
        post path
        assert_response :redirect
        assert_equal response.status, result['status'], path
        PROJECT_STATE.zip(result.fetch('stored_state')).each do |sql, rows|
          assert_equal Project.connection.select_rows(sql), rows, sql
        end
      end
      raise ActiveRecord::Rollback
    end
  ensure
    token&.destroy!
    User.current = nil
  end

  test 'native directory board list saved query and exports match Rails project selection' do
    log_user('admin', 'admin')
    token = Token.create!(:user => User.find(1), :action => 'api')
    paths = %w[/projects /projects?display_type=list&sort=name /projects?query_id=11
               /projects.csv?display_type=list&sort=name /projects.atom /projects/new?parent_id=1]
    fields = %w[name description homepage identifier parent_id inherit_members]
    with_settings(:text_formatting => 'none', :project_list_display_type => 'board', :feeds_limit => '20') do
      results = native_responses(paths, :auth_headers => {'X-Redmine-API-Key' => token.value})
      paths.zip(results).each do |path, result|
        get path
        assert_response :success, path
        assert_equal response.status, result['status'], path
        body = result.fetch('directory_body')
        if path.start_with?('/projects/new')
          fields.each do |field|
            assert_includes response.body, "project[#{field}]"
            assert_includes body, "project[#{field}]"
          end
        elsif path.include?('query_id')
          assert_includes body, 'Projects as list'
          assert_includes response.body, 'Projects as list'
          assert_includes body, '<table>'
        else
          names = Project.active.order(:name).pluck(:name)
          names.each do |name|
            assert_includes response.body, name, path
            assert_includes body, name, path
          end
          if path.include?('sort=name')
            if path.start_with?('/projects.csv')
              assert_equal CSV.parse(response.body).drop(1).map(&:first), CSV.parse(body).drop(1).map(&:first)
            else
              expected = response.parsed_body.css('table.projects tbody td.name a').map(&:text)
              assert_equal names.size, expected.size
              assert_equal expected, Nokogiri::HTML(body).css('table tbody td:first-child a').map(&:text)
            end
          end
        end
      end
    end
  ensure
    token&.destroy!
    User.current = nil
  end

  test 'native directory creation matches Rails tree memberships wiki tracker and module defaults' do
    log_user('admin', 'admin')
    token = Token.create!(:user => User.find(1), :action => 'api')
    attrs = {'name' => 'Project directory', 'identifier' => 'directory-test', 'description' => 'Created from HTML',
             'homepage' => 'https://example.test', 'parent_id' => '1', 'is_public' => '0', 'inherit_members' => '1',
             'enabled_module_names' => %w[wiki issue_tracking]}
    data = attrs.to_h {|k, v| ["project[#{k}]#{'[]' if v.is_a?(Array)}", v]}
    paths = %w[/projects/new?parent_id=1 /projects]
    with_settings(:text_formatting => 'none') do
      results = native_responses(paths, :auth_headers => {'X-Redmine-API-Key' => token.value},
                                 :writes => [['GET', nil], ['POST', data]], :stored_state => PROJECT_STATE)
      assert_equal [200, 302], results.pluck('status')
      browser = browser_form_changes([[*paths, data]], PROJECT_STATE, :login => 'admin').first
      assert_equal 302, browser['status']
      assert_equal '/projects/directory-test/settings', browser['headers']['location']
      assert_equal results.last['stored_state'], browser['stored_state']
      Project.transaction do
        post '/projects', :params => {:project => attrs}
        assert_response :redirect
        assert_equal URI(response.location).path, browser['headers']['location']
        assert_equal URI(response.location).path, results.last['headers']['location']
        PROJECT_STATE.zip(results.last.fetch('stored_state')).each do |sql, rows|
          assert_equal Project.connection.select_rows(sql), rows, sql
        end
        raise ActiveRecord::Rollback
      end
    end
  ensure
    token&.destroy!
    User.current = nil
  end

  test 'native dashboard matches Rails overview activity and feed on shared fixtures' do
    log_user('admin', 'admin')
    token = Token.create!(:user => User.find(1), :action => 'api')
    paths = {
      '/projects/ecookbook' => ['eCookbook', 'Issue tracking', '100,000 downloads for eCookbook', 'Members'],
      '/projects/1/activity?show_issues=1' => ['Cannot print recipes', '/issues/1'],
      '/activity?from=2006-07-20&show_news=1' => ['100,000 downloads for eCookbook', '/news/2'],
      '/projects/ecookbook/activity.atom?show_news=1' => ['100,000 downloads for eCookbook', '/news/2'],
      '/activity?user_id=99999' => []
    }
    with_settings(:text_formatting => 'none', :activity_days_default => '10', :timespan_format => 'minutes') do
      results = native_responses(paths.keys, :auth_headers => {'X-Redmine-API-Key' => token.value})
      paths.keys.zip(results).each do |path, result|
        get path
        assert_equal response.status, result['status'], path
        paths[path].each do |label|
          assert_includes response.body, label
          assert_includes result['dashboard_html'], label
        end
        next unless path == '/projects/ecookbook'

        project = Project.find(1)
        cond = project.project_condition(Setting.display_subprojects_issues?)
        hours = TimeEntry.visible.where(cond).sum(:hours)
        label = Object.new.extend(Redmine::I18n).l_hours(hours)
        assert_includes response.body, label
        assert_includes result['dashboard_html'], label
      end
    end
  ensure
    token&.destroy!
    User.current = nil
  end

  test 'native browser accepts a Rails password and rotates the session after a password change' do
    password = SecureRandom.hex(16)
    login = {:username => 'jsmith', :password => 'jsmith'}
    change = {:password => login[:password], :new_password => password, :new_password_confirmation => password}
    paths = %w[/login /login /my/account /my/password /my/password /logout /logout /login /login /login /my/account]
    writes = [
      ['GET', nil], ['POST', login], ['GET', nil], ['GET', nil], ['POST', change],
      ['GET', nil], ['POST', {}], ['GET', nil], ['POST', login], ['POST', login.merge(:password => password)],
      ['GET', nil]
    ]
    queries = ["SELECT COUNT(*) FROM tokens WHERE user_id=2 AND action='session'",
               "SELECT COUNT(*) FROM python_user_notifications WHERE user_id=2 AND kind='password'"]
    results = native_responses(paths, :writes => writes, :stored_state => queries)
    assert_equal [200, 302, 200, 200, 302, 200, 302, 200, 401, 302, 200], results.pluck('status')
    assert_equal '/my/account', results[4]['headers']['location']
    assert_equal [[[1]], [[1]]], results.last['stored_state']
    assert User.find(2).check_password?('jsmith')
  end

  test 'native browser manages Rails email addresses and renews the current session on removal' do
    user = User.find(2)
    extra = user.email_addresses.create!(:address => 'secondary@example.test', :notify => true)
    base = '/users/2/email_addresses'
    member = "#{base}/#{extra.id}"
    paths = ['/login', '/login', base, member, base, member, base, base]
    password = {'password' => 'jsmith'}
    writes = [
      ['GET', nil], ['POST', password.merge('username' => 'jsmith')],
      ['GET', nil], ['POST', password.merge('_method' => 'patch', 'notify' => '0')],
      ['GET', nil], ['POST', password.merge('_method' => 'delete')],
      ['GET', nil], ['POST', password.merge('email_address[address]' => 'new@example.test')]
    ]
    queries = ['SELECT address,notify FROM email_addresses WHERE user_id=2 AND is_default=0 ORDER BY id',
               "SELECT COUNT(*) FROM tokens WHERE user_id=2 AND action='session'",
               "SELECT kind FROM python_user_notifications WHERE address='jsmith@somenet.foo' ORDER BY id"]
    results = native_responses(paths, :writes => writes, :stored_state => queries)
    assert_equal [200, 302, 200, 302, 200, 302, 200, 302], results.pluck('status')
    assert_equal [['secondary@example.test', 0]], results[3]['stored_state'].first
    assert_empty results[5]['stored_state'].first
    assert_equal [[['new@example.test', 1]], [[1]], [%w[alias_disabled], %w[alias_removed], %w[alias_added]]],
                 results.last['stored_state']
    assert extra.reload.notify?
    assert_not user.email_addresses.exists?(:address => 'new@example.test')
  ensure
    extra&.destroy!
  end

  test 'native personal custom fields match Rails on API and form updates' do
    user = User.find(2)
    token = Token.create!(:user => user, :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    paths = %w[/my/account.json /my/account /my/account /my/account]
    profile = {:user => {:custom_fields => [{:id => 4, :value => '555-0188'}, {:id => 5, :value => '37.5'}]}}
    form = {'_method' => 'put', 'user[custom_field_values][4]' => '555-0199'}
    writes = [['PUT', profile], ['GET', nil], ['POST', form], ['GET', nil]]
    sql = "SELECT custom_field_id,value FROM custom_values WHERE customized_type='Principal' " \
          "AND customized_id=2 ORDER BY custom_field_id,id"
    results = native_responses(paths, :auth_headers => headers, :writes => writes, :stored_state => [sql])
    assert_equal [204, 200, 302, 200], results.pluck('status')
    assert_includes results[1]['dashboard_html'], 'value="555-0188"'
    assert_includes results.last['dashboard_html'], 'value="555-0199"'
    User.transaction do
      put paths.first, :params => profile, :headers => headers
      assert_response :no_content
      assert_equal '555-0188', user.reload.custom_field_value(4)
      put paths.first, :params => {:user => {:custom_field_values => {'4' => '555-0199'}}}, :headers => headers
      assert_response :no_content
      assert_equal '555-0199', user.reload.custom_field_value(4)
      assert_equal User.connection.select_rows(sql), results.last['stored_state'].first
      raise ActiveRecord::Rollback
    end
  ensure
    token&.destroy!
    User.current = nil
  end

  test 'native personal email changes match Rails addresses and login token revocation' do
    user = User.find(2)
    token = Token.create!(:user => user, :action => 'api')
    extras = %w[session recovery autologin].map {|action| Token.create!(:user => user, :action => action)}
    headers = {'X-Redmine-API-Key' => token.value}
    paths = %w[/my/account.json /users/2/email_addresses /users/2/email_addresses]
    profile = {:user => {:mail => 'new@example.test'}}
    additional = 'extra@example.test'
    writes = [['PUT', profile], ['GET', nil], ['POST', {'email_address[address]' => additional}]]
    queries = ['SELECT address,is_default,notify FROM email_addresses WHERE user_id=2 ORDER BY id',
               'SELECT action FROM tokens WHERE user_id=2 ORDER BY action',
               'SELECT kind,address FROM python_user_notifications WHERE user_id=2 ORDER BY id']
    results = native_responses(paths, :auth_headers => headers, :writes => writes, :stored_state => queries)
    assert_equal [204, 200, 302], results.pluck('status')
    stored = results.last['stored_state']
    assert_equal [['primary_changed', 'new@example.test'], ['email', 'jsmith@somenet.foo'],
                  ['alias_added', 'new@example.test'], ['alias_added', additional]], stored.last
    User.transaction do
      put paths.first, :params => profile, :headers => headers
      assert_response :no_content
      user.reload.email_addresses.create!(:address => additional)
      queries.first(2).each_with_index do |sql, index|
        assert_equal User.connection.select_rows(sql), stored[index]
      end
      raise ActiveRecord::Rollback
    end
  ensure
    extras&.each(&:destroy!)
    token&.destroy!
    User.current = nil
  end

  test 'native personal account updates match Rails profile notifications and typed preferences' do
    user = User.find(2)
    token = Token.create!(:user => user, :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    profile = {:firstname => 'Avery', :language => 'fr', :mail_notification => 'selected', :notified_project_ids => ['1']}
    pref = {:time_zone => 'Tokyo', :hide_mail => '0', :comments_sorting => 'desc',
            :auto_watch_on => ['issue_assigned_to_me'], :recently_used_projects => '8'}
    paths = %w[/my/account.json /my/account /my/account /my/account]
    form = {'_method' => 'put', 'user[lastname]' => 'West', 'pref[textarea_font]' => 'monospace'}
    writes = [['PUT', {:user => profile, :pref => pref}], ['GET', nil], ['POST', form], ['GET', nil]]
    queries = ['SELECT firstname,lastname,language,mail_notification FROM users WHERE id=2',
               'SELECT project_id FROM members WHERE user_id=2 AND mail_notification=1 ORDER BY project_id',
               'SELECT time_zone,hide_mail,others FROM user_preferences WHERE user_id=2']
    results = native_responses(paths, :auth_headers => headers, :writes => writes, :stored_state => queries)
    assert_equal [204, 200, 302, 200], results.pluck('status')
    assert_includes results.last['dashboard_html'], 'value="West"'
    assert_equal '/my/account', results[2]['headers']['location']
    User.transaction do
      put paths.first, :params => {:user => profile, :pref => pref}, :headers => headers
      assert_response :no_content
      assert_equal [1], user.reload.notified_projects_ids
      put paths.first, :params => {:user => {:lastname => 'West'}, :pref => {:textarea_font => 'monospace'}},
          :headers => headers
      assert_response :no_content
      stored = results.last['stored_state']
      queries.first(2).each_with_index do |sql, index|
        assert_equal User.connection.select_rows(sql), stored[index]
      end
      zone, hidden, raw = stored.last.first
      assert_equal [user.reload.pref.time_zone, user.pref.hide_mail], [zone, hidden == 1]
      assert_equal user.pref.others, UserPreference.type_for_attribute('others').deserialize(raw)
      raise ActiveRecord::Rollback
    end
  ensure
    token&.destroy!
    User.current = nil
  end

  test 'native my page matches Rails assigned and reported issue rows' do
    log_user('jsmith', 'jsmith')
    token = Token.create!(:user => User.find(2), :action => 'api')
    results = native_responses(%w[/my /my/page], :auth_headers => {'X-Redmine-API-Key' => token.value})
    assert_equal [200, 200], results.pluck('status')
    get '/my/page'
    assert_response :success
    rails = response.parsed_body
    results.each do |result|
      native = Nokogiri::HTML(result['dashboard_html'])
      %w[issuesassignedtome issuesreportedbyme].each do |block|
        selector = "#block-#{block} table.issues tbody tr"
        ids = rails.css(selector).map {|row| row['id'].delete_prefix('issue-')}
        assert_not_empty ids
        assert_equal ids, native.css(selector).pluck('data-issue')
      end
    end
  ensure
    token&.destroy!
    User.current = nil
  end

  test 'native my page keeps the types of untouched Rails block settings' do
    user = User.find(2)
    token = Token.create!(:user => user, :action => 'api')
    previous = user.pref.others.deep_dup
    user.pref.my_page_layout = {'left' => ['issuequery'], 'right' => ['issueswatched']}
    user.pref.my_page_settings = {'issuequery' => {:query_id => 1, :columns => [:subject, :due_date]},
                                  'issueswatched' => {}}
    user.pref.save!
    paths = %w[/my/page /my/order_blocks /my/page]
    writes = [['GET', nil], ['POST', {'group' => 'top', 'blocks[]' => ['issuequery']}], ['GET', nil]]
    results = native_responses(paths, :auth_headers => {'X-Redmine-API-Key' => token.value},
                               :writes => writes, :stored_state => ['SELECT others FROM user_preferences WHERE user_id=2'])
    assert_equal [200, 302, 200], results.pluck('status')
    stored = UserPreference.type_for_attribute('others').deserialize(results[1]['stored_state'].first.first.first)
    assert_equal user.pref.my_page_settings, stored[:my_page_settings]
    user.pref.order_blocks('top', ['issuequery'])
    assert_equal user.pref.my_page_layout, stored[:my_page_layout]
  ensure
    user.pref.update_column(:others, previous) if previous
    token&.destroy!
  end

  test 'native my page layout and settings round trip through Rails' do
    user = User.find(2)
    token = Token.create!(:user => user, :action => 'api')
    paths = %w[/my /my/add_block /my/page /my/page /my/page /my/order_blocks /my/page /my/remove_block /my/page]
    writes = [
      ['GET', nil], ['POST', {'block' => 'issueswatched'}], ['GET', nil],
      ['POST', {'settings[issueswatched][columns][]' => %w[subject due_date],
                'settings[issueswatched][sort]' => 'due_date:desc'}], ['GET', nil],
      ['POST', {'group' => 'left', 'blocks[]' => %w[issueswatched issuesassignedtome]}], ['GET', nil],
      ['POST', {'block' => 'issueswatched'}], ['GET', nil]
    ]
    results = native_responses(paths, :auth_headers => {'X-Redmine-API-Key' => token.value},
                               :writes => writes, :stored_state => ['SELECT others FROM user_preferences WHERE user_id=2'])
    assert_equal [200, 302] * 4 + [200], results.pluck('status')
    browser = native_responses(
      %w[/login /login] + paths,
      :writes => [['GET', nil], ['POST', {:username => 'jsmith', :password => 'jsmith'}]] + writes,
      :stored_state => ['SELECT others FROM user_preferences WHERE user_id=2']
    )
    assert_equal [200, 302] * 5 + [200], browser.pluck('status')
    assert_equal results.pluck('stored_state'), browser.drop(2).pluck('stored_state')
    pref = user.pref
    pref.add_block('issueswatched')
    pref.update_block_settings('issueswatched', :columns => %w[subject due_date], :sort => 'due_date:desc')
    pref.order_blocks('left', %w[issueswatched issuesassignedtome])
    saved = UserPreference.type_for_attribute('others').deserialize(results[5]['stored_state'].first.first.first)
    assert_equal pref.my_page_layout, saved[:my_page_layout]
    assert_equal pref.my_page_settings, saved[:my_page_settings]
    assert_equal pref[:no_self_notified], saved[:no_self_notified]
    removed = UserPreference.type_for_attribute('others').deserialize(results[7]['stored_state'].first.first.first)
    assert_not_includes removed[:my_page_layout].values.flatten, 'issueswatched'
    assert_not removed[:my_page_settings].key?('issueswatched')
  ensure
    token&.destroy!
  end

  test 'native dashboard bookmarks and activity filters round trip through Rails preferences' do
    log_user('admin', 'admin')
    user = User.find(1)
    user.pref[:bookmarked_project_ids] = '5'
    user.pref.save!
    token = Token.create!(:user => User.find(1), :action => 'api')
    paths = %w[/projects/1 /projects/1/bookmark /activity /activity /projects/1 /projects/1/bookmark]
    writes = [['GET', nil], ['POST', {}], ['GET', nil], ['POST', {'show_news' => '1'}], ['GET', nil], ['DELETE', {}]]
    sql = ['SELECT others FROM user_preferences WHERE user_id=1']
    with_settings(:text_formatting => 'none') do
      results = native_responses(paths, :auth_headers => {'X-Redmine-API-Key' => token.value},
                                 :writes => writes, :stored_state => sql)
      assert_equal [200, 302] * 3, results.pluck('status')
      changes = [['/projects/1', '/projects/ecookbook/bookmark', {}],
                 ['/activity', '/activity', {'show_news' => '1'}],
                 ['/projects/1', '/projects/ecookbook/bookmark', {'_method' => 'delete'}]]
      browser = browser_form_changes(changes, sql, :login => 'admin')
      assert_equal [302] * 3, browser.pluck('status')
      assert_equal results.values_at(1, 3, 5).pluck('stored_state'), browser.pluck('stored_state')
      UserPreference.transaction do
        post '/projects/1/bookmark'
        assert_response :redirect
        get '/activity', :params => {:show_news => '1', :submit => 'Apply'}
        assert_response :success
        raw = results[3]['stored_state'].first.first.first
        preference = UserPreference.type_for_attribute('others').deserialize(raw)
        assert_equal User.find(1).pref[:bookmarked_project_ids], preference[:bookmarked_project_ids]
        assert_equal User.find(1).pref.activity_scope, preference[:activity_scope]
        delete '/projects/1/bookmark'
        assert_response :redirect
        raw = results.last['stored_state'].first.first.first
        preference = UserPreference.type_for_attribute('others').deserialize(raw)
        assert_equal User.find(1).pref[:bookmarked_project_ids], preference[:bookmarked_project_ids]
        assert_equal User.find(1).pref.activity_scope, preference[:activity_scope]
        raise ActiveRecord::Rollback
      end
    end
  ensure
    token&.destroy!
    User.current = nil
  end

  test 'native forum pages match Rails board topics replies and attachments' do
    log_user('admin', 'admin')
    token = Token.create!(:user => User.find(1), :action => 'api')
    labels = {
      '/projects/ecookbook/boards' => ['Help', 'Discussion'],
      '/projects/1/boards/1' => ['First post', 'Post 2'],
      '/boards/1/topics/1' => ['First post', 'First reply', 'foo.zip'],
      '/boards/1/topics/2' => ['First post', 'First reply'],
      '/boards/2/topics/1' => []
    }
    with_settings(:text_formatting => 'none') do
      results = native_responses(labels.keys, :auth_headers => {'X-Redmine-API-Key' => token.value})
      labels.keys.zip(results).each do |path, result|
        get path
        assert_equal response.status, result['status'], path
        labels[path].each do |label|
          assert_includes response.body, label
          assert_includes result['forum_html'], label
        end
      end
    end
  ensure
    token&.destroy!
    User.current = nil
  end

  test 'native forum mutations match Rails topic moves replies watchers positions and counters' do
    log_user('admin', 'admin')
    token = Token.create!(:user => User.find(1), :action => 'api')
    sql = [
      'SELECT id,project_id,parent_id,name,position,topics_count,messages_count,last_message_id FROM boards ORDER BY id',
      'SELECT id,board_id,parent_id,author_id,subject,content,replies_count,last_reply_id,sticky,locked FROM messages ORDER BY id',
      "SELECT watchable_type,watchable_id,user_id FROM watchers WHERE watchable_type IN ('Board','Message') ORDER BY 1,2,3"
    ]
    base = '/projects/1/boards'
    topic = '/boards/1/topics/1'
    new_topic = '/boards/1/topics/new'
    steps = [
      ["#{base}/new", 'POST', base, {'board[name]' => 'Feedback', 'board[description]' => 'Ideas', 'board[parent_id]' => '1'}],
      ["#{base}/2/edit", 'PATCH', "#{base}/2", {'board[name]' => 'General', 'board[description]' => 'Chat', 'board[position]' => '1'}],
      [new_topic, 'POST', new_topic, {'message[subject]' => 'Release', 'message[content]' => 'Details', 'message[sticky]' => '1'}],
      [topic, 'POST', "#{topic}/replies", {'reply[subject]' => 'Confirmed', 'reply[content]' => 'Ready'}],
      [topic, 'POST', '/boards/1/topics/2/destroy', {'confirm' => '1'}],
      ["#{topic}/edit", 'POST', "#{topic}/edit", {'message[subject]' => 'Moved', 'message[content]' => 'New text',
                                               'message[board_id]' => '2', 'message[locked]' => '1'}]
    ]
    paths = steps.flat_map {|get, _, write, _| [get, write]}
    writes = steps.flat_map {|_, method, _, params| [['GET', nil], [method, params]]}
    with_settings(:text_formatting => 'none', :notified_events => []) do
      headers = {'X-Redmine-API-Key' => token.value}
      results = native_responses(paths, :auth_headers => headers, :writes => writes, :stored_state => sql)
      assert_equal [200, 302] * steps.size, results.pluck('status')
      assert_browser_content_changes(steps, sql, results)
      Board.transaction do
        paths.zip(writes, results).each do |path, (method, params), result|
          process method.downcase.to_sym, path, :params => params && Rack::Utils.parse_nested_query(URI.encode_www_form(params))
          assert_equal response.status, result['status'], path
          next unless params

          sql.zip(result['stored_state']).each do |statement, actual|
            assert_equal Board.connection.select_rows(statement), actual, "#{path} #{statement}"
          end
        end
        raise ActiveRecord::Rollback
      end
    end
  ensure
    token&.destroy!
    User.current = nil
  end

  test 'native content page forms match Rails news documents comments and stored state' do
    log_user('admin', 'admin')
    token = Token.create!(:user => User.find(1), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    sql = [
      'SELECT project_id,author_id,title,summary,description,comments_count FROM news ORDER BY id',
      'SELECT project_id,title,category_id,description FROM documents ORDER BY id',
      "SELECT commented_id,author_id,content FROM comments WHERE commented_type='News' ORDER BY id",
      "SELECT watchable_id,user_id FROM watchers WHERE watchable_type='News' ORDER BY 1,2"
    ]
    steps = [
      ['/projects/1/news/new', 'POST', '/projects/1/news',
       {'news[title]' => 'Release', 'news[summary]' => 'Changes', 'news[description]' => 'Published'}],
      ['/news/1/edit', 'PATCH', '/news/1', {'news[title]' => 'Revision'}],
      ['/news/1', 'POST', '/news/1/comments?form=1', {'comment[comments]' => 'Confirmed'}],
      ['/projects/1/documents/new', 'POST', '/projects/1/documents',
       {'document[title]' => 'Guide', 'document[category_id]' => '1', 'document[description]' => 'Instructions'}],
      ['/documents/1/edit', 'PATCH', '/documents/1', {'document[title]' => 'New guide'}]
    ]
    paths = steps.flat_map {|get, _, write, _| [get, write]}
    writes = steps.flat_map {|_, method, _, params| [['GET', nil], [method, params]]}
    with_settings(:text_formatting => 'none', :notified_events => [], :webhooks_enabled => '0') do
      results = native_responses(paths, :auth_headers => headers, :writes => writes, :stored_state => sql)
      assert_equal [200, 302] * steps.size, results.pluck('status')
      assert_browser_content_changes(steps, sql, results)
      News.transaction do
        paths.zip(writes, results).each do |path, (method, params), result|
          process method.downcase.to_sym, path, :params => params && Rack::Utils.parse_nested_query(URI.encode_www_form(params))
          assert_equal response.status, result['status'], path
          next unless params

          sql.zip(result['stored_state']).each do |statement, actual|
            assert_equal News.connection.select_rows(statement), actual, "#{path} #{statement}"
          end
        end
        raise ActiveRecord::Rollback
      end
    end
  ensure
    token&.destroy!
    User.current = nil
  end

  test 'native content page details match Rails attachment lists and comment text' do
    log_user('admin', 'admin')
    token = Token.create!(:user => User.find(1), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    with_settings(:text_formatting => 'none') do
      paths = ['/news/1', '/documents/1', '/projects/1/news', '/projects/1/documents?sort_by=title']
      results = native_responses(paths, :auth_headers => headers)
      paths.zip(results).each do |path, result|
        get path
        assert_response :success
        assert_equal 200, result['status'], path
        record = path.include?('news') ? News.find(1) : Document.find(1)
        labels = [record.title]
        unless path.start_with?('/projects/')
          labels.concat(record.attachments.pluck(:filename))
          labels.concat(record.comments.pluck(:content)) if record.is_a?(News)
        end
        labels.each do |label|
          assert_includes response.body, ERB::Util.html_escape(label)
          assert_includes result['content_html'], ERB::Util.html_escape(label)
        end
      end
    end
  ensure
    token&.destroy!
    User.current = nil
  end

  test 'native roadmap downloads match Rails for project and version files' do
    https!
    set_tmp_attachments_directory
    user = User.find(2)
    token = Token.create!(:user => user, :action => 'api')
    role = Role.generate!(:permissions => [:view_files])
    project = Project.generate!(:enabled_module_names => %w[files])
    User.add_to_project(user, project, role)
    version = Version.generate!(:project => project)
    [project, version].each do |owner|
      file = mock_file_with_options(:original_filename => 'release.txt', :content_type => 'text/plain',
                                    :content => SecureRandom.hex(16))
      attachment = Attachment.create!(:author => user, :file => file, :container => owner)
      assert_download_parity({'X-Redmine-API-Key' => token.value}, attachment, :browser => true)
    end
  ensure
    https!(false)
    version&.attachments&.destroy_all
    project&.attachments&.destroy_all
    project&.reload&.destroy!
    role&.destroy!
    token&.destroy!
    set_fixtures_attachments_directory
  end

  test 'native roadmap embeds release Wiki content and preserves attached versions' do
    set_tmp_attachments_directory
    user = User.find(1)
    token = Token.create!(:user => user, :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    version = Version.create!(:project_id => 1, :name => 'Release summary', :wiki_page_title => 'CookBook documentation')
    content = SecureRandom.hex(16)
    upload = mock_file_with_options(:original_filename => 'summary.txt', :content_type => 'text/plain',
                                    :content => content, :size => content.bytesize)
    attachment = Attachment.create!(:container => version, :author => user, :file => upload)
    path = "/versions/#{version.id}"
    with_settings(:text_formatting => 'none') do
      paths = [path, '/projects/1/roadmap', '/projects/1/files?sort=filename:desc']
      results = native_responses(paths, :auth_headers => headers)
      log_user('admin', 'admin')
      paths.zip(results).each do |url, result|
        get url
        assert_response :success
        assert_equal 200, result['status'], url
        expected = url.include?('/files') ? 'summary.txt' : 'CookBook documentation'
        assert_includes response.body, expected
        assert_includes result['release_html'], expected
        assert_includes result['release_html'], 'summary.txt'
      end
    end
    steps = [[:delete, "#{path}.json", nil, 422], [:delete, "#{path}.xml", nil, 422]]
    assert_resource_writes(steps, headers, :version, [], :seed => [attachment.id, content]) do
      assert_equal content, File.binread(attachment.reload.diskfile)
    end
  ensure
    attachment&.destroy!
    version&.reload&.destroy!
    token&.destroy!
    set_fixtures_attachments_directory
    User.current = nil
  end

  test 'native roadmap matches Rails version and category forms and project modules' do
    log_user('admin', 'admin')
    token = Token.create!(:user => User.find(1), :action => 'api')
    project = '/projects/1'
    sql = [
      'SELECT project_id,name,status,sharing,effective_date FROM versions ORDER BY id',
      'SELECT project_id,name,assigned_to_id FROM issue_categories ORDER BY id',
      'SELECT id,category_id,lock_version FROM issues ORDER BY id',
      'SELECT project_id,name FROM enabled_modules ORDER BY 1,2'
    ]
    steps = [
      ["#{project}/versions/new", 'POST', "#{project}/versions",
       {'version[name]' => 'Target', 'version[effective_date]' => '2000-01-01', 'version[status]' => 'locked'}],
      ['/versions/2/edit', 'PATCH', '/versions/2', {'version[name]' => 'Revision'}],
      ["#{project}/settings/versions", 'PUT', "#{project}/versions/close_completed", {'confirm' => '1'}],
      ["#{project}/issue_categories/new", 'POST', "#{project}/issue_categories", {'issue_category[name]' => 'Operations'}],
      ['/issue_categories/2/edit', 'PATCH', '/issue_categories/2', {'issue_category[name]' => 'Kitchen'}],
      ['/issue_categories/1/edit', 'DELETE', '/issue_categories/1', {'todo' => 'reassign', 'reassign_to_id' => '2', 'confirm' => '1'}],
      ["#{project}/settings/info", 'PATCH', project, {'project[enabled_module_names][]' => %w[issue_tracking wiki time_tracking]}]
    ]
    paths = steps.flat_map {|get, _, write, _| [get, write]}
    writes = steps.flat_map {|_, method, _, params| [['GET', nil], [method, params]]}
    headers = {'X-Redmine-API-Key' => token.value}
    results = native_responses(paths, :auth_headers => headers, :writes => writes, :stored_state => sql)
    assert_equal [200, 302] * steps.size, results.pluck('status')
    changes = steps.map do |source, method, target, params|
      data = method == 'POST' ? params : params.merge('_method' => method.downcase)
      [source, target.sub(project, '/projects/ecookbook'), data]
    end
    browser = browser_form_changes(changes, sql, :login => 'admin')
    assert_equal [302] * steps.size, browser.pluck('status')
    assert_equal results.each_slice(2).map {|_, write| write['stored_state']}, browser.pluck('stored_state')
    Version.transaction do
      paths.zip(writes, results).each do |path, (method, params), result|
        process method.downcase.to_sym, path, :params => params && Rack::Utils.parse_nested_query(URI.encode_www_form(params))
        assert_equal response.status, result['status'], path
        next unless params

        sql.zip(result['stored_state']).each do |statement, actual|
          assert_equal Version.connection.select_rows(statement), actual, "#{path} #{statement}"
        end
      end
      raise ActiveRecord::Rollback
    end
  ensure
    token&.destroy!
    User.current = nil
  end

  test 'native field admin matches Rails field copies choices priorities and project activities' do
    log_user('admin', 'admin')
    token = Token.create!(:user => User.find(1), :action => 'api')
    field = GroupCustomField.create!(:name => 'Survey', :field_format => 'enumeration')
    first = field.enumerations.create!(:name => 'East')
    second = field.enumerations.create!(:name => 'West')
    url = "/custom_fields/#{field.id}"
    choices = "#{url}/enumerations"
    project = '/projects/1'
    sql = [
      "SELECT id,name,type,field_format,position,is_required,visible,multiple FROM custom_fields ORDER BY id",
      "SELECT custom_field_id,name,position,active FROM custom_field_enumerations ORDER BY 1,3,2",
      "SELECT custom_field_id,tracker_id FROM custom_fields_trackers ORDER BY 1,2",
      "SELECT custom_field_id,project_id FROM custom_fields_projects ORDER BY 1,2",
      "SELECT custom_field_id,role_id FROM custom_fields_roles ORDER BY 1,2",
      "SELECT id,type,name,active,is_default,position,position_name,parent_id,project_id FROM enumerations ORDER BY id",
      "SELECT customized_id,custom_field_id,value FROM custom_values WHERE customized_type='Enumeration' ORDER BY 1,2,3",
      "SELECT id,activity_id FROM time_entries ORDER BY id",
      "SELECT id,priority_id,lock_version FROM issues ORDER BY id",
      "SELECT possible_values FROM custom_fields WHERE name='Region'"
    ]
    steps = [
      ['/custom_fields/new?type=IssueCustomField', 'POST', '/custom_fields',
       {'type' => 'IssueCustomField', 'custom_field[name]' => 'Region', 'custom_field[field_format]' => 'list',
        'custom_field[possible_values]' => "West\n01\n日本語", 'custom_field[tracker_ids][]' => %w[1 2],
        'custom_field[project_ids][]' => ['1'], 'custom_field[visible]' => '0', 'custom_field[role_ids][]' => ['2']}],
      ["#{url}/edit", 'PATCH', url, {'custom_field[name]' => 'District', 'custom_field[is_required]' => '1'}],
      [choices, 'POST', choices, {'custom_field_enumeration[name]' => 'Central'}],
      [choices, 'PUT', choices, {"custom_field_enumerations[#{first.id}][name]" => 'North',
                                 "custom_field_enumerations[#{first.id}][active]" => '0'}],
      [choices, 'DELETE', "#{choices}/#{second.id}", {'confirm' => '1'}],
      ["/custom_fields/new?type=GroupCustomField&copy=#{field.id}", 'POST', '/custom_fields',
       {'type' => 'GroupCustomField', 'copy' => field.id.to_s, 'custom_field[name]' => 'District copy'}],
      ['/enumerations/new?type=IssuePriority', 'POST', '/enumerations',
       {'enumeration[type]' => 'IssuePriority', 'enumeration[name]' => 'Hotfix', 'enumeration[is_default]' => '1'}],
      ['/enumerations/9/edit', 'PATCH', '/enumerations/9',
       {'enumeration[name]' => 'Design work', 'enumeration[custom_field_values][7]' => '1'}],
      ["#{project}/settings/activities", 'PUT', "#{project}/enumerations",
       {'enumerations[9][parent_id]' => '9', 'enumerations[9][active]' => '0', 'enumerations[9][custom_field_values][7]' => '1'}],
      ["#{project}/settings/activities", 'DELETE', "#{project}/enumerations", {'confirm' => '1'}],
      ['/enumerations/5/edit', 'DELETE', '/enumerations/5', {'confirm' => '1', 'reassign_to_id' => '6'}],
      ["#{url}/edit", 'DELETE', url, {'confirm' => '1'}]
    ]
    paths = steps.flat_map {|get, _, write, _| [get, write]}
    writes = steps.flat_map {|_, method, _, params| [['GET', nil], [method, params]]}
    results = native_responses(paths, :auth_headers => {'X-Redmine-API-Key' => token.value}, :writes => writes, :stored_state => sql)
    assert_equal [200, 302] * steps.size, results.pluck('status')
    CustomField.transaction do
      paths.zip(writes, results).each do |path, (method, params), result|
        process method.downcase.to_sym, path, :params => params && Rack::Utils.parse_nested_query(URI.encode_www_form(params))
        assert_equal response.status, result['status'], path
        next unless params

        sql.zip(result['stored_state']).each do |statement, actual|
          expected = CustomField.connection.select_rows(statement)
          if statement.include?('possible_values')
            assert_equal YAML.safe_load(expected.dig(0, 0)), YAML.safe_load(actual.dig(0, 0))
          else
            assert_equal expected, actual, "#{path} #{statement}"
          end
        end
      end
      raise ActiveRecord::Rollback
    end
  ensure
    field&.reload&.destroy!
    token&.destroy!
    User.current = nil
  end

  test 'native workflow admin matches Rails transitions permissions copy and catalogs' do
    log_user('admin', 'admin')
    token = Token.create!(:user => User.find(1), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    scope = {'tracker_id' => '1', 'role_id' => '2', 'used_statuses_only' => '0'}
    query = URI.encode_www_form(scope)
    sql = [
      "SELECT tracker_id,role_id,old_status_id,new_status_id,author,assignee,type,field_name,rule " \
      "FROM workflows ORDER BY 1,2,3,4,5,6,7,8,9",
      "SELECT name,position,description,is_closed,default_done_ratio FROM issue_statuses ORDER BY id",
      "SELECT name,position,description,fields_bits,default_status_id,is_in_roadmap,private_by_default FROM trackers ORDER BY id",
      "SELECT tracker_id,custom_field_id FROM custom_fields_trackers ORDER BY 1,2",
      "SELECT tracker_id,project_id FROM projects_trackers ORDER BY 1,2"
    ]
    paths = [
      "/workflows/edit?#{query}", '/workflows/update', "/workflows/permissions?#{query}", '/workflows/update_permissions',
      '/workflows/copy', '/workflows/duplicate', '/issue_statuses/new', '/issue_statuses',
      '/issue_statuses/2/edit', '/issue_statuses/2', '/trackers/new?copy=1', '/trackers',
      '/trackers/1/edit', '/trackers/1', '/trackers/fields', '/trackers/fields'
    ]
    writes = [
      ['GET', nil], ['PATCH', scope.merge('transitions[1][2][always]' => '0', 'transitions[1][2][author]' => '1',
                                         'transitions[1][2][assignee]' => '1', 'transitions[0][2][always]' => '1')],
      ['GET', nil], ['PATCH', scope.merge('permissions[2][due_date]' => 'required', 'permissions[1][subject]' => 'readonly')],
      ['GET', nil], ['POST', {'source_tracker_id' => '1', 'source_role_id' => 'any', 'confirm' => '1',
                              'target_role_ids[]' => ['2'], 'target_tracker_ids[]' => ['2']}],
      ['GET', nil], ['POST', {'issue_status[name]' => 'Audited', 'issue_status[is_closed]' => '1'}],
      ['GET', nil], ['PATCH', {'issue_status[name]' => 'Accepted', 'issue_status[description]' => 'In review'}],
      ['GET', nil], ['POST', {'tracker[name]' => 'Dispatch', 'tracker[default_status_id]' => '2',
                              'tracker[project_ids][]' => %w[1 2], 'tracker[core_fields][]' => %w[description due_date],
                              'copy_workflow_from' => '1'}],
      ['GET', nil], ['PATCH', {'tracker[private_by_default]' => '1', 'tracker[is_in_roadmap]' => '0'}],
      ['GET', nil], ['POST', {'trackers[1][core_fields][]' => %w[due_date start_date],
                              'trackers[1][custom_field_ids][]' => ['1']}]
    ]
    results = native_responses(paths, :auth_headers => headers, :writes => writes, :stored_state => sql)
    assert_equal [200, 302] * 8, results.pluck('status')
    WorkflowRule.transaction do
      paths.zip(writes, results).each do |path, (method, params), result|
        process method.downcase.to_sym, path, :params => params && Rack::Utils.parse_nested_query(URI.encode_www_form(params))
        assert_equal response.status, result['status'], path
        next unless params

        sql.zip(result['stored_state']).each do |statement, rows|
          assert_equal WorkflowRule.connection.select_rows(statement), rows, "#{path} #{statement}"
        end
      end
      raise ActiveRecord::Rollback
    end
  ensure
    token&.destroy!
    User.current = nil
  end

  test 'native role admin permissions report matches Rails in each locale' do
    admin = User.find(1)
    language = admin.language
    token = Token.create!(:user => admin, :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    log_user('admin', 'admin')
    paths = ['/roles/permissions.csv', '/roles/permissions.csv?ids[]=4&ids[]=3&ids[]=5&encoding=UTF-8']
    %w(en fr ja).each do |locale|
      admin.update_column(:language, locale)
      results = native_responses(paths, :auth_headers => headers)
      paths.zip(results).each do |path, result|
        assert_equal 200, result['status'], "#{locale} #{path}"
        get path
        assert_response :success
        assert_equal response.body.b, Base64.strict_decode64(result.fetch('role_csv')), "#{locale} #{path}"
      end
    end
  ensure
    admin&.update_column(:language, language)
    token&.destroy!
    User.current = nil
  end

  test 'native role admin and project settings match Rails stored grants and defaults' do
    log_user('admin', 'admin')
    token = Token.create!(:user => User.find(1), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    role = Role.generate!(:name => 'Dispatch')
    url = "/roles/#{role.id}"
    sql = [
      "SELECT name,position,assignable,issues_visibility,users_visibility,time_entries_visibility," \
      "all_roles_managed,permissions,settings FROM roles ORDER BY id",
      "SELECT role_id,managed_role_id FROM roles_managed_roles ORDER BY 1,2",
      "SELECT tracker_id,old_status_id,new_status_id,assignee,author,type,field_name,rule FROM workflows " \
      "WHERE role_id=(SELECT id FROM roles WHERE name='Planning') ORDER BY 1,2,3,4,5,6,7,8",
      "SELECT name,homepage,description,is_public,default_assigned_to_id FROM projects WHERE id=1",
      "SELECT tracker_id FROM projects_trackers WHERE project_id=1 ORDER BY 1"
    ]
    paths = [
      '/roles/new?copy=2', '/roles', "#{url}/edit", url, '/roles/permissions', '/roles/permissions',
      "#{url}/edit", url, '/projects/1/settings/info', '/projects/1', '/projects/1/settings/issues', '/projects/1'
    ]
    writes = [
      ['GET', nil], ['POST', {'role[name]' => 'Planning', 'copy_workflow_from' => '2',
                              'role[permissions][]' => %w[view_issues edit_issues]}],
      ['GET', nil], ['PUT', {'role[permissions][]' => %w[view_issues manage_members],
                             'role[all_roles_managed]' => '0', 'role[managed_role_ids][]' => ['2'],
                             'role[permissions_all_trackers][view_issues]' => '0',
                             'role[permissions_tracker_ids][view_issues][]' => %w[1 3],
                             'role[assignable]' => '0', 'role[position]' => '1'}],
      ['GET', nil], ['POST', {'permissions[2][]' => %w[view_issues manage_members], 'permissions[5][]' => ['view_issues']}],
      ['GET', nil], ['DELETE', {'confirm' => '1'}],
      ['GET', nil], ['PATCH', {'project[homepage]' => 'https://example.org/', 'project[description]' => 'Planning'}],
      ['GET', nil], ['PATCH', {'tab' => 'issues', 'project[tracker_ids][]' => %w[1 2], 'project[default_assigned_to_id]' => '2'}]
    ]
    results = native_responses(paths, :auth_headers => headers, :writes => writes, :stored_state => sql)
    assert_equal [200, 302] * 6, results.pluck('status')
    Role.transaction do
      paths.zip(writes, results).each do |path, (method, params), result|
        process method.downcase.to_sym, path, :params => params && Rack::Utils.parse_nested_query(URI.encode_www_form(params))
        assert_equal response.status, result['status'], path
        next unless params

        sql.zip(result['stored_state']).each do |statement, rows|
          assert_equal Role.connection.select_rows(statement), rows, "#{path} #{statement}"
        end
      end
      raise ActiveRecord::Rollback
    end
  ensure
    role&.reload&.destroy!
    token&.destroy!
    User.current = nil
  end

  test 'native browser project settings and inherited memberships match Rails' do
    log_user('admin', 'admin')
    project = Project.generate!
    child = Project.generate!(:parent => project, :inherit_members => true)
    User.add_to_project(User.find(2), project, Role.find(2))
    member = project.members.find_by!(:user_id => 2)
    url = "/memberships/#{member.id}"
    base = "/projects/#{project.identifier}/memberships"
    sql = [
      'SELECT name,homepage,description,default_assigned_to_id FROM projects WHERE id=1',
      'SELECT tracker_id FROM projects_trackers WHERE project_id=1 ORDER BY 1',
      'SELECT name FROM enabled_modules WHERE project_id=1 ORDER BY 1',
      "SELECT m.project_id,m.user_id,r.role_id,r.inherited_from IS NULL FROM members m " \
      "JOIN member_roles r ON r.member_id=m.id WHERE m.project_id IN (#{project.id},#{child.id}) ORDER BY 1,2,3,4"
    ]
    path = "/projects/#{Project.find(1).identifier}"
    changes = [
      ["#{path}/settings/info", path, {'_method' => 'patch', 'tab' => 'info', 'project[description]' => 'Planning',
                                       'project[enabled_module_names][]' => %w[issue_tracking wiki time_tracking]}],
      ["#{path}/settings/issues", path, {'_method' => 'patch', 'tab' => 'issues', 'project[tracker_ids][]' => %w[1 2],
                                         'project[default_assigned_to_id]' => '2'}],
      ["#{base}/new", base, {'membership[user_ids][]' => %w[7 8], 'membership[role_ids][]' => ['2']}],
      ["#{url}/edit", url, {'_method' => 'put', 'membership[role_ids][]' => %w[2 3]}],
      ["#{url}/edit", url, {'_method' => 'delete', 'confirm' => '1'}]
    ]
    results = browser_form_changes(changes, sql, :login => 'admin')
    Project.transaction do
      changes.zip(results).each do |(_, target, data), result|
        assert_equal 302, result['status'], target
        params = Rack::Utils.parse_nested_query(URI.encode_www_form(data.except('_method')))
        process data.fetch('_method', 'post').to_sym, target, :params => params
        assert_response :redirect
        sql.zip(result.fetch('stored_state')).each do |statement, rows|
          assert_equal Project.connection.select_rows(statement), rows, "#{target} #{statement}"
        end
      end
      raise ActiveRecord::Rollback
    end
  ensure
    child&.destroy!
    project&.destroy!
    User.current = nil
  end

  test 'native member admin matches Rails user projects and project role changes' do
    log_user('admin', 'admin')
    token = Token.create!(:user => User.find(1), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    project = Project.generate!
    child = Project.generate!(:parent => project, :inherit_members => true)
    User.add_to_project(User.find(2), project, Role.find(2))
    member = project.members.find_by!(:user_id => 2)
    member.update_column(:mail_notification, true)
    sql = [
      "SELECT m.project_id,m.user_id,m.mail_notification,r.role_id,r.inherited_from IS NULL " \
      "FROM members m JOIN member_roles r ON r.member_id=m.id " \
      "WHERE m.project_id IN (#{project.id},#{child.id}) ORDER BY 1,2,4,5"
    ]
    base = "/projects/#{project.id}/memberships"
    user = "/users/2/memberships/#{member.id}"
    url = "/memberships/#{member.id}"
    paths = [
      '/users/2/edit?tab=memberships', "#{user}/edit", user, "#{base}/new", base,
      '/users/4/memberships/new', '/users/4/memberships', "#{url}/edit", url, "#{url}/edit", url
    ]
    writes = [
      ['GET', nil], ['GET', nil], ['PUT', {'membership[role_ids][]' => ['3']}],
      ['GET', nil], ['POST', {'membership[user_ids][]' => %w[7 8], 'membership[role_ids][]' => ['2']}],
      ['GET', nil], ['POST', {'membership[project_ids][]' => [project.id], 'membership[role_ids][]' => ['3']}],
      ['GET', nil], ['PUT', {'membership[role_ids][]' => %w[2 3]}],
      ['GET', nil], ['DELETE', {'confirm' => '1'}]
    ]
    results = native_responses(paths, :auth_headers => headers, :writes => writes, :stored_state => sql)
    assert_equal [200, 200, 302, 200, 302, 200, 302, 200, 302, 200, 302], results.pluck('status')
    Member.transaction do
      paths.zip(writes, results).each do |path, (method, params), result|
        process method.downcase.to_sym, path, :params => params && Rack::Utils.parse_nested_query(URI.encode_www_form(params))
        assert_equal response.status, result['status'], path
        next unless params

        assert_equal Member.connection.select_rows(sql.first), result['stored_state'].first, path
      end
      raise ActiveRecord::Rollback
    end
  ensure
    child&.destroy!
    project&.destroy!
    token&.destroy!
    User.current = nil
  end

  test 'native member admin exports match Rails for multiple roles and locales' do
    admin = User.find(1)
    language = admin.language
    token = Token.create!(:user => admin, :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    log_user('admin', 'admin')
    overlap = MemberRole.create!(:member_id => 5, :role_id => 1, :inherited_from => 6)
    paths = ['/projects/5/memberships.csv', '/projects/ecookbook/memberships.csv?encoding=UTF-8']
    %w(en fr ja).each do |locale|
      admin.update_column(:language, locale)
      results = native_responses(paths, :auth_headers => headers)
      paths.zip(results).each do |path, result|
        assert_equal 200, result['status'], "#{locale} #{path}"
        get path
        assert_response :success
        assert_equal response.headers['Content-Disposition'].split(';').second,
                     result['headers']['content-disposition'].split(';').second
        assert_equal response.body.b, Base64.strict_decode64(result.fetch('member_csv')), "#{locale} #{path}"
      end
    end
  ensure
    overlap&.destroy!
    admin&.update_column(:language, language)
    token&.destroy!
    User.current = nil
  end

  test 'native group administration matches Rails directory, updates, user links and role grants' do
    log_user('admin', 'admin')
    token = Token.create!(:user => User.find(1), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    group = Group.generate!(:name => 'Testing team')
    project = Project.generate!
    base = "/groups/#{group.id}"
    sql = [
      "SELECT lastname,twofa_required FROM users WHERE id=#{group.id}",
      "SELECT user_id FROM groups_users WHERE group_id=#{group.id} ORDER BY user_id",
      "SELECT m.user_id,r.role_id,r.inherited_from IS NULL FROM members m JOIN member_roles r ON r.member_id=m.id " \
      "WHERE m.project_id=#{project.id} ORDER BY 1,2,3"
    ]
    paths = ['/groups', '/groups?name=team', "#{base}/edit", base, "#{base}/users/new",
             "#{base}/users", "#{base}/memberships/new", "#{base}/memberships",
             "#{base}/memberships/new", "#{base}/memberships", "#{base}/edit?tab=memberships"]
    writes = [
      ['GET', nil], ['GET', nil], ['GET', nil], ['PUT', {'group[name]' => 'QA team'}],
      ['GET', nil], ['POST', {'user_ids[]' => %w[2 3]}], ['GET', nil],
      ['POST', {'membership[project_ids][]' => [project.id], 'membership[role_ids][]' => ['2']}], ['GET', nil],
      ['POST', {'membership[project_ids][]' => [project.id], 'membership[role_ids][]' => ['3']}], ['GET', nil]
    ]
    results = native_responses(paths, :auth_headers => headers, :writes => writes, :stored_state => sql)
    assert_equal [200, 200, 200, 302, 200, 302, 200, 302, 200, 302, 200], results.pluck('status')
    Group.transaction do
      paths.zip(writes, results).each do |path, (method, params), result|
        process method.downcase.to_sym, path, :params => params && Rack::Utils.parse_nested_query(URI.encode_www_form(params))
        assert_equal response.status, result['status'], path
        if path.start_with?('/groups?') || path == '/groups'
          expected = response.parsed_body.css('tr[id^="group-"]').pluck('id')
          actual = Nokogiri::HTML(result.fetch('group_html')).css('[id^="group-"]').pluck('id')
          assert_not_empty expected
          assert_equal expected, actual
        end
        next unless params

        sql.zip(result['stored_state']).each do |statement, rows|
          assert_equal Group.connection.select_rows(statement), rows, statement
        end
      end
      raise ActiveRecord::Rollback
    end
  ensure
    project&.destroy!
    group&.destroy!
    token&.destroy!
    User.current = nil
  end

  test 'group writes match Rails for custom values, user replacement, builtins and deletion' do
    https!
    admin = User.generate!(:admin => true, :language => 'en')
    field = GroupCustomField.generate!(:name => 'Group code', :field_format => 'string', :visible => true)
    hidden = GroupCustomField.generate!(:name => 'Private code', :field_format => 'string', :visible => false)
    values = [{:id => field.id, :value => 'Ops & QA'}, {:id => hidden.id, :value => 'Internal'}]
    attrs = {:name => 'Release team', :twofa_required => true, :user_ids => [2, 3], :custom_fields => values}
    token = nil
    project = nil
    Rails.logger.silence do
      token = Token.create!(:user => admin, :action => 'api')
      headers = {'X-Redmine-API-Key' => token.value}
      assert_group_parity(
        [
          [:post, '/groups.xml', {:name => ''}, 422],
          [:post, '/groups.json', {:name => 'A TEAM'}, 422],
          [:post, '/groups.json', {:name => 'x' * 256}, 422],
          [:put, '/groups/12.xml', {:name => 'Protected'}, 204],
          [:delete, '/groups/13.json', nil, 204],
          [:post, '/groups.xml', attrs, 201]
        ], headers
      )
      group = Group.find(@group_ids.last)
      project = Project.generate!
      User.add_to_project(group, project, Role.find(2))
      issue = Issue.generate!(:project => project)
      issue.update_column(:assigned_to_id, group.id)
      Watcher.create!(:watchable => issue, :user => group)
      category = IssueCategory.create!(:project => project, :name => 'Assigned')
      category.update_column(:assigned_to_id, group.id)
      project.update_column(:default_assigned_to_id, group.id)
      path = "/groups/#{group.id}"
      assert_group_parity(
        [
          [:put, "#{path}.json", {:name => 'Release', :user_ids => [3, 5], :twofa_required => false}, 204],
          [:patch, "#{path}.xml", {:custom_field_values => {field.id.to_s => 'New'}}, 204],
          [:patch, "#{path}.json", {:name => ''}, 422],
          [:delete, "#{path}.xml", nil, 204]
        ], headers
      )
      assert_nil issue.reload.assigned_to_id
    end
  ensure
    https!(false)
    token&.destroy!
    project&.destroy!
    Group.where(:id => @group_ids).destroy_all if @group_ids
    field&.destroy!
    hidden&.destroy!
    admin&.destroy!
  end

  test 'group OAuth assignments maintain nested grants when users join and leave' do
    https!
    admin = User.generate!(:admin => true, :language => 'en')
    first = User.generate!
    second = User.generate!
    project = Project.generate!
    group = Group.generate!
    User.add_to_project(first, project, Role.find(2))
    User.add_to_project(group, project, [Role.find(2), Role.find(3)])
    Project.generate_with_parent!(project, :inherit_members => true)
    users = "/groups/#{group.id}/users"
    Rails.logger.silence do
      application = Doorkeeper::Application.create!(
        :name => 'Group Test', :redirect_uri => 'http://localhost/callback', :scopes => 'view_members admin'
      )
      begin
        %w[view_members admin].each do |scope|
          token = Doorkeeper::AccessToken.create!(
            :application_id => application.id, :resource_owner_id => admin.id, :scopes => scope, :expires_in => 7200
          )
          headers = {'Authorization' => "Bearer #{token.plaintext_token}"}
          if scope == 'view_members'
            assert_group_parity([[:post, "#{users}.json", {:user_id => first.id}, 403]], headers)
          else
            assert_group_parity(
              [
                [:post, "#{users}.xml", {:user_id => first.id}, 204],
                [:post, "#{users}.json", {:user_id => first.id}, 422],
                [:post, "#{users}.json", {:user_ids => [first.id, second.id]}, 204],
                [:delete, "#{users}/#{first.id}.xml", nil, 204],
                [:delete, "#{users}.json", {:user_ids => [second.id]}, 204],
                [:post, "#{users}.json", {:user_id => first.id}, 204],
                [:delete, "/groups/#{group.id}.json", nil, 204]
              ], headers
            )
            assert_equal [2], Member.find_by!(:project => project, :user_id => first.id).role_ids
          end
        end
      ensure
        Doorkeeper::AccessToken.where(:application_id => application.id).delete_all
        application.destroy!
      end
    end
  ensure
    https!(false)
    project&.destroy!
    Group.find_by(:id => group.id)&.destroy! if group
    first&.destroy!
    second&.destroy!
    admin&.destroy!
  end

  test 'membership writes propagate group grants to users and nested projects and clear assignments' do
    https!
    manager = User.generate!(:language => 'en')
    role = Role.generate!(:permissions => [:manage_members])
    project = Project.generate!
    User.add_to_project(manager, project, role)
    child = Project.generate_with_parent!(project, :inherit_members => true)
    leaf = Project.generate_with_parent!(child, :inherit_members => true)
    group = Group.generate!
    user = User.generate!
    second = User.generate!
    group.users << user
    path = "/projects/#{project.identifier}/memberships.xml"
    token = nil
    Rails.logger.silence do
      token = Token.create!(:user => manager, :action => 'api')
      headers = {'X-Redmine-API-Key' => token.value}
      assert_membership_parity(
        [
          [:post, path, {}, 422],
          [:post, path, {:user_id => 9999999, :role_ids => [1]}, 422],
          [:post, path, {:user_id => manager.id, :role_ids => [2]}, 422],
          [:post, path, {:user_id => group.id, :role_ids => [9999999]}, 422],
          [:post, path, {:user_id => group.id, :role_ids => [3, 2]}, 201]
        ], headers
      )
      group_path = "/memberships/#{@membership_ids.last}.json"
      group.users << second
      inherited = Member.find_by!(:project => leaf, :user_id => user.id)
      leaf.update_column(:default_assigned_to_id, user.id)
      category = IssueCategory.create!(:project => leaf, :name => 'Queue')
      category.update_column(:assigned_to_id, user.id)
      assert_membership_parity(
        [
          [:delete, "/memberships/#{inherited.id}.xml", nil, 422],
          [:patch, group_path, {:role_ids => [2, 1]}, 204],
          [:put, group_path, {:role_ids => [1]}, 204],
          [:delete, group_path, nil, 204],
          [:delete, group_path, nil, 404],
          [:post, "/projects/#{project.id}/memberships.json", {:user_ids => [user.id, second.id], :role_ids => [2]}, 201]
        ], headers
      )
      assert_nil leaf.reload.default_assigned_to_id
      assert_nil category.reload.assigned_to_id
    end
  ensure
    https!(false)
    token&.destroy!
    project&.destroy!
    group&.destroy!
    user&.destroy!
    second&.destroy!
    role&.destroy!
    manager&.destroy!
  end

  test 'membership OAuth writes preserve unmanaged roles and require the management scope' do
    https!
    manager = User.generate!(:language => 'en')
    role = Role.generate!(:permissions => [:manage_members], :all_roles_managed => false)
    role.managed_roles = [Role.find(2), Role.find(3)]
    project = Project.generate!
    User.add_to_project(manager, project, role)
    user = User.generate!
    path = "/projects/#{project.id}/memberships.json"
    Rails.logger.silence do
      application = Doorkeeper::Application.create!(
        :name => 'Membership Test', :redirect_uri => 'http://localhost/callback', :scopes => 'view_members manage_members'
      )
      begin
        %w[view_members manage_members].each do |scope|
          token = Doorkeeper::AccessToken.create!(
            :application_id => application.id, :resource_owner_id => manager.id, :scopes => scope, :expires_in => 7200
          )
          headers = {'Authorization' => "Bearer #{token.plaintext_token}"}
          attrs = {:user_id => user.id, :role_ids => [1, 2]}
          if scope == 'view_members'
            assert_membership_parity([[:post, path, attrs, 403]], headers)
          else
            assert_membership_parity([[:post, path, attrs, 201]], headers)
            detail = "/memberships/#{@membership_ids.last}.xml"
            target = Member.find(@membership_ids.last)
            assert_equal [2], target.role_ids
            target.member_roles.create!(:role_id => 1)
            assert_membership_parity([[:put, detail, {:role_ids => [3]}, 204], [:delete, detail, nil, 422]], headers)
            assert_equal [1, 3], target.reload.role_ids.sort
          end
        end
      ensure
        Doorkeeper::AccessToken.where(:application_id => application.id).delete_all
        application.destroy!
      end
    end
  ensure
    https!(false)
    project&.destroy!
    user&.destroy!
    role&.destroy!
    manager&.destroy!
  end

  test 'time entry webhooks and attachment fields follow the saved custom value' do
    https!
    set_tmp_attachments_directory
    user = User.generate!(:language => 'en', :admin => true)
    token = Token.create!(:user => user, :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    project = Project.generate!(:enabled_module_names => %w[issue_tracking time_tracking], :tracker_ids => [1])
    issue = Issue.generate!(:project => project, :tracker_id => 1)
    field = TimeEntryCustomField.generate!(:field_format => 'attachment')
    hook = Webhook.new(:user => user, :events => %w[time_entry.created time_entry.updated],
                       :active => true, :url => 'https://receiver.example/entries')
    hook.save!(:validate => false)
    hook.projects << project
    files = []
    seed = %w[first.txt second.txt].map do |name|
      data = SecureRandom.hex(16)
      upload = mock_file_with_options(:original_filename => name, :content_type => 'text/plain',
                                      :content => data, :size => data.bytesize)
      files << Attachment.create!(:author => user, :file => upload)
      [files.last.id, data]
    end
    created = []
    check = lambda do |steps, pending|
      clear_enqueued_jobs
      assert_resource_writes(steps, headers, :time_entry, created, :seed => pending) do |url, result|
        TIME_STATE.zip(result.fetch('stored_state')).each do |sql, rows|
          assert_equal ActiveRecord::Base.connection.select_rows(sql), rows, "#{url} #{sql}"
        end
        digests = files.select {|file| File.exist?(file.diskfile)}.map {|file| Digest::SHA256.file(file.diskfile).hexdigest}
        assert_equal digests.sort, result.fetch('disk_digests'), url
        assert_equal enqueued_jobs.select {|job| job[:job] == WebhookJob}.pluck(:args), result.fetch('hooks'), url
      end
    end
    with_settings(:webhooks_enabled => '1') do
      attrs = {:hours => '25m', :activity_id => 9, :custom_fields => [{:id => field.id, :value => {:token => files.first.token}}]}
      check.call([[:post, "/issues/#{issue.id}/time_entries.json", attrs, 201]], seed)
      entry = TimeEntry.find(created.first)
      assert_equal files.first.id.to_s, entry.custom_field_value(field)
      assert_equal entry, files.first.reload.container.customized
      path = "/time_entries/#{entry.id}"
      edits = [
        [:patch, "#{path}.xml", {:custom_field_values => {field.id => {:id => files.first.id}}}, 204],
        [:put, "#{path}.json", {:custom_field_values => {field.id => {:token => files.second.token}}}, 204],
        [:patch, "#{path}.json", {:custom_field_values => {field.id => ''}}, 204]
      ]
      check.call(edits, seed)
      assert_empty Attachment.where(:id => files.map(&:id))
    end
  ensure
    https!(false)
    hook&.destroy!
    token&.destroy!
    project&.reload&.destroy!
    field&.destroy!
    Attachment.where(:id => files.map(&:id)).destroy_all if files
    user&.destroy!
    clear_enqueued_jobs
  end

  test 'time entry webhooks follow the worker and destination and match Rails job arguments' do
    https!
    author = User.generate!(:language => 'en', :admin => true)
    worker = User.generate!(:language => 'en')
    token = Token.create!(:user => author, :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    project = Project.generate!(:enabled_module_names => %w[issue_tracking time_tracking], :tracker_ids => [1])
    other = Project.generate!(:enabled_module_names => %w[issue_tracking time_tracking], :tracker_ids => [1])
    role = Role.generate!(:permissions => [:view_time_entries, :log_time, :use_webhooks], :time_entries_visibility => 'own')
    User.add_to_project(worker, project, role)
    User.add_to_project(worker, other, role)
    field = TimeEntryCustomField.generate!(:visible => false, :role_ids => [role.id])
    hidden = TimeEntryCustomField.generate!(:visible => false, :role_ids => [Role.find_by_name('Manager').id])
    hooks = []
    [author, worker].each do |user|
      hook = Webhook.new(:user => user, :events => %w[time_entry.created time_entry.updated time_entry.deleted],
                         :active => true, :url => "https://receiver.example/time/#{user.id}")
      hook.save!(:validate => false)
      hooks << hook
      hook.projects << project
      hook.projects << other if user == worker
    end
    Rails.logger.silence do
      with_settings(:webhooks_enabled => '1') do
        issue = Issue.generate!(:project => project, :tracker_id => 1)
        values = [{:id => field.id, :value => 'Billable'}, {:id => hidden.id, :value => 'Restricted'}]
        attrs = {:hours => '25m', :comments => 'Review & test', :activity_id => 9, :user_id => worker.id,
                 :custom_fields => values}
        clear_enqueued_jobs
        create = [[:post, "/issues/#{issue.id}/time_entries.json", attrs, 201]]
        assert_time_write_parity(create, headers)
        assert_equal 2, enqueued_jobs.count {|job| job[:job] == WebhookJob}
        clear_enqueued_jobs
        entry = TimeEntry.find(@created_time_ids.first)
        entry.update_columns(:updated_on => 1.hour.ago)
        path = "/time_entries/#{entry.id}"
        edits = [
          [:patch, "#{path}.json", {:hours => -1}, 422],
          [:put, "#{path}.xml", {:comments => attrs[:comments]}, 204],
          [:patch, "#{path}.json", {:custom_field_values => {field.id.to_s => 'Updated'}}, 204],
          [:patch, "#{path}.json", {:user_id => author.id}, 204],
          [:put, "#{path}.xml", {:user_id => worker.id, :hours => '1:15'}, 204],
          [:patch, "#{path}.json", {:project_id => other.id, :issue_id => ''}, 204],
          [:delete, "#{path}.json", nil, 204],
          [:delete, "#{path}.json", nil, 404]
        ]
        assert_time_write_parity(edits, headers)
        jobs = enqueued_jobs.select {|job| job[:job] == WebhookJob}
        assert_equal hooks.last.id, jobs.last[:args].first
        assert_equal 'time_entry.deleted', JSON.parse(jobs.last[:args].last)['type']
      end
    end
  ensure
    https!(false)
    hooks&.each(&:destroy!)
    token&.destroy!
    project&.reload&.destroy!
    other&.reload&.destroy!
    hidden&.destroy!
    field&.destroy!
    role&.destroy!
    worker&.destroy!
    author&.destroy!
  end

  test 'time entry writes match Rails validation, defaults, hours and custom values' do
    https!
    project = Project.find(1)
    user = User.generate!(:language => 'en')
    role = Role.generate!(:permissions => [:view_issues, :view_time_entries, :log_time, :edit_own_time_entries],
                          :default_time_entry_activity_id => 11)
    member = User.add_to_project(user, project, role)
    destination = User.add_to_project(user, Project.find(3), role)
    field = TimeEntryCustomField.generate!(:visible => false, :role_ids => [role.id])
    hidden = TimeEntryCustomField.generate!(:visible => false, :role_ids => [Role.find_by_name('Manager').id])
    values = [{:id => field.id, :value => 'Time & cost'}, {:id => hidden.id, :value => 'Ignored'}]
    global = '/time_entries.json'
    scoped = "/projects/#{project.identifier}/time_entries.xml"
    steps = [
      [:post, global, {}, 422],
      [:post, scoped, {:hours => ''}, 422],
      [:post, global, {:project_id => 1, :hours => 0}, 422],
      [:post, global, {:issue_id => 1, :hours => 'bad'}, 422],
      [:post, global, {:project_id => 1, :hours => 1, :spent_on => '2025-02-29'}, 422],
      [:post, global, {:issue_id => 1, :hours => 1, :spent_on => '2099-01-01'}, 422],
      [:post, scoped, {:issue_id => 9999, :hours => 1}, 422],
      [:post, scoped, {:activity_id => 9999, :hours => 1}, 422],
      [:post, scoped, {:user_id => 2, :hours => 1}, 422],
      [:post, scoped, {:comments => 'a' * 1025, :hours => 1}, 422],
      [:post, scoped, {:hours => '25m', :comments => 'Work & test', :custom_fields => values}, 201],
      [:post, global, {:issue_id => 1, :hours => '0.99', :spent_on => '2021-01-01'}, 201],
      [:post, '/issues/1/time_entries.json', {:hours => '2:30', :spent_on => '2021-01-01'}, 201],
      [:post, global, {:project_id => 1, :hours => 6, :spent_on => '2021-01-01'}, 422]
    ]
    token = nil
    Rails.logger.silence do
      token = Token.create!(:user => user, :action => 'api')
      headers = {'X-Redmine-API-Key' => token.value}
      with_settings(:timelog_max_hours_per_day => '8', :timelog_accept_0_hours => '0',
                    :timelog_accept_future_dates => '0') do
        assert_time_write_parity(steps, headers)
        path = "/time_entries/#{@created_time_ids.first}"
        edits = [
          [:put, "#{path}.xml", {:hours => '3 h 15 m', :issue_id => 1, :spent_on => '2024-02-29'}, 204],
          [:patch, "#{path}.json", {:hours => '1,5h', :custom_field_values => {field.id.to_s => 'Updated'}}, 204],
          [:put, "#{path}.json", {:issue_id => 5}, 204],
          [:patch, "#{path}.xml", {:project_id => 1, :issue_id => 1}, 204],
          [:patch, "#{path}.json", {:issue_id => '', :comments => nil}, 204],
          [:put, "#{path}.xml", {:hours => -1}, 422],
          [:put, '/time_entries/1.json', {:hours => 2}, 403],
          [:delete, '/time_entries/1.xml', nil, 403],
          [:delete, "#{path}.json", nil, 204],
          [:delete, "#{path}.json", nil, 404]
        ]
        assert_time_write_parity(edits, headers)
      end
    end
  ensure
    https!(false)
    token&.destroy!
    TimeEntry.where(:id => @created_time_ids).destroy_all if @created_time_ids
    field&.destroy!
    hidden&.destroy!
    destination&.destroy!
    member&.destroy!
    user&.destroy!
    role&.destroy!
  end

  test 'time entry OAuth writes distinguish the worker, author and editor' do
    https!
    user = User.generate!(:language => 'en')
    role = Role.generate!(:permissions => [:log_time, :view_time_entries, :log_time_for_other_users, :edit_time_entries],
                          :time_entries_visibility => 'all')
    member = User.add_to_project(user, Project.find(1), role)
    path = '/time_entries.json'
    attrs = {:project_id => 1, :user_id => 2, :hours => '1.25', :spent_on => '2024-01-01'}
    full = 'log_time view_time_entries log_time_for_other_users edit_time_entries'
    Rails.logger.silence do
      application = Doorkeeper::Application.create!(
        :name => 'Time Entry Test', :redirect_uri => 'http://localhost/callback', :scopes => full
      )
      begin
        ['view_time_entries', 'log_time', full].each do |scope|
          token = Doorkeeper::AccessToken.create!(
            :application_id => application.id, :resource_owner_id => user.id, :scopes => scope, :expires_in => 7200
          )
          headers = {'Authorization' => "Bearer #{token.plaintext_token}"}
          if scope == full
            assert_time_write_parity([[:post, path, attrs, 201]], headers)
            detail = "/time_entries/#{@created_time_ids.last}.xml"
            assert_time_write_parity([[:put, detail, {:comments => 'Adjusted'}, 204],
                                      [:delete, detail, nil, 204]], headers)
          else
            expected = scope == 'log_time' ? 422 : 403
            assert_time_write_parity([[:post, path, attrs, expected], [:delete, '/time_entries/1.json', nil, 403]], headers)
          end
        end
      ensure
        Doorkeeper::AccessToken.where(:application_id => application.id).delete_all
        application.destroy!
      end
    end
  ensure
    https!(false)
    TimeEntry.where(:id => @created_time_ids).destroy_all if @created_time_ids
    member&.destroy!
    user&.destroy!
    role&.destroy!
  end

  test 'relation callbacks compare journal mail and scheduled issue webhooks with Rails' do
    https!
    user = User.generate!(:language => 'en', :admin => true)
    user.pref.update!(:no_self_notified => '1')
    reader = User.generate!(:language => 'en', :mail_notification => 'all')
    local = User.generate!(:language => 'en', :mail_notification => 'all')
    role = Role.generate!(:permissions => [:view_issues, :use_webhooks])
    project, other = Array.new(2) do
      Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1], :is_public => false)
    end
    User.add_to_project(reader, project, role)
    User.add_to_project(reader, other, role)
    User.add_to_project(local, project, role)
    hooks = [reader, local].map do |owner|
      hook = Webhook.new(:user => owner, :events => %w[issue.updated], :active => true,
                         :url => "https://receiver.example/relation/#{owner.id}")
      hook.save!(:validate => false)
      hook.projects << project
      hook
    end
    token = Token.create!(:user => user, :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    Rails.logger.silence do
      with_settings(:notified_events => %w[issue_updated], :webhooks_enabled => '1', :cross_project_issue_relations => '1',
                    :non_working_week_days => %w[6 7]) do
        attrs = {:project => project, :author => user, :tracker_id => 1, :status_id => 1,
                 :start_date => '2026-12-17', :due_date => '2026-12-18'}
        a, b, c, d, parent = Array.new(5) {|i| Issue.generate!(attrs.merge(:subject => "Relation #{i}"))}
        Issue.generate!(attrs.merge(:parent_issue_id => parent.id, :subject => 'Leaf'))
        remote = Issue.generate!(attrs.merge(:project => other, :subject => 'External'))
        Issue.where(:project => [project, other]).update_all(:updated_on => 1.hour.ago)
        path = "/issues/#{a.id}/relations.json"
        steps = [
          [:post, path, {:issue_to_id => [d.id, remote.id, 'unknown'], :relation_type => 'blocks'}, 422],
          [:post, path, {:issue_to_id => d.id}, 422],
          [:post, "/issues/#{c.id}/relations.xml", {:issue_to_id => b.id, :relation_type => 'follows'}, 201],
          [:post, path, {:issue_to_id => b.id, :relation_type => 'precedes', :delay => 1}, 201],
          [:post, "/issues/#{remote.id}/relations.json", {:issue_to_id => d.id, :relation_type => 'precedes'}, 201],
          [:post, path, {:issue_to_id => parent.id, :relation_type => 'precedes'}, 201]
        ]
        assert_write_callbacks(steps, headers, :relation)
        relation = IssueRelation.find_by!(:issue_from_id => a.id, :issue_to_id => remote.id)
        detail = "/relations/#{relation.id}.xml"
        assert_write_callbacks([[:delete, detail, nil, 204], [:delete, detail, nil, 404]], headers, :relation)
      end
    end
  ensure
    https!(false)
    hooks&.each(&:destroy!)
    token&.destroy!
    project&.reload&.destroy!
    other&.reload&.destroy!
    role&.destroy!
    reader&.destroy!
    local&.destroy!
    user&.destroy!
  end

  test 'browser issue relations match Rails dates, direction and journals on create and removal' do
    issues = Array.new(2) do
      Issue.generate!(:project => Project.find(1), :start_date => '2026-12-17', :due_date => '2026-12-18')
    end
    source, target = issues.map(&:id)
    path = "/issues/#{source}/relations"
    state = [
      'SELECT issue_from_id,issue_to_id,relation_type,delay FROM issue_relations ORDER BY id',
      'SELECT id,start_date,due_date,lock_version FROM issues ORDER BY id',
      'SELECT j.journalized_id,j.user_id,d.property,d.prop_key,d.old_value,d.value ' \
      "FROM journal_details d JOIN journals j ON j.id=d.journal_id WHERE j.journalized_type='Issue' ORDER BY d.id"
    ]
    log_user('admin', 'admin')
    with_settings(:notified_events => [], :non_working_week_days => %w[6 7]) do
      attributes = {:issue_to_id => target.to_s, :relation_type => 'follows', :delay => '2'}
      data = attributes.transform_keys {|key| "relation[#{key}]"}
      added = browser_form_changes([[path, path, data]], state, :login => 'admin').first
      assert_equal 302, added['status']
      post path, :params => {:relation => attributes}
      assert_response :redirect
      assert_equal state.map {|sql| ActiveRecord::Base.connection.select_rows(sql)}, added['stored_state']
      link = IssueRelation.find_by!(:issue_from_id => target, :issue_to_id => source)
      action = "/relations/#{link.id}"
      removed = browser_form_changes([[path, action, {}]], state, :login => 'admin').first
      assert_equal 302, removed['status']
      delete action
      assert_response :redirect
      assert_equal state.map {|sql| ActiveRecord::Base.connection.select_rows(sql)}, removed['stored_state']
    end
  ensure
    issues&.each {|issue| issue.reload.destroy!}
  end

  test 'relation writes match Rails validation, direction, batches, dates and journals' do
    https!
    user = User.generate!(:language => 'en')
    role = Role.generate!(:permissions => [:view_issues, :manage_issue_relations, :add_issue_watchers])
    member = User.add_to_project(user, Project.find(1), role)
    issues = Array.new(6) do
      Issue.generate!(:project => Project.find(1), :start_date => '2026-12-18', :due_date => '2026-12-21')
    end
    a, b, c, d, e, f = issues.map(&:id)
    child = Issue.generate!(:parent_issue_id => e, :start_date => '2026-12-18', :due_date => '2026-12-21')
    field = IssueCustomField.generate!(:is_for_all => true, :tracker_ids => [issues.first.tracker_id],
                                       :field_format => 'string', :default_value => 'Only for new issues')
    path = "/issues/#{a}/relations.json"
    steps = [
      [:post, path, {:issue_to_id => 'unknown'}, 422],
      [:post, path, {:issue_to_id => a}, 422],
      [:post, path, {:issue_to_id => b, :relation_type => ''}, 422],
      [:post, path, {:issue_to_id => b, :delay => 'invalid'}, 422],
      [:post, "/issues/#{c}/relations.xml", {:issue_to_id => b, :relation_type => 'follows'}, 201],
      [:post, path, {:issue_to_id => " ##{b} ", :relation_type => 'precedes', :delay => 4}, 201],
      [:post, path, {:issue_to_id => b}, 422],
      [:post, "/issues/#{b}/relations.json", {:issue_to_id => a, :relation_type => 'follows'}, 422],
      [:post, "/issues/#{c}/relations.xml", {:issue_to_id => a, :relation_type => 'precedes'}, 422],
      [:post, "/issues/#{e}/relations.json", {:issue_to_id => child.id}, 422],
      [:post, "/issues/#{b}/relations.xml", {:issue_to_id => e, :relation_type => 'precedes'}, 201],
      [:post, "/issues/#{child.id}/relations.json", {:issue_to_id => b, :relation_type => 'precedes'}, 422],
      [:post, path, {:issue_to_id => "#{d},#{e}", :relation_type => 'blocked', :delay => 7}, 201],
      [:post, "/issues/#{f}/relations.xml", {:issue_to_id => a}, 201],
      [:post, "/issues/#{f}/relations.json", {:issue_to_id => a}, 422],
      [:post, "/issues/#{d}/relations.xml", {:issue_to_id => e, :relation_type => 'copied_from'}, 201],
      [:post, "/issues/#{f}/relations.json", {:issue_to_id => [d, 'unknown'], :relation_type => 'duplicated'}, 422]
    ]
    token = nil
    Rails.logger.silence do
      token = Token.create!(:user => user, :action => 'api')
      headers = {'X-Redmine-API-Key' => token.value}
      with_settings(:notified_events => [], :non_working_week_days => %w[6 7]) do
        assert_relation_parity(steps, headers)
        relation = IssueRelation.find_by!(:issue_from_id => a, :issue_to_id => b)
        detail = "/relations/#{relation.id}.xml"
        assert_relation_parity([[:delete, detail, nil, 204], [:delete, detail, nil, 404]], headers)
      end
    end
  ensure
    https!(false)
    token&.destroy!
    field&.destroy!
    child&.reload&.destroy!
    issues&.each {|issue| issue.reload.destroy!}
    member&.destroy!
    user&.destroy!
    role&.destroy!
  end

  test 'relation OAuth writes require endpoint visibility and management on the requested project' do
    https!
    user = User.generate!(:language => 'en')
    role = Role.generate!(:permissions => [:view_issues, :manage_issue_relations])
    other = Role.generate!(:permissions => [:view_issues])
    one = User.add_to_project(user, Project.find(1), role)
    two = User.add_to_project(user, Project.find(2), other)
    source = Issue.generate!(:project => Project.find(1))
    target = Issue.generate!(:project => Project.find(2))
    source_path = "/issues/#{source.id}/relations.json"
    target_path = "/issues/#{target.id}/relations.xml"
    attrs = {:issue_to_id => target.id, :relation_type => 'blocked'}
    Rails.logger.silence do
      application = Doorkeeper::Application.create!(
        :name => 'Relation Test', :redirect_uri => 'http://localhost/callback', :scopes => 'view_issues manage_issue_relations'
      )
      begin
        ['view_issues', 'manage_issue_relations', 'view_issues manage_issue_relations'].each do |scope|
          token = Doorkeeper::AccessToken.create!(
            :application_id => application.id, :resource_owner_id => user.id, :scopes => scope, :expires_in => 7200
          )
          headers = {'Authorization' => "Bearer #{token.plaintext_token}"}
          if scope.include?(' ')
            with_settings(:cross_project_issue_relations => '0') do
              assert_relation_parity([[:post, source_path, attrs, 422]], headers)
            end
            with_settings(:notified_events => [], :cross_project_issue_relations => '1') do
              assert_relation_parity([[:post, target_path, {:issue_to_id => source.id}, 403],
                                      [:post, source_path, attrs, 201]], headers)
              relation = IssueRelation.find_by!(:issue_from_id => target.id, :issue_to_id => source.id)
              assert_relation_parity([[:delete, "/relations/#{relation.id}.json", nil, 204]], headers)
            end
          else
            assert_relation_parity([[:post, source_path, attrs, 403]], headers)
          end
        end
      ensure
        Doorkeeper::AccessToken.where(:application_id => application.id).delete_all
        application.destroy!
      end
    end
  ensure
    https!(false)
    source&.destroy!
    target&.destroy!
    one&.destroy!
    two&.destroy!
    user&.destroy!
    role&.destroy!
    other&.destroy!
  end

  test 'wiki writes compare history, conflicts, hierarchy, mail and webhooks with Rails' do
    https!
    user = User.generate!(:language => 'en')
    user.pref.update!(:no_self_notified => '1')
    reader = User.generate!(:language => 'en', :mail_notification => 'only_my_events')
    role = Role.generate!(:permissions => [:view_wiki_pages, :edit_wiki_pages, :rename_wiki_pages, :manage_wiki,
                                           :delete_wiki_pages, :use_webhooks])
    project = Project.generate!(:enabled_module_names => %w[wiki])
    User.add_to_project(user, project, role)
    User.add_to_project(reader, project, role)
    wiki = project.wiki || Wiki.create!(:project => project, :start_page => 'Wiki')
    wiki.add_watcher(reader)
    hook = Webhook.new(:user => reader, :events => %w[wiki_page.created wiki_page.updated wiki_page.deleted],
                       :active => true, :url => 'https://receiver.example/wiki')
    hook.save!(:validate => false)
    hook.projects << project
    token = Token.create!(:user => user, :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    path = "/projects/#{project.id}/wiki"
    root = "#{path}/Start_here.json"
    child = "#{path}/Child.xml"
    steps = [
      [:put, "#{path}/Sidebar.json", {:text => 'Protected'}, 403],
      [:delete, root, nil, 404],
      [:put, root, {:text => 'First', :comments => 'Created', :is_start_page => '1'}, 201],
      [:put, child, {:text => 'Nested & saved', :parent_title => 'Start here'}, 201],
      [:put, root, {:text => 'Second', :comments => 'Edited', :version => '1'}, 204],
      [:patch, root, {:text => 'Conflict', :version => 1}, 409],
      [:put, root, {:text => ''}, 422],
      [:put, root, {:text => 'Second', :comments => 'Ignored'}, 204],
      [:patch, root, {:text => 'Third', :title => 'New name', :version => 2}, 204],
      [:delete, "#{path}/New_name.json", nil, 204],
      [:delete, child, nil, 204]
    ]
    Rails.logger.silence do
      with_settings(:notified_events => %w[wiki_content_added wiki_content_updated],
                    :webhooks_enabled => '1', :wiki_compression => 'gzip') do
        assert_write_callbacks(steps, headers, :wiki_page)
      end
    end
  ensure
    https!(false)
    hook&.destroy!
    token&.destroy!
    project&.reload&.destroy!
    role&.destroy!
    reader&.destroy!
    user&.destroy!
  end

  {
    'common_mark' => [
      "Guide\n=====\n\nIntro", "Part\r\n----\r\n\r\n##1\r\n\r\n~~~ ruby\r\n## Hidden\r\n~~~\r\n\r\n### Child",
      "## End", "## Revised"
    ],
    'textile' => [
      "h1. Guide\n\n<pre class=\"example\">Intro</pre>",
      "h2(section)[en].\tPart\r\n\r\n<pre><code class=\"ruby\">\r\n\r\nh2. Hidden\r\n</code></pre>\r\n\r\nh3. Child",
      "h2. End", "h2. Revised"
    ]
  }.each do |format, (intro, middle, last, replacement)|
    test "wiki writes compare #{format} section conflicts, history and callbacks" do
      https!
      user = User.generate!(:language => 'en')
      role = Role.generate!(:permissions => [:view_wiki_pages, :edit_wiki_pages, :use_webhooks])
      project = Project.generate!(:enabled_module_names => %w[wiki])
      User.add_to_project(user, project, role)
      wiki = project.wiki || Wiki.create!(:project => project, :start_page => 'Wiki')
      wiki.add_watcher(user)
      user.pref.update!(:no_self_notified => '0')
      hook = Webhook.new(:user => user, :events => %w[wiki_page.created wiki_page.updated],
                         :active => true, :url => 'https://receiver.example/sections')
      hook.save!(:validate => false)
      hook.projects << project
      token = Token.create!(:user => user, :action => 'api')
      headers = {'X-Redmine-API-Key' => token.value}
      path = "/projects/#{project.id}/wiki/Section.json"
      with_settings(:text_formatting => format, :notified_events => %w[wiki_content_added wiki_content_updated],
                    :webhooks_enabled => '1', :wiki_compression => 'gzip') do
        text = [intro, middle, last].join("\r\n\r\n")
        formatter = Redmine::WikiFormatting.formatter.new(text)
        section, digest = formatter.get_section(2)
        assert_equal middle, section
        edit = "#{path}?section=2&section_hash=#{digest}"
        sibling = "#{path}?section=4&section_hash=#{formatter.get_section(4).last}"
        steps = [
          [:put, path, {:text => text}, 201],
          [:patch, sibling, {:text => "#{last}\n\nUpdated"}, 204],
          [:put, edit, {:text => replacement, :comments => 'Section edit', :version => 1}, 204],
          [:patch, edit, {:text => 'Stale'}, 409],
          [:patch, "#{path}?section=2", {:text => replacement, :comments => 'Unchanged'}, 204],
          [:put, "#{path}?section=2", {:text => ''}, 204],
          [:put, "#{path}?section=1", {:text => ''}, 422]
        ]
        assert_write_callbacks(steps, headers, :wiki_page)
      end
    ensure
      https!(false)
      hook&.destroy!
      token&.destroy!
      project&.reload&.destroy!
      role&.destroy!
      user&.destroy!
    end
  end

  test 'wiki writes extract section text and tokens like the Rails formatters' do
    inputs = {
      'common_mark' => [
        "# Intro\n\n~~~\n---\n# Hidden\n~~~\n# Visible",
        "Preamble\n# Heading\n\n```ruby\n## Hidden\n```\n## Section\n# End\n",
        "One\r\n===\r\nChild\r\n---\r\n\r\n##1\r\n## Part\r\n\r\n### Details\r\nDone\r\n====",
        "## Section\n\n#123\n\n### Child\n\n~~~\n# Literal\n~~~\n\n## Next"
      ],
      'textile' => [
        "h1. Title\n\n<pre class=\"code\">\n\nh1. Hidden\n\n</pre>\n\nh1. Visible",
        "h1. Parent\n\nh2>. Right\n\nh3{color:red}. Red\n \nh2.\tNext\nh1. Still text",
        "h1. Intro\n\n<kbd>\n\nh1. Ignored\n\n</kbd>\n\nh2. Part\n\n<notextile>\n\nh1. Raw\n\n</notextile>",
        "h1. Start\r\n\r\nh2. Café\r\n\r\n<pre><code class=\"ruby\">\r\n\r\nh1. Raw\r\n\r\n</code></pre>"
      ]
    }
    expected = inputs.flat_map do |format, texts|
      texts.flat_map do |text|
        formatter = Redmine::WikiFormatting.formatter_for(format).new(text)
        (1..5).map {|index| formatter.get_section(index)}
      end
    end
    script = <<~PYTHON
      import json, sys
      sys.path.insert(0, sys.argv[1])
      from python_core_wiki_sections import extract_sections, section_hash
      sections = [extract_sections(text, fmt, index)[1] for fmt, texts in json.load(sys.stdin).items()
                  for text in texts for index in range(1, 6)]
      print(json.dumps([[section, section_hash(section)] for section in sections]))
    PYTHON
    output, error, status = Open3.capture3(
      'python3', '-I', '-S', '-B', '-c', script, Rails.root.join('tools').to_s, :stdin_data => JSON.generate(inputs)
    )
    assert status.success?, error
    assert_equal expected, JSON.parse(output)
  end

  test 'wiki writes compare page protection, revision removal and final page deletion with browser actions' do
    https!
    set_tmp_attachments_directory
    password = SecureRandom.base64(24)
    user = User.generate!(:language => 'en', :password => password, :password_confirmation => password)
    role = Role.generate!(:permissions => [:view_wiki_pages, :delete_wiki_pages, :protect_wiki_pages, :use_webhooks])
    project = Project.generate!(:enabled_module_names => %w[wiki])
    User.add_to_project(user, project, role)
    wiki = project.wiki || Wiki.create!(:project => project, :start_page => 'Wiki')
    page = WikiPage.create!(:wiki => wiki, :title => 'History')
    child = WikiPage.create!(:wiki => wiki, :parent => page, :title => 'Child')
    page.add_watcher(user)
    with_settings(:wiki_compression => 'gzip') do
      content = WikiContent.create!(:page => page, :text => 'First', :comments => 'Original', :author => user)
      content.update!(:text => 'Second', :comments => 'Intermediate')
      content.update!(:text => 'Third', :comments => 'Latest')
    end
    data = SecureRandom.hex(32)
    file = mock_file_with_options(:original_filename => 'history.txt', :content_type => 'text/plain',
                                  :content => data, :size => data.bytesize)
    attachment = Attachment.create!(:author => user, :container => page, :file => file)
    hook = Webhook.new(:user => user, :events => %w[wiki_page.updated wiki_page.deleted],
                       :active => true, :url => 'https://receiver.example/wiki')
    hook.save!(:validate => false)
    hook.projects << project
    token = Token.create!(:user => user, :action => 'api')
    path = "/projects/#{project.id}/wiki/History"
    steps = [
      [:post, "#{path}/protect", {:protected => '1'}, 302],
      [:post, "#{path}/protect", {:protected => '1'}, 302],
      [:delete, "#{path}/2", nil, 302],
      [:delete, "#{path}/2", nil, 404],
      [:delete, "#{path}/3", nil, 302],
      [:post, "#{path}/protect", {:protected => '0'}, 302],
      [:delete, "#{path}/1", nil, 302],
      [:delete, "#{path}/1", nil, 404]
    ]
    Rails.logger.silence do
      with_settings(:webhooks_enabled => '1', :notified_events => %w[wiki_content_updated]) do
        log_user(user.login, password)
        results = assert_wiki_actions(steps, token, [attachment.id, data])
        assert_nil child.reload.parent_id
        assert_not WikiPage.exists?(page.id)
        assert_not Attachment.exists?(attachment.id)
        assert_empty results.last.fetch('disk_digests')
      end
    end
  ensure
    https!(false)
    hook&.destroy!
    token&.destroy!
    project&.reload&.destroy!
    role&.destroy!
    user&.destroy!
  end

  test 'wiki writes compare staged attachments, renames and moves with browser actions' do
    https!
    set_tmp_attachments_directory
    password = SecureRandom.base64(24)
    user = User.generate!(:language => 'en', :password => password, :password_confirmation => password)
    role = Role.generate!(:permissions => [:view_wiki_pages, :edit_wiki_pages, :rename_wiki_pages, :manage_wiki,
                                           :delete_wiki_pages_attachments, :use_webhooks])
    source = Project.generate!(:enabled_module_names => %w[wiki])
    target = Project.generate!(:enabled_module_names => %w[wiki], :is_public => false)
    [source, target].each do |project|
      User.add_to_project(user, project, role)
      Wiki.create!(:project => project, :start_page => 'Wiki') unless project.wiki
    end
    page = WikiPage.create!(:wiki => source.wiki, :title => 'Guide')
    child = WikiPage.create!(:wiki => source.wiki, :parent => page, :title => 'Child')
    parent = WikiPage.create!(:wiki => target.wiki, :title => 'Manual')
    [page, child, parent].each do |entry|
      WikiContent.create!(:page => entry, :text => entry.title, :comments => 'Original', :author => user)
    end
    page.add_watcher(user)
    data = SecureRandom.hex(32)
    file = mock_file_with_options(:original_filename => 'draft.txt', :content_type => 'text/plain',
                                  :content => data, :size => data.bytesize)
    attachment = Attachment.create!(:author => user, :file => file)
    hook = Webhook.new(:user => user, :events => %w[wiki_page.updated], :active => true, :url => 'https://receiver.example/wiki')
    hook.save!(:validate => false)
    hook.projects << [source, target]
    token = Token.create!(:user => user, :action => 'api')
    old = "/projects/#{source.id}/wiki/Guide"
    moved = "/projects/#{target.id}/wiki/New_guide"
    files = {'1' => {:token => attachment.token, :filename => 'guide.txt', :description => ' Notes '},
             '2' => {:token => '999999.abc'}}
    steps = [
      [:post, "#{old}/add_attachment", {:attachments => files}, 302],
      [:post, "#{old}/rename", {:wiki_page => {:wiki_id => target.wiki.id, :title => 'New guide',
                                               :parent_id => parent.id, :is_start_page => '1'}}, 302],
      [:post, "#{old}/rename", {:wiki_page => {:title => 'Ignore'}}, 302],
      [:post, "#{moved}/rename", {:wiki_page => {:title => 'Final', :redirect_existing_links => '0',
                                                 :parent_id => '', :deleted_attachment_ids => [attachment.id]}}, 302]
    ]
    Rails.logger.silence do
      with_settings(:webhooks_enabled => '1', :notified_events => %w[wiki_content_updated]) do
        log_user(user.login, password)
        results = assert_wiki_actions(steps, token, [attachment.id, data])
        assert_equal [Digest::SHA256.hexdigest(data)], results.first.fetch('disk_digests')
        assert_empty results.last.fetch('disk_digests')
        assert_equal 'Final', target.wiki.reload.start_page
        assert_equal target.wiki, child.reload.wiki
        assert_equal page, child.parent
        assert_equal 'Guide', page.reload.content.text
        assert_equal 1, page.content.version
        assert_not Attachment.exists?(attachment.id)
      end
    end
  ensure
    https!(false)
    hook&.destroy!
    token&.destroy!
    source&.reload&.destroy!
    target&.reload&.destroy!
    role&.destroy!
    user&.destroy!
  end

  test 'wiki writes move nested pages across projects and route callbacks to the destination' do
    https!
    set_tmp_attachments_directory
    user = User.generate!(:language => 'en')
    user.pref.update!(:no_self_notified => '1')
    reader = User.generate!(:language => 'en', :mail_notification => 'only_my_events')
    role = Role.generate!(:permissions => [:view_wiki_pages, :edit_wiki_pages, :rename_wiki_pages,
                                           :manage_wiki, :use_webhooks])
    source = Project.generate!(:enabled_module_names => %w[wiki])
    target = Project.generate!(:enabled_module_names => %w[wiki], :is_public => false)
    hooks = []
    [source, target].each do |project|
      User.add_to_project(user, project, role)
      User.add_to_project(reader, project, role)
      hook = Webhook.new(:user => reader, :events => %w[wiki_page.created wiki_page.updated],
                         :active => true, :url => "https://receiver.example/wiki/#{project.id}")
      hook.save!(:validate => false)
      hooks << hook
      hook.projects << project
    end
    target.wiki.add_watcher(reader)
    token = Token.create!(:user => user, :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    from = "/projects/#{source.id}/wiki"
    to = "/projects/#{target.id}/wiki"
    tree = [%w[Parent], %w[Root Parent], %w[Alpha Root], %w[Beta Root], %w[Clash Root],
            %w[Leaf Alpha], %w[Last Leaf], %w[Left Clash]]
    steps = tree.map do |title, parent|
      [:put, "#{from}/#{title}.json", {:text => title, :parent_title => parent}, 201]
    end
    steps << [:put, "#{to}/Clash.json", {:text => 'Keep'}, 201]
    steps << [:put, "#{to}/Top.json", {:text => 'Welcome'}, 201]
    Rails.logger.silence do
      with_settings(:notified_events => %w[wiki_content_added wiki_content_updated],
                    :webhooks_enabled => '1', :wiki_compression => 'gzip') do
        assert_write_callbacks(steps, headers, :wiki_page)
        root = source.wiki.pages.find_by!(:title => 'Root')
        root.add_watcher(reader)
        file = mock_file_with_options(:original_filename => 'move.txt', :content_type => 'text/plain',
                                      :content => 'Moved', :size => 5)
        attachment = Attachment.create!(:author => user, :container => root, :file => file)
        WikiRedirect.create!(:wiki => source.wiki, :title => 'Old', :redirects_to => root.title)
        WikiRedirect.create!(:wiki => target.wiki, :title => 'Moved', :redirects_to => 'Top')
        move = {:wiki_id => target.wiki.id.to_s, :text => 'Moved text', :title => 'Moved', :version => 1,
                :parent_title => 'Top', :is_start_page => '1'}
        steps = [
          [:patch, "#{from}/Root.json", move.merge(:version => 2), 409],
          [:put, "#{from}/Root.json", move.merge(:title => 'clash'), 422],
          [:patch, "#{from}/Root.json", move, 204],
          [:put, "#{from}/Old.xml", {:text => 'Through old title', :version => 2}, 204]
        ]
        assert_write_callbacks(steps, headers, :wiki_page)
        assert_equal target.wiki.id, root.reload.wiki_id
        assert_equal 'Top', root.parent.title
        assert_equal 'Moved', target.wiki.reload.start_page
        assert_equal root.id, attachment.reload.container_id
        assert_nil source.wiki.pages.find_by!(:title => 'Clash').parent_id
        assert_equal 'Clash', source.wiki.pages.find_by!(:title => 'Left').parent.title
        assert_equal 'Leaf', target.wiki.pages.find_by!(:title => 'Last').parent.title
        steps = [
          [:patch, "#{to}/Moved.json", {:text => 'Through old title', :wiki_id => source.wiki.id, :title => 'Root',
                                        :redirect_existing_links => '0'}, 204],
          [:put, "#{from}/Direct.json", {:text => 'New in destination', :wiki_id => target.wiki.id}, 201]
        ]
        assert_write_callbacks(steps, headers, :wiki_page)
        assert_nil root.reload.parent_id
        assert_equal source.wiki.id, root.wiki_id
        assert_equal root, source.wiki.find_page('Old')
        assert_nil target.wiki.find_page('Moved')
        assert target.wiki.pages.exists?(:title => 'Direct')
      end
    end
  ensure
    https!(false)
    hooks&.each(&:destroy!)
    token&.destroy!
    source&.reload&.destroy!
    target&.reload&.destroy!
    role&.destroy!
    reader&.destroy!
    user&.destroy!
  end

  test 'wiki writes ignore a destination without rename permission' do
    https!
    user = User.generate!(:language => 'en')
    source = Project.generate!(:enabled_module_names => %w[wiki])
    target = Project.generate!(:enabled_module_names => %w[wiki])
    manager = Role.generate!(:permissions => [:view_wiki_pages, :edit_wiki_pages, :rename_wiki_pages])
    editor = Role.generate!(:permissions => [:view_wiki_pages, :edit_wiki_pages])
    User.add_to_project(user, source, manager)
    User.add_to_project(user, target, editor)
    token = Token.create!(:user => user, :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    path = "/projects/#{source.id}/wiki/Guide.json"
    steps = [
      [:put, path, {:text => 'Initial'}, 201],
      [:patch, path, {:text => 'Local', :wiki_id => target.wiki.id}, 204],
      [:patch, path, {:text => 'Local again', :wiki_id => 999999}, 204]
    ]
    with_settings(:notified_events => [], :webhooks_enabled => '0') do
      assert_write_callbacks(steps, headers, :wiki_page)
      assert_equal 'Local again', source.wiki.find_page('Guide').content.text
      assert_nil target.wiki.find_page('Guide')
    end
  ensure
    https!(false)
    token&.destroy!
    source&.reload&.destroy!
    target&.reload&.destroy!
    manager&.destroy!
    editor&.destroy!
    user&.destroy!
  end

  test 'wiki writes compare uploads, reassignments and nested deletion order with Rails' do
    https!
    set_tmp_attachments_directory
    user = User.generate!(:language => 'en', :admin => true)
    project = Project.generate!(:enabled_module_names => %w[wiki])
    wiki = project.wiki || Wiki.create!(:project => project, :start_page => 'Wiki')
    hook = Webhook.new(:user => user, :events => %w[wiki_page.created wiki_page.updated wiki_page.deleted],
                       :active => true, :url => 'https://receiver.example/wiki')
    hook.save!(:validate => false)
    hook.projects << project
    token = Token.create!(:user => user, :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    content = SecureRandom.hex(32)
    file = mock_file_with_options(:original_filename => 'draft.txt', :content_type => 'text/plain',
                                  :content => content, :size => content.bytesize)
    attachment = Attachment.create!(:author => user, :file => file)
    path = "/projects/#{project.id}/wiki"
    pages = [%w[Guide], %w[Old], %w[Alpha Old], %w[Beta Old], %w[Leaf Alpha], %w[Child Beta], %w[Last Leaf]]
    steps = pages.map do |title, parent|
      attrs = {:text => "Content for #{title}", :parent_title => parent}
      attrs[:uploads] = [{:token => attachment.token, :filename => 'draft.txt'}] if title == 'Guide'
      [:put, "#{path}/#{title}.json", attrs, 201]
    end
    Rails.logger.silence do
      with_settings(:notified_events => [], :webhooks_enabled => '1', :wiki_compression => '') do
        assert_write_callbacks(steps, headers, :wiki_page, :seed => [attachment.id, content])
        guide = wiki.pages.find_by!(:title => 'Guide')
        assert_equal guide, attachment.reload.container
        steps = [
          [:delete, "#{path}/Old.json?todo=reassign&reassign_to_id=#{guide.id}", nil, 204],
          [:delete, "#{path}/Guide.xml?todo=destroy", nil, 204]
        ]
        assert_write_callbacks(steps, headers, :wiki_page, :seed => [attachment.id, content])
        assert_empty wiki.pages.reload
      end
    end
  ensure
    https!(false)
    hook&.destroy!
    token&.destroy!
    project&.reload&.destroy!
    user&.destroy!
  end

  test 'version callbacks leave required links alone when another open version exists' do
    https!
    user = User.generate!(:language => 'en')
    role = Role.generate!(:permissions => [:manage_versions, :edit_issues, :view_issues, :use_webhooks])
    parent = Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1])
    child = Project.generate_with_parent!(parent, :tracker_ids => [1], :enabled_module_names => %w[issue_tracking])
    User.add_to_project(user, parent, role)
    User.add_to_project(user, child, role)
    version = Version.create!(:project => parent, :name => 'Shared', :sharing => 'descendants')
    Version.create!(:project => child, :name => 'Local')
    issue = Issue.generate!(:project => child, :author => user, :tracker_id => 1, :status_id => 1, :fixed_version => version)
    WorkflowPermission.create!(:role_id => role.id, :tracker_id => 1, :old_status_id => 1,
                               :field_name => 'fixed_version_id', :rule => 'required')
    hook = Webhook.new(:user => user, :events => %w[issue.updated], :active => true, :url => 'https://receiver.example/issues')
    hook.save!(:validate => false)
    hook.projects << child
    token = Token.create!(:user => user, :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    Rails.logger.silence do
      with_settings(:notified_events => %w[issue_updated], :webhooks_enabled => '1') do
        assert_write_callbacks([[:patch, "/versions/#{version.id}.json", {:sharing => 'none'}, 204]], headers, :version)
        assert_equal 'none', version.reload.sharing
        assert_equal version.id, issue.reload.fixed_version_id
      end
    end
  ensure
    https!(false)
    hook&.destroy!
    token&.destroy!
    child&.reload&.destroy!
    parent&.reload&.destroy!
    role&.destroy!
    user&.destroy!
  end

  test 'version callbacks compare fields, project moves and issue notifications with Rails' do
    https!
    admin = User.generate!(:admin => true, :language => 'en')
    admin.pref.update!(:no_self_notified => '1')
    reader = User.generate!(:language => 'en', :mail_notification => 'all')
    role = Role.generate!(:permissions => [:view_issues, :view_time_entries, :use_webhooks])
    tracker = Tracker.generate!(:fields_bits => 1 << Tracker::CORE_FIELDS.index('fixed_version_id'))
    parent = Project.generate!(:enabled_module_names => %w[issue_tracking time_tracking], :tracker_ids => [1])
    child = Project.generate_with_parent!(parent, :tracker_ids => [1, tracker.id], :enabled_module_names => %w[issue_tracking])
    User.add_to_project(reader, parent, role)
    User.add_to_project(reader, child, role)
    field = VersionCustomField.generate!(:field_format => 'string', :visible => false)
    field.roles << role
    hidden = VersionCustomField.generate!(:field_format => 'string', :visible => false)
    version = Version.create!(:project => parent, :name => 'Current', :sharing => 'descendants')
    moved = Version.create!(:project => parent, :name => 'Move', :sharing => 'descendants')
    issue = Issue.generate!(:project => child, :author => admin, :tracker_id => 1, :fixed_version => version)
    disabled = Issue.generate!(:project => child, :author => admin, :tracker => tracker)
    disabled.update_column(:fixed_version_id, version.id)
    other = Issue.generate!(:project => child, :author => admin, :tracker_id => 1, :fixed_version => moved)
    hook = Webhook.new(:user => reader, :events => %w[version.created version.updated version.deleted issue.updated],
                       :active => true, :url => 'https://receiver.example/versions')
    hook.save!(:validate => false)
    hook.projects << [parent, child]
    token = Token.create!(:user => admin, :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    path = "/versions/#{version.id}.json"
    fields = {field.id.to_s => 'Visible & saved', hidden.id.to_s => 'Hidden'}
    steps = [
      [:post, "/projects/#{parent.id}/versions.json", {:name => 'New', :custom_field_values => fields}, 201],
      [:patch, path, {:name => ''}, 422],
      [:delete, path, nil, 422],
      [:put, path, {:name => 'Current'}, 204],
      [:patch, path, {:custom_field_values => fields}, 204],
      [:put, "/versions/#{version.id}.xml", {:sharing => 'none', :description => 'Ready'}, 204],
      [:delete, path, nil, 204],
      [:delete, path, nil, 404]
    ]
    Rails.logger.silence do
      with_settings(:notified_events => %w[issue_fixed_version_updated], :webhooks_enabled => '1') do
        assert_write_callbacks(steps, headers, :version)
        assert_nil issue.reload.fixed_version_id
        assert_nil disabled.reload.fixed_version_id
        assert_equal moved.id, other.reload.fixed_version_id
        assert_write_callbacks([[:patch, "/projects/#{child.id}.json", {:parent_id => nil}, 204]], headers, :project)
        assert_nil other.reload.fixed_version_id
      end
    end
  ensure
    https!(false)
    hook&.destroy!
    token&.destroy!
    child&.reload&.destroy!
    parent&.reload&.destroy!
    tracker&.destroy!
    field&.destroy!
    hidden&.destroy!
    role&.destroy!
    reader&.destroy!
    admin&.destroy!
  end

  test 'version writes match Rails validation, defaults, sharing and custom values' do
    https!
    project = Project.find(1)
    original = project.default_version_id
    user = User.generate!(:language => 'en')
    role = Role.generate!(:permissions => [:manage_versions, :view_time_entries])
    member = User.add_to_project(user, project, role)
    version = Version.create!(:project => project, :name => 'Initial')
    field = VersionCustomField.generate!(:field_format => 'string', :visible => false)
    field.roles << role
    hidden = VersionCustomField.generate!(:field_format => 'string', :visible => false)
    list = "/projects/#{project.identifier}/versions"
    path = "/versions/#{version.id}"
    values = [{:id => field.id, :value => 'First & last'}, {:id => hidden.id, :value => 'Ignored'}]
    steps = [
      [:post, "#{list}.json", {:name => ' '}, 422],
      [:post, "#{list}.xml", {:name => 'Initial'}, 422],
      [:post, "#{list}.json", {:name => 'Bad', :due_date => '2026-02-29', :status => 'pending'}, 422],
      [:post, "#{list}.xml", {:name => 'x' * 61, :description => 'x' * 256, :wiki_page_title => 'x' * 256}, 422],
      [:post, "#{list}.json", {:name => 'Release & API', :sharing => 'system', :due_date => '2028-02-29',
                               :custom_fields => values, :default_project_version => true}, 201],
      [:post, '/projects/1/versions.xml', {:name => 'Tree', :sharing => 'tree', :wiki_page_title => 'Guide'}, 201],
      [:put, "#{path}.json", {:name => 'Tree'}, 422],
      [:patch, "#{path}.json", {:description => 'Before field assignment'}, 204],
      [:put, "#{path}.xml", {:name => 'Updated', :description => 'Notes', :status => 'locked',
                             :effective_date => '2028-02-29', :custom_field_values => {field.id.to_s => 'Changed'}}, 204],
      [:patch, "#{path}.json", {:default_project_version => '1', :due_date => nil}, 204],
      [:delete, "#{path}.json", nil, 204],
      [:delete, "#{path}.xml", nil, 404]
    ]
    token = nil
    Rails.logger.silence do
      token = Token.create!(:user => user, :action => 'api')
      assert_version_parity(steps, {'X-Redmine-API-Key' => token.value})
    end
  ensure
    https!(false)
    token&.destroy!
    Version.where(:id => [version&.id, *@created_version_ids]).destroy_all
    project&.update_column(:default_version_id, original)
    field&.destroy!
    hidden&.destroy!
    member&.destroy!
    user&.destroy!
    role&.destroy!
  end

  test 'version OAuth management protects linked issues and journals reductions in sharing' do
    https!
    user = User.generate!
    role = Role.generate!(:permissions => [:manage_versions])
    member = User.add_to_project(user, Project.find(2), role)
    version = Version.create!(:project => Project.find(2), :name => 'Across projects', :sharing => 'system')
    issue = Issue.generate!(:project => Project.find(1))
    issue.update_column(:fixed_version_id, version.id)
    path = "/versions/#{version.id}.json"
    Rails.logger.silence do
      application = Doorkeeper::Application.create!(
        :name => 'Version Test', :redirect_uri => 'http://localhost/callback', :scopes => 'view_issues manage_versions'
      )
      begin
        %w[view_issues manage_versions].each do |scope|
          token = Doorkeeper::AccessToken.create!(
            :application_id => application.id, :resource_owner_id => user.id, :scopes => scope, :expires_in => 7200
          )
          headers = {'Authorization' => "Bearer #{token.plaintext_token}"}
          with_settings(:notified_events => []) do
            if scope == 'view_issues'
              assert_version_parity([[:put, path, {:sharing => 'none'}, 403], [:delete, path, nil, 403]], headers)
            else
              steps = [[:delete, path, nil, 422], [:patch, path, {:sharing => 'none'}, 204], [:delete, path, nil, 204]]
              assert_version_parity(steps, headers)
            end
          end
        end
      ensure
        Doorkeeper::AccessToken.where(:application_id => application.id).delete_all
        application.destroy!
      end
    end
  ensure
    https!(false)
    issue&.reload&.destroy!
    Version.where(:id => version&.id).destroy_all
    member&.destroy!
    user&.destroy!
    role&.destroy!
  end

  test 'category writes match Rails responses, assignment and issue locks' do
    https!
    project = Project.find(1)
    user = User.generate!(:language => 'en')
    role = Role.generate!(:permissions => [:manage_categories])
    member = User.add_to_project(user, project, role)
    group = Group.generate!
    source = IssueCategory.create!(:project => project, :name => 'Moving')
    target = IssueCategory.create!(:project => project, :name => 'Destination')
    issue = Issue.generate!(:project => project, :category => source)
    list = "/projects/#{project.identifier}/issue_categories"
    path = "/issue_categories/#{source.id}"
    steps = [
      [:post, "#{list}.xml", {:name => ''}, 422],
      [:post, "#{list}.json", {:name => 'x' * 61}, 422],
      [:post, "#{list}.json", {:name => 'Category & API', :assigned_to_id => user.id, :project_id => 2}, 201],
      [:post, "#{list}.xml", {:name => 'Category & API'}, 422],
      [:post, '/projects/1/issue_categories.xml', {:name => 'Group <API>', :assigned_to_id => group.id}, 201],
      [:put, "#{path}.json", {:name => 'Destination'}, 422],
      [:put, "#{path}.xml", {:name => 'Updated', :assigned_to_id => user.id}, 204],
      [:patch, "#{path}.json", {:assigned_to_id => nil}, 204],
      [:delete, "#{path}.xml?reassign_to_id=#{target.id}", nil, 204],
      [:delete, "#{path}.json", nil, 404],
      [:delete, "/issue_categories/#{target.id}.json", nil, 204]
    ]
    token = nil
    Rails.logger.silence do
      token = Token.create!(:user => user, :action => 'api')
      headers = {'X-Redmine-API-Key' => token.value}
      assert_category_parity(steps, headers)
      user.update_column(:language, 'ja')
      localized = [
        [:post, "#{list}.json", {:name => '  '}, 422],
        [:post, "#{list}.xml", {:name => 'Guests', :assigned_to_id => Group.anonymous.id}, 201]
      ]
      assert_category_parity(localized, headers)
      user.update_column(:language, 'ru')
      assert_category_parity([[:post, "#{list}.xml", {:name => 'x' * 61}, 422]], headers)
    end
  ensure
    https!(false)
    token&.destroy!
    issue&.reload&.destroy!
    IssueCategory.where(:id => [source&.id, target&.id]).destroy_all
    IssueCategory.where(:id => @created_category_ids).destroy_all
    member&.destroy!
    group&.destroy!
    user&.destroy!
    role&.destroy!
  end

  test 'category management requires both the project role and OAuth grant' do
    https!
    user = User.generate!
    role = Role.generate!(:permissions => [:manage_categories])
    member = User.add_to_project(user, Project.find(1), role)
    path = '/projects/1/issue_categories.json'
    Rails.logger.silence do
      application = Doorkeeper::Application.create!(
        :name => 'Category Test', :redirect_uri => 'http://localhost/callback', :scopes => 'view_issues manage_categories'
      )
      begin
        %w[view_issues manage_categories].each do |scope|
          token = Doorkeeper::AccessToken.create!(
            :application_id => application.id, :resource_owner_id => user.id, :scopes => scope, :expires_in => 7200
          )
          headers = {'Authorization' => "Bearer #{token.plaintext_token}"}
          expected = scope == 'manage_categories' ? 201 : 403
          assert_category_parity([[:post, path, {:name => 'OAuth category'}, expected]], headers)
          if expected == 201
            role.remove_permission! :manage_categories
            assert_category_parity([[:post, path, {:name => 'Denied category'}, 403]], headers)
          end
        end
      ensure
        Doorkeeper::AccessToken.where(:application_id => application.id).delete_all
        application.destroy!
      end
    end
  ensure
    https!(false)
    IssueCategory.where(:id => @created_category_ids).destroy_all
    member&.destroy!
    user&.destroy!
    role&.destroy!
  end

  test 'browser quote drafts and journal differences match Rails' do
    controller = JournalsController.new
    paths = %w[/issues/6/quoted /issues/6/quoted?journal_id=4 /journals/3/diff /journals/3/diff?detail_id=4]
    description, note, default_diff, selected_diff = browser_issue_pages(paths)
    assert_equal controller.quote_issue(Issue.find(6)), description.at_css('#reply').text.delete_prefix("\n")
    assert_equal controller.quote_issue_journal(Journal.find(4), :indice => 1), note.at_css('#reply').text.delete_prefix("\n")
    detail = JournalDetail.find(4)
    expected = Redmine::Helpers::Diff.new(detail.value, detail.old_value).to_html
    [default_diff, selected_diff].each do |doc|
      assert_equal expected, doc.at_css('.text-diff').inner_html
    end
  end

  test 'browser quote reply preserves the original private journal and matches Rails writes' do
    issue = Issue.generate!(:project => Project.find(1))
    journal = Journal.create!(:journalized => issue, :user => User.find(2), :notes => 'Private source', :private_notes => true)
    text = JournalsController.new.quote_issue_journal(journal, :indice => 1) + 'Acknowledged'
    path = "/issues/#{issue.id}/quoted"
    suffix = "?journal_id=#{journal.id}"
    sql = "SELECT user_id,notes,private_notes FROM journals WHERE journalized_type='Issue' AND journalized_id=#{issue.id} ORDER BY id"
    result = browser_form_changes([[path + suffix, "#{path}/reply#{suffix}", {'notes' => text}]], [sql], :login => 'admin').first
    assert_equal 302, result['status']
    log_user('admin', 'admin')
    put "/issues/#{issue.id}", :params => {:issue => {:notes => text, :private_notes => '1'}}
    assert_response :redirect
    assert_equal ActiveRecord::Base.connection.select_rows(sql), result['stored_state'].first
  ensure
    issue&.reload&.destroy!
  end

  test 'journal edits match Rails for private notes, blank text and authorship' do
    https!
    issue = Issue.generate!(:project => Project.find(1))
    journal = Journal.create!(:journalized => issue, :user => User.find(2), :notes => 'Initial')
    path = "/journals/#{journal.id}"
    sql = "SELECT notes, private_notes, user_id, updated_by_id FROM journals WHERE id=#{journal.id}"
    changes = [['Edited & private', '1'], ['Public again', '0'], ['', '0']]
    forms = changes.map do |notes, private_notes|
      ["#{path}/edit", path, {'journal[notes]' => notes, 'journal[private_notes]' => private_notes}]
    end
    browser = browser_form_changes(forms, [sql], :login => 'admin')
    headers = {'X-Redmine-API-Key' => User.find(1).api_key}
    writes = changes.map {|text, flag| ['PUT', {:journal => {:notes => text, :private_notes => flag}}]}
    paths = ["#{path}.json", "#{path}.xml", "#{path}.json"]
    api = native_responses(paths, :auth_headers => headers, :writes => writes, :stored_state => [sql])
    writes.each_with_index do |(_, body), index|
      put paths[index], :params => body.to_json, :headers => headers.merge('CONTENT_TYPE' => 'application/json')
      assert_response :no_content
      assert_equal 302, browser[index]['status']
      assert_equal response.status, api[index]['status']
      expected = ActiveRecord::Base.connection.select_rows(sql)
      assert_equal expected, browser[index]['stored_state'].first
      assert_equal expected, api[index]['stored_state'].first
    end
    assert_equal '', journal.reload.notes
  ensure
    https!(false)
    issue&.reload&.destroy!
  end

  test 'browser reactions on issues and private journals match Rails' do
    issue = Issue.generate!(:project => Project.find(1))
    journal = Journal.create!(:journalized => issue, :user => User.find(2), :notes => 'Private history', :private_notes => true)
    issue_path = "/issues/#{issue.id}"
    paths = ["#{issue_path}/reaction", "#{issue_path}/journals/#{journal.id}/reaction"]
    assert_reaction_parity([issue, journal], paths)
  ensure
    issue&.reload&.destroy!
  end

  test 'browser reactions on news, comments, forum topics and replies match Rails' do
    author = User.find(2)
    project = Project.find(1)
    news = News.create!(:project => project, :author => author, :title => 'Update', :description => 'Release notes')
    comment = Comment.create!(:commented => news, :author => author, :comments => 'Good news')
    board = Board.generate!(:project => project)
    topic = Message.create!(:board => board, :author => author, :subject => 'Welcome', :content => 'Hello')
    reply = Message.create!(:board => board, :parent => topic, :author => author, :subject => 'Reply', :content => 'Hi')
    topic.update!(:locked => true)
    paths = [
      "/news/#{news.id}/reaction", "/news/#{news.id}/comments/#{comment.id}/reaction",
      "/boards/#{board.id}/topics/#{topic.id}/reaction", "/boards/#{board.id}/topics/#{reply.id}/reaction"
    ]
    assert_reaction_parity([news, comment, topic, reply], paths)
  ensure
    board&.reload&.destroy!
    comment&.reload&.destroy!
    news&.reload&.destroy!
  end

  test 'browser personal subscriptions match Rails for all core watchable types and issue selections' do
    Watcher.where(:user_id => 1).delete_all
    news_module = Project.find(1).enabled_module('news')
    targets = [
      ['news', 1], ['enabled_module', news_module.id], ['wiki', 1], ['wiki_page', 1],
      ['board', 1], ['message', 1], ['issue', 1], ['issue', [1, 2]]
    ]
    sql = 'SELECT watchable_type,watchable_id FROM watchers WHERE user_id=1 ORDER BY 1,2'
    changes = targets.flat_map do |type, id|
      path = "/watchers/watch?object_type=#{type}&#{id.to_query('object_id')}"
      [[path, path, {}], [path, path, {}]]
    end
    results = browser_form_changes(changes, [sql], :login => 'admin')
    assert_equal [302] * changes.size, results.pluck('status')
    log_user('admin', 'admin')
    targets.each_with_index do |(type, id), index|
      params = {:object_type => type, :object_id => id}
      post '/watchers/watch', :params => params
      assert_response :success
      stored = ActiveRecord::Base.connection.select_rows(sql)
      assert_equal Array(id).size, stored.size
      assert_equal stored, results[2 * index]['stored_state'].first
      delete '/watchers/watch', :params => params
      assert_response :success
      assert_equal ActiveRecord::Base.connection.select_rows(sql), results[2 * index + 1]['stored_state'].first
    end
  end

  test 'delegated browser watchers match Rails for Wiki pages topics and issues' do
    user = User.generate!
    group = Group.generate!
    role = Role.generate!(:permissions => [:view_wiki_pages, :view_messages, :view_issues])
    membership = User.add_to_project(user, Project.find(1), role)
    targets = %w[wiki_page message issue]
    ids = [user.id, group.id]
    sql = 'SELECT watchable_type,watchable_id,user_id FROM watchers ORDER BY 1,2,3'
    changes = targets.flat_map do |type|
      query = "?object_type=#{type}&object_id=1"
      form = "/watchers/new#{query}"
      action = "/watchers#{query}"
      [
        [form, action, {'watcher[user_ids][]' => ids}],
        [form, "#{action}&user_id=#{group.id}", {}],
        [form, "#{action}&user_id=#{user.id}", {}]
      ]
    end
    results = browser_form_changes(changes, [sql], :login => 'admin')
    assert_equal [302] * changes.size, results.pluck('status')
    log_user('admin', 'admin')
    targets.each do |type|
      params = {:object_type => type, :object_id => 1}
      assert_difference('Watcher.count', 2) do
        post '/watchers', :params => params.merge(:watcher => {:user_ids => ids})
        assert_response :success
      end
      assert_equal ActiveRecord::Base.connection.select_rows(sql), results.shift['stored_state'].first
      ids.reverse_each do |uid|
        assert_difference('Watcher.count', -1) do
          delete '/watchers', :params => params.merge(:user_id => uid)
          assert_response :success
        end
        assert_equal ActiveRecord::Base.connection.select_rows(sql), results.shift['stored_state'].first
      end
    end
  ensure
    membership&.destroy!
    role&.destroy!
    group&.destroy!
    user&.destroy!
  end

  test 'browser issue watcher additions and removals match Rails for users and groups' do
    user = User.generate!
    group = Group.generate!
    role = Role.generate!(:permissions => [:view_issues])
    membership = User.add_to_project(user, Project.find(1), role)
    issue = Issue.generate!(:project => Project.find(1))
    path = "/issues/#{issue.id}/watchers"
    selections = [user.id, group.id]
    sql = "SELECT user_id FROM watchers WHERE watchable_type='Issue' AND watchable_id=#{issue.id} ORDER BY user_id"
    changes = [
      [path, path, {'watcher[user_ids][]' => selections}],
      [path, "#{path}/#{group.id}", {}],
      [path, "#{path}/#{user.id}", {}]
    ]
    results = browser_form_changes(changes, [sql], :login => 'admin')
    assert_equal [302, 302, 302], results.pluck('status')
    log_user('admin', 'admin')
    post path, :params => {:watcher => {:user_ids => selections}}
    assert_response :success
    assert_equal ActiveRecord::Base.connection.select_rows(sql), results.first['stored_state'].first
    changes.drop(1).each_with_index do |(_, action, _), index|
      delete action
      assert_response :success
      assert_equal ActiveRecord::Base.connection.select_rows(sql), results[index + 1]['stored_state'].first
    end
  ensure
    issue&.reload&.destroy!
    membership&.destroy!
    role&.destroy!
    group&.destroy!
    user&.destroy!
  end

  test 'issue watcher writes match Rails for users, groups, duplicates and unavailable records' do
    https!
    user = User.generate!
    group = Group.generate!
    role = Role.generate!(:permissions => [:view_issues, :add_issue_watchers, :delete_issue_watchers],
                          :users_visibility => 'all')
    member = User.add_to_project(user, Project.find(1), role)
    steps = [
      ['/issues/1/watchers.json', {:user_id => user.id}, 204],
      ['/issues/1/watchers.xml', {:watcher => {:user_ids => [group.id, user.id, group.id, 999999]}}, 204],
      ["/issues/1/watchers/#{user.id}.xml", nil, 204],
      ["/issues/1/watchers/#{user.id}.json", nil, 204],
      ['/issues/1/watchers/999999.json', nil, 404],
      ["/issues/1/watchers/#{group.id}.xml", nil, 204],
      ['/issues/999999/watchers.json', {:user_id => user.id}, 403]
    ]
    token = nil
    Rails.logger.silence do
      token = Token.create!(:user => user, :action => 'api')
      assert_watcher_parity(steps, {'X-Redmine-API-Key' => token.value})
    end
  ensure
    https!(false)
    token&.destroy!
    member&.destroy!
    user&.destroy!
    group&.destroy!
    role&.destroy!
  end

  test 'issue watcher writes require the matching OAuth grants' do
    https!
    user = User.generate!
    role = Role.generate!(:permissions => [:view_issues, :add_issue_watchers, :delete_issue_watchers])
    member = User.add_to_project(user, Project.find(1), role)
    Rails.logger.silence do
      scopes = 'view_issues add_issue_watchers delete_issue_watchers'
      application = Doorkeeper::Application.create!(
        :name => 'Watch Test', :redirect_uri => 'http://localhost/callback', :scopes => scopes
      )
      begin
        ['view_issues', scopes].each do |scope|
          token = Doorkeeper::AccessToken.create!(
            :application_id => application.id, :resource_owner_id => user.id, :scopes => scope, :expires_in => 7200
          )
          expected = scope == scopes ? 204 : 403
          steps = [
            ['/issues/1/watchers.json', {:watcher => {:user_id => user.id}}, expected],
            ["/issues/1/watchers/#{user.id}.xml", nil, expected]
          ]
          assert_watcher_parity(steps, {'Authorization' => "Bearer #{token.plaintext_token}"})
        end
      ensure
        Doorkeeper::AccessToken.where(:application_id => application.id).delete_all
        application.destroy!
      end
    end
  ensure
    https!(false)
    member&.destroy!
    user&.destroy!
    role&.destroy!
  end

  test 'standalone Python matches Rails for all public catalog representations' do
    paths = CATALOG.product(%w[json xml]).map {|name, format| "#{name}.#{format}"}
    assert_catalog_parity(paths)
  end

  test 'authenticated catalog reads and user index follow API key grants' do
    https!
    Setting.login_required = '1'
    user = User.generate!
    field = TimeEntryActivityCustomField.generate!(:visible => false, :field_format => 'string')
    CustomValue.create!(:customized => TimeEntryActivity.shared.first, :custom_field => field, :value => 'hidden item')
    catalogs = CATALOG.product(%w[json xml]).map {|name, format| "#{name}.#{format}"}
    users = %w[/users.json /users.xml?include=auth_source /users.json?status=3 /users.xml?status=*
               /users.json?status=1%7C3&limit=2&page=2 /users.json?group_id=10 /users.xml?name=jsmith
               /users.json?name=example.net /users.xml?admin=0&sort=lastname:desc,login
               /users.json?sort=login:desc&offset=1&nometa=1]
    Rails.logger.silence do
      token = Token.create!(:user => user, :action => 'api')
      headers = {'X-Redmine-API-Key' => token.value}
      assert_authenticated_parity(catalogs, headers)
      assert_authenticated_denial(users.first(2), headers, 403)
      user.update_columns(:admin => true, :auth_source_id => 1, :twofa_scheme => 'totp')
      assert_authenticated_parity(catalogs, headers)
      assert_authenticated_parity(users, headers)
      with_settings(:gravatar_enabled => '1', :gravatar_default => 'mm') do
        assert_authenticated_parity(users.first(2), headers)
      end
      token.destroy!
      assert_authenticated_denial(catalogs + users.first(2), headers, 401)
    end
  ensure
    https!(false)
    field&.destroy!
    user&.destroy!
  end

  test 'authenticated custom fields match Rails choices, roles and project associations' do
    https!
    fields = []
    user = User.generate!
    paths = %w[/custom_fields.json /custom_fields.xml]
    Rails.logger.silence do
      token = Token.create!(:user => user, :action => 'api')
      headers = {'X-Redmine-API-Key' => token.value}
      assert_authenticated_denial(paths, headers, 403)
      user.update_columns(:admin => true, :language => 'ja')
      assert_authenticated_parity(paths, headers)
      fields << IssueCustomField.generate!(
        :field_format => 'list', :multiple => true, :is_for_all => false,
        :project_ids => [3, 1], :tracker_ids => [2, 1], :visible => false, :role_ids => [2, 1],
        :possible_values => ["A & <B>", "a: 'b'", "001", "Yes", "例", "wrapped " * 15,
                             "release \u{1F642}", '\\U0001F642', "a\u2028b", "alpha\t   beta " * 12]
      )
      fields << IssueCustomField.generate!(
        :field_format => 'date', :default_value_mode => 'date_offset', :default_value => '-3'
      )
      fields << IssueCustomField.generate!(:field_format => 'enumeration')
      fields.last.enumerations.create!(:name => 'First & second')
      fields.last.enumerations.create!(:name => 'Inactive', :active => false)
      fields.last.enumerations.create!(:name => 'Last')
      fields << IssueCustomField.generate!(:field_format => 'user')
      fields << IssueCustomField.generate!(:field_format => 'version')
      fields << IssueCustomField.generate!(:field_format => 'version', :version_status => %w[closed locked])
      [ProjectCustomField, TimeEntryCustomField, VersionCustomField, UserCustomField].each do |klass|
        fields << klass.generate!(:visible => false, :role_ids => [1, 2])
      end
      with_settings(:login_required => '1') do
        assert_authenticated_parity(paths, headers)
        user.update_column(:language, 'fr')
        assert_authenticated_parity(paths, headers)
        with_settings(:force_default_language_for_loggedin => '1', :default_language => 'en') do
          assert_authenticated_parity(paths, headers)
        end
        token.destroy!
        assert_authenticated_denial(paths, headers, 401)
      end
    end
  ensure
    https!(false)
    fields&.reverse_each(&:destroy!)
    user&.destroy!
  end

  test 'authenticated user index and custom fields need both administrator privileges and OAuth scope' do
    https!
    user = User.generate!
    catalogs = %w[/issue_statuses.xml /trackers.json /enumerations/issue_priorities.json]
    restricted = %w[/users.json?include=auth_source /users.xml?status=*&limit=2 /custom_fields.json /custom_fields.xml]
    Rails.logger.silence do
      application = Doorkeeper::Application.create!(
        :name => 'Catalog test', :redirect_uri => 'http://localhost/callback', :scopes => 'admin view_issues'
      )
      begin
        [[false, 'admin'], [true, 'view_issues'], [true, 'admin']].each do |admin, scope|
          user.update_column(:admin, admin)
          token = Doorkeeper::AccessToken.create!(
            :application_id => application.id, :resource_owner_id => user.id, :scopes => scope, :expires_in => 7200
          )
          headers = {'Authorization' => "Bearer #{token.plaintext_token}"}
          assert_authenticated_parity(catalogs, headers)
          if admin && scope == 'admin'
            assert_authenticated_parity(restricted, headers)
          else
            assert_authenticated_denial(restricted, headers, 403)
          end
          token.revoke
          assert_authenticated_denial(catalogs + restricted, headers, 401)
        end
      ensure
        Doorkeeper::AccessToken.where(:application_id => application.id).delete_all
        application.destroy!
      end
    end
  ensure
    https!(false)
    user&.destroy!
  end

  test 'custom fields, disabled fields and tracker descriptions match Rails' do
    tracker = Tracker.first
    original = tracker.attributes.slice('name', 'description', 'fields_bits')
    tracker.update_columns(:name => '日本語 <B>', :description => "A & \"B\" \u2028", :fields_bits => 5)
    activity = TimeEntryActivity.shared.first
    field = TimeEntryActivityCustomField.generate!(:field_format => 'list', :multiple => true,
                                                    :possible_values => %w[Monday Tuesday])
    hidden = TimeEntryActivityCustomField.generate!(:visible => false, :field_format => 'string')
    %w[Monday Tuesday].each do |day|
      CustomValue.create!(:customized => activity, :custom_field => field, :value => day)
    end
    CustomValue.create!(:customized => activity, :custom_field => hidden, :value => 'hidden item')
    get '/enumerations/time_entry_activities.json'
    entry = response.parsed_body.fetch('time_entry_activities').find {|item| item['id'] == activity.id}
    visible = entry.fetch('custom_fields').index_by {|item| item.fetch('id')}
    assert_equal %w[Monday Tuesday], visible.fetch(field.id).fetch('value')
    assert_not visible.key?(hidden.id)
    assert_catalog_parity(%w[/trackers.json /trackers.xml /enumerations/time_entry_activities.json
                             /enumerations/time_entry_activities.xml])
  ensure
    tracker.update_columns(original) if original
    [field, hidden].compact.each(&:destroy!)
  end

  test 'native group details follow principal visibility and visible memberships' do
    project = Project.find(1)
    group = Group.find(10)
    membership = User.add_to_project(group, project, Role.find(2))
    paths = %w[/groups/10.json /groups/10.xml?include=users,memberships /groups/11.json?include=memberships
               /groups/12.xml?include=users /groups/13.json?include=memberships]
    assert_catalog_parity(paths)
    with_settings(:user_format => 'lastname_comma_firstname') { assert_catalog_parity(paths) }
  ensure
    membership&.destroy!
  end

  test 'authenticated directory reads preserve private grants and localized membership names' do
    https!
    user = User.generate!(:language => 'ja')
    project = Project.find(5)
    original = project.status
    group = Group.generate!
    group.users << user
    role = Role.generate!(:permissions => [], :users_visibility => 'all')
    override = User.add_to_project(Group.non_member, Project.find(1), role)
    field = GroupCustomField.generate!(:name => 'Team code', :field_format => 'string', :visible => true)
    hidden = GroupCustomField.generate!(:name => 'Internal', :field_format => 'string', :visible => false)
    group.custom_field_values = {field.id => 'Team & role', hidden.id => 'hidden item'}
    group.save!
    public_paths = %W[/projects/ecookbook/memberships.json /memberships/#{override.id}.xml
                      /roles.json /roles/4.xml /roles/#{role.id}.json /groups/10.json?include=users,memberships
                      /groups/#{group.id}.xml?include=memberships,users]
    private_paths = %w[/projects/private-child/memberships.json /projects/5/memberships.xml?limit=2&page=2
                       /memberships/6.xml /memberships/7.json]
    token = nil
    membership = nil
    Rails.logger.silence do
      token = Token.create!(:user => user, :action => 'api')
      headers = {'X-Redmine-API-Key' => token.value}
      assert_authenticated_parity(public_paths, headers)
      assert_authenticated_denial(private_paths + %w[/groups.json], headers, 403)
      assert_authenticated_denial(%w[/memberships/999999.xml /roles/999999.json /groups/999999.xml], headers, 404)
      membership = User.add_to_project(group, project, role)
      with_settings(:login_required => '1') { assert_authenticated_parity(public_paths + private_paths, headers) }
      project.update_column(:status, Project::STATUS_CLOSED)
      assert_authenticated_parity(private_paths, headers)
      membership.destroy!
      assert_authenticated_denial(private_paths, headers, 403)
      user.update_column(:admin, true)
      catalogs = %w[/groups.json /groups.xml?builtin=1 /groups/12.json?include=users,memberships]
      assert_authenticated_parity(public_paths + private_paths + catalogs, headers)
      project.update_column(:status, Project::STATUS_ARCHIVED)
      assert_authenticated_denial(private_paths, headers, 403)
      token.destroy!
      with_settings(:login_required => '1') { assert_authenticated_denial(public_paths, headers, 401) }
    end
  ensure
    https!(false)
    project.update_column(:status, original) if original
    token&.destroy! unless token&.destroyed?
    membership&.destroy! unless membership&.destroyed?
    override&.destroy!
    group&.destroy!
    user&.destroy!
    role&.destroy!
    hidden&.destroy!
    field&.destroy!
  end

  test 'authenticated directory scopes distinguish group visibility from member access' do
    https!
    user = User.generate!
    project = Project.find(5)
    role = Role.generate!(:permissions => [], :users_visibility => 'members_of_visible_projects')
    membership = User.add_to_project(user, project, role)
    members = %w[/projects/1/memberships.xml /projects/5/memberships.json /memberships/7.xml]
    groups = %w[/groups/10.xml?include=memberships,users /groups/10.json?include=memberships]
    roles = %w[/roles.json /roles/5.xml]
    Rails.logger.silence do
      application = Doorkeeper::Application.create!(
        :name => 'Directory test', :redirect_uri => 'http://localhost/callback', :scopes => 'view_project view_members'
      )
      begin
        ['view_project', 'view_members', 'view_project view_members'].each do |scope|
          token = Doorkeeper::AccessToken.create!(
            :application_id => application.id, :resource_owner_id => user.id, :scopes => scope, :expires_in => 7200
          )
          headers = {'Authorization' => "Bearer #{token.plaintext_token}"}
          assert_authenticated_parity(roles, headers)
          if scope.include?('view_members')
            assert_authenticated_parity(members, headers)
          else
            assert_authenticated_denial(members, headers, 403)
          end
          if scope.include?('view_project')
            assert_authenticated_parity(groups, headers)
          else
            assert_authenticated_denial(groups, headers, 404)
          end
          token.revoke
          assert_authenticated_denial(members + groups + roles, headers, 401)
        end
      ensure
        Doorkeeper::AccessToken.where(:application_id => application.id).delete_all
        application.destroy!
      end
    end
  ensure
    https!(false)
    membership&.destroy!
    user&.destroy!
    role&.destroy!
  end

  test 'native membership reads include locked users and follow Rails project access' do
    paths = %w[
      /projects/ecookbook/memberships.json /projects/1/memberships.xml
      /projects/1/memberships.json?limit=2&page=2 /projects/1/memberships.xml?limit=1&offset=1
      /projects/1/memberships.xml?nometa=1 /projects/1/memberships.json?offset=99
      /projects/3/memberships.xml /memberships/1.json /memberships/2.xml /memberships/4.json
    ]
    assert_catalog_parity(paths)
    %w[/memberships/3.xml /projects/2/memberships.json /memberships/999999.json
       /projects/999999/memberships.xml].each do |path|
      get path
      assert_includes [401, 404], response.status
      assert_equal response.status, native_responses([path]).first['status']
    end
  end

  test 'native memberships preserve group grants, inherited roles and user formatting' do
    project = Project.find(5)
    saved = project.attributes.slice('is_public', 'status')
    project.update_columns(:is_public => true, :status => Project::STATUS_CLOSED)
    with_settings(:user_format => 'lastname_comma_firstname') do
      assert_catalog_parity(%w[/projects/5/memberships.xml /projects/5/memberships.json
                               /memberships/6.xml /memberships/6.json /memberships/7.xml /memberships/7.json])
      assert_equal [true, true], response.parsed_body.fetch('membership').fetch('roles').pluck('inherited')
    end
    project.update_column(:status, Project::STATUS_ARCHIVED)
    %w[/projects/5/memberships.json /memberships/6.xml].each do |path|
      get path
      assert_response :forbidden
      assert_equal response.status, native_responses([path]).first['status']
    end
  ensure
    project.update_columns(saved) if saved
  end

  test 'native memberships localize the anonymous and non-member groups' do
    role = Role.generate!(:permissions => [])
    project = Project.find(1)
    anonymous = Member.create!(:project => project, :principal => Group.anonymous, :roles => [role])
    non_member = Member.create!(:project => project, :principal => Group.non_member, :roles => [role])
    paths = %W[/projects/1/memberships.json /memberships/#{anonymous.id}.xml /memberships/#{non_member.id}.json]
    assert_catalog_parity(paths, 'ja')
    with_settings(:default_language => 'fr', :force_default_language_for_anonymous => '1') do
      assert_catalog_parity(paths, 'ja')
    end
  ensure
    anonymous&.destroy!
    non_member&.destroy!
    role&.destroy!
  end

  test 'native roles match givable roles and ordered permissions including built-ins' do
    assert_catalog_parity(%w[/roles.json /roles.xml /roles/1.xml /roles/2.json /roles/4.json /roles/5.xml])
    assert_catalog_parity(%w[/roles/4.xml /roles/5.json], 'ja')
    role = Role.generate!(:permissions => [], :name => 'Research & Operations')
    paths = %W[/roles/#{role.id}.json /roles/#{role.id}.xml]
    assert_catalog_parity(paths)
    role.update!(:permissions => [:view_issues, :view_documents], :assignable => false)
    assert_catalog_parity(paths)
    path = '/roles/999999.json'
    get path
    assert_response :not_found
    assert_equal response.status, native_responses([path]).first['status']
  ensure
    role&.destroy!
  end

  test 'native account reads match OAuth scopes and respect revocation' do
    user = User.generate!
    member = User.add_to_project(user, Project.find(2))
    Rails.logger.silence do
      application = Doorkeeper::Application.create!(
        :name => 'Account Test', :redirect_uri => 'http://localhost/callback', :scopes => 'view_members view_issues'
      )
      begin
        %w[view_issues view_members].each do |scope|
          token = Doorkeeper::AccessToken.create!(
            :application_id => application.id, :resource_owner_id => user.id, :scopes => scope, :expires_in => 7200
          )
          headers = {'Authorization' => "Bearer #{token.plaintext_token}"}
          with_settings(:login_required => '1') do
            assert_account_parity(user, headers)
          end
          assert_not Token.exists?(:user_id => user.id, :action => 'api')
          token.revoke
          assert_account_denied(headers, 401)
        end
      ensure
        Doorkeeper::AccessToken.where(:application_id => application.id).delete_all
        application.destroy!
      end
    end
  ensure
    member&.destroy!
    user&.destroy!
  end

  test 'native account reads match API key usage and administrator includes' do
    user = User.generate!
    group = Group.generate!
    group.users << user
    member = User.add_to_project(user, Project.find(2))
    Rails.logger.silence do
      token = Token.create!(:user => user, :action => 'api')
      headers = {'X-Redmine-API-Key' => token.value}
      token.update_column(:updated_on, 2.minutes.ago)
      start = Time.current
      assert_account_parity(user, headers)
      used = token.reload.updated_on
      assert_operator used, :>=, start.change(:usec => 0)
      user.update_columns(:admin => true, :auth_source_id => 1)
      assert_account_parity(user, headers)
      assert_equal used, token.reload.updated_on
      user.update_column(:status, User::STATUS_LOCKED)
      assert_account_denied(headers, 401)
      with_settings(:rest_api_enabled => '0') do
        assert_account_denied(headers, 403)
      end
    end
  ensure
    member&.destroy!
    group&.destroy!
    user&.destroy!
  end

  test 'authenticated profiles follow private membership, mail preferences and administrator grants' do
    https!
    user = User.generate!
    target = User.generate!
    group = Group.generate!
    group.users << target
    target.update_columns(:auth_source_id => 1, :twofa_scheme => 'totp')
    target.pref.update!(:hide_mail => true)
    project = Project.find(5)
    original = project.status
    role = Role.generate!(:permissions => [], :users_visibility => 'members_of_visible_projects')
    owner = User.add_to_project(target, project)
    member = User.add_to_project(user, Project.find(1), role)
    shared = nil
    paths = %W[/users/#{target.id}.json?include=groups,auth_source,memberships /users/#{target.id}.xml?include=memberships]
    Rails.logger.silence do
      token = Token.create!(:user => user, :action => 'api')
      headers = {'X-Redmine-API-Key' => token.value}
      assert_authenticated_denial(paths, headers, 404)
      shared = User.add_to_project(user, project, role)
      assert_authenticated_parity(paths, headers)
      target.pref.update!(:hide_mail => false)
      project.update_column(:status, Project::STATUS_CLOSED)
      with_settings(:gravatar_enabled => '1') { assert_authenticated_parity(paths, headers) }
      project.update_column(:status, Project::STATUS_ARCHIVED)
      assert_authenticated_denial(paths, headers, 404)
      project.update_column(:status, original)
      target.update_column(:status, User::STATUS_LOCKED)
      assert_authenticated_denial(paths, headers, 404)
      user.update_column(:admin, true)
      assert_admin_profile_parity(paths + %w[/users/6.json /users/6.xml], headers)
      target.update_column(:status, User::STATUS_REGISTERED)
      assert_admin_profile_parity(paths, headers)
      assert_not Token.exists?(:user_id => target.id, :action => 'api')
      token.destroy!
      with_settings(:login_required => '1') { assert_authenticated_denial(paths, headers, 401) }
    end
  ensure
    https!(false)
    project.update_column(:status, original) if original
    shared&.destroy!
    owner&.destroy!
    member&.destroy!
    role&.destroy!
    group&.destroy!
    target&.destroy!
    user&.destroy!
  end

  test 'authenticated profiles distinguish OAuth project, membership and administrator access' do
    https!
    user = User.generate!(:admin => true)
    target = User.generate!
    project = Project.find(5)
    role = Role.generate!(:permissions => [], :users_visibility => 'members_of_visible_projects')
    member = User.add_to_project(user, project, role)
    owner = User.add_to_project(target, project)
    paths = %W[/users/#{target.id}.json?include=memberships /users/#{target.id}.xml?include=groups,memberships]
    Rails.logger.silence do
      application = Doorkeeper::Application.create!(
        :name => 'Profile test', :redirect_uri => 'http://localhost/callback', :scopes => 'view_project view_members admin'
      )
      begin
        ['view_members', 'view_project', 'view_project view_members', 'admin'].each do |scope|
          token = Doorkeeper::AccessToken.create!(
            :application_id => application.id, :resource_owner_id => user.id, :scopes => scope, :expires_in => 7200
          )
          headers = {'Authorization' => "Bearer #{token.plaintext_token}"}
          case scope
          when 'view_members'
            assert_authenticated_denial(paths, headers, 404)
          when 'admin'
            assert_admin_profile_parity(paths, headers)
          else
            assert_authenticated_parity(paths, headers)
          end
          token.revoke
          assert_authenticated_denial(paths, headers, 401)
        end
      ensure
        Doorkeeper::AccessToken.where(:application_id => application.id).delete_all
        application.destroy!
      end
    end
  ensure
    https!(false)
    owner&.destroy!
    member&.destroy!
    role&.destroy!
    target&.destroy!
    user&.destroy!
  end

  test 'authenticated user queries match Rails filters, sorting and saved queries' do
    https!
    admin = User.generate!(:admin => true)
    admin.update_columns(:auth_source_id => 1, :twofa_scheme => 'totp')
    query = UserQuery.new(:name => 'Filtered directory', :user => admin)
    query.filters = {'admin' => {:operator => '=', :values => ['0']}}
    query.sort_criteria = [['auth_source.name', 'desc'], ['login', 'desc']]
    query.save!
    paths = %w[/users.json?login=%5Ejsm /users.xml?login=!jsmith /users.json?firstname=~John
               /users.xml?lastname=%24ith /users.json?mail=~somenet /users.xml?mail=!~somenet
               /users.json?mail=!* /users.xml?is_member_of_group=10 /users.json?is_member_of_group=!10
               /users.xml?is_member_of_group=* /users.json?is_member_of_group=!*
               /users.xml?auth_source_id=* /users.json?auth_source_id=!1 /users.json?twofa_scheme=totp
               /users.xml?status=!3 /users.json?admin=!1 /users.xml?sort=mail:desc,login
               /users.json?sort=auth_source.name:desc,login /users.xml?sort=twofa_scheme,login
               /users.json?created_on=%3C%3D2010-01-01 /users.xml?last_login_on=!*
               /users.json?created_on=w /users.xml?created_on=lw /users.json?created_on=l2w]
    paths += %W[/users.json?query_id=#{query.id} /users.xml?query_id=#{query.id}&sort=login
                /users.json?query_id=#{query.id}&name=jsmith /users.xml?query_id=#{query.id}&group_id=10]
    Rails.logger.silence do
      token = Token.create!(:user => admin, :action => 'api')
      headers = {'X-Redmine-API-Key' => token.value}
      assert_authenticated_parity(paths, headers)
      assert_authenticated_denial(%w[/users.json?query_id=999999 /users.xml?query_id=1], headers, 404)
      admin.update_columns(:language => 'fr', :last_login_on => Time.current.beginning_of_week(:sunday).noon)
      with_settings(:force_default_language_for_loggedin => '1', :default_language => 'en') do
        assert_authenticated_parity(%w[/users.xml?last_login_on=w /users.json?last_login_on=lw], headers)
      end
    end
  ensure
    https!(false)
    query&.destroy!
    admin&.destroy!
  end

  test 'authenticated structured user filters match Rails lists and overrides' do
    https!
    admin = User.generate!(:admin => true)
    token = Token.create!(:user => admin, :action => 'api')
    paths = %w[
      /users.json?set_filter=1&f[]=status&op[status]=%3D&v[status][]=1&v[status][]=3&limit=2&page=2
      /users.xml?fields[]=login&operators[login]=%3D&values[login][]=jsmith&values[login][]=admin
      /users.json?f[]=name&op[name]=~&v[name][]=jsmith&name=admin&nometa=1
      /users.xml?f[]=is_member_of_group&op[is_member_of_group]=!*&group_id=10
      /users.json?f[]=last_login_on&op[last_login_on]=!*&sort=login:desc
      /users.xml?f[]=created_on&op[created_on]=%3E%3C&v[created_on][]=2000-01-01&v[created_on][]=2020-01-01
      /users.json?f[]=admin&op[admin]=%3D&v[admin][]=0&f[]=status&op[status]=!&v[status][]=3
      /users.xml?f[]=&include=auth_source
    ]
    headers = {'X-Redmine-API-Key' => token.value}
    assert_authenticated_parity(paths, headers)
    admin.update_column(:admin, false)
    assert_authenticated_denial(paths, headers, 403)
  ensure
    https!(false)
    admin&.destroy!
  end

  test 'authenticated user query dates follow local boundaries in Rails' do
    https!
    admin = User.generate!(:admin => true)
    admin.pref.update!(:time_zone => 'Tokyo')
    admin.update_column(:created_on, Time.utc(2026, 12, 31, 15, 0, 0))
    token = Token.create!(:user => admin, :action => 'api')
    paths = %w[/users.json?created_on=2026-12-31 /users.xml?created_on=2027-01-01]
    assert_authenticated_parity(paths, 'X-Redmine-API-Key' => token.value)
  ensure
    https!(false)
    token&.destroy!
    admin&.destroy!
  end

  test 'native profiles match public user fields and membership grants' do
    assert_catalog_parity(
      %w[/users/1.json /users/2.xml /users/3.json /users/2.json?include=memberships
         /users/3.xml?include=memberships,groups,auth_source]
    )
    project = Project.find(5)
    original = project.attributes.slice('is_public', 'status')
    preference = UserPreference.find_by(:user_id => 8)
    project.update_columns(:is_public => true, :status => Project::STATUS_CLOSED)
    assert_catalog_parity(%w[/users/8.json?include=memberships /users/8.xml?include=memberships])
  ensure
    if original
      project.update_columns(original)
      UserPreference.where(:user_id => 8).delete_all unless preference
    end
  end

  test 'native profiles match avatar URLs for visible and hidden mail' do
    Redmine::Configuration.with('avatar_server_url' => 'https://avatars.example.test') do
      with_settings(:gravatar_enabled => '1', :gravatar_default => 'robohash') do
        assert_catalog_parity(%w[/users/2.json /users/2.xml /users/3.json /users/3.xml])
      end
    end
  end

  test 'native profiles respect anonymous visibility and login requirements' do
    role = Role.anonymous
    original = role.users_visibility
    role.update_column(:users_visibility, 'members_of_visible_projects')
    assert_catalog_parity(%w[/users/2.json?include=memberships /users/3.xml])
    paths = %w[/users.json /users/current.xml /users/1.json /users/5.json /users/6.xml /users/10.json /users/999999.xml]
    paths.zip(native_responses(paths)).each do |path, result|
      get path
      assert_includes [401, 404], response.status, path
      assert_equal response.status, result['status'], path
    end
  ensure
    role.update_column(:users_visibility, original) if original
  end

  test 'native search matches mixed event types, localized titles and pagination' do
    changes = [
      [Issue.find(1), :subject], [News.find(1), :title], [Document.find(1), :title],
      [Changeset.find(100), :comments], [WikiPage.find(1), :title], [Message.find(1), :subject],
      [Message.find(2), :subject], [Project.find(1), :name]
    ]
    originals = changes.map {|record, field| [record, field, record[field]]}
    changes.each do |record, field|
      record.update_column(field, field == :comments ? "NativeSearch\r\n\nDetails" : 'NativeSearch_日本')
    end
    get '/search.json?q=NativeSearch'
    assert_response :success
    assert_equal %w[changeset document issue message news project reply wiki-page],
                 response.parsed_body['results'].pluck('type').sort
    assert_catalog_parity(
      %w[/search.json?q=NativeSearch /search.xml?q=NativeSearch /search.json?q=NativeSearch&limit=3&page=2
         /search.xml?q=NativeSearch&limit=2&offset=50 /search.xml?q=NativeSearch&nometa=1
         /projects/ecookbook/search.json?q=NativeSearch /projects/1/search.xml?q=NativeSearch&scope=all
         /search.json?q=NativeSearch&issues=1&wiki_pages=1&projects=1]
    )
    assert_catalog_parity(%w[/search.json?q=NativeSearch /search.xml?q=NativeSearch], 'ja')
  ensure
    originals&.each {|record, field, value| record.update_column(field, value)}
  end

  test 'native browser welcome text and latest news match Rails for visitors and members' do
    with_settings(:welcome_text => 'Welcome to the team', :text_formatting => 'none') do
      visitor = native_responses(%w[/login /], :writes => [['GET', nil], ['GET', nil]]).last
      [false, true].each do |member|
        log_user('jsmith', 'jsmith') if member
        result = member ? browser_reads(['/']).first : visitor
        get '/'
        assert_response :success
        assert_equal 200, result['status']
        html = Nokogiri::HTML(result['welcome'])
        assert_equal css_select('#content .wiki').first.text.strip, html.at_css('#welcome').text.strip
        expected = css_select('#content .news p a[href^="/news/"]').map {|link| link.text.strip}
        assert_not_empty expected
        titles = html.css('.news article h3').map {|node| node.children.first.text.strip}
        assert_equal expected, titles
        assert_equal css_select('#content .news .summary').map(&:text), html.css('.news article p').map(&:text)
      end
    end
  end

  test 'native browser welcome robots matches Rails regardless of session or login policy' do
    %w[0 1].each do |required|
      with_settings(:login_required => required) do
        get '/robots.txt'
        assert_response :success
        result = browser_reads(['/robots.txt']).first
        assert_equal 200, result['status']
        assert_equal response.body, result['welcome']
      end
    end
  end

  test 'native browser search matches Rails global and project results for a local user' do
    log_user('jsmith', 'jsmith')
    paths = %w[/search?q=recipe /projects/ecookbook/search?q=recipe&issues=1
               /search?q=recipe&scope=my_projects&issues=1&open_issues=1]
    paths.zip(browser_reads(paths)).each do |path, result|
      get path
      assert_response :success
      assert_equal 200, result['status'], path
      expected = css_select('#search-results dt a').map {|link| link.text.strip}
      assert_not_empty expected, path
      html = Nokogiri::HTML(result['search_html'])
      assert_equal expected, html.css('#search-results article h3').map {|node| node.text.strip}, path
    end
  end

  test 'native browser autocomplete matches Rails issue and wiki suggestions' do
    log_user('jsmith', 'jsmith')
    paths = %w[/issues/auto_complete /issues/auto_complete?term=ReCiPe&project_id=ecookbook
               /issues/auto_complete?project_id=ecookbook&scope=all&q=%2313
               /issues/auto_complete?project_id=subproject1&scope=hierarchy&status=o&issue_id=13
               /wiki_pages/auto_complete?project_id=ecookbook /wiki_pages/auto_complete?project_id=1&q=wiki]
    paths.zip(browser_reads(paths)).each do |path, result|
      get path
      assert_response :success
      assert_equal 200, result['status'], path
      assert_equal response.parsed_body, result['suggestions'], path
    end
  end

  test 'native browser search opens Rails issue filters for full text and subject matches' do
    log_user('jsmith', 'jsmith')
    paths = %w[/search?q=recipe&issues=1 /projects/ecookbook/search?q=recipe&issues=1&titles_only=1
               /projects/ecookbook/search?q=recipe&issues=1&scope=subprojects&open_issues=1]
    targets = paths.zip(browser_reads(paths)).map do |path, result|
      get path
      assert_response :success
      rails = css_select('a.icon-list').find {|a| a['href'].include?('set_filter=1')}
      assert rails, path
      native = Nokogiri::HTML(result['search_html']).at_css('a[href*="set_filter=1"]')
      assert native, path
      assert_equal Rack::Utils.parse_nested_query(URI.parse(rails['href']).query),
                   Rack::Utils.parse_nested_query(URI.parse(native['href']).query), path
      rails['href']
    end
    targets.zip(browser_issue_pages(targets)).each do |path, native|
      get path
      assert_response :success
      expected = css_select('tr.issue').map {|row| row['id']}.sort
      assert_not_empty expected, path
      assert_equal expected, native.css('tr.ticket').map {|row| row['id']}.sort, path
    end
  end

  test 'native browser filter arrays match Rails issue and time entry selections' do
    log_user('jsmith', 'jsmith')
    paths = %w[
      /projects/1/issues?set_filter=1&f[]=tracker_id&op[tracker_id]=%3D&v[tracker_id][]=1&v[tracker_id][]=2
      /issues?set_filter=1&f[]=issue_id&op[issue_id]=%3E%3C&v[issue_id][]=1&v[issue_id][]=5
      /time_entries?set_filter=1&f[]=spent_on&op[spent_on]=%3E%3C&v[spent_on][]=2007-03-12&v[spent_on][]=2007-03-23
    ]
    paths.zip(browser_reads(paths)).each do |path, result|
      get path
      assert_response :success
      assert_equal 200, result['status'], path
      time = path.start_with?('/time_entries')
      native = Nokogiri::HTML(result.fetch(time ? 'time_html' : 'issue_html'))
      expected = response.parsed_body.css(time ? 'tr.time-entry' : 'tr.issue').pluck('id').sort
      assert_not_empty expected, path
      assert_equal expected, native.css(time ? 'tr.time-entry' : 'tr.ticket').pluck('id').sort, path
    end
  end

  test 'native issue navigation follows the Rails project query across pages' do
    with_settings :display_subprojects_issues => '0' do
      log_user('jsmith', 'jsmith')
      paths = %w[/issues/3 /issues/1]
      pages = browser_issue_pages(['/projects/1/issues?sort=id&status_id=open&per_page=2'] + paths)
      get '/projects/1/issues', :params => {:set_filter => '1', :sort => 'id:asc', :status_id => 'o', :per_page => '2'}
      assert_response :success
      paths.zip(pages.drop(1)).each do |path, native|
        get path
        assert_response :success
        rails = response.parsed_body
        %w[previous next].each do |direction|
          selector = ".next-prev-links .#{direction} a"
          links = lambda {|doc| doc.css(selector).map {|a| [a['href'], a['title'], a.text.strip]}}
          assert_equal links.call(rails), links.call(native), path
        end
        selector = '.next-prev-links .position a'
        assert_not_nil rails.at_css(selector), path
        assert_equal rails.at_css(selector).text, native.at_css(selector).text, path
      end
    end
  end

  test 'native saved searches round trip Rails filters and scoped results' do
    log_user('jsmith', 'jsmith')
    fields = IssueQuery.column_names
    state = ["SELECT #{fields.join(',')} FROM queries WHERE name='Stored recipe search'"]
    data = {'query[name]' => 'Stored recipe search', 'search_field' => 'any_searchable',
            'match_words' => 'any', 'project_scope' => 'current', 'q' => 'recipe absentword',
            'sort' => 'id:desc', 'status_id' => '*'}
    path = '/projects/1/queries'
    result = browser_form_changes([["#{path}/new", path, data]], state).first
    assert_equal 302, result['status']
    native = IssueQuery.instantiate(fields.zip(result.fetch('stored_state').first.fetch(0)).to_h)
    User.current = User.find(2)
    assert native.valid?, native.errors.full_messages.join(', ')
    assert_equal ['recipe absentword'], native.values_for('any_searchable')
    assert_equal '*~', native.operator_for('any_searchable')
    assert_equal '!*', native.operator_for('subproject_id')
    assert_not_empty native.issues
    saved = []
    [['*~', '!*'], ['~', '*'], ['!~', '*']].each do |operator, children|
      query = IssueQuery.new(:name => "Rails #{operator}", :project_id => 1, :user => User.current, :filters => {})
      query.add_filter('status_id', '*')
      query.add_filter('any_searchable', operator, [operator == '*~' ? 'recipe absentword' : 'recipe'])
      query.add_filter('subproject_id', children)
      query.save!
      saved << query
    end
    assert_equal native.issues.map(&:id).sort, saved.first.issues.map(&:id).sort
    pages = browser_issue_pages(saved.map {|q| "/projects/1/issues?query_id=#{q.id}"})
    saved.zip(pages).each do |query, page|
      assert_equal query.issues.map {|i| "issue-#{i.id}"}.sort, page.css('tr.ticket').pluck('id').sort
    end
  ensure
    saved&.each(&:destroy!)
  end

  test 'native search matches Rails tokenization, associations and project scope' do
    assert_catalog_parity(
      %w[/search.json /search.xml /search.json?q=3 /search.xml?q=abcxyz /search.json?q=recipe
         /search.xml?q=ecookbook /search.json?q=recipe&issues=1&open_issues=1
         /search.xml?q=ecookbook&titles_only=1 /search.json?q=recipe+document&all_words=
         /search.xml?q=%22test+document%22 /search.json?q=archive.zip&attachments=only
         /search.xml?q=project_file.zip&attachments=1 /search.json?q=logo.gif&attachments=only&titles_only=1
         /projects/1/search.xml?q=subproject&scope=subprojects /projects/ecookbook/search.json?q=recipe&issues=1
         /search.json?q=recipe&scope=my_projects /search.xml?q=recipe&scope=bookmarks]
    )
    paths = %w[/projects/2/search.json?q=recipe&scope=all /projects/999999/search.xml?q=recipe]
    paths.zip(native_responses(paths)).each do |path, result|
      get path
      assert_includes [401, 404], response.status, path
      assert_equal response.status, result['status'], path
    end
  end

  test 'native search counts reflect current journal and group visibility' do
    journal = Journal.find(1)
    original = journal.attributes.slice('notes', 'private_notes')
    journal.update_columns(:notes => 'UniqueSearchNote', :private_notes => false)
    paths = %w[/search.json?id=ecookbook&q=UniqueSearchNote /search.xml?id=1&q=UniqueSearchNote
               /projects/1/search.json?id=2&q=UniqueSearchNote /search.json?q=UniqueSearchNote&issues=1]
    assert_catalog_parity(paths)
    assert_equal 1, response.parsed_body['total_count']
    journal.update_column(:private_notes, true)
    assert_catalog_parity(paths)
    assert_equal 0, response.parsed_body['total_count']
    role = Role.generate!(:permissions => [:view_issues, :view_private_notes])
    member = Member.create!(:project => Project.find(1), :principal => Group.anonymous, :roles => [role])
    assert_catalog_parity(paths)
    assert_equal 1, response.parsed_body['total_count']
    role.update!(:permissions => [])
    assert_catalog_parity(paths)
    assert_equal 0, response.parsed_body['total_count']
  ensure
    member&.destroy!
    role&.destroy!
    journal.update_columns(original) if original
  end

  test 'authenticated search filters private projects, bookmarks and localized events before paging' do
    https!
    user = User.generate!(:language => 'ja')
    user.pref[:bookmarked_project_ids] = '2,3'
    user.pref.save!
    role = Role.generate!(:permissions => [:view_issues, :view_news, :view_documents, :view_wiki_pages,
                                           :view_messages, :view_changesets], :issues_visibility => 'default')
    member = User.add_to_project(user, Project.find(1), role)
    paths = %w[/search.xml /search.json?q=x /search.json?q=recipe /search.xml?q=ecookbook
               /search.json?q=project&scope=my_projects /search.xml?q=project&scope=bookmarks
               /search.json?q=project&limit=2&offset=1 /search.xml?q=project&limit=1&offset=999
               /projects/1/search.xml?q=subproject&scope=subprojects /projects/ecookbook/search.json?q=recipe
               /search.json?q=logo.gif&attachments=only /search.xml?q=project_file.zip&attachments=1
               /search.json?q=private&news=1]
    private_paths = %w[/projects/2/search.json?q=project /projects/onlinestore/search.xml?q=recipe&scope=all
                       /search.json?id=2&q=private&scope=bookmarks]
    Rails.logger.silence do
      token = Token.create!(:user => user, :action => 'api')
      headers = {'X-Redmine-API-Key' => token.value}
      assert_authenticated_parity(paths, headers)
      assert_authenticated_denial(private_paths, headers, 403)
      assert_authenticated_denial(%w[/projects/999999/search.json?q=recipe], headers, 404)
      private_member = User.add_to_project(user, Project.find(2), role)
      begin
        assert_authenticated_parity(paths + private_paths, headers)
        assert_includes response.parsed_body.fetch('results').pluck('type'), 'news'
        user.pref[:bookmarked_project_ids] = '2'
        user.pref.save!
        assert_authenticated_parity(%w[/search.json?q=private&news=1&scope=bookmarks], headers)
        assert_equal [3], response.parsed_body.fetch('results').pluck('id')
      ensure
        private_member.destroy!
      end
      assert_authenticated_parity(%w[/search.json?q=private&news=1&scope=bookmarks], headers)
      assert_equal 0, response.parsed_body.fetch('total_count')
      user.update_column(:admin, true)
      assert_authenticated_parity(paths + private_paths, headers)
      token.destroy!
      with_settings(:login_required => '1') {assert_authenticated_denial(paths.first(3), headers, 401)}
    end
  ensure
    https!(false)
    member&.destroy!
    user&.destroy!
    role&.destroy!
  end

  test 'authenticated search checks OAuth scopes, restricted fields and private notes by their author' do
    https!
    user = User.generate!
    role = Role.generate!(:permissions => [:view_issues, :view_private_notes], :issues_visibility => 'default')
    role.set_permission_trackers(:view_issues, [1])
    role.save!
    member = User.add_to_project(user, Project.find(1), role)
    issue = Issue.find(1)
    saved = issue.attributes.slice('is_private', 'assigned_to_id')
    issue.update_columns(:is_private => true, :assigned_to_id => user.id)
    journal = Journal.generate!(:journalized => issue, :user => user, :notes => 'AuthorSearchNote', :private_notes => true)
    field = IssueCustomField.generate!(:searchable => true)
    field.roles << role
    field.update_column(:visible, false)
    CustomValue.create!(:customized => issue, :custom_field => field, :value => 'RoleSearchField')
    paths = %w[/search.json?q=recipe /search.xml?q=ingredients&issues=1 /search.json?q=ecookbook&projects=1
               /projects/1/search.xml?q=recipe&news=1 /search.json?q=RoleSearchField&issues=1
               /search.json?q=AuthorSearchNote&issues=1]
    full = 'search_project view_project view_issues view_private_notes'
    Rails.logger.silence do
      application = Doorkeeper::Application.create!(
        :name => 'Search Test', :redirect_uri => 'http://localhost/callback', :scopes => full
      )
      begin
        ['view_issues', 'search_project view_project', 'search_project view_issues', full].each do |scope|
          token = Doorkeeper::AccessToken.create!(
            :application_id => application.id, :resource_owner_id => user.id, :scopes => scope, :expires_in => 7200
          )
          headers = {'Authorization' => "Bearer #{token.plaintext_token}"}
          if scope == 'view_issues'
            assert_authenticated_denial(paths + %w[/search.xml], headers, 403)
          else
            assert_authenticated_parity(paths, headers)
            assert_equal(scope == full ? 1 : 0, response.parsed_body.fetch('total_count'))
            if scope == full
              assert_authenticated_parity([paths[-2]], headers)
              assert_equal [1], response.parsed_body.fetch('results').pluck('id')
              field.roles.clear
              assert_authenticated_parity([paths[-2]], headers)
              assert_equal 0, response.parsed_body.fetch('total_count')
              issue.update_column(:assigned_to_id, nil)
              assert_authenticated_parity([paths.last], headers)
              assert_equal 0, response.parsed_body.fetch('total_count')
            end
          end
          token.revoke
          assert_authenticated_denial(paths.first(2), headers, 401)
        end
      ensure
        Doorkeeper::AccessToken.where(:application_id => application.id).delete_all
        application.destroy!
      end
    end
  ensure
    https!(false)
    issue.update_columns(saved) if saved
    journal&.destroy!
    field&.destroy!
    member&.destroy!
    user&.destroy!
    role&.destroy!
  end

  test 'authenticated project reads match inherited roles and principal changes' do
    user = User.generate!
    group = Group.generate!
    group.users << user
    project = Project.find(5)
    saved = project.attributes.slice('status', 'default_assigned_to_id')
    role = Role.generate!(:permissions => [:view_issues])
    role.set_permission_trackers(:view_issues, [1])
    role.save!
    field = ProjectCustomField.find(3)
    visible = field.visible
    field.update_column(:visible, false)
    field.roles << role
    override = User.add_to_project(Group.non_member, Project.find(1), role)
    includes = 'trackers,issue_categories,time_entry_activities,enabled_modules,issue_custom_fields'
    paths = %W[/projects.json /projects.xml?limit=2&page=2 /projects.json?is_public=0
               /projects.xml?id=1%7C5 /projects.json?id=!1%7C3 /projects.xml?is_public=!0
               /projects/6.xml /projects/ecookbook.json?include=#{includes}]
    Rails.logger.silence do
      token = Token.create!(:user => user, :action => 'api')
      headers = {'X-Redmine-API-Key' => token.value}
      assert_authenticated_parity(paths, headers)
      token.update_column(:updated_on, 2.minutes.ago)
      start = Time.current
      assert_authenticated_denial(%w[/projects/5.json /projects/private-child.xml], headers, 403)
      assert_operator token.reload.updated_on, :>=, start.change(:usec => 0)
      assert_authenticated_denial(%w[/projects/999999.xml], headers, 404)
      membership = User.add_to_project(group, project, role)
      assert Member.where(:user_id => user.id, :project_id => project.id).exists?
      project.update_columns(:default_assigned_to_id => user.id)
      with_settings(:login_required => '1') do
        assert_authenticated_parity(paths + %W[/projects/5.json?include=#{includes} /projects/private-child.xml], headers)
      end
      project.update_columns(:status => 5)
      assert_authenticated_parity(%w[/projects.json?status=5 /projects.xml?status=1%7C5 /projects/5.xml], headers)
      membership.destroy!
      assert_authenticated_denial(%w[/projects/5.xml], headers, 403)
      user.update_column(:admin, true)
      assert_authenticated_parity(paths + %W[/projects/5.xml /projects/2.json?include=#{includes}], headers)
      project.update_columns(:status => 9)
      assert_authenticated_denial(%w[/projects/5.json], headers, 403)
      token.destroy!
      assert_authenticated_parity(%w[/projects.json /projects/1.xml], headers)
      assert_authenticated_denial(%w[/projects/2.json], headers, 401)
      with_settings(:login_required => '1') do
        assert_authenticated_denial(%w[/projects.json /projects/1.xml], headers, 401)
      end
    end
  ensure
    project.update_columns(saved) if saved
    override&.destroy!
    group&.destroy!
    user&.destroy!
    field.roles.delete(role) if field && role
    field.update_column(:visible, visible) if field
    role&.destroy!
  end

  test 'authenticated project reads match OAuth visibility and module scopes' do
    user = User.generate!
    member = User.add_to_project(user, Project.find(2))
    includes = 'trackers,issue_categories,time_entry_activities,enabled_modules,issue_custom_fields'
    Rails.logger.silence do
      application = Doorkeeper::Application.create!(
        :name => 'Project Test', :redirect_uri => 'http://localhost/callback',
        :scopes => 'view_project view_issues view_time_entries admin'
      )
      begin
        ['view_issues', 'view_project', 'view_project view_issues view_time_entries', 'admin'].each do |scope|
          user.update_column(:admin, true) if scope == 'admin'
          token = Doorkeeper::AccessToken.create!(
            :application_id => application.id, :resource_owner_id => user.id, :scopes => scope, :expires_in => 7200
          )
          headers = {'Authorization' => "Bearer #{token.plaintext_token}"}
          assert_authenticated_parity(%W[/projects.json?include=#{includes} /projects.xml?offset=1&limit=2], headers)
          details = %W[/projects/1.xml?include=#{includes} /projects/onlinestore.json?include=#{includes}]
          if scope == 'view_issues'
            assert_authenticated_denial(details, headers, 403)
          else
            assert_authenticated_parity(details, headers)
          end
          token.revoke
          assert_authenticated_denial(%w[/projects.xml /projects/2.json], headers, 401)
        end
      ensure
        Doorkeeper::AccessToken.where(:application_id => application.id).delete_all
        application.destroy!
      end
    end
  ensure
    member&.destroy!
    user&.destroy!
  end

  test 'native project filter arrays match Rails scopes, ordering and paging' do
    project = Project.find(1)
    original = project.attributes.slice('status', 'created_on')
    project.update_columns(:status => 5, :created_on => Time.zone.local(2019, 3, 2, 12))
    paths = %w[
      /projects.json?set_filter=1 /projects.xml?f[]=
      /projects.json?fields[]=status&operators[status]=%3D&values[status][]=1&values[status][]=5
      /projects.xml?f[]=status&op[status]=!&v[status][]=1&include=trackers
      /projects.json?f[]=parent_id&op[parent_id]=!&v[parent_id][]=1&limit=2
      /projects.xml?f[]=parent_id&op[parent_id]=%3D&v[parent_id][]=1
      /projects.json?f[]=name&op[name]=~&v[name][]=cook&nometa=1
      /projects.xml?f[]=created_on&op[created_on]=%3E%3C&v[created_on][]=2019-03-01&v[created_on][]=2019-03-02
      /projects.json?f[]=id&op[id]=%3D&v[id][]=1&v[id][]=3&limit=1&page=2&sort=identifier
      /projects.xml?f[]=is_public&op[is_public]=%3D&v[is_public][]=1&f[]=status&op[status]=!&v[status][]=5
    ]
    assert_catalog_parity(paths)
  ensure
    project&.update_columns(original)
  end

  test 'native projects match Rails tree order, pagination, identifiers and includes' do
    paths = %w[
      /projects.json /projects.xml /projects/1.json /projects/ecookbook.xml
      /projects/3.json /projects/subproject1.xml /projects/project6.json /projects/6.xml
      /projects.json?limit=2&page=2 /projects.xml?offset=2&limit=1
      /projects.json?nometa=1&sort=name:desc /projects.xml?nometa=1&limit=1000
      /projects.xml?offset=999 /projects.json?offset=-1&limit=0
    ]
    includes = 'trackers,issue_categories,time_entry_activities,enabled_modules,issue_custom_fields'
    %w[/projects.json /projects.xml /projects/1.xml /projects/ecookbook.json].each do |path|
      paths << "#{path}?include=#{includes}"
    end
    assert_catalog_parity(paths)
  end

  test 'project status, defaults and anonymous permissions match Rails' do
    project = Project.find(1)
    original = project.attributes.slice('status', 'default_version_id', 'default_assigned_to_id')
    project.update_columns(:status => 5, :default_version_id => project.versions.first.id,
                           :default_assigned_to_id => User.find(2).id)
    paths = %w[
      /projects.json /projects.xml?status=5 /projects.json?status=* /projects/1.json /projects/ecookbook.xml
      /projects.xml?status=1%7C5 /projects.json?status=!1 /projects.json?status=%3D5
    ]
    assert_catalog_parity(paths)
    project.update_columns(:status => 9)
    %w[/projects/1.json /projects/onlinestore.xml /projects/999999.json].each do |path|
      get path
      assert_equal response.status, native_responses([path]).first['status'], path
    end
  ensure
    project.update_columns(original) if original
  end

  test 'project fields and includes respect role grants' do
    project = Project.find(1)
    field = ProjectCustomField.find(3)
    original_visible = field.visible
    field.update_column(:visible, false)
    role = Role.generate!(:permissions => [])
    field.roles << role
    member = Member.create!(:project => project, :principal => Group.anonymous, :roles => [role])
    paths = %w[/projects/1.json?include=trackers,issue_categories,time_entry_activities,enabled_modules
               /projects/1.xml?include=issue_custom_fields /projects/subproject1.json]
    assert_catalog_parity(paths)
    get paths.first
    entry = response.parsed_body.fetch('project')
    assert_not entry.key?('trackers')
    assert_not entry.key?('time_entry_activities')
    assert_equal 'Stable', entry.fetch('custom_fields').first.fetch('value')
  ensure
    member&.destroy!
    field.roles.delete(role) if field && role
    field.update_column(:visible, original_visible) if field
    role&.destroy!
  end

  test 'native category and wiki reads match the Rails API' do
    paths = %w[
      /projects/1/issue_categories.json /projects/ecookbook/issue_categories.xml
      /projects/ecookbook/issue_categories.json?nometa=1 /projects/1/issue_categories.xml?nometa=1
      /issue_categories/1.json /issue_categories/1.xml /issue_categories/2.xml
      /projects/ecookbook/wiki/index.xml /projects/1/wiki/index.json
    ]
    assert_catalog_parity(paths)
    %w[/projects/2/issue_categories.json /issue_categories/3.xml /issue_categories/999999.json
       /projects/999999/wiki/index.xml /projects/2/wiki/index.json].each do |path|
      get path
      assert_includes [401, 403, 404], response.status
      assert_equal response.status, native_responses([path]).first['status'], path
    end
  end

  test 'native wiki pages match Rails for normalized titles, attachments and explicit versions' do
    paths = %w[
      /projects/ecookbook/wiki.xml /projects/1/wiki.json
      /projects/1/wiki/CookBook%20documentation.xml /projects/1/wiki/cookbook_DOCUMENTATION.json
      /projects/1/wiki/Another_page.json /projects/1/wiki/Page_with_an_inline_image.xml?include=attachments
      /projects/1/wiki/Page_with_an_inline_image.json?include=attachments
      /projects/1/wiki/CookBook_documentation/2.xml /projects/1/wiki/CookBook_documentation/3.json
      /projects/1/wiki.json?version=2 /projects/1/wiki/CookBook_documentation.xml?version=2
    ]
    paths << "/projects/1/wiki/#{ERB::Util.url_encode(WikiPage.find(10).title)}.json"
    assert_catalog_parity(paths)
    %w[/projects/1/wiki/Missing.json /projects/1/wiki/CookBook_documentation/99.xml
       /projects/2/wiki.json /projects/999999/wiki.xml].each do |path|
      get path
      assert_includes [401, 403, 404], response.status
      assert_equal response.status, native_responses([path]).first['status'], path
    end
  end

  test 'native wiki reads preserve compressed text and optional authors' do
    revision = WikiContentVersion.find(2)
    saved = revision.attributes.slice('data', 'compression', 'author_id')
    revision.update_columns(:data => Zlib::Deflate.deflate("Wiki & <revision>\n"), :compression => 'gzip', :author_id => nil)
    assert_catalog_parity(%w[/projects/1/wiki/CookBook_documentation/2.json /projects/1/wiki.xml?version=2])
    revision.update_column(:author_id, User.anonymous.id)
    assert_catalog_parity(%w[/projects/1/wiki.json?version=2], 'ja')
  ensure
    revision.update_columns(saved) if saved
  end

  test 'native wiki redirects match Rails path and query version handling' do
    redirect = WikiRedirect.create!(:wiki_id => 1, :title => 'Old_title', :redirects_to => 'Another_page')
    paths = %w[/projects/1/wiki/Old_title.json /projects/1/wiki/Old_title/2.xml /projects/1/wiki/Old_title.xml?version=2]
    paths.zip(native_responses(paths)).each do |path, result|
      get path
      assert_response :redirect
      assert_equal response.status, result['status']
      assert_equal response.location, result['headers']['location']
    end
  ensure
    redirect&.destroy!
  end

  test 'native wiki collapse matches Rails labels and block text' do
    token = Token.create!(:user => User.find(2), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    path = '/projects/ecookbook/wiki/Another_page'
    content = WikiPage.find(2).content
    previous = content.text
    content.update_column(:text, <<~TEXT)
      {{collapse
      First
      }}

      {{collapse(Notes)
      Second
      }}

      {{collapse("More, please", Less)
      Third
      }}
    TEXT
    log_user('jsmith', 'jsmith')
    with_settings(:text_formatting => 'none') do
      get path
      assert_response :success
      expected = css_select('.wiki.wiki-page').first
      result = native_responses([path], :auth_headers => headers).first
      assert_equal 200, result['status']
      actual = Nokogiri::HTML(result['wiki_html']).at_css('article')
      assert_equal 3, actual.css('details:not([open])').size
      labels = expected.css('a.collapsible').map {|link| link.text.strip}
      assert_equal ['Show', 'Hide', 'Notes', 'Notes', 'More, please', 'Less'], labels
      assert_equal labels, actual.css('summary span').map(&:text)
      bodies = expected.css('.collapsed-text').map {|block| block.text.strip}
      assert_equal %w(First Second Third), bodies
      assert_equal bodies, actual.css('.collapsed-text').map {|block| block.text.strip}
    end
  ensure
    content.update_column(:text, previous) if content && previous
    token&.destroy!
  end

  test 'native wiki includes match Rails for nested calls, repeated pages and cycles' do
    token = Token.create!(:user => User.find(2), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    path = '/projects/ecookbook/wiki/Another_page'
    contents = WikiContent.where(:page_id => [2, 5, 6]).index_by(&:page_id)
    previous = contents.transform_values(&:text)
    contents.fetch(2).update_column(:text, <<~TEXT)
      {{include(Child 1)}}

      {{include(ecookbook:Child_1)}}

      {{include(Absent)}}

      !{{include(Child 2)}}
    TEXT
    contents.fetch(5).update_column(:text, "First fragment\n\n{{include(Child 2)}}")
    contents.fetch(6).update_column(:text, "Second fragment\n\n{{include(Child 1)}}")
    log_user('jsmith', 'jsmith')
    with_settings(:text_formatting => 'none') do
      get path
      assert_response :success
      fragments = lambda do |page|
        page.text.scan(/First fragment|Second fragment|Circular inclusion detected|Page not found|\{\{include\(Child 2\)\}\}/)
      end
      expected = fragments.call(css_select('.wiki.wiki-page').first)
      assert_equal 8, expected.size
      assert_equal 2, expected.count('Circular inclusion detected')
      result = native_responses([path], :auth_headers => headers).first
      assert_equal 200, result['status']
      assert_equal expected, fragments.call(Nokogiri::HTML(result['wiki_html']).at_css('article'))
    end
  ensure
    previous&.each {|id, text| contents.fetch(id).update_column(:text, text)}
    token&.destroy!
  end

  test 'native query editor writes Rails issue query filters, sort, columns and role associations' do
    token = Token.create!(:user => User.find(2), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    log_user('jsmith', 'jsmith')
    path = '/projects/ecookbook/queries'
    name = 'Recipe issues'
    columns = %w(subject priority author)
    fields = %w(type project_id user_id name description visibility filters column_names sort_criteria group_by)
    data = {'query[name]' => name, 'query[description]' => 'A & B', 'query[visibility]' => '1',
            'query[role_ids][]' => %w(1 2), 'tracker_id' => '1', 'status_id' => 'open',
            'q' => 'recipes', 'c[]' => columns, 'sort' => 'id:desc', 'group_by' => 'priority'}
    state = ["SELECT #{fields.join(',')} FROM queries WHERE name='Recipe issues'",
             "SELECT role_id FROM queries_roles WHERE query_id=(SELECT id FROM queries WHERE name='Recipe issues') ORDER BY role_id"]
    result = native_responses([path], :auth_headers => headers, :writes => [['POST', data]], :stored_state => state).first
    assert_equal 302, result['status']
    browser = browser_form_changes([["#{path}/new", '/projects/1/queries', data]], state).first
    assert_equal 302, browser['status']
    assert_equal result.fetch('stored_state'), browser.fetch('stored_state')
    stored, assignments = result['stored_state']
    assert_equal 1, stored.size
    native = IssueQuery.instantiate(fields.zip(stored.first).to_h)
    native.association(:roles).target = Role.where(:id => assignments.flatten).to_a
    assert native.valid?, native.errors.full_messages.join(', ')
    post path, :params => {
      :f => %w(status_id tracker_id subject), :op => {'status_id' => 'o', 'tracker_id' => '=', 'subject' => '~'},
      :v => {'status_id' => [''], 'tracker_id' => ['1'], 'subject' => ['recipes']},
      :query => {:name => name, :description => 'A & B', :visibility => '1', :role_ids => %w(1 2)},
      :sort => 'id:desc', :group_by => 'priority', :c => columns
    }
    assert_response :redirect
    saved = IssueQuery.find_by!(:name => name)
    assert_equal saved.role_ids.sort, assignments.flatten
    assert_equal saved.attributes.slice(*fields), native.attributes.slice(*fields)
    assert_not_empty saved.issues
    assert_equal saved.issues.map(&:id), native.issues.map(&:id)
    page = native_responses(["/projects/1/issues?query_id=#{saved.id}"], :auth_headers => headers).first
    assert_equal 200, page['status']
    assert_equal saved.issues.map {|issue| "issue-#{issue.id}"}, Nokogiri::HTML(page['issue_html']).css('tr.ticket').pluck('id')
  ensure
    saved&.destroy!
    token&.destroy!
  end

  test 'native issue PDF snapshot matches Rails fields, family, relations and journal order' do
    user = User.find(2)
    token = Token.create!(:user => user, :action => 'api')
    log_user('jsmith', 'jsmith')
    child = Issue.generate!(:project_id => 1, :author_id => user.id, :tracker_id => 1,
                            :subject => 'Report child', :parent_issue_id => 1)
    issues = [Issue.find(1), Issue.find(3), child.reload]
    paths = issues.map {|issue| "/issues/#{issue.id}.pdf"}
    results = native_responses(paths, :auth_headers => {'X-Redmine-API-Key' => token.value})
    issues.zip(paths, results).each do |issue, path, result|
      get path
      assert_response :success
      assert response.body.start_with?('%PDF')
      assert_equal 200, result['status'], path
      filename = "#{issue.project.identifier}-#{issue.id}.pdf"
      assert_include filename, response.headers['Content-Disposition']
      assert_include filename, result['headers']['content-disposition']
      report = result.fetch('issue_report')
      assert_equal issue.subject, report['subject']
      assert_equal issue.status.name, report['attributes'].to_h['Status']
      assert_equal issue.ancestors.visible(user).map(&:id), report['parents'].pluck('id')
      assert_equal issue.descendants.visible(user).sort_by(&:lft).map(&:id), report['children'].pluck('id')
      peers = issue.relations.map {|r| r.other_issue(issue)}.select {|peer| peer.visible?(user)}
      assert_equal peers.map(&:id).sort, report['related'].pluck('id').sort
      journals = issue.visible_journals_with_index(user)
      journals.reverse! if user.wants_comments_in_reverse_order?
      assert_equal journals.map(&:indice), report['journals'].pluck('index')
      assert_equal issue.attachments.map(&:filename).sort, report['attachments'].pluck('filename').sort
    end
  ensure
    token&.destroy!
  end

  test 'native public browser news matches Rails lists and article comments' do
    paths = %w[/news /projects/ecookbook/news /news/1]
    with_settings :text_formatting => 'none', :login_required => '0' do
      guests = native_responses(
        ['/login'] + paths, :writes => Array.new(paths.size + 1) {['GET', nil]}
      ).drop(1)
      paths.zip(guests).each do |path, result|
        get path
        assert_response :success
        assert_equal 200, result['status'], path
        html = Nokogiri::HTML(result.fetch('content_html'))
        assert_empty html.css('form')
        if path == '/news/1'
          assert_equal News.find(1).title, html.at_css('h1').text
          assert_equal css_select('.news .wiki').first.text.strip, html.at_css('.wiki').text.strip
          assert_equal css_select('.journal-content').map {|item| item.text.strip},
                       html.css('article .wiki').map {|item| item.text.strip}
        else
          links = css_select('#news-list h3 a[href^="/news/"]')
          assert_not_empty links
          assert_equal links.map {|a| [a['href'], a.text]}, html.css('article h2 a').map {|a| [a['href'], a.text]}
        end
      end
    end
  end

  test 'native news draft preview matches Rails text without updating the article' do
    log_user('admin', 'admin')
    token = Token.create!(:user => User.find(1), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    draft = 'Draft & details'
    with_settings :text_formatting => 'none' do
      get '/news/preview', :params => {:project_id => 1, :id => 1, :text => draft}
      assert_response :success
      paths = ['/news/1/edit', '/news/preview?project_id=1&id=1']
      pages = native_responses(
        paths, :auth_headers => headers, :writes => [['GET', nil], ['POST', {'text' => draft}]],
        :stored_state => ['SELECT description FROM news WHERE id=1']
      )
      assert_equal [200, 200], pages.pluck('status')
      assert_equal Nokogiri::HTML.fragment(response.body).text.strip,
                   Nokogiri::HTML(pages.last.fetch('content_html')).at_css('.wiki').text.strip
      assert_equal pages.first.fetch('stored_state'), pages.last.fetch('stored_state')
    end
  ensure
    token&.destroy!
    User.current = nil
  end

  test 'native news atom matches Rails for public and authenticated feeds' do
    token = Token.create!(:user => User.find(2), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    paths = %w[/news.atom /projects/ecookbook/news.atom /news.atom?page=2]
    with_settings :text_formatting => 'none', :feeds_limit => '2' do
      guests = native_responses(
        ['/login'] + paths, :writes => Array.new(paths.size + 1) {['GET', nil]}
      ).drop(1)
      [false, true].each do |member|
        log_user('jsmith', 'jsmith') if member
        pages = member ? browser_reads(paths) : guests
        api = native_responses(paths, :auth_headers => headers) if member
        paths.zip(pages).each_with_index do |(path, result), index|
          assert_equal 200, result['status'], path
          get path
          assert_response :success
          bodies = [response.body, result.fetch('news_atom')]
          bodies << api[index].fetch('news_atom') if member
          feeds = bodies.map {|body| Nokogiri::XML(body) {|config| config.strict.nonet}.remove_namespaces!}
          expected = feeds.shift
          entries = lambda do |feed|
            feed.xpath('/feed/entry').map do |entry|
              [entry.at_xpath('title').text, entry.at_xpath('author/name').text,
               member && entry.at_xpath('author/email')&.text,
               Time.iso8601(entry.at_xpath('updated').text).utc, URI.parse(entry.at_xpath('id').text).request_uri,
               URI.parse(entry.at_xpath('link/@href').text).request_uri]
            end
          end
          assert_not_empty entries.call(expected) unless path.include?('page=2')
          feeds.each do |feed|
            assert_equal expected.at_xpath('/feed/title').text, feed.at_xpath('/feed/title').text
            assert_equal entries.call(expected), entries.call(feed), path
          end
        end
      end
    end
  ensure
    token&.destroy!
  end

  test 'native issue atom matches Rails list, changes and individual history events' do
    token = Token.create!(:user => User.find(2), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    log_user('jsmith', 'jsmith')
    # Rails leaves ties unordered. Give each fixture a distinct timestamp for the ordering comparison.
    Journal.find_each {|journal| journal.update_column(:created_on, journal.created_on + journal.id.seconds)}
    paths = %w[/issues.atom /projects/ecookbook/issues.atom /issues/changes.atom
               /issues/changes.atom?project_id=ecookbook /issues/1.atom]
    with_settings :text_formatting => '', :feeds_limit => '5' do
      paths.zip(native_responses(paths, :auth_headers => headers)).each do |path, result|
        assert_equal 200, result['status'], path
        get path
        assert_response :success
        feeds = [response.body, result.fetch('issue_atom')].map {|body| Nokogiri::XML(body).remove_namespaces!}
        unless path == '/issues/1.atom'
          assert_equal feeds.first.at_xpath('/feed/title').text, feeds.last.at_xpath('/feed/title').text, path
        end
        entries = feeds.map do |feed|
          feed.xpath('/feed/entry').map do |entry|
            [entry.at_xpath('title').text, entry.at_xpath('author/name').text, entry.at_xpath('author/email')&.text,
             Time.iso8601(entry.at_xpath('updated').text).utc, URI.parse(entry.at_xpath('id').text).request_uri,
             URI.parse(entry.at_xpath('link/@href').text).request_uri]
          end
        end
        assert_not_empty entries.first
        assert_equal entries.first, entries.last, path
      end
    end
  ensure
    token&.destroy!
  end

  test 'native time atom matches Rails event titles, author, timestamps and links' do
    token = Token.create!(:user => User.find(2), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    log_user('jsmith', 'jsmith')
    paths = %w[/time_entries.atom /projects/ecookbook/time_entries.atom /time_entries.atom?issue_id=1]
    with_settings :text_formatting => '', :feeds_limit => '15' do
      results = native_responses(paths, :auth_headers => headers)
      paths.zip(results).each do |path, result|
        assert_equal 200, result['status'], path
        get path
        assert_response :success
        feeds = [response.body, result.fetch('time_html')].map {|body| Nokogiri::XML(body).remove_namespaces!}
        assert_equal feeds.first.at_xpath('/feed/title').text, feeds.last.at_xpath('/feed/title').text
        entries = feeds.map do |feed|
          feed.xpath('/feed/entry').map do |entry|
            [entry.at_xpath('title').text, entry.at_xpath('author/name').text, entry.at_xpath('author/email')&.text,
             Time.iso8601(entry.at_xpath('updated').text).utc, URI.parse(entry.at_xpath('id').text).request_uri,
             Nokogiri::HTML.fragment(entry.at_xpath('content').text).text.strip]
          end
        end
        assert_not_empty entries.first
        assert_equal entries.first, entries.last, path
      end
    end
  ensure
    token&.destroy!
  end

  def user_deletion_state
    sql = [
      'SELECT id,status FROM users ORDER BY id',
      'SELECT id,author_id,assigned_to_id,lock_version FROM issues ORDER BY id',
      'SELECT id,user_id,updated_by_id FROM journals ORDER BY id',
      "SELECT id,old_value,value FROM journal_details WHERE property='attr' AND prop_key='assigned_to_id' ORDER BY id",
      'SELECT id,user_id,author_id FROM time_entries ORDER BY id',
      'SELECT id,default_assigned_to_id FROM projects ORDER BY id',
      'SELECT id,assigned_to_id FROM issue_categories ORDER BY id',
      'SELECT id,member_id,inherited_from FROM member_roles ORDER BY id',
      'SELECT group_id,user_id FROM groups_users ORDER BY 1,2',
      'SELECT query_id,role_id FROM queries_roles ORDER BY 1,2',
      'SELECT project_id,webhook_id FROM projects_webhooks ORDER BY 1,2',
      'SELECT id,customized_type,customized_id,custom_field_id FROM custom_values ORDER BY id',
      'SELECT id,resource_owner_id FROM oauth_access_grants ORDER BY id',
      'SELECT id,resource_owner_id FROM oauth_access_tokens ORDER BY id',
      'SELECT id,actor_id FROM project_sprint_events ORDER BY id'
    ]
    %w[attachments comments messages news wiki_contents wiki_content_versions].each do |table|
      sql << "SELECT id,author_id FROM #{table} ORDER BY id"
    end
    %w[changesets email_addresses members queries reactions tokens user_preferences watchers webhooks].each do |table|
      sql << "SELECT id,user_id FROM #{table} ORDER BY id"
    end
    sql
  end

  test 'native user bulk actions preserve the acting administrator and match Rails callbacks' do
    log_user('admin', 'admin')
    token = Token.create!(:user => User.find(1), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    ids = [1, 2, 8, 10]
    sql = user_deletion_state
    paths = %w[/users/bulk_lock /users/bulk_unlock /users/bulk_destroy /users/bulk_destroy]
    writes = %w[POST POST DELETE DELETE].map {|method| [method, {'ids[]' => ids}]}
    writes.last.last['confirm'] = 'Yes'
    native = native_responses(paths, :auth_headers => headers, :writes => writes, :stored_state => sql)
    assert_equal [302, 302, 200, 302], native.pluck('status')
    User.transaction do
      paths.zip(native, writes).each do |path, result, (method, fields)|
        process method.downcase.to_sym, path, :params => fields.except('ids[]').merge(:ids => ids)
        assert_equal response.status, result['status'], path
        sql.zip(result['stored_state']).each do |statement, rows|
          assert_equal User.connection.select_rows(statement), rows, "#{path} #{statement}"
        end
      end
      raise ActiveRecord::Rollback
    end
  ensure
    token&.destroy!
    User.current = nil
  end

  test 'native user deletion matches Rails ownership, access, group and lock effects' do
    token = Token.create!(:user => User.find(1), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    sessions = %w[session recovery autologin].map {|action| Token.create!(:user => User.find(8), :action => action)}
    sql = user_deletion_state
    paths = %w[/users/8.xml?lock=1 /users/2.json /users/8.xml /users/2.xml /users/10.json]
    native = native_responses(paths, :auth_headers => headers, :writes => paths.map {['DELETE', nil]}, :stored_state => sql)
    assert_equal [204, 204, 204, 404, 404], native.pluck('status')
    User.transaction do
      paths.zip(native).each do |path, result|
        delete path, :headers => headers
        assert_equal response.status, result['status'], path
        sql.zip(result['stored_state']).each do |statement, rows|
          assert_equal User.connection.select_rows(statement), rows, "#{path} #{statement}"
        end
      end
      raise ActiveRecord::Rollback
    end
  ensure
    sessions&.each(&:destroy!)
    token&.destroy!
    User.current = nil
  end

  test 'native user editor matches Rails accounts, preferences, custom values and group roles' do
    log_user('admin', 'admin')
    token = Token.create!(:user => User.find(1), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    sql = [
      'SELECT u.login,u.firstname,u.lastname,e.address,u.language,u.status,u.mail_notification,' \
      'p.hide_mail,p.time_zone,length(u.hashed_password)>0 FROM users u ' \
      'JOIN email_addresses e ON e.user_id=u.id AND e.is_default=1 LEFT JOIN user_preferences p ON p.user_id=u.id ' \
      "WHERE u.login='formuser' OR u.id=2 ORDER BY u.id",
      'SELECT group_id FROM groups_users WHERE user_id=2 ORDER BY group_id',
      'SELECT m.project_id,m.mail_notification,r.role_id,r.inherited_from FROM members m ' \
      'JOIN member_roles r ON r.member_id=m.id WHERE m.user_id=2 ORDER BY 1,2,3,4',
      "SELECT u.login,c.value FROM custom_values c JOIN users u ON c.customized_id=u.id AND c.customized_type='Principal' " \
      "WHERE (u.id=2 OR u.login='formuser') AND c.custom_field_id=4 ORDER BY u.login",
      'SELECT others FROM user_preferences WHERE user_id=2'
    ]
    create = {'user[login]' => 'formuser', 'user[firstname]' => 'Form', 'user[lastname]' => 'Example',
              'user[mail]' => 'formuser@example.test', 'user[language]' => 'ja', 'user[generate_password]' => '1',
              'user[custom_field_values][4]' => '123', 'pref[hide_mail]' => '0', 'pref[time_zone]' => 'Tokyo'}
    update = {'user[lastname]' => 'Updated', 'user[group_ids][]' => %w[10 11], 'user[mail_notification]' => 'selected',
              'user[notified_project_ids][]' => ['2'], 'user[custom_field_values][4]' => '456',
              'pref[comments_sorting]' => 'desc', 'pref[auto_watch_on][]' => ['issue_assigned_to_me'],
              'pref[recently_used_projects]' => '7', 'pref[no_self_notified]' => '1'}
    paths = %w[/users/new /users /users/2/edit /users/2]
    writes = [['GET', nil], ['POST', create], ['GET', nil], ['PUT', update]]
    native = native_responses(paths, :auth_headers => headers, :writes => writes, :stored_state => sql)
    assert_equal [200, 302, 200, 302], native.pluck('status')
    User.transaction do
      paths.zip(writes, native).each do |path, (method, params), result|
        process method.downcase.to_sym, path, :params => params && Rack::Utils.parse_nested_query(URI.encode_www_form(params))
        assert_equal response.status, result['status'], path
        next unless params

        assert_equal URI.parse(response.location).path, result['headers']['location']
        sql.zip(result['stored_state']).each do |statement, rows|
          if statement == sql.last
            native_preferences = UserPreference.type_for_attribute('others').deserialize(rows.first.first)
            assert_equal User.find(2).pref.others, native_preferences
          else
            assert_equal User.connection.select_rows(statement), rows, statement
          end
        end
      end
      raise ActiveRecord::Rollback
    end
  ensure
    token&.destroy!
    User.current = nil
  end

  test 'native user writes match Rails creation, group roles, notifications and lock effects' do
    token = Token.create!(:user => User.find(1), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    sessions = %w[session recovery autologin].map {|action| Token.create!(:user => User.find(2), :action => action)}
    sql = [
      'SELECT u.login,u.firstname,u.lastname,e.address,u.language,u.admin,u.auth_source_id,u.must_change_passwd,' \
      'u.status,u.mail_notification,p.hide_mail,p.time_zone,length(u.hashed_password)>0 ' \
      'FROM users u JOIN email_addresses e ON e.user_id=u.id AND e.is_default=1 ' \
      "LEFT JOIN user_preferences p ON p.user_id=u.id WHERE u.login='nativeuser' OR u.id=2 ORDER BY u.id",
      'SELECT group_id FROM groups_users WHERE user_id=2 ORDER BY group_id',
      'SELECT m.project_id,m.mail_notification,r.role_id,r.inherited_from FROM members m ' \
      'JOIN member_roles r ON r.member_id=m.id WHERE m.user_id=2 ORDER BY 1,2,3,4',
      'SELECT action FROM tokens WHERE user_id=2 ORDER BY action'
    ]
    create = {:user => {:login => 'nativeuser', :firstname => 'New', :lastname => 'User',
                        :mail => 'native@example.net', :generate_password => true, :language => 'ja'},
              :pref => {:hide_mail => false, :time_zone => 'Tokyo'}}
    update = {:user => {:lastname => 'Changed', :group_ids => [10, 11], :mail_notification => 'selected',
                        :notified_project_ids => [2]}}
    lock = {:user => {:status => 3, :group_ids => []}}
    actions = [['POST', '/users.json', create], ['PUT', '/users/2.xml', update], ['PATCH', '/users/2.json', lock],
               ['POST', '/users.json', create], ['PUT', '/users/2.xml', {:user => {:firstname => ''}}]]
    native = native_responses(actions.map(&:second), :auth_headers => headers,
                              :writes => actions.map {|method, _, params| [method, params]}, :stored_state => sql)
    assert_equal [201, 204, 204, 422, 422], native.pluck('status')
    User.transaction do
      actions.zip(native).each do |(method, path, params), result|
        public_send(method.downcase, path, :params => params, :headers => headers, :as => :json)
        assert_equal response.status, result['status'], path
        assert_equal sql.map {|statement| User.connection.select_rows(statement)}, result['stored_state'], path
      end
      raise ActiveRecord::Rollback
    end
  ensure
    sessions&.each(&:destroy!)
    token&.destroy!
    User.current = nil
  end

  test 'native user import matches Rails account attributes and local password verification' do
    User.current = User.find(1)
    fields = %w[login firstname lastname mail language admin auth_source password must_change_passwd status cf_4]
    mapping = fields.each_with_index.to_h {|key, index| [key, (index + 1).to_s]}
    options = {'separator' => ';', 'wrapper' => '"', 'encoding' => 'UTF-8', 'date_format' => '%Y-%m-%d'}
    sql = <<~SQL
      SELECT t.position,t.message,u.login,u.firstname,u.lastname,e.address,e.is_default,e.notify,u.language,
             u.admin,u.auth_source_id,u.must_change_passwd,u.status,u.mail_notification,v.value
      FROM import_items t LEFT JOIN users u ON u.id=t.obj_id
      LEFT JOIN email_addresses e ON e.user_id=u.id
      LEFT JOIN custom_values v ON v.customized_type='Principal' AND v.customized_id=u.id AND v.custom_field_id=4
      WHERE t.import_id=(SELECT max(id) FROM imports) ORDER BY t.position
    SQL
    native = native_user_import(options.merge('mapping' => mapping.merge('allow_admin' => '1')), sql)
    User.transaction do
      import = UserImport.new(:user => User.current)
      import.file = uploaded_test_file('import_users.csv', 'text/csv')
      import.settings = options.merge('mapping' => mapping)
      import.save!
      import.run
      assert_equal 3, import.saved_objects.size
      assert_equal User.connection.select_rows(sql), native
      import.destroy!
      raise ActiveRecord::Rollback
    end
  ensure
    User.current = nil
  end

  def native_user_import(options, sql)
    script = <<~PYTHON
      import json, sqlite3, sys
      from datetime import UTC, datetime
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_core_auth import Caller
      from python_core_import_csv import parse
      from python_core_user_import import import_users
      from python_core_user_mail import initialize
      settings, sql = json.load(sys.stdin)
      settings["processed"] = 0
      rows = parse(settings, raw=Path(sys.argv[4]).read_bytes())
      db = sqlite3.connect(sys.argv[3])
      sqlite3.connect(Path(sys.argv[2]).as_uri() + "?mode=ro", uri=True).backup(db)
      db.execute("PRAGMA journal_mode=DELETE")
      initialize(Path(sys.argv[3]))
      db.row_factory = sqlite3.Row
      actor = Caller(db.execute("SELECT * FROM users WHERE id=1").fetchone(), None)
      iid = db.execute("INSERT INTO imports(user_id,type,created_at,updated_at) VALUES(1,'UserImport',datetime('now'),datetime('now'))").lastrowid
      assert import_users(db, actor, {"id": iid}, settings, rows, datetime.now(UTC), b"en")
      db.commit()
      print(json.dumps([list(row) for row in db.execute(sql)]))
    PYTHON
    Dir.mktmpdir do |dir|
      database = Rails.root.join(ActiveRecord::Base.connection_db_config.database)
      copy = File.realpath(dir) + '/users.sqlite3'
      output, error, status = Open3.capture3(
        'python3', '-I', '-S', '-B', '-c', script, Rails.root.join('tools').to_s, database.to_s, copy,
        Rails.root.join('test/fixtures/files/import_users.csv').to_s, :stdin_data => JSON.generate([options, sql])
      )
      assert status.success?, error
      SQLite3::Database.open(copy) do |snapshot|
        rows = snapshot.execute("SELECT salt,hashed_password FROM users WHERE login IN ('user1','user2')")
        assert_equal 2, rows.size
        rows.each do |salt, digest|
          account = User.new(:salt => salt, :hashed_password => digest)
          assert account.check_password?('password')
          assert_not account.check_password?('different')
        end
      end
      JSON.parse(output)
    end
  end

  test 'native issue import matches Rails for forward and backward parent references' do
    compare_issue_import('import_subtasks.csv', {'tracker' => '1', 'subject' => '2', 'parent_issue_id' => '3'}, 4)
  end

  test 'native issue import matches Rails for status, assignment, dates, custom values and existing parents' do
    mapping = {'priority' => '0', 'subject' => '1', 'description' => '2', 'start_date' => '3', 'due_date' => '4',
               'parent_issue_id' => '5', 'is_private' => '6', 'done_ratio' => '7', 'cf_1' => '8', 'fixed_version' => '9',
               'category' => '10', 'assigned_to' => '11', 'estimated_hours' => '12', 'tracker' => '13', 'status' => '14'}
    compare_issue_import('import_issues.csv', mapping, 3)
  end

  def compare_issue_import(file, mapping, expected)
    User.current = User.find(2)
    token = Token.create!(:user => User.current, :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    csv = Rails.root.join('test/fixtures/files', file).read
    options = {'separator' => ';', 'wrapper' => '"', 'encoding' => 'UTF-8', 'date_format' => '%Y-%m-%d'}
    fields = mapping.transform_keys {|key| "import_settings[mapping][#{key}]"}
    paths = %w[/imports /imports/current/settings /imports/current/mapping /imports/current/run]
    steps = [
      ['POST', {'issues' => csv}], ['POST', options.transform_keys {|key| "import_settings[#{key}]"}],
      ['POST', fields], ['POST', {}]
    ]
    sql = <<~SQL
      SELECT t.position,t.message,i.project_id,i.tracker_id,i.status_id,i.subject,i.description,i.author_id,
             i.assigned_to_id,i.priority_id,i.category_id,i.fixed_version_id,i.start_date,i.due_date,i.estimated_hours,
             i.done_ratio,i.is_private,p.subject,v.value
      FROM import_items t LEFT JOIN issues i ON i.id=t.obj_id LEFT JOIN issues p ON p.id=i.parent_id
      LEFT JOIN custom_values v ON v.customized_id=i.id AND v.customized_type='Issue' AND v.custom_field_id=1
      WHERE t.import_id=(SELECT max(id) FROM imports) ORDER BY t.position
    SQL
    results = native_responses(paths, :auth_headers => headers, :writes => steps, :stored_state => [sql])
    assert_equal [302, 302, 302, 302], results.pluck('status')
    Issue.transaction do
      import = IssueImport.new(:user => User.current)
      import.file = uploaded_test_file(file, 'text/csv')
      import.settings = options.merge('mapping' => mapping.merge('project_id' => '1'))
      import.save!
      import.run
      assert_equal expected, import.saved_objects.size
      assert_equal Issue.connection.select_rows(sql), results.last.fetch('stored_state').first
      import.destroy!
      raise ActiveRecord::Rollback
    end
  ensure
    token&.destroy!
    User.current = nil
  end

  test 'native time import matches Rails CSV rows, errors, activity and overtime values' do
    User.current = User.find(2)
    token = Token.create!(:user => User.current, :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    csv = Rails.root.join('test/fixtures/files/import_time_entries.csv').read
    mapping = {'project_id' => '1', 'issue_id' => '1', 'spent_on' => '2', 'hours' => '3',
               'comments' => '4', 'activity' => '5', 'cf_10' => '6'}
    options = {'separator' => ';', 'wrapper' => '"', 'encoding' => 'UTF-8', 'date_format' => '%Y-%m-%d'}
    fields = mapping.except('project_id').transform_keys {|key| "import_settings[mapping][#{key}]"}
    paths = %w[/imports /imports/current/settings /imports/current/mapping /imports/current/run]
    steps = [
      ['POST', csv], ['POST', options.transform_keys {|key| "import_settings[#{key}]"}],
      ['POST', fields], ['POST', {}]
    ]
    stored = ['SELECT settings,total_items,finished FROM imports ORDER BY id DESC LIMIT 1',
              'SELECT position,message FROM import_items WHERE import_id=(SELECT max(id) FROM imports) ORDER BY position']
    results = native_responses(paths, :auth_headers => headers, :writes => steps, :stored_state => stored)
    assert_equal [302, 302, 302, 302], results.pluck('status')
    native = results.last
    record, items = native.fetch('stored_state')
    settings, total, finished = record.first
    import = TimeEntryImport.new(:user => User.current)
    import.file = uploaded_test_file('import_time_entries.csv', 'text/csv')
    import.settings = options.merge('mapping' => mapping)
    import.save!
    import.run
    assert_equal import.mapping, TimeEntryImport.type_for_attribute('settings').deserialize(settings).fetch('mapping')
    assert_equal [import.total_items, 1], [total, finished]
    assert_equal import.items.order(:position).pluck(:position, :message), items
    actual = native.fetch('entries').last(3)
    assert_equal 3, import.saved_objects.size
    import.saved_objects.zip(actual).each do |entry, row|
      assert_equal [entry.project_id, entry.issue_id, entry.user_id, entry.author_id, entry.activity_id, entry.hours,
                    entry.comments, entry.spent_on.to_s, entry.tyear, entry.tmonth, entry.tweek], row.drop(1)
      assert_includes native.fetch('values'), [row.first, 10, entry.custom_field_value(10)]
    end
  ensure
    import&.saved_objects&.destroy_all
    import&.destroy!
    token&.destroy!
    User.current = nil
  end

  test 'native user export matches Rails CSV for user queries and localized columns' do
    admin = User.find(1)
    language = admin.language
    token = Token.create!(:user => admin, :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    log_user('admin', 'admin')
    query = UserQuery.new(:name => 'Active users', :user_id => 1)
    query.column_names = %w(login mail status cf_4)
    query.save!
    paths = [
      '/users.csv',
      '/users.csv?status=*&c[]=all_inline&encoding=UTF-8&limit=1&offset=2',
      '/users.csv?name=smith&c[]=lastname&c[]=firstname&c[]=mail&query_name=Name+search',
      '/users.csv?group_id=10&sort=login:desc&c[]=login&c[]=admin&encoding=UTF-8',
      '/users.csv?f[]=status&op[status]=%3D&v[status][]=1&v[status][]=3&c[]=login&c[]=status',
      '/users.csv?fields[]=login&operators[login]=%3D&values[login][]=jsmith&values[login][]=admin&c[]=login',
      '/users.csv?f[]=&c[]=login&c[]=status',
      "/users.csv?query_id=#{query.id}&field_separator=%3B"
    ]
    %w(en fr ja).each do |locale|
      admin.update_column(:language, locale)
      results = native_responses(paths, :auth_headers => headers)
      paths.zip(results).each do |path, result|
        assert_equal 200, result['status'], "#{locale} #{path}"
        get path
        assert_response :success
        assert_equal response.headers['Content-Disposition'].split(';').second,
                     result['headers']['content-disposition'].split(';').second
        assert_equal response.body.b, Base64.strict_decode64(result.fetch('user_csv')), "#{locale} #{path}"
      end
    end
  ensure
    admin&.update_column(:language, language)
    query&.destroy!
    token&.destroy!
    User.current = nil
  end

  test 'native time export matches Rails CSV across scopes, columns and saved queries' do
    token = Token.create!(:user => User.find(2), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    log_user('jsmith', 'jsmith')
    query = TimeEntryQuery.new(:project_id => 1, :name => 'Design work', :user_id => 2)
    query.column_names = %w(issue comments hours activity author)
    query.save!
    paths = [
      '/time_entries.csv?limit=1&offset=2',
      '/projects/ecookbook/time_entries.csv?sort=hours:desc&query_name=Ordered+entries',
      '/time_entries.csv?issue_id=1&c[]=author&c[]=user&c[]=activity&c[]=tweek&c[]=created_on&c[]=hours',
      '/projects/1/time_entries.csv?c[]=issue.tracker&c[]=issue.status&c[]=issue.category&c[]=issue.fixed_version',
      '/time_entries.csv?c[]=project&c[]=cf_10&c[]=comments&c[]=hours',
      "/projects/1/time_entries.csv?query_id=#{query.id}&field_separator=%3B"
    ].map {|path| "#{path}&encoding=UTF-8"}
    results = native_responses(paths, :auth_headers => headers)
    paths.zip(results).each do |path, result|
      assert_equal 200, result['status'], path
      get path
      assert_response :success
      assert_equal response.headers['Content-Disposition'].split(';').second,
                   result['headers']['content-disposition'].split(';').second
      assert_operator response.body.lines.size, :>, 1
      assert_equal response.body.b, Base64.strict_decode64(result.fetch('time_csv')), path
    end
  ensure
    query&.destroy!
    token&.destroy!
  end

  test 'native time query writes Rails filters, sort, columns and role assignments' do
    token = Token.create!(:user => User.find(2), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    log_user('jsmith', 'jsmith')
    path = '/projects/ecookbook/queries'
    name = 'Hours by activity'
    columns = %w(issue hours comments)
    fields = %w(type project_id user_id name description visibility filters column_names sort_criteria group_by)
    data = {'type' => 'TimeEntryQuery', 'query[name]' => name, 'query[description]' => 'Weekly',
            'query[visibility]' => '1', 'query[role_ids][]' => %w(1 2), 'issue_id' => '1',
            'from' => '2007-03-01', 'to' => '2007-03-31', 'sort' => 'hours:desc',
            'group_by' => 'activity', 'c[]' => columns}
    state = ["SELECT #{fields.join(',')} FROM queries WHERE name='Hours by activity'",
             "SELECT role_id FROM queries_roles WHERE query_id=(SELECT id FROM queries WHERE name='Hours by activity') ORDER BY role_id"]
    result = native_responses([path], :auth_headers => headers, :writes => [['POST', data]], :stored_state => state).first
    assert_equal 302, result['status']
    browser = browser_form_changes([["#{path}/new?type=TimeEntryQuery", '/projects/1/queries', data]], state).first
    assert_equal 302, browser['status']
    assert_equal result.fetch('stored_state'), browser.fetch('stored_state')
    stored, assignments = result['stored_state']
    assert_equal 1, stored.size
    native = TimeEntryQuery.instantiate(fields.zip(stored.first).to_h)
    native.association(:roles).target = Role.where(:id => assignments.flatten).to_a
    assert native.valid?, native.errors.full_messages.join(', ')
    post path, :params => {
      :type => 'TimeEntryQuery', :issue_id => '1', :from => '2007-03-01', :to => '2007-03-31',
      :query => {:name => name, :description => 'Weekly', :visibility => '1', :role_ids => %w(1 2)},
      :sort => 'hours:desc', :group_by => 'activity', :c => columns
    }
    assert_response :redirect
    saved = TimeEntryQuery.find_by!(:name => name)
    assert_equal saved.role_ids.sort, assignments.flatten
    assert_equal saved.attributes.slice(*fields), native.attributes.slice(*fields)
    assert_not_empty saved.results_scope
    assert_equal saved.results_scope.ids, native.results_scope.ids
    page = native_responses(["/projects/1/time_entries?query_id=#{saved.id}"], :auth_headers => headers).first
    assert_equal 200, page['status']
    rows = Nokogiri::HTML(page['time_html']).css('tr.time-entry').pluck('id')
    assert_equal saved.results_scope.map {|entry| "time-entry-#{entry.id}"}, rows
  ensure
    saved&.destroy!
    token&.destroy!
  end

  test 'native time attachment controls match Rails for creation and individual edits' do
    set_tmp_attachments_directory
    user = User.find(2)
    token = Token.create!(:user => user, :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    log_user('jsmith', 'jsmith')
    field = TimeEntryCustomField.generate!(:field_format => 'attachment')
    role = Role.generate!
    hidden = TimeEntryCustomField.generate!(:field_format => 'attachment', :visible => false, :role_ids => [role.id])
    data = SecureRandom.hex(16)
    upload = mock_file_with_options(:original_filename => 'receipt.txt', :content_type => 'text/plain',
                                    :content => data, :size => data.bytesize)
    file = Attachment.create!(:author => user, :file => upload)
    entry = TimeEntry.generate!(:issue => Issue.find(1), :user => user, :custom_field_values => {field.id => {:token => file.token}})
    paths = ['/issues/1/time_entries/new', "/time_entries/#{entry.id}/edit", '/time_entries/bulk_edit?ids[]=1&ids[]=2']
    pages = native_responses(paths, :auth_headers => headers, :seed => [file.id, data])
    paths.zip(pages).each do |path, page|
      assert_equal 200, page['status'], path
      native = Nokogiri::HTML(page.fetch('time_html'))
      get path
      assert_response :success
      [field, hidden].each do |custom|
        key = "time_entry[custom_field_values][#{custom.id}]"
        rails = css_select("input[type=file][name='#{key}[dummy][file]']").size
        expected = custom == field && !path.include?('bulk_edit') ? 1 : 0
        assert_equal expected, rails, path
        assert_equal rails, native.css("input[type=file][name='#{key}']").size, path
      end
      if path.end_with?('/edit')
        assert_includes response.body, 'receipt.txt'
        assert_includes native.text, 'receipt.txt'
      end
    end
  ensure
    entry&.destroy!
    file&.destroy! if file && Attachment.exists?(file.id)
    field&.destroy!
    hidden&.destroy!
    role&.destroy!
    token&.destroy!
  end

  test 'native time creation follows the user across local midnight' do
    user = User.find(2)
    original_zone = user.pref.time_zone
    user.pref.update_column(:time_zone, 'Tokyo')
    token = Token.create!(:user => user, :action => 'api')
    path = '/projects/ecookbook/time_entries/new'
    selector = "input[name='time_entry[spent_on]']"
    midnight = Time.utc(2024, 2, 29, 15)
    travel_to(midnight - 1) { log_user('jsmith', 'jsmith') }
    [[midnight - 1, '2024-02-29'], [midnight, '2024-03-01']].each do |instant, expected|
      travel_to instant do
        get path
        assert_response :success
        assert_equal expected, css_select(selector).first['value']
        native = native_responses([path], :auth_headers => {'X-Redmine-API-Key' => token.value}).first
        assert_equal 200, native['status']
        assert_equal expected, Nokogiri::HTML(native.fetch('time_html')).at_css(selector)['value']
      end
    end
  ensure
    token&.destroy!
    user.pref.update_column(:time_zone, original_zone) if user
    User.current = nil
  end

  test 'native time creation matches Rails defaults and stored values' do
    token = Token.create!(:user => User.find(2), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    log_user('jsmith', 'jsmith')
    paths = ['/projects/ecookbook/time_entries/new', '/issues/1/time_entries/new']
    pages = native_responses(paths, :auth_headers => headers)
    paths.zip(pages).each do |path, page|
      assert_equal 200, page['status'], path
      native = Nokogiri::HTML(page.fetch('time_html'))
      get path
      assert_response :success
      %w[issue_id spent_on].each do |key|
        selector = "input[name='time_entry[#{key}]']"
        assert_equal css_select(selector).first['value'].to_s, native.at_css(selector)['value'].to_s, path
      end
      options = "select[name='time_entry[activity_id]'] option"
      assert_equal css_select(options).pluck('value').compact_blank.sort, native.css(options).pluck('value').compact_blank.sort
    end
    data = {'time_entry[activity_id]' => '9', 'time_entry[hours]' => '1:30', 'time_entry[comments]' => 'Planning',
            'time_entry[spent_on]' => '2021-01-01', 'continue' => '1'}
    result = native_responses(['/issues/1/time_entries'], :auth_headers => headers, :writes => [['POST', data]]).first
    assert_equal 302, result['status']
    browser = browser_form_changes([[paths.last, '/issues/1/time_entries', data]]).first
    assert_equal 302, browser['status']
    assert_equal result.fetch('entries'), browser.fetch('entries')
    post '/issues/1/time_entries', :params => {:time_entry => {:activity_id => '9', :hours => '1:30',
                                                             :comments => 'Planning', :spent_on => '2021-01-01'},
                                             :continue => '1'}
    assert_response :redirect
    entry = TimeEntry.find_by!(:comments => 'Planning')
    assert_equal [entry.project_id, entry.issue_id, entry.user_id, entry.author_id, entry.activity_id, entry.hours,
                  entry.comments, entry.spent_on.to_s, entry.tyear, entry.tmonth, entry.tweek],
                 result.fetch('entries').last.drop(1)
  ensure
    entry&.destroy!
    token&.destroy!
  end

  test 'native time report matches Rails grouped CSV rows across periods' do
    token = Token.create!(:user => User.find(2), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    log_user('jsmith', 'jsmith')
    paths = [
      '/projects/ecookbook/time_entries/report.csv?columns=month&criteria[]=project&criteria[]=user&criteria[]=cf_10',
      '/time_entries/report.csv?columns=week&criteria[]=issue&criteria[]=activity',
      '/projects/ecookbook/time_entries/report.csv?columns=day&criteria[]=tracker&criteria[]=status',
      '/time_entries/report.csv?columns=year&criteria[]=activity&criteria[]=project',
      '/time_entries/report.csv?columns=month&criteria[]=project&set_filter=1&f[]=hours&op[hours]=%3E%3D&v[hours][]=4'
    ]
    results = native_responses(paths, :auth_headers => headers)
    paths.zip(results, browser_reads(paths)).each do |path, result, browser|
      assert_equal 200, browser['status'], path
      assert_equal result.fetch('time_csv'), browser.fetch('time_csv'), path
      assert_equal 200, result['status'], path
      get path
      assert_response :success
      actual = Base64.strict_decode64(result.fetch('time_csv')).lines
      expected = response.body.b.lines
      assert_equal expected.first, actual.first, path
      assert_equal expected.last, actual.last, path
      assert_equal expected.sort, actual.sort, path
    end
  ensure
    token&.destroy!
  end

  test 'native time menu matches Rails activity shortcuts, editable fields and saved rows' do
    token = Token.create!(:user => User.find(2), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    log_user('jsmith', 'jsmith')
    field = TimeEntryCustomField.generate!(:name => 'Phase', :field_format => 'list', :possible_values => %w[Plan Build])
    ids = [1, 2]
    paths = [[1], ids, [1, 4]].map {|selection| "/time_entries/context_menu?#{selection.to_query('ids')}"}
    pages = native_responses(paths, :auth_headers => headers)
    paths.zip(pages).each do |path, page|
      assert_equal 200, page['status'], path
      native = Nokogiri::HTML(page.fetch('time_html'))
      get path
      assert_response :success
      assert_equal css_select('a.icon-edit:not(.disabled)').any?, native.css('#time-actions nav a:not(.delete)').any?
      assert_equal css_select('a.icon-del:not(.disabled)').any?, native.css('#time-actions a.delete').any?
      options = css_select('a[data-method="post"]').filter_map do |link|
        Rack::Utils.parse_nested_query(URI.parse(link['href']).query).dig('time_entry', 'activity_id')
      end
      assert_equal options.sort, native.css("button[name='time_entry[activity_id]']:not([disabled])").pluck('value').sort
    end
    form = Nokogiri::HTML(pages[1].fetch('time_html'))
    key = "time_entry[custom_field_values][#{field.id}]"
    assert_equal %w[Plan Build __none__], form.css("button[name='#{key}']").pluck('value')
    data = {'ids[]' => ids, 'revision' => form.at_css('input[name=revision]')['value'], key => 'Build',
            'time_entry[activity_id]' => '10', 'time_entry[hours]' => '1:15', 'time_entry[comments]' => 'Review'}
    path = '/time_entries/bulk_update'
    result = native_responses([path], :auth_headers => headers, :writes => [['POST', data]]).first
    assert_equal 302, result['status']
    browser = browser_form_changes([[paths[1], path, data.except('revision')]]).first
    assert_equal 302, browser['status']
    assert_equal result.fetch('entries'), browser.fetch('entries')
    assert_equal result.fetch('values'), browser.fetch('values')
    post path, :params => {:ids => ids, :time_entry => {:custom_field_values => {field.id.to_s => 'Build'},
                                                       :activity_id => '10', :hours => '1:15', :comments => 'Review'}}
    assert_response :redirect
    rows = TimeEntry.where(:id => ids).order(:id).pluck(:id, :activity_id, :hours, :comments)
    assert_equal rows, result['entries'].select {|r| ids.include?(r.first)}.map {|r| r.values_at(0, 5, 6, 7)}
    values = CustomValue.where(:customized_type => 'TimeEntry', :custom_field_id => field.id).order(:customized_id)
    assert_equal values.pluck(:customized_id, :custom_field_id, :value), result['values'].select {|r| r[1] == field.id}
  end

  test 'native time menu matches Rails deletion and denies inaccessible entries' do
    token = Token.create!(:user => User.find(2), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    log_user('jsmith', 'jsmith')
    path = '/time_entries/destroy'
    ids = [1, 2]
    page = native_responses(["#{path}?#{ids.to_query('ids')}"], :auth_headers => headers).first
    assert_equal 200, page['status']
    revision = Nokogiri::HTML(page.fetch('time_html')).at_css('input[name=revision]')['value']
    data = {'ids[]' => ids, 'revision' => revision, 'confirm' => '1'}
    result = native_responses([path], :auth_headers => headers, :writes => [['DELETE', data]]).first
    assert_equal 302, result['status']
    browser = browser_form_changes([["#{path}?#{ids.to_query('ids')}", path, data.except('revision')]]).first
    assert_equal 302, browser['status']
    assert_equal result.fetch('entries'), browser.fetch('entries')
    delete path, :params => {:ids => ids}
    assert_response :redirect
    assert_equal TimeEntry.order(:id).ids, result['entries'].map(&:first)
    token = Token.create!(:user => User.find(4), :action => 'api')
    denied = native_responses(['/time_entries/context_menu?ids[]=5'], :auth_headers => {'X-Redmine-API-Key' => token.value})
    assert_equal 404, denied.first['status']
  end

  test 'native issue menu matches Rails actions across one or more projects' do
    token = Token.create!(:user => User.find(2), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    log_user('jsmith', 'jsmith')
    paths = [[1], [1, 2], [1, 2, 6]].map do |ids|
      "/issues/context_menu?#{ids.to_query('ids')}&back_url=/issues"
    end
    results = native_responses(paths, :auth_headers => headers, :writes => paths.map {['GET', nil]})
    paths.zip(results).each do |path, result|
      assert_equal 200, result['status'], path
      native = Nokogiri::HTML(result['issue_html'])
      get path
      assert_response :success
      links = native.css('#issue-actions nav a')
      assert_equal css_select('a.icon-edit').first['href'], links.first['href']
      assert_equal css_select('a.icon-del').any?, links.any? {|link| link['class'] == 'delete'}
      assert_equal css_select('a.icon-list').any?, links.any? {|link| link.text == 'Filter'}
      rails_url = URI.parse(css_select('a.icon-copy-link').first['data-clipboard-text'])
      native_url = URI.parse(native.at_css('input[readonly]')['value'])
      assert_equal rails_url.path, native_url.path
      assert_equal Rack::Utils.parse_nested_query(rails_url.query), Rack::Utils.parse_nested_query(native_url.query)
      %w(status_id priority_id).each do |field|
        values = css_select('a[data-method="patch"]').filter_map do |link|
          Rack::Utils.parse_nested_query(URI.parse(link['href']).query).dig('issue', field)
        end
        assert_not_empty values
        assert_equal values.sort, native.css("button[name='issue[#{field}]']:not([disabled])").pluck('value').sort
      end
    end
  end

  test 'native issue bulk copy matches Rails fields, attachments, watchers and linked journals' do
    token = Token.create!(:user => User.find(2), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    log_user('jsmith', 'jsmith')
    last = Issue.maximum(:id)
    ids = [2, 1]
    path = '/issues/bulk_update'
    options = {:copy => '1', :link_copy => '1', :copy_attachments => '1', :copy_watchers => '1', :notes => 'Batch copy'}
    attrs = {:priority_id => '7', :fixed_version_id => '3'}
    data = options.merge('ids[]' => ids, 'issue[priority_id]' => '7', 'issue[fixed_version_id]' => '3')
    Issue.find(1).add_watcher(User.find(3))
    Issue.where(:id => ids).each {|issue| data["lock_versions[#{issue.id}]"] = issue.lock_version}
    state = ['SELECT id,subject,author_id,project_id,tracker_id,status_id,priority_id,fixed_version_id ' \
               "FROM issues WHERE id>#{last} ORDER BY id",
             "SELECT container_id,disk_filename,downloads FROM attachments WHERE container_type='Issue' " \
               "AND container_id>#{last} ORDER BY container_id,disk_filename",
             "SELECT watchable_id,user_id FROM watchers WHERE watchable_type='Issue' AND watchable_id>#{last} " \
               'ORDER BY watchable_id,user_id',
             "SELECT issue_from_id,issue_to_id,relation_type FROM issue_relations WHERE issue_to_id>#{last} ORDER BY issue_to_id",
             'SELECT j.journalized_id,j.user_id,j.notes,d.prop_key,d.value FROM journals j ' \
               "LEFT JOIN journal_details d ON d.journal_id=j.id WHERE j.journalized_type='Issue' " \
               "AND j.journalized_id>#{last} ORDER BY j.id,d.id"]
    with_settings(:link_copied_issue => 'ask', :copy_attachments_on_issue_copy => 'ask') do
      result = native_responses([path], :auth_headers => headers, :stored_state => state, :writes => [['POST', data]]).first
      assert_equal 302, result['status'], Nokogiri::HTML(result['issue_html']).css('li').text
      browser = browser_form_changes([['/issues/bulk_edit?ids[]=2&ids[]=1&copy=1', path, data]], state).first
      assert_equal 302, browser['status']
      assert_equal result['stored_state'], browser['stored_state']
      post path, :params => options.merge(:ids => ids, :issue => attrs)
      assert_response :redirect
      assert_equal 2, result['stored_state'].first.size
      assert_not_empty result['stored_state'].second
      assert_not_empty result['stored_state'].third
      assert_equal state.map {|sql| ActiveRecord::Base.connection.select_rows(sql)}, result['stored_state']
    end
  ensure
    token&.destroy!
  end

  test 'native issue bulk copy retains successful copies when a target version is locked' do
    token = Token.create!(:user => User.find(2), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    log_user('jsmith', 'jsmith')
    path = '/issues/bulk_update'
    ids = [1, 2]
    data = {'ids[]' => ids, 'copy' => '1'}
    Issue.where(:id => ids).each {|issue| data["lock_versions[#{issue.id}]"] = issue.lock_version}
    state = ["SELECT subject FROM issues WHERE id>#{Issue.maximum(:id)} ORDER BY id"]
    result = native_responses([path], :auth_headers => headers, :stored_state => state, :writes => [['POST', data]]).first
    post path, :params => {:ids => ids, :copy => '1', :issue => {:project_id => ''}}
    assert_response :success
    assert_equal 422, result['status']
    assert_includes result['issue_html'], 'ids%5B%5D=2&amp;copy=1'
    assert_equal [[Issue.find(1).subject]], result['stored_state'].first
    assert_equal ActiveRecord::Base.connection.select_rows(state.first), result['stored_state'].first
  ensure
    token&.destroy!
  end

  test 'native issue bulk edit compares shared controls, saved fields and journals with Rails' do
    token = Token.create!(:user => User.find(2), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    log_user('jsmith', 'jsmith')
    ids = [2, 1]
    form_path = '/issues/bulk_edit?ids[]=2&ids[]=1'
    path = '/issues/bulk_update'
    data = {'ids[]' => ids, 'notes' => 'Batch review', 'issue[priority_id]' => '7', 'issue[assigned_to_id]' => ''}
    Issue.where(:id => ids).each {|issue| data["lock_versions[#{issue.id}]"] = issue.lock_version}
    state = ['SELECT id,priority_id,assigned_to_id,lock_version FROM issues WHERE id IN (1,2) ORDER BY id',
             'SELECT j.journalized_id,j.user_id,j.notes,d.property,d.prop_key,d.old_value,d.value ' \
             "FROM journals j JOIN journal_details d ON d.journal_id=j.id WHERE j.notes='Batch review' ORDER BY j.id,d.id"]
    page, result = native_responses([form_path, path], :auth_headers => headers, :stored_state => state,
                                    :writes => [['GET', nil], ['POST', data]])
    assert_equal 200, page['status']
    native = Nokogiri::HTML(page['issue_html'])
    get form_path
    assert_response :success
    %w(priority_id status_id).each do |key|
      selector = "select[name='issue[#{key}]'] option"
      assert_equal css_select(selector).pluck('value').reject(&:blank?).sort,
                   native.css(selector).pluck('value').reject(&:blank?).sort
    end
    browser = browser_form_changes([[form_path, path, data]], state).first
    assert_equal 302, browser['status']
    assert_equal result['stored_state'], browser['stored_state']
    post path, :params => {:ids => ids, :notes => 'Batch review', :issue => {:priority_id => '7', :assigned_to_id => ''}}
    assert_response :redirect
    assert_equal 302, result['status']
    assert_equal 2, result['stored_state'].last.size
    assert_equal state.map {|sql| ActiveRecord::Base.connection.select_rows(sql)}, result['stored_state']
  ensure
    token&.destroy!
  end

  test 'native issue bulk edit retains successful changes on mixed validation results' do
    token = Token.create!(:user => User.find(2), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    log_user('jsmith', 'jsmith')
    path = '/issues/bulk_update'
    issues = Issue.where(:id => [1, 2]).order(:id).to_a
    data = {'ids[]' => [1, 2], 'issue[due_date]' => '2026-04-01', 'notes' => 'Batch dates'}
    issues.each do |issue|
      issue.update_columns(:start_date => Date.new(2026, issue.id == 1 ? 3 : 5, 1), :due_date => nil)
      data["lock_versions[#{issue.id}]"] = issue.lock_version
    end
    state = ['SELECT id,due_date,lock_version FROM issues WHERE id IN (1,2) ORDER BY id',
             "SELECT journalized_id,notes FROM journals WHERE notes='Batch dates' ORDER BY id"]
    result = native_responses([path], :auth_headers => headers, :stored_state => state, :writes => [['POST', data]]).first
    post path, :params => {:ids => [1, 2], :notes => 'Batch dates', :issue => {:due_date => '2026-04-01'}}
    assert_response :success
    assert_equal 422, result['status']
    assert_equal [[1, 'Batch dates']], result['stored_state'].last
    assert_equal state.map {|sql| ActiveRecord::Base.connection.select_rows(sql)}, result['stored_state']
  ensure
    token&.destroy!
  end

  test 'native issue file fields match Rails links, journal labels and CSV' do
    set_tmp_attachments_directory
    user = User.find(2)
    project = Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1])
    role = Role.generate!(:permissions => [:view_issues, :edit_issues])
    User.add_to_project(user, project, role)
    token = Token.create!(:user => user, :action => 'api')
    field = IssueCustomField.generate!(:project_ids => [project.id], :tracker_ids => [1], :field_format => 'attachment')
    issue = Issue.generate!(:project => project, :author => user, :tracker_id => 1)
    files = %w[proof.txt first.txt second.txt].map do |name|
      content = SecureRandom.hex(16)
      upload = mock_file_with_options(:original_filename => name, :content_type => 'text/plain',
                                      :content => content, :size => content.bytesize)
      Attachment.create!(:author => user, :file => upload)
    end
    issue.init_journal(user)
    issue.custom_field_values = {field.id.to_s => {:token => files.first.token}}
    issue.save!
    issue.attachments << files.drop(1)
    log_user('jsmith', 'jsmith')
    detail = "/issues/#{issue.id}"
    list = "/projects/#{project.identifier}/issues"
    columns = "c[]=subject&c[]=attachments&c[]=cf_#{field.id}"
    csv = "#{list}.csv?#{columns}&encoding=UTF-8"
    results = native_responses([detail, "#{list}?#{columns}", csv], :auth_headers => {'X-Redmine-API-Key' => token.value})
    assert_equal [200, 200, 200], results.pluck('status')
    get detail
    assert_response :success
    update = "#{field.name} updated"
    assert_includes css_select('#history').text, update
    assert_includes Nokogiri::HTML(results.first['issue_html']).at_css('#history').text, update
    [detail, "#{list}?set_filter=1&#{columns}"].each_with_index do |path, index|
      get path
      assert_response :success
      link = css_select('.attachment-filename a.icon-download').find {|a| a['href'].end_with?('/proof.txt')}
      assert_not_nil link
      page = Nokogiri::HTML(results[index]['issue_html'])
      assert_equal 'proof.txt', page.at_css("a[href='#{link['href']}']").text
    end
    get csv
    assert_response :success
    assert_includes response.body, "first.txt\nsecond.txt"
    assert_includes response.body, 'proof.txt'
    assert_equal response.body.b, Base64.strict_decode64(results.last['issue_csv'])
  ensure
    token&.destroy!
    project&.reload&.destroy!
    field&.destroy!
    Attachment.where(:id => files.map(&:id)).destroy_all if files
    role&.destroy!
  end

  test 'issue reports match Rails project rows statuses and exports' do
    log_user('jsmith', 'jsmith')
    root = '/projects/ecookbook/issues/report'
    dimensions = %w[tracker priority assigned_to author version subproject category]
    paths = dimensions.map {|dimension| "#{root}/#{dimension}.csv?encoding=UTF-8"}
    %w[0 1].each do |children|
      with_settings(:display_subprojects_issues => children, :issue_group_assignment => children) do
        results = browser_reads([root] + paths)
        overview = results.shift
        assert_equal 200, overview['status']
        page = Nokogiri::HTML(overview['issue_html'])
        assert_equal dimensions.sort, page.css('section[id]').map {|s| s['id'].delete_prefix('report-')}.sort
        paths.zip(results).each do |path, result|
          get path
          assert_response :success
          assert_equal 200, result['status'], path
          assert_equal response.body.b, Base64.strict_decode64(result['issue_csv']), path
        end
      end
    end
  end

  test 'native issue list exports match Rails CSV cells for filtered and saved queries' do
    token = Token.create!(:user => User.find(2), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    log_user('jsmith', 'jsmith')
    query = IssueQuery.new(:project_id => 1, :name => 'Team report', :user_id => 2)
    query.column_names = %w(subject status priority tracker category estimated_hours done_ratio)
    query.save!
    paths = [
      '/issues.csv?sort=id:desc&c[]=project&c[]=tracker&c[]=priority&c[]=subject&c[]=assigned_to',
      '/projects/ecookbook/issues.csv?sort=id&status_id=*&tracker_id=1&c[]=subject&c[]=author&c[]=due_date',
      '/issues.csv?sort=id&c[]=created_on&c[]=updated_on&c[]=start_date&c[]=fixed_version',
      "/projects/ecookbook/issues.csv?query_id=#{query.id}&sort=id&field_separator=%3B"
    ].map {|path| "#{path}&encoding=UTF-8"}
    with_settings(:issues_export_limit => '4') do
      results = native_responses(paths, :auth_headers => headers)
      paths.each_with_index do |path, index|
        get path
        assert_response :success
        assert_equal 200, results[index]['status']
        assert_equal response.headers['Content-Disposition'].split(';').second,
                     results[index]['headers']['content-disposition'].split(';').second
        assert_operator response.body.lines.size, :>, 1
        assert_equal response.body.b, Base64.strict_decode64(results[index]['issue_csv']), path
      end
    end
  ensure
    query&.destroy!
    token&.destroy!
  end

  test 'native agile board and backlog match visible Rails cards in order' do
    token = Token.create!(:user => User.find(2), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    log_user('jsmith', 'jsmith')
    sprint = ProjectSprint.create!(:project_id => 1, :name => 'Sprint snapshot',
                                   :starts_on => Date.current, :ends_on => Date.current + 7)
    IssueSprintAssignment.create!(:issue_id => 1, :project_sprint => sprint)
    base = '/projects/ecookbook/issues'
    paths = ['board', 'board?sprint=unassigned', "board?sprint=#{sprint.id}", 'backlog'].map {|part| "#{base}/#{part}"}
    results = native_responses(paths, :auth_headers => headers)
    browser = browser_issue_pages(paths)
    paths.zip(results, browser).each do |path, result, session_page|
      get path
      assert_response :success
      assert_equal 200, result['status'], path
      page = Nokogiri::HTML(result['issue_html'])
      if path.end_with?('/backlog')
        links = css_select('a.scrum-backlog-issue-link')
      else
        links = css_select('.issue-board-card a')
        columns = css_select('.issue-board-column').map {|node| node['aria-labelledby'].split('-').last}
        assert_equal columns, page.css('.lane').pluck('data-status')
        assert_equal columns, session_page.css('.lane').pluck('data-status')
      end
      expected = links.map {|a| a['href'].split('/').last}
      assert_equal expected, page.css('li[data-issue]').pluck('data-issue'), path
      assert_equal expected, session_page.css('li[data-issue]').pluck('data-issue'), path
    end
  ensure
    sprint&.destroy!
    token&.destroy!
  end

  test 'native agile writes match Rails sprint history, assignments and WIP limits' do
    token = Token.create!(:user => User.find(2), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    log_user('jsmith', 'jsmith')
    sprint = ProjectSprint.create!(:project_id => 1, :name => 'Release plan',
                                   :starts_on => Date.current, :ends_on => Date.current + 7)
    base = '/projects/1/issues'
    path = "#{base}/sprints/#{sprint.id}"
    paths = ["#{base}/sprints", path, "#{path}/start", "#{base}/1/sprint", "#{base}/board/limits/2",
             "#{path}/close", "#{path}/reopen", "#{base}/1/sprint", "#{base}/board/limits/2"]
    fields = {'project_sprint[name]' => 'Future sprint', 'project_sprint[starts_on]' => '2027-01-02',
              'project_sprint[ends_on]' => '2027-01-09'}
    writes = [['POST', fields], ['PATCH', {'project_sprint[name]' => 'Updated plan'}], ['PATCH', {}],
              ['PATCH', {'project_sprint_id' => sprint.id.to_s}], ['PATCH', {'maximum_issues' => '15'}],
              ['PATCH', {}], ['PATCH', {}], ['PATCH', {'project_sprint_id' => ''}], ['PATCH', {'maximum_issues' => ''}]]
    state = [
      'SELECT project_id,name,starts_on,ends_on,state FROM project_sprints ORDER BY name',
      'SELECT actor_id,actor_login,event_type,changes_json FROM project_sprint_events ORDER BY id',
      'SELECT issue_id,project_sprint_id FROM issue_sprint_assignments ORDER BY issue_id',
      'SELECT project_id,issue_status_id,maximum_issues FROM issue_board_limits ORDER BY 1,2'
    ]
    results = native_responses(paths, :auth_headers => headers, :writes => writes, :stored_state => state)
    browser = browser_agile_changes(base, sprint, paths, writes, state)
    paths.zip(writes, results, browser).each do |url, (method, params), result, session_result|
      public_send(method.downcase, url, :params => Rack::Utils.parse_nested_query(URI.encode_www_form(params)))
      assert_response :redirect
      [result, session_result].each do |native|
        assert_equal response.status, native['status'], url
        state.zip(native.fetch('stored_state')).each do |sql, rows|
          assert_equal ActiveRecord::Base.connection.select_rows(sql), rows, "#{url} #{sql}"
        end
      end
    end
  ensure
    if sprint
      ids = [sprint.id, ProjectSprint.find_by(:project_id => 1, :name => 'Future sprint')&.id].compact
      ProjectSprintEvent.where(:project_sprint_id => ids).delete_all
      ProjectSprint.where(:id => ids).destroy_all
      IssueBoardLimit.where(:project_id => 1, :issue_status_id => 2).delete_all
    end
    token&.destroy!
  end

  test 'native calendar matches Rails weeks, issue endpoints and version dates' do
    token = Token.create!(:user => User.find(2), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    log_user('jsmith', 'jsmith')
    start = Issue.find(1).start_date
    version = Version.create!(:project => Project.find(1), :name => 'Calendar milestone', :effective_date => start)
    paths = ['/issues/calendar', '/projects/ecookbook/issues/calendar']
    urls = paths.map {|path| "#{path}?set_filter=1&year=#{start.year}&month=#{start.month}"}
    browser = browser_issue_pages(urls)
    results = native_responses(urls, :auth_headers => headers)
    urls.each_with_index do |url, index|
      get url
      assert_response :success
      assert_equal 200, results[index]['status']
      page = Nokogiri::HTML(results[index]['issue_html'])
      days = css_select('ul.cal li.calbody')
      cells = page.css('table.month tbody td')
      assert_includes page.css('article.event').pluck('data-issue'), '1'
      assert_select ".icon-package a[href='/versions/#{version.id}']"
      weeks = css_select('ul.cal li.week-number:not(.calhead)').map {|week| week.text.split.last}
      assert_equal weeks, page.css('table.month tbody th').map(&:text)
      assert_equal days.size, cells.size
      browser_cells = browser[index].css('table.month tbody td')
      assert_equal weeks, browser[index].css('table.month tbody th').map(&:text)
      assert_equal cells.size, browser_cells.size
      days.zip(cells, browser_cells).each do |day, cell, browser_cell|
        assert_equal cell.at_css('time')['datetime'], browser_cell.at_css('time')['datetime']
        assert_equal day.at_css('.day-value').text.to_i, Date.iso8601(cell.at_css('time')['datetime']).day
        expected = day.css('div.issue').map do |event|
          [event.at_css('input')['value'], event['class'].split & %w[starting ending]]
        end
        versions = day.css('.icon-package a').pluck('href').map {|href| href.split('/').last}
        [cell, browser_cell].each do |rendered|
          actual = rendered.css('article.event').map do |event|
            [event['data-issue'], event['class'].split & %w[starting ending]]
          end
          assert_equal expected, actual
          assert_equal versions.sort, rendered.css('.milestone').pluck('data-version').sort
        end
      end
    end
  ensure
    version&.destroy!
    token&.destroy!
  end

  test 'native Gantt matches Rails issue selection and visible scheduled bars' do
    token = Token.create!(:user => User.find(2), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    log_user('jsmith', 'jsmith')
    start = Issue.find(1).start_date
    paths = ['/issues/gantt', '/projects/ecookbook/issues/gantt']
    urls = paths.map {|path| "#{path}?set_filter=1&year=#{start.year}&month=#{start.month}&months=3&zoom=2"}
    browser = browser_issue_pages(urls)
    results = native_responses(urls, :auth_headers => headers)
    urls.each_with_index do |url, index|
      get url
      assert_response :success
      assert_equal 200, results[index]['status']
      page = Nokogiri::HTML(results[index]['issue_html'])
      expected = css_select('.issue-subject').pluck('id')
      assert_includes expected, 'issue-1'
      scheduled = css_select('[id^="task-todo-issue-"]').pluck('id').map {|id| id.delete_prefix('task-todo-')}
      assert_includes scheduled, 'issue-1'
      [page, browser[index]].each do |rendered|
        rows = rendered.css('tbody tr[id]')
        assert_equal expected.sort, rows.pluck('id').sort
        assert_equal scheduled.sort, rows.select {|tr| tr.at_css('.bar')}.pluck('id').sort
      end
    end
  ensure
    token&.destroy!
  end

  test 'native Gantt exposes actions on visible issues and previews scheduled subjects' do
    token = Token.create!(:user => User.find(2), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    log_user('jsmith', 'jsmith')
    issue = Issue.find(1)
    start = issue.start_date
    url = "/projects/ecookbook/issues/gantt?set_filter=1&year=#{start.year}&month=#{start.month}&months=3"
    get url
    assert_response :success
    result = native_responses([url], :auth_headers => headers).first
    assert_equal 200, result['status']
    page = Nokogiri::HTML(result['issue_html'])
    expected = css_select('.issue-subject.hascontextmenu').pluck('id')
    assert_equal expected.sort, page.css('tr[id]:has(.open-menu)').pluck('id').sort
    assert_includes css_select('.tooltip.hascontextmenu[data-collapse-expand="issue-1"] .tip').first.text, issue.subject
    assert_includes page.at_css('#tip-1').text, issue.subject
    menu = page.at_css('#issue-1 .open-menu')['href']
    assert_equal ['1'], Rack::Utils.parse_nested_query(URI.parse(menu).query)['ids']
    get menu
    assert_response :success
    response = native_responses([menu], :auth_headers => headers, :writes => [['GET', nil]]).first
    assert_equal 200, response['status']
    actions = Nokogiri::HTML(response['issue_html'])
    assert_equal css_select('a.icon-edit').first['href'], actions.at_css('#issue-actions nav a')['href']
  ensure
    token&.destroy!
  end

  test 'native Gantt matches Rails selected columns and keeps project hierarchy over list grouping' do
    token = Token.create!(:user => User.find(2), :action => 'api')
    log_user('jsmith', 'jsmith')
    url = '/projects/ecookbook/issues/gantt?set_filter=1&draw_selected_columns=1&c[]=priority&c[]=status&c[]=subject'
    result = native_responses([url], :auth_headers => {'X-Redmine-API-Key' => token.value}).first
    assert_equal 200, result['status']
    get "#{url}&group_by=priority"
    assert_response :success
    page = Nokogiri::HTML(result['issue_html'])
    columns = css_select('td.gantt_selected_column').pluck('id')
    assert_equal %w[priority status], columns
    assert_equal columns, page.css('#issue-1 td[data-column]').pluck('data-column')
    columns.each do |column|
      expected = css_select("##{column}_issue_1").first.text.strip
      assert_equal expected, page.at_css("#issue-1 td[data-column='#{column}']").text.strip
    end
    assert_equal css_select('.issue-subject').pluck('id').sort, page.css('tbody tr[id]').pluck('id').sort
  ensure
    token&.destroy!
  end

  test 'native Gantt query preserves Rails schedule filters and drawing options' do
    token = Token.create!(:user => User.find(2), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    log_user('jsmith', 'jsmith')
    issue = Issue.find(1)
    first = issue.start_date.to_s
    last = (issue.start_date + 1).to_s
    path = '/projects/ecookbook/queries'
    name = 'Two day Gantt'
    fields = %w(type project_id user_id name description visibility filters column_names options group_by sort_criteria)
    data = {'query[name]' => name, 'gantt' => '1', 'status_id' => '*', 'c[]' => %w(status priority),
            'start_date_min' => first, 'start_date_max' => last, 'done_ratio_max' => '100',
            'draw_relations' => '0', 'draw_progress_line' => '1', 'draw_selected_columns' => '1'}
    state = ["SELECT #{fields.join(',')} FROM queries WHERE name='Two day Gantt'"]
    result = native_responses([path], :auth_headers => headers, :writes => [['POST', data]], :stored_state => state).first
    assert_equal 302, result['status']
    browser = browser_form_changes([["#{path}/new?gantt=1", '/projects/1/queries', data]], state).first
    assert_equal 302, browser['status']
    assert_equal result.fetch('stored_state'), browser.fetch('stored_state')
    native = IssueQuery.instantiate(fields.zip(result['stored_state'].first.first).to_h)
    assert native.valid?, native.errors.full_messages.join(', ')
    post path, :params => {
      :gantt => '1', :f => %w(status_id start_date done_ratio),
      :op => {'status_id' => '*', 'start_date' => '><', 'done_ratio' => '<='},
      :v => {'status_id' => [''], 'start_date' => [first, last], 'done_ratio' => ['100']},
      :query => {:name => name, :visibility => '0', :draw_relations => '0',
                 :draw_progress_line => '1', :draw_selected_columns => '1'},
      :c => %w(status priority)
    }
    assert_response :redirect
    saved = IssueQuery.find_by!(:name => name)
    assert_equal saved.filters, native.filters
    assert_equal saved.column_names, native.column_names
    assert_not native.draw_relations
    assert native.draw_selected_columns
    assert native.draw_progress_line
    assert_includes native.issues.map(&:id), issue.id
    assert_equal saved.issues.map(&:id).sort, native.issues.map(&:id).sort
    url = "/projects/1/issues/gantt?query_id=#{saved.id}"
    chart = native_responses([url], :auth_headers => headers).first
    assert_equal 200, chart['status']
    page = Nokogiri::HTML(chart['issue_html'])
    assert_equal name, page.at_css('h1').text
    assert_equal '0', page.at_css('select[name=draw_relations] option[selected]')['value']
    assert_equal '1', page.at_css('select[name=draw_progress_line] option[selected]')['value']
    assert_equal %w(status priority), page.css('#issue-1 td[data-column]').pluck('data-column')
  ensure
    saved&.destroy!
    token&.destroy!
  end

  test 'native Gantt defaults round trip as integer Rails preferences' do
    token = Token.create!(:user => User.find(2), :action => 'api')
    paths = %w[/projects/ecookbook/issues/gantt?months=1&zoom=1 /projects/1/issues/gantt/preferences /issues/gantt]
    writes = [['GET', nil], ['POST', {}], ['GET', nil]]
    results = native_responses(paths, :auth_headers => {'X-Redmine-API-Key' => token.value},
                               :writes => writes, :stored_state => ['SELECT others FROM user_preferences WHERE user_id=2'])
    assert_equal [200, 302, 200], results.pluck('status')
    raw = results[1]['stored_state'].first.first.first
    preference = UserPreference.type_for_attribute('others').deserialize(raw)
    assert_equal 1, preference[:gantt_months]
    assert_equal 1, preference[:gantt_zoom]
    assert_equal results[1]['stored_state'], results.last['stored_state']
    page = Nokogiri::HTML(results.last['issue_html'])
    %w[months zoom].each do |field|
      assert_equal '1', page.at_css("select[name='#{field}'] option[selected]")['value']
    end
    UserPreference.transaction do
      User.current = User.find(2)
      User.current.pref.update!(:others => preference)
      chart = Redmine::Helpers::Gantt.new
      assert_equal [1, 1], [chart.months, chart.zoom]
      raise ActiveRecord::Rollback
    end
  ensure
    token&.destroy!
    User.current = nil
  end

  test 'browser Gantt defaults are shared with Rails' do
    result = browser_form_changes(
      [['/projects/ecookbook/issues/gantt?months=2&zoom=1', '/projects/1/issues/gantt/preferences', {}]],
      ['SELECT others FROM user_preferences WHERE user_id=2']
    ).first
    assert_equal 302, result['status']
    raw = result['stored_state'].first.first.first
    preference = UserPreference.type_for_attribute('others').deserialize(raw)
    assert_equal [2, 1], preference.values_at(:gantt_months, :gantt_zoom)
    User.current = User.find(2)
    User.current.pref.update!(:others => preference)
    chart = Redmine::Helpers::Gantt.new
    assert_equal [2, 1], [chart.months, chart.zoom]
  ensure
    User.current = nil
  end

  test 'native Gantt filters include the Rails schedule boundaries and draw progress' do
    token = Token.create!(:user => User.find(2), :action => 'api')
    log_user('jsmith', 'jsmith')
    start = Date.current.beginning_of_month + 1
    issue = Issue.generate!(:project => Project.find(1), :start_date => start, :due_date => start + 10,
                            :done_ratio => 40, :estimated_hours => 2.5)
    url = "/projects/ecookbook/issues/gantt?set_filter=1&year=#{start.year}&month=#{start.month}&draw_progress_line=1"
    native = "#{url}&start_date_min=#{start}&due_date_max=#{start + 10}&done_ratio_min=40&estimated_hours_max=2.5"
    result = native_responses([native], :auth_headers => {'X-Redmine-API-Key' => token.value}).first
    assert_equal 200, result['status']
    get "#{url}&start_date=%3E%3D#{start}&due_date=%3C%3D#{start + 10}&done_ratio=%3E%3D40&estimated_hours=%3C%3D2.5"
    assert_response :success
    expected = css_select('.issue-subject').pluck('id')
    assert_includes expected, "issue-#{issue.id}"
    page = Nokogiri::HTML(result['issue_html'])
    assert_equal expected.sort, page.css('tbody tr[id]').pluck('id').sort
    assert page.at_css("#issue-#{issue.id} [data-progress='done']")
    assert page.at_css("select[name='draw_progress_line'] option[value='1'][selected]")
  ensure
    issue&.destroy!
    token&.destroy!
  end

  test 'native Gantt uses the Rails version schedule and visible weighted progress' do
    token = Token.create!(:user => User.find(2), :action => 'api')
    log_user('jsmith', 'jsmith')
    project = Project.find(1)
    start = Date.current.beginning_of_month + 2
    version = Version.create!(:project => project, :name => 'Gantt milestone', :effective_date => start + 26)
    first = Issue.generate!(:project => project, :fixed_version => version, :start_date => start,
                            :estimated_hours => 2, :done_ratio => 25)
    second = Issue.generate!(:project => project, :fixed_version => version, :start_date => start + 7,
                             :estimated_hours => 6, :done_ratio => 75)
    relation = IssueRelation.create!(:issue_from => first, :issue_to => second, :relation_type => 'blocks')
    url = "/projects/ecookbook/issues/gantt?set_filter=1&year=#{start.year}&month=#{start.month}&months=2&zoom=3"
    result = native_responses([url], :auth_headers => {'X-Redmine-API-Key' => token.value}).first
    assert_equal 200, result['status']
    get url
    assert_response :success
    assert_select "#task-todo-version-#{version.id}"
    assert_select "#task-todo-issue-#{first.id}[data-rels]"
    page = Nokogiri::HTML(result['issue_html'])
    row = page.css('tr.version').find {|tr| tr.text.include?(version.name)}
    assert_not_nil row
    percent = version.visible_fixed_issues.completed_percent.round
    assert_equal 63, percent
    assert_includes row.text, "#{version.start_date} – #{version.due_date} · #{percent}% complete"
    assert_equal 'left:16px;width:216px', row.at_css('.bar')['style']
    assert_equal 'left:0;width:135px', row.at_css('.done')['style']
    assert page.at_css("#issue-#{first.id} a[data-relation='blocks'][href='#issue-#{second.id}']")
  ensure
    relation&.destroy!
    second&.destroy!
    first&.destroy!
    version&.destroy!
    token&.destroy!
  end

  test 'native issue list matches visible Rails rows across projects, filters and pages' do
    token = Token.create!(:user => User.find(2), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    log_user('jsmith', 'jsmith')
    cases = [
      ['/issues', 'sort=id:desc'],
      ['/projects/ecookbook/issues', 'sort=id&status_id=*'],
      ['/issues', 'sort=id&assigned_to_id=me&status_id=*'],
      ['/issues', 'sort=id&status_id=*&per_page=10&page=2'],
      ['/projects/ecookbook/issues', 'sort=id&tracker_id=1&priority_id=4&c[]=priority&c[]=author&c[]=subject']
    ]
    with_settings(:per_page_options => '10,25,50') do
      paths = cases.map {|path, query| "#{path}?#{query}"}
      results = native_responses(paths, :auth_headers => headers)
      browser = browser_issue_pages(paths)
      cases.each_with_index do |(path, query), index|
        get "#{path}?set_filter=1&#{query}"
        assert_response :success
        expected = css_select('tr.issue').pluck('id')
        assert_not_empty expected
        assert_equal 200, results[index]['status']
        page = Nokogiri::HTML(results[index]['issue_html'])
        assert_equal expected, page.css('tr.ticket').pluck('id'), query
        assert_equal expected, browser[index].css('tr.ticket').pluck('id'), query
        columns = css_select('table.issues thead th:not(.checkbox):not(.buttons)').pluck('class')
        assert_equal columns, page.css('thead th').pluck('data-column'), query
        assert_equal expected.map {|id| id.sub('issue-', '/issues/')}, page.css('a.subject').pluck('href')
      end
    end
  ensure
    token&.destroy!
  end

  test 'native personal defaults match Rails queries and toolbar language preferences' do
    user = User.find(2)
    token = Token.create!(:user => user, :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    query = IssueQuery.new(:name => 'My open issues', :user_id => user.id)
    query.column_names = %w(subject priority tracker)
    query.sort_criteria = [['id', 'asc']]
    query.save!
    pref = {:default_issue_query => query.id.to_s, :default_project_query => '11',
            :toolbar_language_options => 'Ruby,cpp, bar, c, java_script,css'}
    paths = %w[/my/account.json /issues /projects/ecookbook/issues /projects /issues?without_default=1]
    writes = [['PUT', {:pref => pref}]] + Array.new(paths.length - 1) {['GET', nil]}
    results = native_responses(paths, :auth_headers => headers, :writes => writes,
                               :stored_state => ['SELECT others FROM user_preferences WHERE user_id=2'])
    assert_equal [204, 200, 200, 200, 200], results.pluck('status')
    stored = UserPreference.type_for_attribute('others').deserialize(results.first['stored_state'].first.first.first)
    assert_not_includes results.last['issue_html'], 'name="query_id"'
    assert_includes results[3]['directory_body'], '<h1>Projects as list</h1>'
    log_user('jsmith', 'jsmith')
    User.transaction do
      user.pref.update!(pref)
      assert_equal user.pref.others, stored
      [1, 2].each do |index|
        get paths[index]
        assert_response :success
        assert_select 'h2', :text => query.name
        expected = css_select('tr.issue').pluck('id')
        assert_not_empty expected
        page = Nokogiri::HTML(results[index]['issue_html'])
        assert_equal expected, page.css('tr.ticket').pluck('id')
        assert_equal %w(id subject priority tracker), page.css('thead th').pluck('data-column')
      end
      get '/projects'
      assert_response :success
      assert_select 'h2', :text => ProjectQuery.find(11).name
      raise ActiveRecord::Rollback
    end
  ensure
    query&.destroy!
    token&.destroy!
    User.current = nil
  end

  test 'native issue list reads Rails column preferences from the authorized saved query' do
    token = Token.create!(:user => User.find(2), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    log_user('jsmith', 'jsmith')
    query = IssueQuery.new(:project_id => 1, :name => 'Ordered fields', :user_id => 2)
    query.column_names = %w(subject priority tracker category estimated_hours)
    query.save!
    path = "/projects/ecookbook/issues?query_id=#{query.id}"
    get path
    assert_response :success
    result = native_responses([path], :auth_headers => headers).first
    assert_equal 200, result['status']
    page = Nokogiri::HTML(result['issue_html'])
    expected = css_select('table.issues thead th:not(.checkbox):not(.buttons)').pluck('class')
    assert_equal %w(id subject priority tracker category estimated_hours), expected
    assert_equal expected, page.css('thead th').pluck('data-column')
    assert_not_empty css_select('tr.issue')
    fields = %w(subject priority tracker category)
    css_select('tr.issue').each do |row|
      fields.each do |column|
        actual = page.at_css("##{row['id']} td[data-column='#{column}']")
        assert_equal row.at_css("td.#{column}").text.strip, actual.text.strip
      end
    end
  ensure
    query&.destroy!
    token&.destroy!
  end

  test 'native issue editor compares creation and copy forms and persisted values with Rails' do
    token = Token.create!(:user => User.find(2), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    log_user('jsmith', 'jsmith')
    path = '/projects/ecookbook/issues'
    attrs = {:subject => 'New form comparison', :tracker_id => '1', :custom_field_values => {'2' => 'Initial'}}
    copy = {:copy_from => '1', :issue => {:subject => 'Copied form comparison', :lock_version => Issue.find(1).lock_version}}
    columns = %w(project_id tracker_id status_id author_id subject priority_id category_id fixed_version_id)
    with_settings(:link_copied_issue => 'ask', :copy_attachments_on_issue_copy => 'ask') do
      state = ["SELECT #{columns.join(',')} FROM issues WHERE subject LIKE '%form comparison' ORDER BY id"]
      results = native_responses(
        ["#{path}/new", "#{path}/1/copy", path, path], :auth_headers => headers,
        :writes => [['GET', nil], ['GET', nil], ['POST', {:issue => attrs}], ['POST', copy]],
        :stored_state => state
      )
      assert_equal [200, 200, 201, 201], results.pluck('status')
      target = '/projects/1/issues'
      browser = browser_form_changes(
        [["#{path}/new", target, {:issue => attrs}], ["#{path}/1/copy", target, copy]], state
      )
      assert_equal [201, 201], browser.pluck('status')
      assert_equal results.last['stored_state'], browser.last['stored_state']
      ["#{path}/new", "#{path}/1/copy"].each_with_index do |url, index|
        get url
        assert_response :success
        form = Nokogiri::HTML(results[index]['issue_html']).at_css('#issue-form')
        ['#issue_subject', '#issue_custom_field_values_2'].each do |selector|
          assert_equal css_select(selector).first['value'].to_s, form.at_css(selector)['value'].to_s
        end
        ['#issue_tracker_id', '#issue_status_id', '#issue_priority_id'].each do |selector|
          expected = css_select("#{selector} option").pluck('value').compact_blank.sort
          assert_not_empty expected
          assert_equal expected, form.css("#{selector} option").pluck('value').compact_blank.sort
        end
        assert_equal css_select('#link_copy[checked]').size, form.css('#link_copy[checked]').size
      end
      post path, :params => {:issue => attrs}
      assert_response :redirect
      post path, :params => {:copy_from => '1', :issue => copy[:issue].except(:lock_version)}
      assert_response :redirect
      actual = Issue.where("subject LIKE '%form comparison'").order(:id).pluck(*columns)
      assert_equal 2, actual.length
      assert_equal actual, results.last['stored_state'].first
    end
  ensure
    token&.destroy!
  end

  test 'native issue editor matches Rails form values, preview links and stored edits' do
    token = Token.create!(:user => User.find(2), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    path = '/issues/1/edit'
    preview = '/issues/preview?issue_id=1&project_id=ecookbook'
    draft = {:text => 'See [[Another page|Guide]] and #2'}
    attrs = {:subject => 'Updated by editor', :notes => 'Reviewed', :lock_version => Issue.find(1).lock_version,
             :custom_field_values => {'1' => 'Oracle', '2' => 'Updated field'}}
    log_user('jsmith', 'jsmith')
    with_settings(:text_formatting => 'none') do
      state = ['SELECT subject,lock_version FROM issues WHERE id=1',
               "SELECT notes FROM journals WHERE journalized_type='Issue' AND journalized_id=1 ORDER BY id",
               "SELECT custom_field_id,value FROM custom_values WHERE customized_type='Issue' " \
                 'AND customized_id=1 ORDER BY custom_field_id']
      results = native_responses(
        [path, preview, path, path], :auth_headers => headers,
        :writes => [['GET', nil], ['POST', draft], ['POST', {:issue => attrs}], ['POST', {:issue => attrs}]],
        :stored_state => state
      )
      assert_equal [200, 200, 204, 409], results.pluck('status')
      browser = browser_form_changes(
        [[path, '/issues/preview?issue_id=1', draft], [path, path, {:issue => attrs}], [path, path, {:issue => attrs}]],
        state
      )
      assert_equal [200, 204, 409], browser.pluck('status')
      assert_includes browser.first['preview'], 'See'
      assert_equal results.drop(1).pluck('stored_state'), browser.pluck('stored_state')
      get path
      assert_response :success
      form = Nokogiri::HTML(results.first['issue_html']).at_css('#issue-form')
      ['#issue_subject', '#issue_lock_version', '#issue_custom_field_values_2', '#issue_parent_issue_id'].each do |selector|
        assert_equal css_select(selector).first['value'].to_s, form.at_css(selector)['value'].to_s
      end
      ['#issue_description', '#issue_notes'].each do |selector|
        assert_equal css_select(selector).first.text.strip, form.at_css(selector).text.strip
      end
      ['#issue_status_id', '#issue_tracker_id', '#issue_project_id', '#issue_custom_field_values_1'].each do |selector|
        expected = css_select("#{selector} option").pluck('value').compact_blank.sort
        assert_not_empty expected
        assert_equal expected, form.css("#{selector} option").pluck('value').compact_blank.sort
      end
      post preview, :params => draft
      assert_response :success
      assert_equal css_select('a').pluck('href'), Nokogiri::HTML.fragment(results.second['preview']).css('a').pluck('href')
      put '/issues/1', :params => {:issue => attrs}
      assert_response :redirect
      issue = Issue.find(1)
      assert_equal [[[issue.subject, issue.lock_version]], issue.journals.order(:id).pluck(:notes).zip,
                    issue.custom_values.order(:custom_field_id).pluck(:custom_field_id, :value)],
                   results.third['stored_state']
      assert_equal results.third['stored_state'], results.last['stored_state']
    end
  ensure
    token&.destroy!
  end

  test 'native wiki markup in issue descriptions and journal notes matches Rails destinations' do
    token = Token.create!(:user => User.find(2), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    issue = Issue.find(1)
    journal = Journal.find(2)
    description = issue.description
    notes = journal.notes
    issue.update_column(:description, 'Read [[Another page|Guide]] and #1')
    journal.update_column(:notes, 'Follow #2 and #note-1')
    log_user('jsmith', 'jsmith')
    with_settings(:text_formatting => 'none') do
      get '/issues/1'
      assert_response :success
      response = native_responses(['/issues/1'], :auth_headers => headers).first
      assert_equal 200, response['status']
      summary = Nokogiri::HTML(response['issue_html'])
      pages = browser_reads(['/projects/ecookbook/wiki/Another_page', '/issues/1'])
      assert_equal [200, 200], pages.pluck('status')
      detail = Nokogiri::HTML(pages.last['issue_html'])
      assert_equal issue.subject, detail.at_css('h1').text
      assert_equal summary.css('#history .note').pluck('id'), detail.css('#history .note').pluck('id')
      assert_equal summary.css('#history .journal-note').map(&:text), detail.css('#history .journal-note').map(&:text)
      ['#issue_description_wiki.wiki', '#journal-2-notes.wiki.journal-note'].each do |selector|
        expected = css_select(selector).first
        assert_equal 2, expected.css('a').size
        [summary, detail].each do |document|
          actual = document.at_css(selector)
          assert_equal expected.css('a').pluck('href'), actual.css('a').pluck('href')
          assert_equal expected.text.strip, actual.text.strip
        end
      end
    end
  ensure
    issue&.update_column(:description, description)
    journal&.update_column(:notes, notes)
    token&.destroy!
  end

  test 'native wiki inline references and issue history match Rails anchors' do
    token = Token.create!(:user => User.find(2), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    path = '/projects/ecookbook/wiki/Another_page'
    content = WikiPage.find(2).content
    previous = content.text
    content.update_column(:text, '#1, [##2], (#1-1) ##1#note-2. !#1 !##1 #01 ##02 #999999 abc#1 #1/guide')
    log_user('jsmith', 'jsmith')
    with_settings(:text_formatting => 'none') do
      get path
      assert_response :success
      links = lambda do |page|
        page.css('a.issue').map {|a| [a['href'], a['class'], a['title'], a.text]}
      end
      expected = links.call(css_select('.wiki.wiki-page').first)
      assert_equal 4, expected.size
      get '/issues/1'
      assert_response :success
      expected_notes = css_select('#history .note').pluck('id')
      assert_includes expected_notes, 'note-2'
      wiki, issue = native_responses([path, '/issues/1'], :auth_headers => headers)
      assert_equal [200, 200], [wiki['status'], issue['status']]
      article = Nokogiri::HTML(wiki['wiki_html']).at_css('article')
      assert_equal expected, links.call(article)
      assert_includes article.text, '#1 ##1 #01 ##02 #999999 abc#1 #1/guide'
      summary = Nokogiri::HTML(issue['issue_html'])
      assert_equal expected_notes, summary.css('#history .note').pluck('id')
      assert_equal ['/issues/2'], summary.css('#history a.issue').pluck('href')
    end
  ensure
    content.update_column(:text, previous) if content && previous
    token&.destroy!
  end

  test 'native wiki issue links match Rails classes, labels, titles and destinations' do
    token = Token.create!(:user => User.find(2), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    path = '/projects/ecookbook/wiki/Another_page'
    content = WikiPage.find(2).content
    previous = content.text
    source = <<~TEXT
      {{issue(1)}}

      {{issue(1, project=true, tracker=false)}}

      {{issue(1, subject=false, tracker=false)}}

      {{issue(2, subject=invalid, project=false)}}

      {{issue(999999)}}
    TEXT
    content.update_column(:text, source)
    log_user('jsmith', 'jsmith')
    with_settings(:text_formatting => 'none') do
      get path
      assert_response :success
      links = lambda do |page|
        page.css('a.issue').map {|a| [a['href'], a['class'], a['title'], a.text, a.parent.text.strip]}
      end
      expected = links.call(css_select('.wiki.wiki-page').first)
      assert_equal 4, expected.size
      result = native_responses([path], :auth_headers => headers).first
      assert_equal 200, result['status']
      article = Nokogiri::HTML(result['wiki_html']).at_css('article')
      assert_equal expected, links.call(article)
      assert_includes article.text, '#999999'
    end
  ensure
    content.update_column(:text, previous) if content && previous
    token&.destroy!
  end

  test 'native wiki recent pages match Rails time labels, limits and tied updates' do
    token = Token.create!(:user => User.find(2), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    path = '/projects/ecookbook/wiki/Another_page'
    content = WikiPage.find(2).content
    previous = content.text
    stamps = WikiContent.where(:page_id => [1, 2, 5, 6]).pluck(:page_id, :updated_on)
    content.update_column(:text, <<~TEXT)
      {{recent_pages(time=true)}}

      {{recent_pages(project=ecookbook, days=3, limit=1)}}

      {{recent_pages(project=missing)}}

      !{{recent_pages}}
    TEXT
    WikiContent.where(:page_id => [5, 6]).update_all(:updated_on => 2.hours.ago)
    WikiContent.where(:page_id => 2).update_all(:updated_on => 1.day.ago)
    WikiContent.where(:page_id => 1).update_all(:updated_on => 8.days.ago)
    log_user('jsmith', 'jsmith')
    with_settings(:text_formatting => 'none') do
      get path
      assert_response :success
      items = lambda do |page|
        page.css('ul > li > a').map {|a| [a['href'], a.parent.text.strip]}
      end
      expected = items.call(css_select('.wiki.wiki-page').first)
      assert_equal 4, expected.size
      assert_equal 'Child 2 (about 2 hours)', expected.first.last
      result = native_responses([path], :auth_headers => headers).first
      assert_equal 200, result['status']
      article = Nokogiri::HTML(result['wiki_html']).at_css('article')
      assert_equal expected, items.call(article)
      assert_equal 1, article.text.scan('{{recent_pages}}').size
    end
  ensure
    content.update_column(:text, previous) if content && previous
    stamps&.each {|id, stamp| WikiContent.where(:page_id => id).update_all(:updated_on => stamp)}
    token&.destroy!
  end

  test 'native wiki child pages match Rails link order, depth and parent selection' do
    token = Token.create!(:user => User.find(2), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    path = '/projects/ecookbook/wiki/Another_page'
    content = WikiPage.find(2).content
    previous = content.text
    source = <<~TEXT
      {{child_pages}}

      {{child_pages(Another page, depth=1, parent=1)}}

      {{child_pages(ecookbook:Another_page, depth=1)}}

      {{child_pages(Child_1, parent=0)}}

      !{{child_pages}}
    TEXT
    content.update_column(:text, source)
    log_user('jsmith', 'jsmith')
    with_settings(:text_formatting => 'none') do
      get path
      assert_response :success
      hierarchy = lambda do |page|
        page.css('ul.pages-hierarchy a').map {|a| [a['href'], a.text, a.ancestors('ul').size]}
      end
      expected = hierarchy.call(css_select('.wiki.wiki-page').first)
      assert_equal 10, expected.size
      result = native_responses([path], :auth_headers => headers).first
      assert_equal 200, result['status']
      article = Nokogiri::HTML(result['wiki_html']).at_css('article')
      assert_equal expected, hierarchy.call(article)
      assert_equal 1, article.text.scan('{{child_pages}}').size
    end
  ensure
    content.update_column(:text, previous) if content && previous
    token&.destroy!
  end

  test 'native wiki toc matches Rails nesting, labels, alignment and heading links' do
    content = WikiPage.find(2).content
    previous = content.text
    source = <<~TEXT
      {{>toc}}

      h1. Guide

      h3. *First* steps

      h2. Setup

      h2. Setup

      h4. Detail

      h5. More

      h6. End
    TEXT
    content.update_column(:text, source)
    log_user('jsmith', 'jsmith')
    with_settings(:text_formatting => 'textile') do
      get '/projects/ecookbook/wiki/Another_page'
      assert_response :success
      expected = css_select('.wiki.wiki-page').first
      # Exercise the renderer without optional Python formatter packages in the Rails test environment.
      script = <<~PYTHON
        import sys
        sys.path.insert(0, sys.argv[1])
        from python_core_wiki_render import WikiMarkup
        parser = WikiMarkup("Another_page", {})
        parser.feed("<p>{{&gt;toc}}</p><h1>Guide</h1><h3><strong>First</strong> steps</h3>"
                    "<h2>Setup</h2><h2>Setup</h2><h4>Detail</h4><h5>More</h5><h6>End</h6>")
        print(parser.result())
      PYTHON
      output, error, status = Open3.capture3('python3', '-I', '-S', '-B', '-c', script, Rails.root.join('tools').to_s)
      assert status.success?, error.lines.last
      actual = Nokogiri::HTML.fragment(output)
      outline = lambda do |page|
        page.css('ul.toc.right a').map {|a| [a['href'], a.text, a.ancestors('ul').size]}
      end
      assert_equal 5, outline.call(expected).size
      assert_equal outline.call(expected), outline.call(actual)
      links = expected.css('a.wiki-anchor').pluck('href')
      assert_equal 7, links.size
      assert_equal links, actual.css('a.wiki-anchor').pluck('href')
    end
  ensure
    content.update_column(:text, previous) if content && previous
  end

  test 'native wiki thumbnail links match Rails sizes, labels and attachment selection' do
    page = WikiPage.find(4)
    content = page.content
    previous = content.text
    source = <<~TEXT
      {{thumbnail(LOGO.gif)}}

      {{thumbnail(logo.gif, size=51, title=Small logo)}}

      {{thumbnail(logo.gif, size=0)}}
    TEXT
    content.update_column(:text, source)
    log_user('jsmith', 'jsmith')
    with_settings(:text_formatting => 'none') do
      get '/projects/ecookbook/wiki/Page_with_an_inline_image'
      assert_response :success
      files = page.attachments.order(:created_on, :id).pluck(:id, :filename, :description)
      script = <<~PYTHON
        import json, sys
        sys.path.insert(0, sys.argv[1])
        from python_core_wiki_attachments import image_index
        from python_core_wiki_render import WikiMarkup
        source, files = json.load(sys.stdin)
        items = [dict(id=i, filename=n, description=d) for i,n,d in files]
        parser = WikiMarkup("Page_with_an_inline_image", {}, images=image_index(items, "images"))
        parser.feed_source(source, "none")
        print(parser.result())
      PYTHON
      output, error, status = Open3.capture3(
        'python3', '-I', '-S', '-B', '-c', script, Rails.root.join('tools').to_s, :stdin_data => [source, files].to_json
      )
      assert status.success?, error.lines.last
      links = lambda do |body|
        body.css('a.thumbnail').map do |link|
          img = link.at_css('img')
          [link['href'], link['title'], img['src'], img['alt']]
        end
      end
      expected = links.call(css_select('.wiki.wiki-page').first)
      assert_equal 3, expected.size
      assert_equal expected, links.call(Nokogiri::HTML.fragment(output))
    end
  ensure
    content.update_column(:text, previous) if content && previous
  end

  test 'native wiki images match Rails on current and historical pages and transfer converted files' do
    https!
    set_fixtures_attachments_directory
    token = Token.create!(:user => User.find(2), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    attachment = Attachment.find(16)
    previous = attachment.attributes.slice('container_type', 'container_id', 'digest')
    attachment.update_columns(:container_type => 'WikiPage', :container_id => 4)
    attachment.update_digest_to_sha256!
    assert_equal 64, attachment.reload.digest.length
    assert_download_parity(headers, attachment)
    log_user('jsmith', 'jsmith')
    with_settings(:text_formatting => 'textile') do
      path = '/projects/ecookbook/wiki/Page_with_an_inline_image'
      files = WikiPage.find(4).attachments.order(:created_on, :id).pluck(:id, :filename, :description)
      script = <<~PYTHON
        import json, sys
        sys.path.insert(0, sys.argv[1])
        from python_core_wiki_attachments import image_index
        from python_core_wiki_render import WikiMarkup
        items = [dict(id=i, filename=n, description=d) for i,n,d in json.load(sys.stdin)]
        parser = WikiMarkup("Page_with_an_inline_image", {}, images=image_index(items))
        parser.feed('<img src="logo.gif" alt="">')
        print(parser.result())
      PYTHON
      output, error, status = Open3.capture3(
        'python3', '-I', '-S', '-B', '-c', script, Rails.root.join('tools').to_s, :stdin_data => files.to_json
      )
      assert status.success?, error.lines.last
      image = Nokogiri::HTML.fragment(output).at_css('img')
      attributes = %w[src alt title loading]
      [path, "#{path}/1"].each do |target|
        get target
        assert_response :success
        expected = css_select('.wiki.wiki-page img').first
        attributes.each do |attribute|
          assert_equal expected[attribute], image[attribute], attribute
        end
      end
    end
  ensure
    attachment.update_columns(previous) if previous
    token&.destroy!
    https!(false)
  end

  test 'native wiki links match Rails destinations, anchors, labels and missing parents' do
    token = Token.create!(:user => User.find(2), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    path = '/projects/ecookbook/wiki/Another_page'
    content = WikiPage.find(2).content
    previous = content.text
    redirect = WikiRedirect.create!(:wiki_id => 1, :title => 'Former', :redirects_to => 'Another_page')
    content.update_column(:text, '[[CookBook documentation#First steps]] [[Another page#Setup|Here]] ' \
                                 '[[#Setup]] [[Former#Setup]] [[New chapter#First steps|Next]] ' \
                                 '[[onlinestore:]] [[OnlineStore:Start page]] [[onlinestore:No page]] ' \
                                 '[[private-child:Wiki]] ![[Escaped]]')
    log_user('jsmith', 'jsmith')
    with_settings(:text_formatting => 'none') do
      get path
      assert_response :success
      expected = css_select('.wiki a.wiki-page').map {|a| [a['href'], a['class'], a.text]}
      assert_equal 8, expected.size
      result = native_responses([path], :auth_headers => headers).first
      assert_equal 200, result['status']
      article = Nokogiri::HTML(result['wiki_html']).at_css('article')
      assert_equal expected, article.css('a.wiki-page').map {|a| [a['href'], a['class'], a.text]}
      assert_includes article.text, '[[private-child:Wiki]]'
      assert_includes article.text, '[[Escaped]]'
    end
  ensure
    content.update_column(:text, previous) if content && previous
    redirect&.destroy!
    token&.destroy!
  end

  test 'native browser wiki management matches Rails protection revisions and child reassignment' do
    log_user('admin', 'admin')
    base = '/projects/ecookbook/wiki'
    protect = "#{base}/CookBook_documentation/protect"
    revision = "#{base}/CookBook_documentation/3"
    rename = "#{base}/Another_page/rename"
    renamed = "#{base}/Browser_guide"
    attrs = {'wiki_id' => '1', 'title' => 'Browser guide', 'parent_id' => '1', 'redirect_existing_links' => '1'}
    children = {'todo' => 'reassign', 'reassign_to_id' => '1'}
    changes = [
      [protect, protect, {}],
      ["#{revision}/delete", "#{revision}/delete", {'confirm' => '1'}],
      [rename, rename, attrs],
      ["#{renamed}/delete", "#{renamed}/delete", children.merge('confirm' => '1')]
    ]
    actions = [
      [:post, protect, {:protected => '0'}],
      [:delete, revision, {}],
      [:post, rename, {:wiki_page => attrs}],
      [:delete, renamed, children]
    ]
    with_settings(:rest_api_enabled => '0') do
      results = browser_form_changes(changes, WIKI_STATE, :login => 'admin')
      WikiPage.transaction do
        actions.zip(results).each do |(method, target, params), result|
          public_send(method, target, :params => params)
          assert_response :redirect
          assert_equal 302, result['status'], target
          WIKI_STATE.zip(result.fetch('stored_state')).each do |sql, rows|
            assert_equal ActiveRecord::Base.connection.select_rows(sql), rows, "#{target} #{sql}"
          end
        end
        assert_equal [1, 1], WikiPage.where(:id => [5, 6]).pluck(:parent_id)
        raise ActiveRecord::Rollback
      end
    end
  end

  test 'native browser wiki matches Rails editor revisions with REST disabled' do
    log_user('jsmith', 'jsmith')
    page = WikiPage.find(1)
    path = "/projects/ecookbook/wiki/#{page.title}"
    edit = "#{path}/edit"
    attrs = {:version => page.content.version, :text => 'Edited in a browser', :comments => 'Compare revisions'}
    with_settings(:rest_api_enabled => '0', :notified_events => [], :wiki_compression => 'gzip') do
      paths = [path, "#{path}/history", "#{path}/2", "#{path}/2/diff", "#{path}/2/annotate", edit]
      paths.zip(browser_reads(paths)).each do |url, result|
        get url
        assert_equal 200, response.status, url
        assert_equal 200, result['status'], url
      end
      changes = [[edit, edit, {:wiki_page => attrs.merge(:page_id => page.id)}]]
      result = browser_form_changes(changes, WIKI_STATE).first
      assert_equal 204, result['status']
      assert_equal 0, result['wiki_notices']
      WikiPage.transaction do
        put path, :params => {:content => attrs}
        assert_response :redirect
        WIKI_STATE.zip(result.fetch('stored_state')).each do |sql, rows|
          assert_equal ActiveRecord::Base.connection.select_rows(sql), rows, sql
        end
        raise ActiveRecord::Rollback
      end
    end
  end

  test 'native wiki editor matches Rails section tokens, new headings and restore locks' do
    token = Token.create!(:user => User.find(2), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    root = '/projects/ecookbook/wiki'
    paths = %w[Page_with_sections/edit?section=2 CookBook_documentation/edit?version=2 New_guide/edit]
    log_user('jsmith', 'jsmith')
    with_settings(:text_formatting => 'textile') do
      requests = paths.map {|suffix| "#{root}/#{suffix.sub('edit', 'edit.json')}"}
      results = native_responses(requests, :auth_headers => headers)
      paths.zip(results).each do |suffix, result|
        get "#{root}/#{suffix}"
        assert_response :success
        assert_equal 200, result['status'], suffix
        edit = result['data']['wiki_edit']
        assert_equal css_select('textarea[name="content[text]"]').first.text.strip, edit['text'].strip
        assert_equal css_select('input[name="content[comments]"]').first['value'].to_s, edit['comments']
        if suffix.include?('section')
          assert_equal css_select('input[name=section_hash]').first['value'], edit['section_hash']
        elsif suffix.include?('version')
          assert_equal css_select('input[name="content[version]"]').first['value'].to_i, edit['version']
          assert_equal 2, edit['source_version']
        end
      end
    end
    with_settings(:text_formatting => 'none') do
      path = "#{root}/New_guide/preview"
      params = {:content => {:text => 'Draft & text'}}
      post path, :params => params, :xhr => true
      assert_response :success
      result = native_responses([path], :auth_headers => headers, :writes => [['POST', params]]).first
      assert_equal 200, result['status']
      assert_equal Nokogiri::HTML.fragment(response.body).text.strip, Nokogiri::HTML.fragment(result['preview']).text.strip
    end
  ensure
    token&.destroy!
  end

  test 'native wiki date index and archives match Rails order, timestamps and revision text' do
    user = User.find(2)
    original = user.pref.time_zone
    user.pref.update!(:time_zone => 'Tokyo')
    token = Token.create!(:user => user, :action => 'api')
    root = '/projects/ecookbook/wiki'
    paths = %w[date_index export.zip CookBook_documentation/2.txt].map {|name| "#{root}/#{name}"}
    index, archive, text = native_responses(paths, :auth_headers => {'X-Redmine-API-Key' => token.value})
    [index, archive, text].each {|result| assert_equal 200, result['status']}
    log_user('jsmith', 'jsmith')
    get paths.first
    assert_response :success
    rails_titles = css_select('#content h3 + ul li a').map(&:text)
    assert_equal Project.find(1).wiki.pages.count, rails_titles.size
    assert_equal rails_titles, Nokogiri::HTML(index['index_html']).css('main h2 + ul li a').map(&:text)
    get paths.second
    assert_response :success
    assert_equal response.headers['Content-Disposition'], archive['headers']['content-disposition']
    entries = lambda do |bytes|
      values = []
      Zip::InputStream.open(StringIO.new(bytes)) do |io|
        while (entry = io.get_next_entry)
          local = entry.instance_variable_get(:@time)
          values << [entry.name.b, io.read.b, local.to_a.first(6), entry.extra[:universaltime].mtime.to_i]
        end
      end
      values
    end
    assert_equal entries.call(response.body), entries.call(Base64.strict_decode64(archive['archive']))
    get paths.last
    assert_response :success
    assert_equal Digest::SHA256.hexdigest(response.body), text['digest']
    assert_equal response.headers['Content-Disposition'], text['headers']['content-disposition']
  ensure
    token&.destroy!
    user&.pref&.update!(:time_zone => original)
  end

  test 'native wiki history matches Rails word comparisons and line authors' do
    token = Token.create!(:user => User.find(1), :action => 'api')
    headers = {'X-Redmine-API-Key' => token.value}
    page = WikiPage.find(1)
    records = page.content.versions.reorder(:version).to_a
    saved = records.map {|record| record.attributes.slice('data', 'compression')}
    texts = ["  one\r\nsame\r\ntwo\r\nsame\r\nend", "two\nsame\n<old> & 'one'\nsame\nend\n",
             "same\r\nsame\r\n<new> & \"two\"\r\nend\r\n\r\n"]
    records.zip(texts).each do |record, text|
      record.update_columns(:data => Zlib::Deflate.deflate(text), :compression => 'gzip')
    end
    root = "/projects/1/wiki/#{page.title}"
    paths = %w[history.json?limit=2 diff.json 1/diff.json?version_from=3 2/diff.json 2/annotate.json 3/annotate.json]
    results = native_responses(paths.map {|path| "#{root}/#{path}"}, :auth_headers => headers)
    results.each {|result| assert_equal 200, result['status']}
    history = results.shift['data']['wiki_history']
    assert_equal records.size, history['total_count']
    assert_equal records.reverse.take(2).map(&:version), history['revisions'].pluck('version')
    [page.diff, page.diff(1, 3), page.diff(2)].each do |diff|
      actual = results.shift['data']['wiki_diff']
      assert_equal diff.content_to.version, actual['version']
      assert_equal diff.content_from.version, actual['version_from']
      assert_equal diff.to_html.to_s, actual['html']
    end
    [2, 3].each do |version|
      lines = results.shift['data']['wiki_annotate']['lines']
      expected = page.annotate(version).lines.map {|number, author, text| [number, author&.id, text]}
      assert_equal expected, lines.map {|line| [line['version'], line.dig('author', 'id'), line['text']]}
    end
  ensure
    records.zip(saved).each {|record, attrs| record.update_columns(attrs)} if saved
    token&.destroy!
  end

  test 'native wiki revisions require the additional history permission' do
    role = Role.generate!(:permissions => [:view_wiki_pages])
    member = Member.create!(:project => Project.find(1), :principal => Group.anonymous, :roles => [role])
    assert_catalog_parity(%w[/projects/1/wiki.xml])
    %w[/projects/1/wiki/CookBook_documentation/3.json /projects/1/wiki.xml?version=2].each do |path|
      get path
      assert_response :unauthorized
      assert_equal response.status, native_responses([path]).first['status']
    end
  ensure
    member&.destroy!
    role&.destroy!
  end

  test 'anonymous category and wiki reads follow project membership overrides' do
    role = Role.generate!(:permissions => [:manage_categories])
    member = Member.create!(:project => Project.find(1), :principal => Group.anonymous, :roles => [role])
    assert_catalog_parity(%w[/projects/1/issue_categories.xml /issue_categories/1.json])
    path = '/projects/1/wiki/index.xml'
    get path
    assert_response :unauthorized
    assert_equal response.status, native_responses([path]).first['status']
  ensure
    member&.destroy!
    role&.destroy!
  end

  test 'native version lists and details match Rails sharing and time totals' do
    paths = %w[
      /projects/1/versions.json /projects/ecookbook/versions.xml
      /projects/1/versions.xml?nometa=1 /projects/subproject1/versions.json?nometa=1
      /versions/1.json /versions/1.xml /versions/2.json /versions/3.xml /versions/4.json
    ]
    assert_catalog_parity(paths)
    get '/projects/1/versions.json'
    ids = response.parsed_body.fetch('versions').pluck('id')
    assert_includes ids, 7
    assert_not_includes ids, 5
    %w[/projects/2/versions.json /versions/7.xml /versions/5.json /versions/999999.xml].each do |path|
      get path
      assert_includes [401, 403, 404], response.status
      assert_equal response.status, native_responses([path]).first['status'], path
    end
  end

  test 'shared version lists distinguish scheduled deletion from archival' do
    owner = Project.find(2)
    original = owner.status
    [Project::STATUS_SCHEDULED_FOR_DELETION, Project::STATUS_ARCHIVED].each do |status|
      owner.update_column(:status, status)
      assert_catalog_parity(%w[/projects/1/versions.xml /projects/1/versions.json])
      ids = response.parsed_body.fetch('versions').pluck('id')
      assert_equal status == Project::STATUS_SCHEDULED_FOR_DELETION, ids.include?(7)
    end
  ensure
    owner.update_column(:status, original) if original
  end

  test 'version estimates follow issue visibility while logged hours span the version' do
    issue = Issue.find(1)
    original = issue.attributes.slice('fixed_version_id', 'is_private', 'estimated_hours')
    issue.update_columns(:fixed_version_id => 1, :is_private => false, :estimated_hours => 3.25)
    paths = %w[/versions/1.xml /versions/1.json]
    assert_catalog_parity(paths)
    before = response.parsed_body.fetch('version')
    assert_operator before.fetch('spent_hours'), :>, 0
    issue.update_column(:is_private, true)
    assert_catalog_parity(paths)
    after = response.parsed_body.fetch('version')
    assert_equal before.fetch('spent_hours'), after.fetch('spent_hours')
    assert_in_delta 3.25, before.fetch('estimated_hours') - after.fetch('estimated_hours')
  ensure
    issue.update_columns(original) if original
  end

  test 'native version custom fields use owner roles and time totals require permission' do
    role = Role.generate!(:permissions => [:view_issues])
    member = Member.create!(:project => Project.find(1), :principal => Group.anonymous, :roles => [role])
    field = VersionCustomField.generate!(:visible => false, :field_format => 'string')
    field.roles << role
    CustomValue.create!(:customized => Version.find(1), :custom_field => field, :value => 'A & B')
    CustomValue.create!(:customized => Version.find(7), :custom_field => field, :value => 'hidden item')
    assert_catalog_parity(%w[/projects/1/versions.json /projects/1/versions.xml /versions/1.xml /versions/1.json])
    entry = response.parsed_body.fetch('version')
    assert_not entry.key?('spent_hours')
    assert_not entry.key?('estimated_hours')
    assert_equal 'A & B', entry.fetch('custom_fields').find {|item| item['id'] == field.id}.fetch('value')
  ensure
    field&.destroy!
    member&.destroy!
    role&.destroy!
  end

  test 'authenticated resource reads follow private owners and visible issue estimates' do
    https!
    user = User.generate!
    role = Role.generate!(:permissions => [:view_issues, :view_time_entries, :manage_issue_relations],
                          :issues_visibility => 'default', :time_entries_visibility => 'own')
    member = User.add_to_project(user, Project.find(1), role)
    field = VersionCustomField.generate!(:visible => false, :field_format => 'string')
    field.roles << role
    CustomValue.create!(:customized => Version.find(7), :custom_field => field, :value => 'Owner value')
    issue = Issue.find(2)
    saved = issue.attributes.slice('assigned_to_id', 'fixed_version_id', 'is_private', 'estimated_hours')
    issue.update_columns(:assigned_to_id => nil, :fixed_version_id => 1, :is_private => true, :estimated_hours => 3.25)
    shared = %w[/projects/ecookbook/versions.json /projects/1/versions.xml?nometa=1 /versions/1.xml /versions/1.json]
    restricted = %w[/projects/2/versions.xml /versions/7.json /projects/2/issue_categories.json /issue_categories/3.xml]
    relations = %w[/issues/2/relations.json /relations/2.xml /relations/2.json]
    Rails.logger.silence do
      token = Token.create!(:user => user, :action => 'api')
      headers = {'X-Redmine-API-Key' => token.value}
      assert_authenticated_parity(shared, headers)
      before = response.parsed_body.fetch('version')
      assert_authenticated_denial(restricted + relations, headers, 403)
      assert_authenticated_denial(%w[/relations/999999.json /issue_categories/999999.xml /versions/999999.json], headers, 404)
      private_member = User.add_to_project(user, Project.find(2), role)
      begin
        issue.update_column(:assigned_to_id, user.id)
        assert_authenticated_parity(restricted + relations + shared, headers)
        after = response.parsed_body.fetch('version')
        assert_equal before.fetch('spent_hours'), after.fetch('spent_hours')
        assert_in_delta 3.25, after.fetch('estimated_hours') - before.fetch('estimated_hours')
      ensure
        private_member.destroy!
      end
      user.update_column(:admin, true)
      assert_authenticated_parity(restricted + relations + shared, headers)
    end
  ensure
    https!(false)
    issue.update_columns(saved) if saved
    field&.destroy!
    member&.destroy!
    user&.destroy!
    role&.destroy!
  end

  test 'authenticated resource scopes separate category and relation management from issue reads' do
    https!
    user = User.generate!
    full = 'view_issues manage_issue_relations manage_categories view_time_entries'
    role = Role.generate!(:permissions => full.split.map(&:to_sym), :issues_visibility => 'all')
    member = User.add_to_project(user, Project.find(1), role)
    categories = %w[/projects/ecookbook/issue_categories.xml /issue_categories/1.json]
    reads = %w[/versions/1.xml /projects/1/versions.json /relations/2.json]
    index = %w[/issues/2/relations.xml]
    Rails.logger.silence do
      application = Doorkeeper::Application.create!(
        :name => 'Resource Test', :redirect_uri => 'http://localhost/callback', :scopes => full
      )
      begin
        ['manage_categories', 'view_issues', full].each do |scope|
          token = Doorkeeper::AccessToken.create!(
            :application_id => application.id, :resource_owner_id => user.id, :scopes => scope, :expires_in => 7200
          )
          headers = {'Authorization' => "Bearer #{token.plaintext_token}"}
          assert_authenticated_parity(categories, headers)
          if scope == 'manage_categories'
            assert_authenticated_denial(reads + index, headers, 403)
          elsif scope == 'view_issues'
            assert_authenticated_parity(reads, headers)
            assert_authenticated_denial(index, headers, 403)
          else
            assert_authenticated_parity(reads + index, headers)
          end
          token.revoke
          assert_authenticated_denial(categories + reads + index, headers, 401)
        end
      ensure
        Doorkeeper::AccessToken.where(:application_id => application.id).delete_all
        application.destroy!
      end
    end
  ensure
    https!(false)
    member&.destroy!
    user&.destroy!
    role&.destroy!
  end

  test 'authenticated issue visibility combines role tracker and privacy grants' do
    https!
    project = Project.find(1)
    user = User.generate!
    group = Group.generate!
    group.users << user
    broad = Role.generate!(:permissions => [:view_issues], :issues_visibility => 'all')
    broad.set_permission_trackers(:view_issues, [2])
    broad.save!
    own = Role.generate!(:permissions => [:view_issues, :view_time_entries], :issues_visibility => 'own',
                         :time_entries_visibility => 'own')
    membership = User.add_to_project(user, project, [broad, own])
    issue = Issue.find(1)
    subscription = Watcher.create!(:watchable => issue, :user => user)
    saved = issue.attributes.slice('assigned_to_id', 'author_id', 'is_private')
    issue.update_columns(:is_private => true)
    paths = %w[/issues.json?status_id=* /issues.xml?limit=2&offset=1 /projects/ecookbook/issues.xml?status_id=*
               /issues.json?watcher_id=me /issues.xml?watcher_id=!me /issues.json?is_private=1 /issues.json?watcher_id=2
               /issues.json?assigned_to_id=me /issues.xml?author_id=me /issues.json?project_id=1&include=relations]
    Rails.logger.silence do
      token = Token.create!(:user => user, :action => 'api')
      headers = {'X-Redmine-API-Key' => token.value}
      assert_authenticated_parity(paths, headers)
      assert_authenticated_denial(%w[/issues/1.json /projects/onlinestore/issues.xml], headers, 403)
      assert_authenticated_denial(%w[/issues/999999.xml /projects/unknown/issues.json], headers, 404)
      issue.update_columns(:assigned_to_id => group.id)
      assert_authenticated_parity(paths + %w[/issues/1.xml /issues/1.json?include=children,journals,relations], headers)
      issue.update_columns(:assigned_to_id => nil, :author_id => user.id)
      assert_authenticated_parity(paths + %w[/issues/1.json], headers)
      own.update_column(:issues_visibility, 'default')
      assert_authenticated_parity(paths, headers)
      assert_authenticated_denial(%w[/issues.json?query_id=3], headers, 403)
      user.update_column(:admin, true)
      admin_paths = %w[/issues.json?query_id=3 /projects/onlinestore/issues.xml
                       /issues.xml?is_private=!1
                       /issues/1.json?include=watchers,allowed_statuses,journals]
      assert_authenticated_parity(paths + admin_paths, headers)
      token.destroy!
      with_settings(:login_required => '1') do
        assert_authenticated_denial(%w[/issues.json /issues/1.xml], headers, 401)
      end
    end
  ensure
    https!(false)
    issue.update_columns(saved) if saved
    subscription&.destroy!
    membership&.destroy!
    user&.destroy!
    group&.destroy!
    own&.destroy!
    broad&.destroy!
  end

  test 'authenticated issue journals and associations respect OAuth scopes' do
    https!
    user = User.generate!
    member = User.add_to_project(user, Project.find(1))
    private_member = User.add_to_project(user, Project.find(2))
    user.pref.comments_sorting = 'desc'
    user.pref.save!
    issue = Issue.find(1)
    own = Journal.generate!(:journalized => issue, :user => user, :notes => 'Personal entry', :private_notes => true)
    other = Journal.generate!(:journalized => issue, :user => User.find(2), :notes => 'Other entry', :private_notes => true)
    change = Changeset.generate!(:comments => 'Issue change')
    issue.changesets << change
    full = 'view_issues view_time_entries view_private_notes view_changesets view_issue_watchers'
    paths = %w[/issues.json?status_id=*&limit=4 /projects/2/issues.xml /issues.xml?notes=~Personal
               /issues.json?notes=~Other /issues.xml?updated_by=me /issues/1.json?include=journals,watchers,changesets
               /issues/1.xml?include=allowed_statuses,children,relations /issues/3.json?include=attachments]
    Rails.logger.silence do
      application = Doorkeeper::Application.create!(
        :name => 'Issue Test', :redirect_uri => 'http://localhost/callback', :scopes => "view_project #{full}"
      )
      begin
        ['view_project', 'view_issues', full].each do |scope|
          token = Doorkeeper::AccessToken.create!(
            :application_id => application.id, :resource_owner_id => user.id, :scopes => scope, :expires_in => 7200
          )
          headers = {'Authorization' => "Bearer #{token.plaintext_token}"}
          if scope == 'view_project'
            assert_authenticated_denial(%w[/issues.json /issues/1.xml /projects/1/issues.json], headers, 403)
          else
            assert_authenticated_parity(paths, headers)
          end
          token.revoke
          assert_authenticated_denial(%w[/issues.xml /issues/1.json], headers, 401)
        end
      ensure
        Doorkeeper::AccessToken.where(:application_id => application.id).delete_all
        application.destroy!
      end
    end
  ensure
    https!(false)
    change&.destroy!
    own&.destroy!
    other&.destroy!
    private_member&.destroy!
    member&.destroy!
    user&.destroy!
  end

  test 'native issue lists and details match Rails fields and paging' do
    paths = %w[
      /issues.json /issues.xml /issues/1.json /issues/2.xml /issues/5.json
      /projects/1/issues.json /projects/ecookbook/issues.xml
      /issues.json?project_id=1&status_id=* /projects/1/issues.json?subproject_id=!*
      /issues.xml?status_id=closed /issues.json?status_id=open&tracker_id=1
      /issues.xml?limit=2&offset=1&nometa=1 /issues.json?limit=3&page=2&sort=id:asc
      /issues.json?status_id=1%7C2&sort=priority:desc,subject /issues.xml?assigned_to_id=!*
      /issues.json?issue_id=1,2,4 /issues.xml?status_id=*&fixed_version_id=2
    ]
    assert_catalog_parity(paths)
    %w[/issues/4.xml /issues/999999.json /projects/2/issues.json /projects/999999/issues.xml].each do |path|
      get path
      assert_includes [401, 403, 404], response.status
      assert_equal response.status, native_responses([path]).first['status'], path
    end
  end

  test 'native issue visibility follows private issues and role tracker restrictions' do
    issue = Issue.find(1)
    original = issue.is_private
    issue.update_column(:is_private, true)
    role = Role.generate!(:permissions => [:view_issues])
    role.set_permission_trackers(:view_issues, [1])
    role.save!
    member = Member.create!(:project => Project.find(1), :principal => Group.anonymous, :roles => [role])
    paths = %w[/issues.json /projects/1/issues.xml?status_id=* /projects/1/issues.json?subproject_id=!*]
    assert_catalog_parity(paths)
    response.parsed_body.fetch('issues').each do |entry|
      assert_equal 1, entry.fetch('tracker').fetch('id')
      assert_not entry.key?('spent_hours')
      assert_not_equal 1, entry.fetch('id')
    end
    get '/issues/1.json'
    assert_response :unauthorized
    assert_equal response.status, native_responses(['/issues/1.json']).first['status']
  ensure
    issue.update_column(:is_private, original) if issue
    member&.destroy!
    role&.destroy!
  end

  test 'native issues match Rails optional associations and empty arrays' do
    paths = %w[
      /issues.json?include=relations,attachments /issues.xml?include=attachments,relations
      /projects/ecookbook/issues.xml?limit=2&include=relations,attachments
      /issues/1.json?include=journals,relations,children,attachments /issues/1.xml?include=journals
      /issues/2.xml?include=journals,relations,attachments /issues/2.json?include=journals,attachments,relations
      /issues/3.json?include=attachments /issues/3.xml?include=attachments,relations
    ]
    assert_catalog_parity(paths)
  end

  test 'native issue relation lists have a separate authorization check' do
    assert_catalog_parity(%w[/relations/2.json /relations/2.xml /issues/2.json?include=relations])
    %w[/issues/2/relations.xml /issues/4/relations.json /issues/999999/relations.xml /relations/999999.json].each do |path|
      get path
      assert_includes [401, 404], response.status
      assert_equal response.status, native_responses([path]).first['status'], path
    end
    project = Project.find(1)
    original = project.status
    role = Role.generate!(:permissions => [:view_issues, :manage_issue_relations])
    member = Member.create!(:project => project, :principal => Group.anonymous, :roles => [role])
    assert_catalog_parity(%w[/issues/1/relations.json /issues/1/relations.xml /issues/2/relations.xml /issues/3/relations.json])
    project.update_column(:status, Project::STATUS_CLOSED)
    path = '/issues/2/relations.json'
    get path
    assert_response :forbidden
    assert_equal response.status, native_responses([path]).first['status']
    assert_catalog_parity(%w[/relations/2.xml])
  ensure
    project.update_column(:status, original) if original
    member&.destroy!
    role&.destroy!
  end

  test 'native relation reads preserve cross-project direction, delays and missing associations' do
    role = Role.generate!(:permissions => [:view_issues, :manage_issue_relations])
    member = Member.create!(:project => Project.find(1), :principal => Group.anonymous, :roles => [role])
    relation = IssueRelation.find(1)
    original = relation.attributes.slice('issue_from_id', 'issue_to_id', 'relation_type', 'delay')
    relation.update_columns(:issue_from_id => 5, :issue_to_id => 2, :relation_type => 'precedes', :delay => -2)
    %w[0 1].each do |value|
      with_settings(:cross_project_issue_relations => value) do
        assert_catalog_parity(%w[/issues/2/relations.xml /relations/1.json /relations/1.xml
                                 /issues/2.json?include=relations /issues/2/relations.json])
        assert_equal [2, 1], response.parsed_body.fetch('relations').pluck('id')
      end
    end
    relation.update_column(:issue_from_id, 999999)
    assert_catalog_parity(%w[/relations/1.json /issues/2/relations.json])
    assert_equal [2], response.parsed_body.fetch('relations').pluck('id')
  ensure
    relation.update_columns(original) if original
    member&.destroy!
    role&.destroy!
  end

  test 'native relation visibility checks tracker permissions at each end' do
    role = Role.generate!(:permissions => [:view_issues, :manage_issue_relations])
    role.set_permission_trackers(:view_issues, [1])
    role.save!
    member = Member.create!(:project => Project.find(1), :principal => Group.anonymous, :roles => [role])
    assert_catalog_parity(%w[/issues/3/relations.json /issues/3/relations.xml])
    %w[/issues/2/relations.json /relations/2.json].each do |path|
      get path
      assert_response :unauthorized
      assert_equal response.status, native_responses([path]).first['status'], path
    end
  ensure
    member&.destroy!
    role&.destroy!
  end

  test 'native issue children match visible Rails branches' do
    issue = Issue.generate_with_descendants!(:project_id => 1)
    child = issue.children.first
    paths = %W[/issues/#{issue.id}.json?include=children /issues/#{issue.id}.xml?include=children]
    assert_catalog_parity(paths)
    child.update_column(:is_private, true)
    assert_catalog_parity(paths)
    assert_not_includes response.body, 'Child11'
  ensure
    issue&.reload&.destroy!
  end

  test 'authenticated content matches private projects and localized authors after membership changes' do
    https!
    set_fixtures_attachments_directory
    user = User.generate!(:language => 'ja')
    role = Role.generate!(:permissions => [:view_news, :view_wiki_pages, :view_wiki_edits, :view_documents, :view_files])
    member = User.add_to_project(user, Project.find(1), role)
    attachment = Attachment.find(6)
    saved = attachment.attributes.slice('container_id', 'container_type', 'author_id')
    attachment.update_columns(:container_id => 3, :container_type => 'News', :author_id => User.anonymous.id)
    field = DocumentCustomField.create!(:name => 'Internal code', :field_format => 'string')
    CustomValue.create!(:customized => Document.find(1), :custom_field => field, :value => 'Internal')
    field.update_column(:visible, false)
    ordinary = %w[/news.json /news.xml?limit=1&page=2 /projects/ecookbook/news.json /news/1.xml?include=comments
                  /projects/1/wiki/index.xml /projects/1/wiki.json?version=2 /projects/1/wiki/CookBook_documentation/3.xml
                  /projects/1/wiki/Page_with_an_inline_image.json?include=attachments
                  /projects/ecookbook/documents.xml /documents/1.json?include=attachments /projects/1/files.json?sort=size:desc]
    restricted = %w[/projects/2/news.xml /news/3.json?include=comments,attachments /projects/2/wiki/index.json
                    /projects/2/wiki.xml /attachments/6.xml /attachments/6.json]
    Rails.logger.silence do
      token = Token.create!(:user => user, :action => 'api')
      headers = {'X-Redmine-API-Key' => token.value}
      assert_authenticated_parity(ordinary, headers)
      assert_authenticated_denial(restricted, headers, 403)
      assert_authenticated_denial(%w[/projects/missing/news.xml /documents/999999.xml /attachments/999999.json], headers, 404)
      private_member = User.add_to_project(user, Project.find(2), role)
      begin
        assert_authenticated_parity(ordinary + restricted, headers)
        assert_includes response.body, '匿名ユーザー'
      ensure
        private_member.destroy!
      end
      assert_authenticated_denial(restricted, headers, 403)
      user.update_column(:admin, true)
      assert_authenticated_parity(restricted + ordinary + %w[/documents/1.xml], headers)
      assert_not_includes response.body, 'Internal code'
      assert_authenticated_denial(%w[/projects/2/documents.xml /projects/2/files.json], headers, 403)
      attachment.update_columns(:container_type => nil, :container_id => nil)
      assert_authenticated_denial(%w[/attachments/6.json], headers, 403)
      attachment.update_column(:author_id, user.id)
      assert_authenticated_parity(%w[/attachments/6.xml], headers)
    end
  ensure
    https!(false)
    attachment.update_columns(saved) if saved
    set_tmp_attachments_directory
    field&.destroy!
    member&.destroy!
    user&.destroy!
    role&.destroy!
  end

  test 'authenticated content scopes distinguish history, redirects, file lists and metadata' do
    https!
    set_fixtures_attachments_directory
    user = User.generate!
    basic = 'view_files view_wiki_pages'
    full = "#{basic} view_project view_wiki_edits view_documents view_news view_issues"
    role = Role.generate!(:permissions => full.split.map(&:to_sym))
    member = User.add_to_project(user, Project.find(1), role)
    attachment = Attachment.find(6)
    saved = attachment.attributes.slice('container_id', 'container_type')
    attachment.update_columns(:container_type => 'Version', :container_id => 1)
    redirect = WikiRedirect.create!(:wiki_id => 1, :title => 'Previous_title', :redirects_to => 'Another_page')
    path = '/projects/1/wiki/Previous_title.xml'
    lists = %w[/projects/1/files.xml /projects/1/wiki/index.json /projects/1/wiki.xml]
    more = %w[/projects/1/wiki.json?version=2 /projects/1/wiki/CookBook_documentation/3.xml /news.xml
              /projects/1/news.json /documents/1.xml /projects/1/documents.json /attachments/6.json]
    Rails.logger.silence do
      application = Doorkeeper::Application.create!(
        :name => 'Project Content Test', :redirect_uri => 'http://localhost/callback', :scopes => full
      )
      begin
        [basic, full].each do |scope|
          token = Doorkeeper::AccessToken.create!(
            :application_id => application.id, :resource_owner_id => user.id, :scopes => scope, :expires_in => 7200
          )
          headers = {'Authorization' => "Bearer #{token.plaintext_token}"}
          assert_authenticated_parity(lists, headers)
          if scope == basic
            assert_authenticated_denial(more, headers, 403)
            assert_authenticated_denial([path], headers, 404)
          else
            assert_authenticated_parity(more, headers)
            get path, :headers => headers
            assert_response :redirect
            result = native_responses([path], :auth_headers => headers).first
            assert_equal response.status, result['status']
            assert_equal response.location, result['headers']['location']
          end
          token.revoke
          assert_authenticated_denial(lists + more, headers, 401)
        end
      ensure
        Doorkeeper::AccessToken.where(:application_id => application.id).delete_all
        application.destroy!
      end
    end
  ensure
    https!(false)
    redirect&.destroy!
    attachment.update_columns(saved) if saved
    set_tmp_attachments_directory
    member&.destroy!
    user&.destroy!
    role&.destroy!
  end

  test 'native attachment metadata requires a readable file before container access' do
    set_fixtures_attachments_directory
    assert_catalog_parity(%w[/attachments/4.json /attachments/5.xml /attachments/6.json /attachments/9.xml])
    path = '/attachments/7.json'
    get path
    assert_response :unauthorized
    assert_equal response.status, native_responses([path]).first['status']
    attachment = Attachment.find(7)
    filename = attachment.disk_filename
    attachment.update_column(:disk_filename, 'absent-file.zip')
    [path, '/attachments/999999.xml'].each do |target|
      get target
      assert_response :not_found
      assert_equal response.status, native_responses([target]).first['status']
    end
  ensure
    attachment.update_column(:disk_filename, filename) if filename
    set_tmp_attachments_directory
  end

  test 'native attachment metadata matches Rails across containers and unassigned uploads' do
    set_fixtures_attachments_directory
    attachment = Attachment.find(6)
    original = attachment.attributes.slice('container_type', 'container_id', 'filename', 'author_id')
    paths = %w[/attachments/6.json /attachments/6.xml]
    attachment.update_column(:filename, 'Sample #1 & 日本語.png')
    %w[Project Version News Document WikiPage Message].each do |model|
      attachment.update_columns(:container_type => model, :container_id => 1)
      assert_catalog_parity(paths)
    end
    attachment.update_columns(:container_id => nil, :container_type => nil)
    get paths.first
    assert_response :unauthorized
    assert_equal response.status, native_responses(paths).first['status']
    attachment.update_column(:author_id, User.anonymous.id)
    assert_catalog_parity(paths, 'ja')
  ensure
    attachment.update_columns(original) if original
    set_tmp_attachments_directory
  end

  test 'native attachment metadata checks the custom field and its issue' do
    set_fixtures_attachments_directory
    attachment = Attachment.find(6)
    owner = attachment.attributes.slice('container_type', 'container_id')
    value = CustomValue.find(6)
    field = value.custom_field
    original = field.attributes.slice('field_format', 'visible')
    previous = value.value
    field.update_columns(:field_format => 'attachment', :visible => true)
    value.update_column(:value, attachment.id.to_s)
    attachment.update_columns(:container_id => value.id, :container_type => 'CustomValue')
    path = '/attachments/6.xml'
    assert_catalog_parity([path])
    field.update_column(:visible, false)
    get path
    assert_response :unauthorized
    assert_equal response.status, native_responses([path]).first['status']
  ensure
    attachment.update_columns(owner) if owner
    value.update_column(:value, previous) if previous
    field.update_columns(original) if original
    set_tmp_attachments_directory
  end

  test 'native time entry attachment visibility checks ownership under the own role' do
    set_fixtures_attachments_directory
    entry = TimeEntry.find(1)
    original_user = entry.user_id
    role = Role.generate!(:permissions => [:view_time_entries], :time_entries_visibility => 'own')
    member = Member.create!(:project => entry.project, :principal => Group.anonymous, :roles => [role])
    attachment = Attachment.find(6)
    owner = attachment.attributes.slice('container_type', 'container_id')
    field = TimeEntryCustomField.find(10)
    original = field.attributes.slice('field_format', 'visible')
    field.update_columns(:field_format => 'attachment', :visible => true)
    value = CustomValue.find(6)
    saved = value.attributes.slice('customized_type', 'customized_id', 'custom_field_id', 'value')
    value.update_columns(:customized_type => 'TimeEntry', :customized_id => entry.id,
                         :custom_field_id => field.id, :value => attachment.id.to_s)
    attachment.update_columns(:container_id => value.id, :container_type => 'CustomValue')
    path = '/attachments/6.json'
    get path
    assert_response :unauthorized
    assert_equal response.status, native_responses([path]).first['status']
    entry.update_column(:user_id, User.anonymous.id)
    assert_catalog_parity([path])
  ensure
    attachment.update_columns(owner) if owner
    value.update_columns(saved) if saved
    field.update_columns(original) if original
    entry.update_column(:user_id, original_user) if original_user
    member&.destroy!
    role&.destroy!
    set_tmp_attachments_directory
  end

  test 'native issue attachment links match Rails filename encoding' do
    attachment = Attachment.find(1)
    original = attachment.filename
    attachment.update_column(:filename, 'status #1 & 日本語.txt')
    assert_catalog_parity(%w[/issues/3.json?include=attachments /issues/3.xml?include=attachments])
  ensure
    attachment.update_column(:filename, original) if original
  end

  test 'native issue includes respect private journals and relation endpoints' do
    journal = Journal.find(2)
    target = Issue.find(3)
    private_notes = journal.private_notes
    private_issue = target.is_private
    journal.update_column(:private_notes, true)
    target.update_column(:is_private, true)
    paths = %w[/issues/1.json?include=journals /issues/1.xml?include=journals
               /issues.json?include=relations /issues/2.xml?include=relations]
    assert_catalog_parity(paths)
  ensure
    journal.update_column(:private_notes, private_notes) if journal
    target.update_column(:is_private, private_issue) if target
  end

  test 'native changesets follow repository permissions independently of the issue' do
    issue = Issue.find(1)
    changeset = Changeset.generate!(:repository => Repository.find(10), :user_id => 3,
                                    :comments => 'Public revision <&>')
    issue.changesets << changeset
    paths = %w[/issues/1.xml?include=changesets,journals /issues/1.json?include=changesets,watchers,allowed_statuses]
    assert_catalog_parity(paths)
    assert_includes response.parsed_body.fetch('issue').fetch('changesets').pluck('comments'), 'Public revision <&>'
    role = Role.generate!(:permissions => [:view_issues])
    member = Member.create!(:project => issue.project, :principal => Group.anonymous, :roles => [role])
    assert_catalog_parity(paths)
    assert_empty response.parsed_body.fetch('issue').fetch('changesets')
  ensure
    member&.destroy!
    role&.destroy!
    changeset&.destroy!
  end

  test 'native watchers and status transitions match anonymous project roles' do
    issue = Issue.find(2)
    paths = %w[/issues/2.xml?include=allowed_statuses,watchers /issues/2.json?include=watchers,allowed_statuses]
    assert_catalog_parity(paths)
    assert_not response.parsed_body.fetch('issue').key?('watchers')
    assert_empty response.parsed_body.fetch('issue').fetch('allowed_statuses')
    role = Role.generate!(:permissions => [:view_issues, :view_issue_watchers, :edit_issues])
    member = Member.create!(:project => issue.project, :principal => Group.anonymous, :roles => [role])
    transition = WorkflowTransition.create!(:role => role, :tracker => issue.tracker,
                                            :old_status => issue.status, :new_status => IssueStatus.find(5))
    assert_catalog_parity(paths)
    result = response.parsed_body.fetch('issue')
    assert_equal [1, 3], result.fetch('watchers').pluck('id').sort
    assert_includes result.fetch('allowed_statuses').pluck('id'), 5
    transition.update_column(:author, true)
    assert_catalog_parity(paths)
    assert_empty response.parsed_body.fetch('issue').fetch('allowed_statuses')
  ensure
    transition&.destroy!
    member&.destroy!
    role&.destroy!
  end

  test 'anonymous names follow request language and site defaults across issue associations' do
    issue = Issue.find(1)
    journal = Journal.find(2)
    attachment = Attachment.find(1)
    authors = [issue.author_id, journal.user_id, attachment.author_id]
    anonymous = User.anonymous.id
    issue.update_column(:author_id, anonymous)
    journal.update_column(:user_id, anonymous)
    attachment.update_column(:author_id, anonymous)
    paths = %w[/issues/1.json?include=journals /issues/3.xml?include=attachments /issues.xml?issue_id=1]
    with_settings(:default_language => 'fr', :force_default_language_for_anonymous => '0') do
      assert_catalog_parity(paths)
      assert_catalog_parity(paths, 'en;q=0.4, ja-JP;q=0.9')
      assert_includes response.body, '匿名ユーザー'
      assert_catalog_parity(paths, 'zh-TW')
      assert_catalog_parity(paths, 'xx, en;q=0.5')
    end
    with_settings(:default_language => 'de', :force_default_language_for_anonymous => '1') do
      assert_catalog_parity(paths, 'ja')
      assert_includes response.body, 'Anonym'
    end
  ensure
    if authors
      issue.update_column(:author_id, authors[0])
      journal.update_column(:user_id, authors[1])
      attachment.update_column(:author_id, authors[2])
    end
  end

  test 'native documents match Rails metadata, visible fields and attachment timestamps' do
    paths = %w[
      /projects/1/documents.xml /projects/ecookbook/documents.json
      /projects/1/documents.json?limit=1&page=2 /projects/1/documents.xml?nometa=1&offset=1
      /documents/1.xml /documents/2.json?include=attachments
      /documents/1.json?include=attachments /documents/1.xml?include=attachments
    ]
    assert_catalog_parity(paths)
    document = Document.find(1)
    field = DocumentCustomField.create!(:name => 'Release code', :field_format => 'string')
    CustomValue.create!(:customized => document, :custom_field => field, :value => 'One & two')
    attachment = Attachment.find(2)
    original = attachment.attributes.slice('created_on', 'author_id')
    attachment.update_columns(:created_on => document.created_on + 1.year, :author_id => User.anonymous.id)
    assert_catalog_parity(paths, 'ja')
    assert_includes response.body, '匿名ユーザー'
    assert_includes response.body, 'One &amp; two'
    field.update_column(:visible, false)
    assert_catalog_parity(paths)
    assert_not_includes response.body, 'Release code'
  ensure
    attachment.update_columns(original) if original
    field&.destroy!
  end

  test 'native project file ordering matches Rails by container and sort' do
    paths = %w[
      /projects/ecookbook/files.xml /projects/1/files.json
      /projects/1/files.xml?sort=filename:desc /projects/1/files.json?sort=downloads:desc,filename
      /projects/1/files.xml?sort=size /projects/1/files.json?sort=created_on:desc
    ]
    assert_catalog_parity(paths)
    files = Attachment.where(:id => [1, 2, 3, 4]).to_a
    original = files.map {|file| file.attributes.slice('container_type', 'container_id', 'downloads', 'author_id')}
    files.zip([['Project', 1], ['Version', 2], ['Version', 3], ['Version', 4]]).each_with_index do |(file, container), i|
      file.update_columns(:container_type => container.first, :container_id => container.last,
                          :downloads => i + 1, :author_id => User.anonymous.id)
    end
    assert_catalog_parity(paths, 'ja')
    ids = response.parsed_body.fetch('files').pluck('id')
    assert_includes ids, 3
    assert_not_includes ids, 4
  ensure
    files.zip(original).each {|file, attrs| file.update_columns(attrs)} if original
  end

  test 'native document and file authorization follow independent project permissions' do
    role = Role.generate!(:permissions => [:view_files])
    member = Member.create!(:project => Project.find(1), :principal => Group.anonymous, :roles => [role])
    assert_catalog_parity(%w[/projects/1/files.json])
    %w[/projects/1/documents.xml /documents/1.json /documents/999999.xml /projects/3/files.json].each do |path|
      get path
      assert_includes [401, 403, 404], response.status, path
      assert_equal response.status, native_responses([path]).first['status'], path
    end
    role.update!(:permissions => [:view_documents])
    assert_catalog_parity(%w[/projects/1/documents.json /documents/1.xml?include=attachments])
    get '/projects/1/files.xml'
    assert_response :unauthorized
    assert_equal response.status, native_responses(['/projects/1/files.xml']).first['status']
  ensure
    member&.destroy!
    role&.destroy!
  end

  test 'native news matches Rails lists, details, comments and attachments' do
    paths = %w[
      /news.json /news.xml /news.xml?limit=1&page=2 /news.json?offset=1&nometa=1
      /projects/ecookbook/news.xml /projects/1/news.json?limit=1 /news.xml?project_id=1
      /news/1.json /news/1.xml?include=comments /news/2.xml?include=attachments,comments
      /news/1.json?include=comments,attachments /news/1.xml?include=attachments,comments
    ]
    assert_catalog_parity(paths)
    news = News.find(1)
    comment = Comment.find(1)
    attachment = Attachment.find(1)
    original = news.attributes.slice('author_id', 'summary')
    author = comment.author_id
    container = attachment.attributes.slice('container_id', 'container_type', 'author_id')
    anonymous = User.anonymous.id
    news.update_columns(:author_id => anonymous, :summary => '　')
    comment.update_column(:author_id, anonymous)
    attachment.update_columns(:container_id => 1, :container_type => 'News', :author_id => anonymous)
    assert_catalog_parity(paths, 'ja')
    assert_includes response.body, '匿名ユーザー'
    assert_includes response.body, 'error281.txt'
  ensure
    attachment.update_columns(container) if container
    comment.update_column(:author_id, author) if author
    news.update_columns(original) if original
  end

  test 'native news matches SQLite paging for tied publication times and long descriptions' do
    news = News.find(1)
    original = news.attributes.slice('created_on', 'description')
    news.update_columns(:created_on => News.find(2).created_on, :description => '長文' * 1024)
    paths = %w[
      /news.json?limit=1 /news.xml?limit=1&page=2
      /projects/1/news.json?limit=1 /projects/1/news.xml?limit=1&page=2
      /news/1.json /news/1.xml
    ]
    assert_catalog_parity(paths)
  ensure
    news.update_columns(original) if original
  end

  test 'native news visibility follows project grants and module status' do
    %w[/news/3.xml /news/999999.json /projects/2/news.json /projects/missing/news.xml /projects/3/news.xml].each do |path|
      get path
      assert_includes [401, 403, 404], response.status, path
      assert_equal response.status, native_responses([path]).first['status'], path
    end
    role = Role.generate!(:permissions => [:view_issues])
    member = Member.create!(:project => Project.find(1), :principal => Group.anonymous, :roles => [role])
    assert_catalog_parity(%w[/news.json /news.xml])
    %w[/news/1.json?include=comments /projects/1/news.xml].each do |path|
      get path
      assert_response :unauthorized
      assert_equal response.status, native_responses([path]).first['status'], path
    end
  ensure
    member&.destroy!
    role&.destroy!
  end

  test 'authenticated time entries use the worker for own hours and membership filters' do
    https!
    project = Project.find(1)
    user = User.generate!
    group = Group.generate!
    group.users << user
    role = Role.generate!(:permissions => [:view_time_entries], :time_entries_visibility => 'own')
    member = User.add_to_project(user, project, role)
    worked = TimeEntry.find(1)
    recorded = TimeEntry.find(2)
    original_worker = worked.user_id
    original_author = recorded.author_id
    worked.update_column(:user_id, user.id)
    recorded.update_column(:author_id, user.id)
    private_query = TimeEntryQuery.generate!(
      :user => user, :visibility => Query::VISIBILITY_PRIVATE,
      :filters => {'user_id' => {:operator => '=', :values => ['me']}}
    )
    shared = TimeEntryQuery.generate!(
      :project => project, :visibility => Query::VISIBILITY_ROLES, :roles => [role],
      :filters => {'user.role' => {:operator => '=', :values => [role.id.to_s]}}
    )
    paths = %W[
      /time_entries.json /time_entries.xml?limit=1&page=2 /projects/ecookbook/time_entries.xml
      /time_entries/1.json /time_entries.xml?user_id=me /time_entries.json?author_id=me
      /time_entries.xml?user_id=!me /time_entries.json?issue_id=~1 /time_entries.xml?activity_id=9
      /time_entries.json?user.group=#{group.id} /time_entries.xml?user.group=!*
      /time_entries.json?user.role=!#{role.id} /time_entries.xml?user.role=*
      /time_entries.json?query_id=#{private_query.id} /projects/1/time_entries.xml?query_id=#{shared.id}
      /queries.xml /queries.json?type=TimeEntryQuery /queries.xml?type=TimeEntryQuery&limit=1&offset=1
    ]
    token = nil
    Rails.logger.silence do
      token = Token.create!(:user => user, :action => 'api')
      headers = {'X-Redmine-API-Key' => token.value}
      assert_authenticated_parity(paths, headers)
      assert_authenticated_denial(%w[/time_entries/2.xml /projects/onlinestore/time_entries.json], headers, 403)
      assert_authenticated_denial(%w[/time_entries/999999.xml /projects/unknown/time_entries.json], headers, 404)
      role.update_column(:time_entries_visibility, 'all')
      assert_authenticated_parity(paths + %w[/time_entries/2.xml], headers)
      private_query.update_column(:user_id, 2)
      assert_authenticated_denial(["/time_entries.json?query_id=#{private_query.id}"], headers, 403)
      user.update_column(:admin, true)
      assert_authenticated_parity(paths, headers)
    end
  ensure
    https!(false)
    worked.update_column(:user_id, original_worker) if original_worker
    recorded.update_column(:author_id, original_author) if original_author
    private_query&.destroy!
    shared&.destroy!
    token&.destroy!
    member&.destroy!
    user&.destroy!
    group&.destroy!
    role&.destroy!
  end

  test 'authenticated time and query lists follow OAuth scope changes and revocation' do
    https!
    user = User.generate!
    member = User.add_to_project(user, Project.find(1))
    paths = %w[/time_entries.json?sort=user /projects/1/time_entries.xml?query_id=10 /time_entries/1.xml]
    queries = %w[/queries.json /queries.xml?type=TimeEntryQuery]
    Rails.logger.silence do
      application = Doorkeeper::Application.create!(
        :name => 'Time Test', :redirect_uri => 'http://localhost/callback', :scopes => 'view_time_entries view_issues'
      )
      begin
        %w[view_issues view_time_entries].each do |scope|
          token = Doorkeeper::AccessToken.create!(
            :application_id => application.id, :resource_owner_id => user.id, :scopes => scope, :expires_in => 7200
          )
          headers = {'Authorization' => "Bearer #{token.plaintext_token}"}
          assert_authenticated_parity(queries, headers)
          if scope == 'view_time_entries'
            assert_authenticated_parity(paths, headers)
          else
            assert_authenticated_denial(paths, headers, 403)
          end
          token.revoke
          assert_authenticated_denial(paths + queries, headers, 401)
        end
      ensure
        Doorkeeper::AccessToken.where(:application_id => application.id).delete_all
        application.destroy!
      end
    end
  ensure
    https!(false)
    member&.destroy!
    user&.destroy!
  end

  test 'native filter arrays match Rails issue and time entry lists' do
    assert_catalog_parity(
      %w[
        /issues.json?set_filter=1&f[]=&limit=3&page=2
        /issues.xml?f[]=status_id&op[status_id]=c&sort=id:asc
        /issues.json?f[]=subject&op[subject]=~&v[subject][]=recipe
        /issues.xml?fields[]=issue_id&operators[issue_id]=%3E%3C&values[issue_id][]=1&values[issue_id][]=4
        /issues.json?f[]=tracker_id&op[tracker_id]=%3D&v[tracker_id][]=1&v[tracker_id][]=2&include=relations
        /issues.xml?f[]=status_id&op[status_id]=o&f[]=assigned_to_id&op[assigned_to_id]=!*
        /issues.json?f[]=project_id&op[project_id]=%3D&v[project_id][]=1&v[project_id][]=3
        /projects/1/issues.xml?f[]=subproject_id&op[subproject_id]=!*
        /time_entries.json?f[]=&limit=2&offset=1
        /time_entries.xml?f[]=hours&op[hours]=%3E%3D&v[hours][]=4
        /time_entries.json?f[]=spent_on&op[spent_on]=%3E%3C&v[spent_on][]=2007-03-12&v[spent_on][]=2007-03-23
        /time_entries.xml?fields[]=user_id&operators[user_id]=%3D&values[user_id][]=1&values[user_id][]=2
        /time_entries.json?f[]=project_id&op[project_id]=!&v[project_id][]=3&nometa=1
        /projects/ecookbook/time_entries.xml?f[]=subproject_id&op[subproject_id]=!*
      ]
    )
  end

  test 'native issue periods and issue numbers match Rails across saved and direct filters' do
    token = Token.create!(:user => User.find(1), :action => 'api')
    User.current = User.find(1)
    project = Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1])
    attrs = {:project => project, :tracker_id => 1, :author => User.current}
    today = User.current.today
    first = Issue.generate!(attrs.merge(:start_date => today - 10, :due_date => today))
    last = Issue.generate!(attrs.merge(:start_date => today, :due_date => today + 7))
    query = IssueQuery.generate!(
      :project => project, :visibility => Query::VISIBILITY_PUBLIC,
      :filters => {'issue_id' => {:operator => '><', :values => [first.id.to_s, last.id.to_s]},
                   'start_date' => {:operator => 'l2w', :values => ['']}}
    )
    assert_equal [first.id], query.issues.map(&:id)
    User.current = nil
    base = "/projects/#{project.id}/issues"
    paths = [
      "#{base}.json?query_id=#{query.id}", "#{base}.xml?issue_id=%3E%3C#{first.id}%7C#{last.id}",
      "#{base}.json?issue_id=%3E%3D#{last.id}", "#{base}.xml?issue_id=%3C%3D#{first.id}",
      "#{base}.json?issue_id=*", "#{base}.xml?issue_id=!*", "#{base}.json?start_date=l2w",
      "#{base}.xml?start_date=lw", "#{base}.json?due_date=nw", "#{base}.xml?due_date=w",
      "#{base}.json?created_on=w", "#{base}.xml?updated_on=l2w"
    ]
    assert_authenticated_parity(paths, 'X-Redmine-API-Key' => token.value)
  ensure
    User.current = nil
    query&.destroy!
    project&.reload&.destroy!
    token&.destroy!
  end

  test 'native issue history matches Rails changes and timestamp comparisons' do
    token = Token.create!(:user => User.find(1), :action => 'api')
    User.current = User.find(1)
    user = User.find(2)
    project = Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1, 2])
    User.add_to_project(user, project, Role.find(1))
    release = Version.generate!(:project => project)
    attrs = {:project => project, :tracker_id => 1, :author => user, :status_id => 1}
    issue = Issue.generate!(attrs.merge(:assigned_to => user, :fixed_version => release))
    other = Issue.generate!(attrs.dup)
    other.update_column(:updated_on, other.created_on)
    priority = issue.priority_id
    issue.init_journal(User.current)
    issue.update!(:status_id => 2, :tracker_id => 2, :assigned_to => nil, :fixed_version => nil,
                  :priority => IssuePriority.where.not(:id => priority).first)
    issue.update_column(:updated_on, issue.created_on + 1.hour)
    query = IssueQuery.generate!(
      :project => project, :visibility => Query::VISIBILITY_PUBLIC,
      :filters => {'status_id' => {:operator => 'cf', :values => %w[1 5]},
                   'tracker_id' => {:operator => 'ev', :values => ['1']},
                   'priority_id' => {:operator => 'cf', :values => [priority.to_s]},
                   'assigned_to_id' => {:operator => 'cf', :values => [user.id.to_s]},
                   'fixed_version_id' => {:operator => 'cf', :values => [release.id.to_s]},
                   'updated_on' => {:operator => '*', :values => ['']}}
    )
    assert_equal [issue.id], query.issues.map(&:id)
    User.current = nil
    base = "/projects/#{project.id}/issues"
    paths = [
      "#{base}.json?query_id=#{query.id}", "#{base}.xml?status_id=ev1%7C5", "#{base}.json?status_id=cf1",
      "#{base}.xml?tracker_id=!ev2", "#{base}.json?priority_id=cf#{priority}",
      "#{base}.xml?assigned_to_id=ev#{user.id}", "#{base}.json?fixed_version_id=!ev#{release.id}",
      "#{base}.xml?updated_on=!*", "#{base}.json?updated_on=*"
    ]
    assert_authenticated_parity(paths, 'X-Redmine-API-Key' => token.value)
  ensure
    User.current = nil
    query&.destroy!
    project&.reload&.destroy!
    token&.destroy!
  end

  test 'native issue links match Rails hierarchy, category history and relation operators' do
    token = Token.create!(:user => User.find(1), :action => 'api')
    User.current = User.find(1)
    project = Project.generate!(:enabled_module_names => %w[issue_tracking], :tracker_ids => [1])
    category = IssueCategory.create!(:project => project, :name => 'Design')
    next_category = IssueCategory.create!(:project => project, :name => 'Review')
    attrs = {:project => project, :tracker_id => 1, :author => User.current}
    parent = Issue.generate!(attrs.dup)
    branch = Issue.generate!(attrs.merge(:parent_issue_id => parent.id))
    leaf = Issue.generate!(attrs.merge(:parent_issue_id => branch.id, :category => category))
    peer = Issue.generate!(attrs.dup)
    leaf.init_journal(User.current)
    leaf.update!(:category => next_category)
    IssueRelation.create!(:issue_from => leaf, :issue_to => peer, :relation_type => 'blocks')
    IssueRelation.create!(:issue_from => branch, :issue_to => peer, :relation_type => 'relates')
    query = IssueQuery.generate!(
      :project => project, :visibility => Query::VISIBILITY_PUBLIC,
      :filters => {'parent_id' => {:operator => '~', :values => [parent.id.to_s]},
                   'category_id' => {:operator => 'cf', :values => [category.id.to_s]},
                   'blocks' => {:operator => '=p', :values => [project.id.to_s]}}
    )
    assert_equal [leaf.id], query.issues.map(&:id)
    User.current = nil
    base = "/projects/#{project.id}/issues"
    paths = [
      "#{base}.json?query_id=#{query.id}", "#{base}.xml?parent_id=~#{parent.id},#{branch.id}",
      "#{base}.json?child_id=~#{leaf.id}", "#{base}.xml?child_id=#{branch.id},#{leaf.id}",
      "#{base}.json?parent_id=!*", "#{base}.xml?child_id=*", "#{base}.json?category_id=ev#{category.id}",
      "#{base}.xml?category_id=!ev#{category.id}", "#{base}.json?category_id=!#{category.id}",
      "#{base}.xml?relates=*", "#{base}.json?relates=!#{peer.id}", "#{base}.xml?relates=!o",
      "#{base}.json?blocks=*o", "#{base}.xml?blocked=#{leaf.id}", "#{base}.json?relates=!p#{project.id}",
      "#{base}.xml?relates=%3D!p#{project.id}", "#{base}.json?blocks=!*&child_id=!*"
    ]
    assert_authenticated_parity(paths, 'X-Redmine-API-Key' => token.value)
  ensure
    User.current = nil
    query&.destroy!
    project&.reload&.destroy!
    token&.destroy!
  end

  test 'native issue membership and spent time match Rails direct and saved filters' do
    token = Token.create!(:user => User.find(1), :action => 'api')
    project = Project.find(1)
    user = User.find(2)
    group = Group.generate!
    group.users << user
    role = Member.find_by!(:project => project, :user => user).roles.first
    issue = Issue.generate!(:project => project, :tracker_id => 1, :author => user, :assigned_to => user)
    entry = TimeEntry.generate!(:issue => issue, :hours => 13.5, :user => user)
    query = IssueQuery.generate!(
      :visibility => Query::VISIBILITY_PUBLIC,
      :filters => {'author.group' => {:operator => '=', :values => [group.id.to_s]},
                   'author.role' => {:operator => '=', :values => [role.id.to_s]},
                   'member_of_group' => {:operator => '=', :values => [group.id.to_s]},
                   'assigned_to_role' => {:operator => '*', :values => ['']},
                   'spent_time' => {:operator => '=', :values => ['13:30']}}
    )
    User.current = User.find(1)
    assert_equal [issue.id], query.issues.map(&:id)
    User.current = nil
    paths = [
      "/issues.json?query_id=#{query.id}", "/issues.xml?author.group=#{group.id}",
      "/projects/1/issues.json?author.role=!#{role.id}", "/issues.xml?assigned_to_role=*",
      "/issues.json?member_of_group=!*", "/issues.xml?member_of_group=#{group.id}",
      "/issues.json?assigned_to_role=!#{role.id}", "/issues.json?spent_time=%3E%3D13:30",
      "/projects/1/issues.xml?subproject_id=!*&spent_time=!*", "/issues.json?spent_time=%3E%3C1%7C14"
    ]
    assert_authenticated_parity(paths, 'X-Redmine-API-Key' => token.value)
  ensure
    User.current = nil
    query&.destroy!
    entry&.destroy!
    issue&.destroy!
    group&.destroy!
    token&.destroy!
  end

  test 'native issue associations match Rails versions and visible custom fields' do
    token = Token.create!(:user => User.find(1), :action => 'api')
    project = Project.find(1)
    user = User.find(2)
    site = VersionCustomField.generate!(:field_format => 'string', :is_filter => true)
    skill = UserCustomField.generate!(:field_format => 'string', :is_filter => true)
    client = ProjectCustomField.create!(:name => 'Delivery client', :is_filter => true, :field_format => 'string')
    CustomValue.create!(:custom_field => skill, :customized => user, :value => 'Review')
    CustomValue.create!(:custom_field => client, :customized => project, :value => 'Team')
    release = Version.generate!(:project => project, :effective_date => '2026-01-02',
                                :custom_field_values => {site.id.to_s => 'London'})
    issue = Issue.generate!(:project => project, :tracker_id => 1, :author => user,
                            :assigned_to => user, :fixed_version => release)
    query = IssueQuery.generate!(
      :visibility => Query::VISIBILITY_PUBLIC,
      :filters => {"fixed_version.cf_#{site.id}" => {:operator => '~', :values => ['ond']},
                   "project.cf_#{client.id}" => {:operator => '=', :values => ['Team']},
                   "author.cf_#{skill.id}" => {:operator => '=', :values => ['Review']},
                   "assigned_to.cf_#{skill.id}" => {:operator => '=', :values => ['Review']},
                   'fixed_version.status' => {:operator => '=', :values => ['open']},
                   'fixed_version.due_date' => {:operator => '=', :values => ['2026-01-02']}}
    )
    User.current = User.find(1)
    assert_equal [issue.id], query.issues.map(&:id)
    User.current = nil
    paths = [
      "/issues.json?query_id=#{query.id}", "/issues.xml?fixed_version.cf_#{site.id}=London",
      "/projects/1/issues.json?fixed_version.status=!open%7Clocked%7Cclosed",
      "/projects/1/issues.xml?fixed_version.due_date=2026-01-02",
      "/issues.json?fixed_version.due_date=!*&project.status=1",
      "/issues.json?author.cf_#{skill.id}=Review&assigned_to.cf_#{skill.id}=Review"
    ]
    assert_authenticated_parity(paths, 'X-Redmine-API-Key' => token.value)
  ensure
    User.current = nil
    query&.destroy!
    issue&.destroy!
    release&.destroy!
    site&.destroy!
    skill&.destroy!
    client&.destroy!
    token&.destroy!
  end

  test 'native linked filters select issues by version and its custom values' do
    token = Token.create!(:user => User.find(1), :action => 'api')
    field = IssueCustomField.generate!(:field_format => 'version', :is_filter => true, :is_for_all => true,
                                        :tracker_ids => [1])
    site = VersionCustomField.generate!(:field_format => 'string', :is_filter => true)
    release = Version.generate!(:project_id => 1, :effective_date => '2026-01-02',
                                :custom_field_values => {site.id.to_s => 'London'})
    issue = Issue.generate!(:project_id => 1, :tracker_id => 1,
                            :custom_field_values => {field.id.to_s => release.id.to_s})
    key = "cf_#{field.id}"
    attribute = "#{key}.cf_#{site.id}"
    query = IssueQuery.generate!(
      :visibility => Query::VISIBILITY_PUBLIC,
      :filters => {attribute => {:operator => '~', :values => ['ond']},
                   "#{key}.status" => {:operator => '=', :values => ['open']}}
    )
    User.current = User.find(1)
    assert_equal [issue.id], query.issues.map(&:id)
    User.current = nil
    paths = [
      "/issues.json?query_id=#{query.id}",
      "/projects/1/issues.xml?#{key}.due_date=2026-01-02",
      "/issues.json?#{attribute}=London",
      "/issues.json?#{key}=#{release.id}"
    ]
    assert_authenticated_parity(paths, 'X-Redmine-API-Key' => token.value)
  ensure
    User.current = nil
    query&.destroy!
    issue&.destroy!
    release&.destroy!
    site&.destroy!
    field&.destroy!
    token&.destroy!
  end

  test 'native time custom filters match Rails direct and saved queries' do
    token = Token.create!(:user => User.find(1), :action => 'api')
    field = TimeEntryCustomField.create!(:name => 'Review points', :field_format => 'int', :is_filter => true)
    issue_field = IssueCustomField.generate!(:is_for_all => true, :tracker_ids => [1], :is_filter => true,
                                             :field_format => 'string')
    issue = Issue.generate!(:project_id => 1, :tracker_id => 1)
    issue.custom_field_values = {issue_field.id.to_s => 'Morning'}
    issue.save!
    entry = TimeEntry.generate!(:issue => issue)
    entry.custom_field_values = {field.id.to_s => '7'}
    entry.save!
    points = "cf_#{field.id}"
    phase = "issue.cf_#{issue_field.id}"
    query = TimeEntryQuery.generate!(
      :visibility => Query::VISIBILITY_PUBLIC,
      :filters => {points => {:operator => '>=', :values => ['6']},
                   phase => {:operator => '~', :values => ['Morning']},
                   'project.status' => {:operator => '=', :values => ['1']}}
    )
    User.current = User.find(1)
    assert_equal [entry.id], query.results_scope.map(&:id)
    User.current = nil
    paths = [
      "/time_entries.json?query_id=#{query.id}",
      "/projects/1/time_entries.xml?#{points}=%3E%3D6",
      "/time_entries.json?#{phase}=~Morning&project.status=1"
    ]
    assert_authenticated_parity(paths, 'X-Redmine-API-Key' => token.value)
  ensure
    User.current = nil
    query&.destroy!
    entry&.destroy!
    issue&.destroy!
    issue_field&.destroy!
    field&.destroy!
    token&.destroy!
  end

  test 'native time issue filters match Rails for visible release work' do
    token = Token.create!(:user => User.find(1), :action => 'api')
    project = Project.find(1)
    version = Version.generate!(:project => project)
    parent = Issue.generate!(:project => project)
    category = project.issue_categories.first
    issue = Issue.generate!(:project => project, :parent => parent, :fixed_version => version,
                            :subject => 'Release sample', :category => category)
    entry = TimeEntry.generate!(:issue => issue)
    paths = [
      "/time_entries.json?issue.fixed_version_id=#{version.id}",
      "/time_entries.xml?issue.parent_id=~#{parent.id}",
      "/projects/1/time_entries.json?issue.category_id=#{category.id}&issue.subject=~Release",
      "/time_entries.xml?issue.tracker_id=#{issue.tracker_id}&issue.status_id=#{issue.status_id}&issue.parent_id=#{parent.id}"
    ]
    assert_authenticated_parity(paths, 'X-Redmine-API-Key' => token.value)
  ensure
    entry&.destroy!
    issue&.destroy!
    parent&.destroy!
    version&.destroy!
    token&.destroy!
  end

  test 'native time entries match Rails lists, projects, filters and details' do
    paths = %w[
      /time_entries.json /time_entries.xml /time_entries/1.json /time_entries/4.xml
      /time_entries.xml?limit=2&page=2 /time_entries.json?offset=1&nometa=1
      /projects/ecookbook/time_entries.json /projects/1/time_entries.xml?subproject_id=!*
      /time_entries.json?project_id=1&subproject_id=* /time_entries.xml?issue_id=1
      /time_entries.json?issue_id=~1 /time_entries.xml?issue_id=!*
      /time_entries.json?activity_id=9 /time_entries.xml?activity_id=!9
      /time_entries.json?user_id=1%7C2&author_id=!2 /time_entries.xml?comments=~hours
      /time_entries.json?hours=4:15 /time_entries.xml?hours=%3E%3D4
      /time_entries.json?spent_on=2007-03-23 /time_entries.xml?spent_on=%3E%3C2007-03-12%7C2007-03-23
      /time_entries.json?sort=activity,hours:desc /time_entries.xml?sort=project,spent_on
    ]
    assert_catalog_parity(paths)
  end

  test 'native project filters preserve Rails issue and time query selection' do
    saved = []
    paths = []
    [[IssueQuery, 'issues'], [TimeEntryQuery, 'time_entries']].each do |model, resource|
      %w[= !].each do |operator|
        query = model.generate!(:visibility => Query::VISIBILITY_PUBLIC,
                                :filters => {'project_id' => {:operator => operator, :values => %w[1 3]}})
        saved << query
        paths << "/#{resource}.json?query_id=#{query.id}"
        child = model.generate!(:visibility => Query::VISIBILITY_PUBLIC, :project_id => 1,
                                :filters => {'subproject_id' => {:operator => operator, :values => %w[3 4]}})
        saved << child
        paths << "/projects/1/#{resource}.xml?query_id=#{child.id}"
        paths << "/projects/1/#{resource}.json?subproject_id=#{operator}3%7C4"
      end
    end
    with_settings(:display_subprojects_issues => '0') { assert_catalog_parity(paths) }
  ensure
    saved&.each(&:destroy!)
  end

  test 'native browser saved arrays preserve Rails filter values and results' do
    fields = Query.column_names
    state = ["SELECT #{fields.join(',')} FROM queries WHERE name='Array selection'"]
    User.current = User.find(2)
    [[IssueQuery, 'issue_id', %w[1 5]], [TimeEntryQuery, 'hours', %w[1 5]]].each do |model, field, bounds|
      data = {'type' => model.name, 'query[name]' => 'Array selection', 'f[]' => [field],
              "op[#{field}]" => '><', "v[#{field}][]" => bounds}
      result = browser_form_changes([["/queries/new?type=#{model.name}&f[]=", '/queries', data]], state).first
      assert_equal 302, result['status']
      saved = model.instantiate(fields.zip(result.fetch('stored_state').first.fetch(0)).to_h)
      assert saved.valid?, saved.errors.full_messages.join(', ')
      assert_equal [field], saved.filters.keys
      assert_equal bounds, saved.values_for(field)
      expected = model.new(:name => 'Reference', :filters => {})
      expected.add_filter(field, '><', bounds)
      assert expected.valid?, expected.errors.full_messages.join(', ')
      rows = lambda {|query| (model == IssueQuery ? query.issues : query.results_scope).map(&:id).sort}
      assert_not_empty rows.call(expected)
      assert_equal rows.call(expected), rows.call(saved)
    end
  ensure
    User.current = nil
  end

  test 'native browser project filters write Rails query values for issues and time entries' do
    fields = Query.column_names
    state = ["SELECT #{fields.join(',')} FROM queries WHERE name='Project selection'"]
    [[IssueQuery, 'id'], [TimeEntryQuery, 'hours']].each do |model, order|
      data = {'type' => model.name, 'query[name]' => 'Project selection', 'project_scope' => 'include',
              'project_values[]' => %w[1 3], 'sort' => order}
      data['status_id'] = '*' if model == IssueQuery
      result = browser_form_changes([["/queries/new?type=#{model.name}", '/queries', data]], state).first
      assert_equal 302, result['status']
      native = model.instantiate(fields.zip(result.fetch('stored_state').first.fetch(0)).to_h)
      User.current = User.find(2)
      assert native.valid?, native.errors.full_messages.join(', ')
      assert_equal '=', native.operator_for('project_id')
      assert_equal %w[1 3], native.values_for('project_id')
      rows = model == IssueQuery ? native.issues : native.results_scope
      assert_not_empty rows
      assert_empty rows.map(&:project_id).uniq - [1, 3]
    end
  end

  test 'native saved time entry queries preserve scope, filters and group order' do
    query = TimeEntryQuery.generate!(
      :visibility => Query::VISIBILITY_PUBLIC, :group_by => 'activity',
      :filters => {'hours' => {:operator => '>=', :values => ['1:00']},
                   'activity_id' => {:operator => '=', :values => %w[9 10]}},
      :sort_criteria => [%w[hours asc]]
    )
    paths = %W[
      /projects/ecookbook/time_entries.xml?query_id=10
      /time_entries.json?query_id=10&project_id=1
      /time_entries.json?query_id=#{query.id} /projects/1/time_entries.xml?query_id=#{query.id}
      /time_entries.xml?query_id=#{query.id}&sort=hours,activity:desc&limit=2&offset=1
    ]
    assert_catalog_parity(paths)
    query.update!(:group_by => 'spent_on', :filters => {'spent_on' => {:operator => '*', :values => []}})
    assert_catalog_parity(paths)
    query.update!(:group_by => 'user', :filters => {'comments' => {:operator => '!~', :values => ['missing']}})
    with_settings(:user_format => 'lastname_firstname') { assert_catalog_parity(paths) }
    query.update!(:project_id => 1, :group_by => 'project',
                  :filters => {'subproject_id' => {:operator => '!*', :values => ['']}})
    assert_catalog_parity(["/projects/1/time_entries.xml?query_id=#{query.id}"])
  ensure
    query&.destroy!
  end

  test 'native weekly project and spent time searches match Rails' do
    User.current = User.find(1)
    token = Token.create!(:user => User.current, :action => 'api')
    project = Project.generate!(:enabled_module_names => %w[issue_tracking time_tracking], :tracker_ids => [1])
    entry = TimeEntry.generate!(:project => project, :user => User.current, :hours => 1.5, :spent_on => User.current.today - 10)
    project.update_columns(:created_on => 10.days.ago, :updated_on => Time.current)
    period = {:operator => 'l2w', :values => ['']}
    projects = ProjectQuery.generate!(
      :visibility => Query::VISIBILITY_PUBLIC,
      :filters => {'created_on' => period, 'id' => {:operator => '=', :values => [project.id.to_s]}}
    )
    times = TimeEntryQuery.generate!(:visibility => Query::VISIBILITY_PUBLIC, :filters => {'spent_on' => period})
    assert_equal [project.id], projects.results_scope.map(&:id)
    User.current = nil
    paths = [
      "/projects.json?query_id=#{projects.id}", "/projects.xml?updated_on=w&id=#{project.id}",
      "/projects.json?created_on=l2w&id=#{project.id}", "/projects/#{project.id}/time_entries.json?spent_on=l2w",
      "/projects/#{project.id}/time_entries.xml?query_id=#{times.id}"
    ]
    assert_authenticated_parity(paths, 'X-Redmine-API-Key' => token.value)
  ensure
    User.current = nil
    times&.destroy!
    projects&.destroy!
    entry&.destroy!
    project&.reload&.destroy!
    token&.destroy!
  end

  test 'native time entry date shortcuts and user order match Rails' do
    paths = %w[
      /time_entries.json?from=2007-03-23 /time_entries.xml?to=2007-03-23
      /time_entries.xml?from=2007-03-12&to=2007-03-23
      /time_entries.json?sort=user:desc /time_entries.xml?sort=author,hours:desc
      /time_entries.json?user_id=me
    ]
    assert_catalog_parity(paths)
    with_settings(:user_format => 'username') { assert_catalog_parity(paths) }
  end

  test 'time entry access is independent of issue visibility and respects field roles' do
    entry = TimeEntry.find(1)
    original = entry.attributes.slice('hours', 'user_id')
    issue = entry.issue
    private_before = issue.is_private?
    issue.update_column(:is_private, true)
    entry.update_columns(:hours => 1.125, :user_id => User.anonymous.id)
    role = Role.generate!(:permissions => [:view_time_entries], :time_entries_visibility => 'all')
    field = TimeEntryCustomField.create!(:name => 'Work code', :field_format => 'string',
                                         :visible => false, :role_ids => [role.id])
    CustomValue.create!(:customized => entry, :custom_field => field, :value => 'Task & test')
    paths = %w[/time_entries.xml?issue_id=1 /time_entries/1.xml /time_entries/1.json]
    assert_catalog_parity(paths, 'ja')
    assert_not_includes response.body, 'Work code'
    member = Member.create!(:project => entry.project, :principal => Group.anonymous, :roles => [role])
    assert_catalog_parity(paths, 'ja')
    result = response.parsed_body.fetch('time_entry')
    assert_equal({'id' => 1}, result.fetch('issue'))
    assert_equal 1.13, result.fetch('hours')
    assert_includes result.fetch('custom_fields').pluck('name'), 'Work code'
    role.update!(:time_entries_visibility => 'own')
    assert_catalog_parity(%w[/projects/1/time_entries.json?subproject_id=!*])
    assert_empty response.parsed_body.fetch('time_entries')
    get '/time_entries/2.json'
    assert_response :unauthorized
    assert_equal 401, native_responses(['/time_entries/2.json']).first['status']
  ensure
    field&.destroy!
    member&.destroy!
    role&.destroy!
    entry.update_columns(original) if original
    issue.update_column(:is_private, private_before) unless private_before.nil?
  end

  test 'native directory query catalogs match Rails visibility and inflections' do
    https!
    rows = []
    user = User.generate!
    role = Role.generate!
    membership = User.add_to_project(user, Project.find(1), role)
    rows << ProjectQuery.generate!(:name => 'A public project search', :visibility => Query::VISIBILITY_PUBLIC)
    rows << ProjectQuery.generate!(:name => 'B role search', :visibility => Query::VISIBILITY_ROLES, :roles => [role])
    rows << ProjectQuery.generate!(:name => 'C my search', :user => user, :visibility => Query::VISIBILITY_PRIVATE)
    rows << ProjectQuery.generate!(:name => 'D another private search', :visibility => Query::VISIBILITY_PRIVATE)
    [ProjectAdminQuery, UserQuery].each do |klass|
      rows << klass.generate!(:name => 'Admin & private', :visibility => Query::VISIBILITY_PRIVATE)
      rows << klass.generate!(:name => 'Marked public', :user => user, :visibility => Query::VISIBILITY_PUBLIC)
    end
    paths = %w[/queries.json?type=ProjectQuery /queries.xml?type=project_query&limit=1&page=2
               /queries.json?type=project_queries&offset=1&nometa=1
               /queries.json?type=ProjectAdminQuery /queries.xml?type=project_admin_queries
               /queries.json?type=project_admin_query&limit=1 /queries.xml?type=UserQuery
               /queries.json?type=user_query /queries.xml?type=user_queries&nometa=1
               /queries.json?type=issue_query /queries.xml?type=issue_queries
               /queries.json?type=time_entry_query /queries.xml?type=time_entry_queries]
    assert_catalog_parity(paths)
    key = Token.create!(:user => user, :action => 'api')
    headers = {'X-Redmine-API-Key' => key.value}
    assert_authenticated_parity(paths, headers)
    membership.destroy!
    assert_authenticated_parity(paths.first(3), headers)
    user.update_column(:admin, true)
    assert_authenticated_parity(paths, headers)
  ensure
    https!(false)
    rows&.each(&:destroy!)
    key&.destroy!
    membership&.destroy! unless membership&.destroyed?
    role&.destroy!
    user&.destroy!
  end

  test 'native saved query indexes follow grants and pagination' do
    paths = %w[/queries.json /queries.xml /queries.xml?limit=2&page=2 /queries.json?offset=1&nometa=1
               /queries.json?type=IssueQuery /queries.xml?type=TimeEntryQuery]
    assert_catalog_parity(paths)
    role = Role.generate!(:permissions => [:view_time_entries])
    member = Member.create!(:project => Project.find(1), :principal => Group.anonymous, :roles => [role])
    assert_catalog_parity(paths)
  ensure
    member&.destroy!
    role&.destroy!
  end

  test 'native issue indexes apply public saved filters and sort criteria' do
    query = IssueQuery.generate!(:project_id => 1, :visibility => Query::VISIBILITY_PUBLIC,
                                 :filters => {'tracker_id' => {:operator => '=', :values => %w[1 2]}},
                                 :sort_criteria => [%w[id asc]])
    paths = %W[
      /issues.json?query_id=4 /issues.xml?query_id=5&limit=3 /projects/1/issues.xml?query_id=4
      /projects/ecookbook/issues.json?query_id=#{query.id} /issues.xml?query_id=#{query.id}&project_id=1
      /projects/1/issues.json?query_id=#{query.id}&sort=id:desc&offset=1&limit=2
    ]
    assert_catalog_parity(paths)
  ensure
    query&.destroy!
  end

  test 'native saved issue queries match Rails group order and custom field filters' do
    paths = %w[
      /projects/1/issues.json?query_id=1 /issues.xml?project_id=1&query_id=1
      /issues.json?query_id=6 /issues.xml?query_id=6&sort=id:asc,tracker:desc&limit=3
      /issues.xml?query_id=9 /issues.json?query_id=9&sort=cf_1:desc,id:asc&page=2&limit=3
    ]
    assert_catalog_parity(paths)
  end

  test 'native grouped issue queries honor explicit and default directions' do
    query = IssueQuery.generate!(:visibility => Query::VISIBILITY_PUBLIC, :group_by => 'priority',
                                 :sort_criteria => [%w[id asc]])
    paths = %W[/issues.json?query_id=#{query.id} /issues.xml?query_id=#{query.id}&sort=id:desc,priority:asc]
    assert_catalog_parity(paths)
    %w[project status category start_date due_date done_ratio cf_8].each do |column|
      query.update_column(:group_by, column)
      assert_catalog_parity(["/issues.json?query_id=#{query.id}&limit=5"])
    end
  ensure
    query&.destroy!
  end

  test 'native boolean groups distinguish false from missing values' do
    field = IssueCustomField.generate!(:field_format => 'bool', :is_filter => true)
    CustomValue.create!(:customized => Issue.find(1), :custom_field => field, :value => '0')
    CustomValue.create!(:customized => Issue.find(2), :custom_field => field, :value => '1')
    name = "cf_#{field.id}"
    query = IssueQuery.generate!(:visibility => Query::VISIBILITY_PUBLIC, :group_by => name)
    paths = %W[/issues.xml?query_id=#{query.id} /issues.json?query_id=#{query.id}&sort=#{name}:desc]
    assert_catalog_parity(paths)
    assert_equal [2, 1], response.parsed_body.fetch('issues').first(2).pluck('id')
    query.update!(:filters => {name => {:operator => '=', :values => ['0']}})
    assert_catalog_parity(paths)
    assert_equal [1], response.parsed_body.fetch('issues').pluck('id')
  ensure
    query&.destroy!
    field&.destroy!
  end

  test 'native multi-select filters preserve counts and exclude any matching value' do
    field = IssueCustomField.generate!(:field_format => 'list', :multiple => true, :is_filter => true,
                                       :possible_values => ['Linux', 'Mac OS'])
    issue = Issue.find(1)
    field.possible_values.each do |value|
      CustomValue.create!(:customized => issue, :custom_field => field, :value => value)
    end
    query = IssueQuery.generate!(:project_id => 1, :visibility => Query::VISIBILITY_PUBLIC, :group_by => 'tracker')
    paths = %W[/projects/1/issues.json?query_id=#{query.id} /projects/1/issues.xml?query_id=#{query.id}&limit=3]
    {'=' => ['Linux', 'Mac OS'], '!' => ['Linux'], '*' => [''], '!*' => ['']}.each do |operator, values|
      query.update!(:filters => {"cf_#{field.id}" => {:operator => operator, :values => values}})
      assert_catalog_parity(paths)
      get paths.first
      ids = response.parsed_body.fetch('issues').pluck('id')
      if %w[= *].include?(operator)
        assert_equal [issue.id], ids
      else
        assert_not_includes ids, issue.id
      end
    end
  ensure
    query&.destroy!
    field&.destroy!
  end

  test 'native issue date and number filters match Rails short expressions' do
    paths = %w[
      /issues.json?done_ratio=0,10&status_id=* /issues.xml?estimated_hours=1:00
      /issues.xml?estimated_hours=%3E%3C1%7C3 /issues.json?estimated_hours=%3C%3D2.5
      /issues.json?created_on=%3E%3C2006-01-01%7C2006-12-31 /issues.xml?updated_on=%3E%3D2006-01-01
      /issues.json?closed_on=!* /issues.xml?start_date=lm /issues.json?due_date=%3E%3Ct-30
      /projects/1/issues.xml?cf_1=MySQL /issues.json?cf_2=125 /projects/1/issues.xml?cf_9=!*
    ]
    assert_catalog_parity(paths)
    assert_equal 400, native_responses(['/issues.xml?cf_8=2009-12-01']).first.fetch('status')
  end

  test 'native saved ranges match integer order, decimal tolerance and date boundaries' do
    fields = %w[int float date].map do |format|
      IssueCustomField.generate!(:field_format => format, :is_filter => true)
    end
    [['10', '2'], ['-2.500001', '-2.50002'], ['2024-02-29', '2024-03-01']].each_with_index do |values, index|
      values.each_with_index do |value, offset|
        CustomValue.create!(:customized => Issue.find(offset + 1), :custom_field => fields[index], :value => value)
      end
    end
    number, weight, target = fields.map {|field| "cf_#{field.id}"}
    assert_catalog_parity(["/issues.xml?#{target}=2024-02-29", "/issues.json?#{target}=%3E%3D2024-03-01"])
    query = IssueQuery.generate!(:project_id => 1, :visibility => Query::VISIBILITY_PUBLIC, :group_by => number)
    paths = %W[/projects/1/issues.xml?query_id=#{query.id} /projects/1/issues.json?query_id=#{query.id}]
    [
      [number, '><', %w[2 10], [2, 1]],
      [weight, '=', ['-2.5'], [1]],
      [weight, '<=', ['-2.50001'], [2]],
      [target, '><', %w[2024-02-29 2024-03-01], [2, 1]],
      [target, '>=', ['2024-03-01'], [2]]
    ].each do |name, operator, values, expected|
      query.update!(:filters => {name => {:operator => operator, :values => values}})
      assert_catalog_parity(paths)
      assert_equal expected, response.parsed_body.fetch('issues').pluck('id')
    end
    query.update!(:filters => {'done_ratio' => {:operator => '>=', :values => ['0']},
                               'created_on' => {:operator => '<=', :values => ['2025-12-31']}})
    assert_catalog_parity(paths)
  ensure
    query&.destroy!
    fields&.each(&:destroy!)
  end

  test 'native issue text filters match Rails tokens, phrases, and attachment metadata' do
    paths = %w[
      /issues.json?subject=~print%20recipes /issues.xml?subject=*~ingredients%20print
      /issues.json?subject=%3DCannot%20print%20recipes /issues.xml?subject=!Cannot%20print%20recipes
      /issues.json?subject=~%22print%20recipes%22 /issues.xml?subject=!~recipes%20ingredients
      /issues.xml?subject=^cannot /issues.json?subject=$recipe /issues.json?description=!*
      /issues.xml?description=~recipe /issues.json?cf_2=~125 /issues.xml?cf_2=!~125
      /projects/1/issues.xml?attachment=* /issues.json?attachment=!~test
      /issues.xml?attachment_description=!* /issues.json?attachment_description=!~test
      /issues.xml?updated_by=1%7C2 /issues.json?last_updated_by=!1
    ]
    assert_catalog_parity(paths)
  end

  test 'native journal filtering uses visible entries before choosing the latest author' do
    journal = Journal.find(2)
    original = journal.attributes.slice('notes', 'private_notes')
    journal.update_columns(:notes => '東京 100%_complete', :private_notes => true)
    query = IssueQuery.generate!(:visibility => Query::VISIBILITY_PUBLIC,
                                 :filters => {'notes' => {:operator => '~', :values => ['東 complete']}})
    paths = %W[
      /issues.xml?notes=~100%25_complete /issues.json?notes=!~complete /issues.xml?notes=!*
      /issues.json?updated_by=2 /issues.xml?last_updated_by=2 /issues.json?query_id=#{query.id}
    ]
    assert_catalog_parity(paths)
    assert_empty response.parsed_body.fetch('issues')
    role = Role.generate!(:permissions => [:view_issues, :view_private_notes])
    member = Member.create!(:project => Project.find(1), :principal => Group.anonymous, :roles => [role])
    assert_catalog_parity(paths)
    assert_equal [1], response.parsed_body.fetch('issues').pluck('id')
  ensure
    member&.destroy!
    role&.destroy!
    query&.destroy!
    journal.update_columns(original) if original
  end

  test 'anonymous catalog access follows the current login requirement' do
    Setting.login_required = '1'
    get '/trackers.json'
    assert_response :unauthorized
    result = native_responses(['/trackers.json']).first
    assert_equal 401, result['status']
    assert_equal response.headers['WWW-Authenticate'], result['headers']['www-authenticate']
    assert_empty result['body']
  end

  private

  def assert_catalog_parity(paths, language = nil)
    results = native_responses(paths, language)
    assert_equal paths.size, results.size
    paths.zip(results).each do |path, result|
      get path, :headers => (language ? {'Accept-Language' => language} : {})
      assert_response :success
      assert_equal 200, result['status'], path
      assert_equal response.body.b, result['body'].b, path
      %w[Content-Type Cache-Control ETag].each do |name|
        assert_equal response.headers[name], result['headers'][name.downcase], "#{path} #{name}"
      end
      assert_equal response.body.bytesize.to_s, result['headers']['content-length']
      assert_not_includes result['body'], 'hidden item'
    end
  end

  def assert_account_parity(user, headers)
    paths = %W[/my/account.json /my/account.xml /users/current.json /users/#{user.id}.xml
               /users/current.xml?include=memberships,groups,auth_source
               /users/#{user.id}.json?include=memberships,groups,auth_source]
    assert_authenticated_parity(paths, headers)
  end

  def assert_admin_profile_parity(paths, headers)
    # Rails would create a permanent key here. Use a placeholder and compare every other byte.
    User.any_instance.stubs(:api_key).returns('synthetic-profile-marker')
    assert_authenticated_parity(paths, headers) do |body|
      expected = body.sub(/,"api_key":"synthetic-profile-marker"|<api_key>synthetic-profile-marker<\/api_key>/, '')
      assert_operator expected.bytesize, :<, body.bytesize
      expected
    end
  end

  def assert_authenticated_parity(paths, headers)
    paths.zip(native_responses(paths, :auth_headers => headers)).each do |path, result|
      get path, :headers => headers
      assert_equal 200, response.status, path
      assert_equal 200, result['status'], path
      expected = block_given? ? yield(response.body) : response.body
      assert_equal Digest::SHA256.hexdigest(expected), result['digest'], path
      assert_equal response.headers['Content-Type'], result['headers']['content-type'], path
      assert_equal expected.bytesize.to_s, result['headers']['content-length'], path
      assert_equal 'private, no-store', result['headers']['cache-control']
      assert_not result['headers'].key?('etag')
    end
  end

  def assert_account_denied(headers, expected)
    assert_authenticated_denial(%w[/my/account.json /users/current.xml], headers, expected)
  end

  def assert_authenticated_denial(paths, headers, expected)
    paths.zip(native_responses(paths, :auth_headers => headers)).each do |path, result|
      get path, :headers => headers
      assert_equal expected, response.status, path
      assert_equal expected, result['status'], path
      assert_equal '0', result['headers']['content-length']
    end
  end

  def assert_issue_changes(steps, headers)
    assert_resource_writes(steps, headers, :issue, []) do |path, result|
      ISSUE_STATE.zip(result.fetch('stored_state')).each do |sql, rows|
        assert_equal ActiveRecord::Base.connection.select_rows(sql), rows, path
      end
    end
  end

  def assert_resource_writes(steps, headers, key, created_ids, seed: nil, callback_state: nil)
    writes = steps.map do |method, path, attrs, _, time|
      payload = attrs && (path.include?('/users.') ? attrs : {key => attrs})
      payload = (payload || {}).merge(:time_entry => time) if time
      [method.upcase, payload]
    end
    state = TIME_STATE if key == :time_entry
    state = ISSUE_STATE if [:issue, :attachment, :relation].include?(key)
    state = PROJECT_STATE if key == :project
    state = CONTENT_STATE if [:news, :document].include?(key)
    results = native_responses(steps.map(&:second), :auth_headers => headers, :writes => writes,
                               :stored_state => callback_state || state, :seed => seed)
    steps.zip(results, writes).each do |(method, path, _, expected), result, (_, payload)|
      if payload
        public_send(method, path, :params => JSON.generate(payload),
                    :headers => headers.merge('CONTENT_TYPE' => 'application/json'))
      else
        public_send(method, path, :headers => headers)
      end
      if response.status == 201 && key != :wiki_page
        created_ids << Integer(response.headers.fetch('Location').split('/').last)
      end
      assert_equal expected, response.status, path
      assert_equal expected, result['status'], path
      if expected == 406 && key == :issue && method == :delete
        # Rails renders an environment-specific HTML exception page for invalid time choices.
        assert_equal Digest::SHA256.hexdigest(''), result['digest'], path
      else
        assert_equal Digest::SHA256.hexdigest(response.body), result['digest'], path
      end
      assert_equal response.headers['Location'], result['headers']['location'], path if expected == 201
      if [201, 422].include?(expected) && response.body.present?
        assert_equal response.headers['Content-Type'], result['headers']['content-type'], path
      end
      yield path, result
    end
  end

  def assert_comment_notices(news, old, headers)
    path = "/news/#{news.id}/comments"
    steps = [
      ['POST', path, {:comment => {:comments => '  '}}, 0],
      ['POST', path, {:comment => {:comments => 'Ready & reviewed', :author_id => news.author_id}}, 1],
      ['DELETE', "#{path}/#{old.id}", nil, 0]
    ]
    writes = steps.map {|method, _, params, _| [method, params]}
    results = native_responses(steps.map(&:second), :auth_headers => headers, :writes => writes, :stored_state => CONTENT_STATE)
    steps.zip(results).each do |(method, target, attrs, count), result|
      before = ActionMailer::Base.deliveries.length
      perform_enqueued_jobs do
        if method == 'POST'
          post target, :params => attrs
        else
          delete target
        end
      end
      assert_redirected_to news_path(news)
      assert_equal 302, result['status']
      assert_equal response.headers['Location'], result['headers']['location']
      assert_empty result['hooks']
      CONTENT_STATE.zip(result.fetch('stored_state')).each do |sql, rows|
        assert_equal ActiveRecord::Base.connection.select_rows(sql), rows, sql
      end
      assert_notice_messages(before, result, count, target, true)
    end
  end

  def assert_notification_headers(messages, result)
    expected = messages.map do |mail|
      fields = %w[List-Id X-Mailer X-Redmine-Host X-Redmine-Site X-Auto-Response-Suppress Auto-Submitted]
      [mail.to.first, mail.message_id, mail.references, mail[:from].display_names.first, *fields.map {|key| mail[key].to_s}]
    end
    assert_equal expected.sort, result.fetch('notification_headers').sort
  end

  def assert_issue_mail_summaries(messages, result)
    assert_notification_headers(messages, result)
    summaries = result.fetch('issue_summaries')
    assert_equal messages.length, summaries.length
    messages.zip(summaries).each do |message, (text, html, assignee)|
      assert_equal message['X-Redmine-Issue-Assignee'].to_s, assignee.to_s
      expected, actual = [message.text_part.decoded, text].map do |body|
        lines = body.lines.map(&:strip).reject(&:empty?)
        lines = lines.drop_while {|line| line != '-' * 40} unless message.subject.include?('] (New) ')
        lines.take_while {|line| line != '--'}
      end
      assert_not_empty expected
      assert_equal expected, actual
      expected, actual = [message.html_part.decoded, html].map do |body|
        fragment = Nokogiri::HTML.fragment(body)
        link = fragment.at_css('h1 a')
        badge = fragment.at_css('h1 .badge')
        details = fragment.at_css('ul.details:not(.journal)')
        files = fragment.at_css('fieldset.attachments')
        [link.text, link['href'], badge['class'], badge.text,
         details.css('li').map {|item| [item.at_css('strong').text, item.text]},
         files&.text&.squish, files&.css('a')&.map {|node| [node.text, node['href']]}]
      end
      assert_equal expected, actual
    end
  end

  def assert_issue_mail_changes(messages, result)
    assert_issue_mail_summaries(messages, result)
    messages.zip(result.fetch('issue_summaries')).each do |message, (text, html)|
      expected, actual = [message.text_part.decoded, text].map do |body|
        body.split('-' * 40, 2).first.lines.map(&:strip).reject(&:empty?)
      end
      assert_equal expected, actual
      expected, actual = [message.html_part.decoded, html].map do |body|
        journal = Nokogiri::HTML.fragment(body).at_css('ul.journal.details')
        assert_not_nil journal
        journal.css('li').map do |item|
          [item.text, item.css('strong, i, del, a').map {|node| [node.name, node.text, node['href']]}]
        end
      end
      assert_equal expected, actual
    end
  end

  def assert_notice_messages(before, result, count, target, threaded)
    deliveries = ActionMailer::Base.deliveries.drop(before).sort_by {|message| message.to.first}
    assert_equal count, deliveries.size, target
    assert_equal count, result['notices'].size, target
    deliveries.zip(result['notices']).each do |message, notice|
      assert_equal message.to, [notice['recipient']]
      assert_equal message.subject, notice['subject']
      assert_equal message.text_part.decoded.lines.map(&:strip).reject(&:empty?), notice['text']
      if threaded
        assert_equal message.message_id, notice['message_id']
        assert_equal message.references, notice['references']
      end
      yield notice if block_given?
    end
  end

  def assert_content_notices(headers, user, password, project)
    connection = ActiveRecord::Base.connection
    first = connection.select_value("SELECT seq FROM sqlite_sequence WHERE name='attachments'").to_i + 1
    doc = connection.select_value("SELECT seq FROM sqlite_sequence WHERE name='documents'").to_i + 1
    content = "Notes for #{user.id}"
    digest = Digest::SHA256.hexdigest(content)
    one, two, three = (first..(first + 2)).map {|id| {:token => "#{id}.#{digest}"}}
    steps = [
      ['/uploads.json?filename=notes.txt', content, 201, 0],
      ['/uploads.json?filename=guide.txt', content, 201, 0],
      ['/uploads.json?filename=extra.txt', content, 201, 0],
      ["/projects/#{project.id}/news.json", {:news => {:title => 'Status', :description => 'Published', :uploads => [one]}}, 204, 2],
      ["/projects/#{project.id}/documents.xml",
       {:document => {:title => 'Guide', :description => 'Chapter 1', :category_id => 1, :uploads => [two]}}, 201, 1],
      ["/documents/#{doc}/add_attachment", {:attachments => {'1' => three}}, 302, 1]
    ]
    writes = steps.map {|_, attrs, _, _| ['POST', attrs]}
    results = native_responses(steps.map(&:first), :auth_headers => headers, :writes => writes, :stored_state => CONTENT_STATE)
    steps.zip(results).each do |(target, attrs, status, count), result|
      log_user(user.login, password) if status == 302
      before = ActionMailer::Base.deliveries.length
      perform_enqueued_jobs do
        if status == 302
          post target, :params => attrs
        elsif attrs.is_a?(String)
          post target, :params => attrs, :headers => headers.merge('CONTENT_TYPE' => 'application/octet-stream')
        else
          post target, :params => JSON.generate(attrs), :headers => headers.merge('CONTENT_TYPE' => 'application/json')
        end
      end
      assert_equal status, response.status, target
      assert_equal status, result['status'], target
      assert_equal response.headers['Location'], result['headers']['location'] if status == 302
      CONTENT_STATE.zip(result.fetch('stored_state')).each do |sql, rows|
        assert_equal connection.select_rows(sql), rows, sql
      end
      assert_notice_messages(before, result, count, target, status == 204) do |notice|
        assert_includes notice['html'], "/attachments/download/#{first}/notes.txt" if status == 204
      end
    end
  end

  def assert_file_writes(headers, user, reader, project, version)
    connection = ActiveRecord::Base.connection
    first = connection.select_value("SELECT seq FROM sqlite_sequence WHERE name='attachments'").to_i + 1
    sql = 'SELECT id,container_type,container_id,filename,description,content_type,digest,downloads ' \
          "FROM attachments WHERE author_id=#{user.id} ORDER BY id"
    content = "File for #{user.id}"
    digest = Digest::SHA256.hexdigest(content)
    one, two, three = (first..(first + 2)).map {|id| {:token => "#{id}.#{digest}"}}
    path = "/projects/#{project.identifier}/files.json"
    steps = [
      ['/uploads.json?filename=first.txt', content, 201],
      ['/uploads.xml?filename=second.txt', content, 201],
      ['/uploads.json?filename=third.txt', content, 201],
      [path, {:file => {:filename => 'missing.txt'}}, 404],
      [path, {:file => one.merge(:filename => 'renamed.txt', :description => '  Text  ', :content_type => 'text/plain')}, 204],
      [path, {:file => one}, 404],
      ["/projects/#{project.id}/files.xml", {:version_id => version.id, :attachments => [two, three]}, 204]
    ]
    writes = steps.map {|_, params, _| ['POST', params]}
    results = native_responses(steps.map(&:first), :auth_headers => headers, :writes => writes, :stored_state => [sql])
    steps.zip(results).each do |(target, params, status), result|
      binary = params.is_a?(String)
      media = binary ? 'application/octet-stream' : 'application/json'
      before = ActionMailer::Base.deliveries.length
      perform_enqueued_jobs do
        post target, :params => binary ? params : JSON.generate(params), :headers => headers.merge('CONTENT_TYPE' => media)
      end
      assert_equal status, response.status, target
      assert_equal status, result['status'], target
      assert_equal connection.select_rows(sql), result['stored_state'].first, target
      next unless status == 204

      assert_equal before + 1, ActionMailer::Base.deliveries.length
      mail = ActionMailer::Base.deliveries.last
      assert_equal [reader.mail], mail.to
      assert_equal mail.to, [result.fetch('recipient')]
      assert_equal mail.subject, result.fetch('subject')
      assert_equal mail.text_part.decoded.lines.map(&:strip).reject(&:empty?), result.fetch('notice')
    end
  end

  def assert_return_rehearsal(root, issue, token, upload)
    output, error, status = Open3.capture3(
      {'RAILS_ENV' => 'test', 'COVERAGE' => nil}, RbConfig.ruby, Rails.root.join('test/support/python_core_return.rb').to_s,
      root.to_s, issue.id.to_s, upload.to_s, token.user_id.to_s, :stdin_data => token.value
    )
    assert status.success?, error.lines.last
    assert_includes output.lines.map(&:strip), 'Rails return verified'

    script = <<~PYTHON
      import json, sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_core_issues import ISSUE_PATH, read_issues
      from python_core_migrate import DATABASE, migrate

      root = Path(sys.argv[2])
      original = root / "copy"
      migrate(original / DATABASE, original / "files", root / "returned",
              rails_template=root / "backup.sqlite3", verify=True)
      trial, imported = root / "rehearsal", root / "reimported"
      migrate(trial / DATABASE, trial / "files", imported)
      migrate(trial / DATABASE, trial / "files", imported, verify=True)
      route = ISSUE_PATH.fullmatch(f"/issues/{sys.argv[3]}.json")
      key = (b"x-redmine-api-key", sys.stdin.buffer.read())
      payload = read_issues(imported / DATABASE, route, b"include=journals,attachments", False,
                            "https://example.invalid", "off", credential=key)
      issue = json.loads(payload)["issue"]
      print(json.dumps([issue["subject"], [j["notes"] for j in issue["journals"]],
                        [a["id"] for a in issue["attachments"]]]))
    PYTHON
    output, error, status = Open3.capture3(
      'python3', '-I', '-S', '-B', '-c', script, Rails.root.join('tools').to_s,
      root.to_s, issue.id.to_s, :stdin_data => token.value
    )
    assert status.success?, error.lines.last
    assert_equal ['Edited in Rails', ['Return trial', 'Rehearsal'], [upload]], JSON.parse(output)
  end

  def run_data_copy(root, attachment, token, issue)
    database = Rails.root.join(ActiveRecord::Base.connection_db_config.database)
    script = <<~PYTHON
      import asyncio, hashlib, json, sqlite3, sys
      from contextlib import closing
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_core_attachment_writes import upload
      from python_core_issue_mail import initialize
      from python_core_issue_updates import update_issue
      from python_core_downloads import prepare_download
      from python_core_migrate import DATABASE, migrate
      from python_core_twofa import challenge

      root = Path(sys.argv[3])
      source = root / "backup.sqlite3"
      output = root / "copy"
      key = sys.stdin.buffer.read()
      with closing(sqlite3.connect(Path(sys.argv[2]).as_uri() + "?mode=ro", uri=True)) as live:
          with closing(sqlite3.connect(source)) as offline:
              live.backup(offline)
              offline.execute("PRAGMA journal_mode=DELETE")
              # The other fixture files do not belong to this temporary attachment directory.
              offline.execute("DELETE FROM attachments WHERE id<>?", (int(sys.argv[4]),))
              offline.commit()
      stats = migrate(source, root / "input", output)
      if migrate(source, root / "input", output, verify=True) != stats:
          raise ValueError("Reverification failed")
      result = prepare_download(output / DATABASE, output / "files", {"id": sys.argv[4], "filename": None},
                                "GET", (b"x-redmine-api-key", key), [])
      if result.status != 200:
          raise ValueError("Download failed")
      digest = hashlib.sha256(b"".join(result.chunks)).hexdigest()
      path, files = output / DATABASE, output / "files"
      initialize(path)
      credential = (b"x-redmine-api-key", key)
      payload = b"New attachment"

      async def receive():
          return {"type": "http.request", "body": payload}

      response = asyncio.run(upload(path, files, {"format": "json"}, credential, b"filename=return.txt",
                                    [(b"content-type", b"application/octet-stream")], len(payload), b"", receive))
      if response.status != 201:
          raise ValueError("Upload failed")
      staged = json.loads(response.body)["upload"]
      body = json.dumps({"issue": {"subject": "Edited in Python", "notes": "Return trial",
                                  "uploads": [{"token": staged["token"]}]}}).encode()
      response = update_issue(path, {"id": sys.argv[5], "format": "json"}, "PUT", credential, b"",
                              [(b"content-type", b"application/json")], body, b"", files=files)
      if response.status != 204:
          raise ValueError("Issue update failed")
      with closing(sqlite3.connect(path)) as db, db:
          db.row_factory = sqlite3.Row
          uid = db.execute("SELECT user_id FROM tokens WHERE action='api' AND value=?", (key.decode(),)).fetchone()[0]
          challenge(db, b"example.invalid", uid, "2001-01-01 00:00:00", stage="e")
      returned = root / "returned"
      exported = migrate(path, files, returned, rails_template=source)
      if migrate(path, files, returned, rails_template=source, verify=True) != exported:
          raise ValueError("Return verification failed")
      print(json.dumps(dict(stats, download=digest, exported=exported, upload=staged["id"])))
    PYTHON
    output, error, status = Open3.capture3(
      'python3', '-I', '-S', '-B', '-c', script, Rails.root.join('tools').to_s, database.to_s,
      root.to_s, attachment.id.to_s, issue.id.to_s, :stdin_data => token.value
    )
    assert status.success?, error.lines.last
    JSON.parse(output)
  end

  def assert_download_parity(headers, attachment, browser: false)
    path = "/attachments/download/#{attachment.id}"
    named = "#{path}/#{ERB::Util.url_encode(attachment.filename)}"
    get path, :headers => headers
    assert_response :success
    etag = response.headers.fetch('ETag')
    sql = "SELECT downloads FROM attachments WHERE id=#{attachment.id}"
    paths = [named, path, named, path, "#{path}/wrong.txt"]
    requests = [['GET', nil], ['HEAD', nil], ['GET', {'If-None-Match' => etag}], ['GET', {'Range' => 'bytes=1-3'}], ['GET', nil]]
    native =
      if browser
        login = [['GET', nil], ['POST', {:username => 'jsmith', :password => 'jsmith'}]]
        native_responses(%w[/login /login] + paths, :writes => login + requests, :stored_state => [sql]).drop(2)
      else
        native_responses(paths, :auth_headers => headers, :writes => requests, :stored_state => [sql])
      end
    compared_headers = %w[Content-Type Content-Disposition Content-Security-Policy ETag]
    paths.zip(requests, native, [200, 200, 304, 200, 404]).each do |target, (method, extra), result, expected|
      public_send(method.downcase, target, :headers => headers.merge(extra || {}))
      assert_equal expected, response.status, target
      assert_equal [[attachment.reload.downloads]], result['stored_state'].first, target
      if extra&.key?('Range')
        # The test Rack stack returns the full file. The standalone server handles a single range.
        assert_equal 206, result['status']
        assert_equal Digest::SHA256.hexdigest(response.body.byteslice(1, 3)), result['digest']
      else
        assert_equal expected, result['status'], target
        assert_equal Digest::SHA256.hexdigest(response.body), result['digest'], target unless expected == 404
      end
      next unless expected == 200

      compared_headers.each do |key|
        assert_equal response.headers.fetch(key), result['headers'][key.downcase], "#{key} #{target}"
      end
    end
  end

  def assert_binary_lifecycle(headers, user)
    connection = ActiveRecord::Base.connection
    first = connection.select_value("SELECT seq FROM sqlite_sequence WHERE name='attachments'").to_i + 1
    sql = 'SELECT id,author_id,filename,filesize,digest,content_type,description,disk_directory,disk_filename ' \
          "FROM attachments WHERE author_id=#{user.id} ORDER BY id"
    content = "Binary\u0000content #{user.id}"
    steps = [
      [:post, '/uploads.json?filename=blocked.exe', content, 422],
      [:post, '/uploads.xml?filename=large.txt', 'x' * 8193, 422],
      [:post, '/uploads.json?filename=folder%2Fguide.txt', content, 201],
      [:post, '/uploads.xml?filename=copy.txt', content, 201],
      [:patch, "/attachments/#{first}.json", {:attachment => {:filename => ''}}, 422],
      [:put, "/attachments/#{first}.xml", {:attachment => {:filename => 'new.txt', :description => 'Edited'}}, 204],
      [:delete, "/attachments/#{first}.json", nil, 204],
      [:delete, "/attachments/#{first + 1}.xml", nil, 204],
      [:post, '/uploads.json?filename=caf%C3%A9.txt', content, 201],
      [:delete, "/attachments/#{first + 2}.json", nil, 204]
    ]
    writes = steps.map {|method, _, params, _| [method.upcase, params]}
    native = native_responses(steps.map(&:second), :auth_headers => headers, :writes => writes, :stored_state => [sql])
    steps.zip(native).each do |(method, path, params, status), result|
      if method == :post
        post path, :params => params, :headers => headers.merge('CONTENT_TYPE' => 'application/octet-stream')
      elsif params
        public_send(method, path, :params => JSON.generate(params), :headers => headers.merge('CONTENT_TYPE' => 'application/json'))
      else
        delete path, :headers => headers
      end
      assert_equal status, response.status, path
      assert_equal status, result['status'], path
      assert_equal Digest::SHA256.hexdigest(response.body), result['digest'], path
      assert_equal connection.select_rows(sql), result['stored_state'].first, path
      files = Attachment.where(:author => user).map(&:diskfile).uniq
      assert_equal files.map {|file| Digest::SHA256.file(file).hexdigest}, result['disk_digests'], path
    end
  end

  def assert_content_parity(steps, headers, key)
    assert_resource_writes(steps, headers, key, []) do |path, result|
      CONTENT_STATE.zip(result.fetch('stored_state')).each do |sql, rows|
        assert_equal ActiveRecord::Base.connection.select_rows(sql), rows, "#{path} #{sql}"
      end
    end
  end

  def populate_project_for_deletion(project, admin)
    issue = Issue.generate!(:project => project)
    issue.init_journal(admin, 'Progress')
    issue.update!(:subject => 'Changed')
    subtask = Issue.generate!(:project => project, :parent_issue_id => issue.id)
    TimeEntry.generate!(:issue => subtask, :custom_field_values => {10 => '1'})
    IssueCategory.create!(:project => project, :name => 'Project category')
    IssueQuery.generate!(:project => project, :visibility => Query::VISIBILITY_ROLES, :roles => [Role.find(1)])
    board = Board.generate!(:project => project)
    Message.create!(:board => board, :author => admin, :subject => 'Topic', :content => 'Message')
    news = News.create!(:project => project, :author => admin, :title => 'Status', :description => 'Description')
    Comment.create!(:commented => news, :author => admin, :content => 'Reply')
    Document.generate!(:project => project)
    page = WikiPage.create!(:wiki => project.wiki, :title => 'Overview')
    WikiContent.create!(:page => page, :text => 'Project page', :author => admin)
    repo = Repository::Git.create!(:project => project, :identifier => 'local', :url => '/tmp/local.git')
    Changeset.generate!(:repository => repo, :issues => [issue])
  end

  def assert_project_parity(steps, headers, ids)
    assert_resource_writes(steps, headers, :project, ids) do |path, result|
      PROJECT_STATE.zip(result.fetch('stored_state')).each do |sql, rows|
        assert_equal ActiveRecord::Base.connection.select_rows(sql), rows, "#{path} #{sql}"
      end
    end
  end

  def assert_membership_parity(steps, headers)
    @membership_ids ||= []
    assert_resource_writes(steps, headers, :membership, @membership_ids) do |path, result|
      assert_membership_rows(path, result)
    end
  end

  def assert_membership_rows(path, result)
    assert_equal Member.order(:id).pluck(:id, :project_id, :user_id, :mail_notification), result['members'], path
    assert_equal MemberRole.order(:id).pluck(:id, :member_id, :role_id, :inherited_from), result['grants'], path
    assert_equal Project.order(:id).pluck(:id, :default_assigned_to_id), result['defaults'], path
    assert_equal IssueCategory.order(:id).pluck(:id, :assigned_to_id), result['assignees'], path
  end

  def assert_group_parity(steps, headers)
    @group_ids ||= []
    assert_resource_writes(steps, headers, :group, @group_ids) do |path, result|
      assert_membership_rows(path, result)
      assert_equal Group.order(:id).pluck(:id, :type, :lastname, :twofa_required, :status, :admin), result['groups'], path
      links = Group.connection.select_rows('SELECT group_id,user_id FROM groups_users ORDER BY group_id,user_id')
      assert_equal links, result['links'], path
      fields = CustomValue.where(:customized_type => 'Principal').order(:customized_id, :custom_field_id, :id)
      assert_equal fields.pluck(:customized_id, :custom_field_id, :value), result['values'], path
      assert_equal Issue.order(:id).pluck(:id, :assigned_to_id, :lock_version), result['issues'], path
      assert_equal Watcher.order(:id).pluck(:id, :user_id), result['subscriptions'], path
    end
  end

  def assert_time_write_parity(steps, headers)
    @created_time_ids ||= []
    assert_resource_writes(steps, headers, :time_entry, @created_time_ids) do |path, result|
      rows = TimeEntry.order(:id).pluck(:id, :project_id, :issue_id, :user_id, :author_id, :activity_id,
                                        :hours, :comments, :spent_on, :tyear, :tmonth, :tweek)
      assert_equal rows.as_json, result['entries'], path
      TIME_STATE.zip(result.fetch('stored_state')).each do |sql, records|
        assert_equal ActiveRecord::Base.connection.select_rows(sql), records, path
      end
      if Webhook.enabled?
        jobs = enqueued_jobs.select {|job| job[:job] == WebhookJob}
        assert_equal jobs.pluck(:args), result.fetch('hooks'), path
      end
      values = CustomValue.where(:customized_type => 'TimeEntry').order(:customized_id, :custom_field_id, :id)
      assert_equal values.pluck(:customized_id, :custom_field_id, :value), result['values'], path
    end
  end

  def assert_wiki_actions(steps, token, seed)
    clear_enqueued_jobs
    headers = {'X-Redmine-API-Key' => token.value}
    writes = steps.map {|verb, _, params, _| [verb.upcase, params]}
    results = native_responses(steps.map(&:second), :auth_headers => headers, :writes => writes,
                               :stored_state => WIKI_STATE, :seed => seed)
    steps.zip(results).each do |(verb, target, params, status), result|
      public_send(verb, target, :params => params)
      assert_equal status, response.status, target
      assert_equal status, result['status'], target
      assert_equal response.headers['Location'], result['headers']['location'], target if status == 302
      WIKI_STATE.zip(result.fetch('stored_state')).each do |sql, rows|
        assert_equal ActiveRecord::Base.connection.select_rows(sql), rows, "#{target} #{sql}"
      end
      assert_equal enqueued_jobs.select {|job| job[:job] == WebhookJob}.pluck(:args), result.fetch('hooks'), target
      assert_empty result.fetch('notification_mail')
      assert_no_enqueued_jobs :only => Mailer::DeliveryJob
    end
    results
  end

  def assert_write_callbacks(steps, headers, key, seed: nil)
    clear_enqueued_jobs
    before = ActionMailer::Base.deliveries.size
    state = {:relation => ISSUE_STATE, :version => VERSION_STATE, :project => VERSION_STATE, :wiki_page => WIKI_STATE}.fetch(key)
    assert_resource_writes(steps, headers, key, [], :callback_state => state, :seed => seed) do |path, result|
      state.zip(result.fetch('stored_state')).each do |sql, rows|
        assert_equal ActiveRecord::Base.connection.select_rows(sql), rows, "#{path} #{sql}"
      end
      jobs = enqueued_jobs.select {|job| job[:job] == WebhookJob}
      assert_equal jobs.pluck(:args), result.fetch('hooks'), path
      perform_enqueued_jobs(:only => Mailer::DeliveryJob)
      messages = ActionMailer::Base.deliveries.drop(before)
      before += messages.size
      expected = messages.map {|mail| [mail.to.first, mail.subject]}
      assert_equal expected.sort, result.fetch('notification_mail').sort, path
      assert_notification_headers(messages, result) if key == :wiki_page
    end
  end

  def assert_relation_parity(steps, headers)
    assert_resource_writes(steps, headers, :relation, []) do |path, result|
      rows = IssueRelation.order(:id).pluck(:id, :issue_from_id, :issue_to_id, :relation_type, :delay)
      assert_equal rows, result['relations'], path
      assert_equal Issue.order(:id).pluck(:id, :start_date, :due_date, :lock_version).as_json, result['issues'], path
      values = CustomValue.where(:customized_type => 'Issue').order(:customized_id, :custom_field_id, :id)
      assert_equal values.pluck(:customized_id, :custom_field_id, :value), result['values'], path
      details = JournalDetail.joins(:journal).where(:journals => {:journalized_type => 'Issue'}).order(:id)
      assert_equal details.pluck(:journal_id, 'journals.journalized_id', 'journals.user_id', :property,
                                 :prop_key, :old_value, :value), result['details'], path
      assert_equal Watcher.where(:watchable_type => 'Issue').order(:watchable_id, :user_id).pluck(:watchable_id, :user_id),
                   result['watchers'], path
    end
  end

  def assert_version_parity(steps, headers)
    @created_version_ids ||= []
    assert_resource_writes(steps, headers, :version, @created_version_ids) do |path, result|
      rows = Version.order(:id).pluck(:id, :project_id, :name, :description, :effective_date, :status, :sharing, :wiki_page_title)
      assert_equal rows.as_json, result['versions'], path
      values = CustomValue.where(:customized_type => 'Version').order(:customized_id, :custom_field_id, :id)
      assert_equal values.pluck(:customized_id, :custom_field_id, :value), result['values'], path
      assert_equal Project.order(:id).pluck(:id, :default_version_id), result['defaults'], path
      assert_equal Issue.order(:id).pluck(:id, :fixed_version_id, :lock_version), result['issues'], path
      details = JournalDetail.joins(:journal).where(:prop_key => 'fixed_version_id').order(:id)
      assert_equal details.pluck('journals.journalized_id', 'journals.user_id', :old_value, :value), result['details'], path
      assert_equal Watcher.where(:watchable_type => 'Issue').order(:watchable_id, :user_id).pluck(:watchable_id, :user_id),
                   result['watchers'], path
    end
  end

  def assert_category_parity(steps, headers)
    @created_category_ids ||= []
    assert_resource_writes(steps, headers, :issue_category, @created_category_ids) do |path, result|
      assert_equal IssueCategory.order(:id).pluck(:id, :project_id, :name, :assigned_to_id), result['categories'], path
      assert_equal Issue.order(:id).pluck(:id, :category_id, :lock_version), result['issues'], path
    end
  end

  def assert_watcher_parity(steps, headers)
    writes = steps.map {|_, body, _| [body ? 'POST' : 'DELETE', body]}
    results = native_responses(steps.map(&:first), :auth_headers => headers, :writes => writes)
    steps.zip(results).each do |(path, body, expected), result|
      if body
        post path, :params => JSON.generate(body), :headers => headers.merge('CONTENT_TYPE' => 'application/json')
      else
        delete path, :headers => headers
      end
      assert_equal expected, response.status, path
      assert_equal response.status, result['status'], path
      assert_equal Digest::SHA256.hexdigest(response.body), result['digest'], path
      assert_equal Watcher.where(:watchable_type => 'Issue').order(:watchable_id, :user_id).pluck(:watchable_id, :user_id),
                   result['watchers'], path
    end
  end

  def browser_agile_changes(base, sprint, paths, writes, state)
    history = "#{base}/sprints/#{sprint.id}"
    sources = ["#{base}/sprints/new", "#{history}/edit", history, "#{base}/backlog", "#{base}/board/limits",
               history, history, "#{base}/backlog", "#{base}/board/limits"]
    targets = %w[/login /login]
    requests = [['GET', nil], ['POST', {:username => 'jsmith', :password => 'jsmith'}]]
    sources.zip(paths, writes).each do |source, target, (_, params)|
      targets.push(source, target)
      if source.end_with?('/edit')
        params = params.merge(
          'project_sprint[starts_on]' => sprint.starts_on.iso8601,
          'project_sprint[ends_on]' => sprint.ends_on.iso8601
        )
      end
      requests.push(['GET', nil], ['POST', params])
    end
    results = native_responses(targets, :writes => requests, :stored_state => state)
    results.drop(2).each_slice(2).map do |form, response|
      assert_equal 200, form['status']
      response
    end
  end

  def assert_browser_content_changes(steps, sql, results)
    changes = steps.map do |source, method, target, params|
      params = params.merge('_method' => method.downcase) unless method == 'POST'
      [source, target.sub('/projects/1/', '/projects/ecookbook/'), params]
    end
    browser = browser_form_changes(changes, sql, :login => 'admin')
    assert_equal [302] * changes.size, browser.pluck('status')
    assert_equal results.each_slice(2).map {|_, write| write['stored_state']}, browser.pluck('stored_state')
  end

  def assert_reaction_parity(targets, paths)
    sql = "SELECT reactable_type,reactable_id,user_id,created_at IS NOT NULL,updated_at IS NOT NULL FROM reactions " \
          "ORDER BY reactable_type,reactable_id,user_id"
    results = browser_form_changes((paths * 2).map {|path| [path, path, {}]}, [sql], :login => 'admin')
    assert_equal [302] * (targets.size * 2), results.pluck('status')
    log_user('admin', 'admin')
    (targets * 2).each_with_index do |target, index|
      params = {:object_type => target.class.name, :object_id => target.id}
      if index < targets.size
        post '/reactions.js', :params => params, :xhr => true
      else
        reaction = target.reactions.find_by!(:user_id => 1)
        delete "/reactions/#{reaction.id}.js", :params => params, :xhr => true
      end
      assert_response :success
      assert_equal ActiveRecord::Base.connection.select_rows(sql), results[index]['stored_state'].first
    end
  end

  def browser_form_changes(changes, state = nil, login: 'jsmith')
    targets = %w[/login /login]
    requests = [['GET', nil], ['POST', {:username => login, :password => login}]]
    changes.each do |source, target, params|
      targets.push(source, target)
      requests.push(['GET', nil], ['POST', params])
    end
    results = native_responses(targets, :writes => requests, :stored_state => state)
    results.drop(2).each_slice(2).map do |form, response|
      assert_equal 200, form['status']
      response
    end
  end

  def browser_reads(paths)
    native_responses(
      %w[/login /login] + paths,
      :writes => [['GET', nil], ['POST', {:username => 'jsmith', :password => 'jsmith'}]] +
        Array.new(paths.length) {['GET', nil]}
    ).drop(2)
  end

  def browser_issue_pages(paths)
    paths.zip(browser_reads(paths)).map do |path, result|
      assert_equal 200, result['status'], path
      Nokogiri::HTML(result['issue_html'])
    end
  end

  def native_responses(paths, language = nil, auth_headers: nil, writes: nil, stored_state: nil, run_deletion: false, seed: nil)
    database = Rails.root.join(ActiveRecord::Base.connection_db_config.database)
    script = <<~PYTHON
      import asyncio, base64, hashlib, html, json, shutil, sqlite3, sys, tempfile
      from contextlib import closing
      from datetime import datetime
      from pathlib import Path
      from urllib.parse import unquote, urlencode
      sys.path.insert(0, sys.argv[1])
      from python_core import PythonCore
      import python_core_attachment_writes
      import python_core_relation_writes
      import python_core_storage
      import python_core_issue_tree
      import python_core_issue_deletion
      import python_core_issue_updates
      import python_core_issue_writes
      import python_core_issue_bulk_copy
      import python_core_issue_mail
      import python_core_content_writes
      import python_core_content_mail
      import python_core_webhooks
      import python_core_file_mail
      import python_core_project_writes
      import python_core_project_jobs
      import python_core_project_mail
      import python_core_activity
      import python_core_calendar
      import python_core_gantt
      import python_core_my_blocks
      import python_core_ranges
      import python_core_time_menu
      import python_core_time_new
      import python_core_time_report
      import python_core_time_writes
      import python_core_user_mail
      import python_core_user_writes
      import python_core_version_writes
      import python_core_wiki_writes
      import python_core_wiki_mail

      class QueryClock(datetime):
          @classmethod
          def now(cls, tz=None):
              return datetime.fromtimestamp(rails_time, tz)

      # Rails freezes time before loading fixtures. Share that instant with
      # form defaults, calendars and query filters even if CI crosses midnight.
      credentials, writes, rails_time, stored_state, run_deletion, project_queue, hooks, seed, version_callbacks = json.load(sys.stdin)
      python_core_project_writes.datetime = QueryClock
      python_core_content_writes.datetime = QueryClock
      python_core_issue_tree.datetime = QueryClock
      python_core_issue_deletion.datetime = QueryClock
      python_core_issue_updates.datetime = QueryClock
      python_core_issue_writes.datetime = QueryClock
      python_core_issue_bulk_copy.datetime = QueryClock
      python_core_attachment_writes.datetime = QueryClock
      python_core_relation_writes.datetime = QueryClock
      python_core_user_writes.datetime = QueryClock
      python_core_activity.datetime = QueryClock
      python_core_calendar.datetime = QueryClock
      python_core_gantt.datetime = QueryClock
      python_core_my_blocks.datetime = QueryClock
      python_core_ranges.datetime = QueryClock
      python_core_time_menu.datetime = QueryClock
      python_core_time_new.datetime = QueryClock
      python_core_time_report.datetime = QueryClock
      python_core_time_writes.datetime = QueryClock
      python_core_version_writes.datetime = QueryClock
      python_core_wiki_writes.datetime = QueryClock

      async def run(directory):
          database = Path(sys.argv[2])
          browser = bool(writes and sys.argv[7] == "/login")
          cookie = None
          if writes or credentials and "X-Redmine-API-Key" in credentials:
              # Native writes must not change the shared Rails fixture database.
              snapshot = Path(directory).resolve() / "account.sqlite3"
              with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as source:
                  with closing(sqlite3.connect(snapshot)) as target:
                      source.backup(target)
                      target.execute("PRAGMA journal_mode=DELETE")
              database = snapshot
              if browser or writes and any(path.startswith(("/users.", "/users/", "/my/account")) for path in sys.argv[7:]):
                  python_core_user_mail.initialize(database)
              if project_queue:
                  python_core_project_jobs.initialize(database)
          mode = "oauth+api-key" if credentials else "off"
          issue_uploads = browser and any(path.partition("?")[0].endswith("/uploads") for path in sys.argv[7:])
          binary = seed or issue_uploads or writes and any(path.startswith("/uploads.") for path in sys.argv[7:])
          downloads = writes and any(path.startswith("/attachments/download/") for path in sys.argv[7:])
          notices = writes and any(path.endswith(("/add_attachment", "/comments")) for path in sys.argv[7:])
          creation = writes and any(method == "POST" and path.split("?")[0].endswith(("/issues.json", "/issues.xml", "/issues"))
                                    for (method, _), path in zip(writes, sys.argv[7:]))
          updating = seed or version_callbacks or writes and any(
              "/relations" in path or "/quoted" in path or path.startswith(("/issues/", "/issues.")) and (method in ("PUT", "PATCH", "DELETE") or path.endswith(("/edit", "/bulk_update")))
              for (method, _), path in zip(writes, sys.argv[7:])
          )
          wiki = writes and any("/wiki/" in path or path.startswith(("/wiki_pages/auto_complete",
                                                                     "/watchers/watch?object_type=wiki",
                                                                     "/watchers/new?object_type=wiki_page"))
                                for path in sys.argv[7:])
          if writes and "/projects/ecookbook/copy" in sys.argv[7:]:
              python_core_issue_mail.initialize(database)
              python_core_wiki_mail.initialize(database)
              python_core_content_mail.initialize(database)
          if wiki:
              python_core_wiki_mail.initialize(database)
          if creation or updating or writes and '/imports' in sys.argv[7:]:
              python_core_issue_mail.initialize(database)
          if hooks:
              python_core_webhooks.initialize(database)
          if notices:
              python_core_content_mail.initialize(database)
          files = Path(sys.argv[5])
          if binary or downloads:
              files = Path(directory).resolve() / "files"
              files.mkdir(mode=0o700)
              python_core_storage.initialize(database, files)
              if seed:
                  with closing(sqlite3.connect(database)) as db:
                      for aid, content in seed if isinstance(seed[0], list) else [seed]:
                          row = db.execute("SELECT disk_directory,disk_filename FROM attachments WHERE id=?", (aid,)).fetchone()
                          target = files.joinpath(row[0] or "", row[1]).resolve()
                          assert target.is_relative_to(files)
                          target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                          target.write_bytes(content.encode())
              if downloads:
                  with closing(sqlite3.connect(database)) as db:
                      for aid in {p.split("/")[3] for p in sys.argv[7:] if p.startswith("/attachments/download/")}:
                          row = db.execute("SELECT disk_directory,disk_filename FROM attachments WHERE id=?", (aid,)).fetchone()
                          if row:
                              (files / row[0]).mkdir(parents=True, exist_ok=True)
                              shutil.copyfile(Path(sys.argv[5]).joinpath(*row), files.joinpath(*row))
          app = PythonCore(database, "www.example.com", thumbnails=sys.argv[3], download_mode=mode,
                           browser_mode="local" if browser else "off",
                           browser_time_mode="edit" if browser else "off",
                           browser_query_mode="edit" if browser else "off",
                           browser_project_mode="read+preferences+create" if browser else "off",
                           browser_project_settings_mode="edit" if browser else "off",
                           browser_membership_mode="edit" if browser else "off",
                           browser_roadmap_mode="edit" if browser else "off",
                           browser_search_mode="read" if browser else "off",
                           browser_news_mode="edit" if browser else "off",
                           browser_document_mode="edit" if browser else "off",
                           browser_forum_mode="edit" if browser else "off",
                           browser_wiki_mode="edit" if browser and wiki else "off",
                           browser_wiki_admin_mode="manage" if browser and wiki else "off",
                           browser_project_file_mode="read" if browser and downloads else "off",
                           browser_issue_actions="menu+watch+delete" if browser else "off",
                           browser_dashboard_mode="edit" if browser else "off",
                           browser_issue_mode="read+schedule" if browser else "off",
                           browser_gantt_preference_mode="edit" if browser else "off",
                           browser_relation_mode="edit" if browser else "off",
                           browser_journal_mode="edit" if browser else "off", journal_write_mode=mode,
                           browser_watcher_mode="edit" if browser else "off",
                           browser_reaction_mode="edit" if browser else "off",
                           browser_content_reaction_mode="edit" if browser else "off",
                           browser_agile_mode="edit" if browser else "off",
                           browser_issue_write_mode="create+update" if browser and (creation or updating) else "off",
                           browser_issue_file_mode="read+write" if issue_uploads else "read" if browser and downloads else "off",
                           files=files, avatar_server=sys.argv[6], attachment_write_mode=mode if binary else "off",
                           account_mode=mode, account_write_mode="api-key", account_email_mode="api-key", profile_mode=mode,
                           project_mode=mode, issue_mode=mode, watcher_mode=mode,
                           time_entry_mode=mode, time_entry_write_mode=mode, query_mode=mode, query_write_mode=mode,
                           membership_mode=mode,
                           membership_write_mode=mode, role_mode=mode, role_write_mode=mode,
                           roadmap_mode=mode, roadmap_write_mode=mode,
                           field_admin_mode=mode, field_admin_write_mode=mode,
                           workflow_mode=mode, workflow_write_mode=mode, group_mode=mode, group_write_mode=mode,
                           user_write_mode=mode, user_delete_mode=mode, user_bulk_mode=mode,
                           relation_mode=mode, relation_write_mode=mode, category_mode=mode, category_write_mode=mode,
                           version_mode=mode, version_write_mode=mode, project_write_mode=mode,
                           issue_write_mode=mode, issue_update_mode=mode, issue_delete_mode=mode, agile_write_mode=mode,
                           news_write_mode=mode, news_comment_mode=mode, document_write_mode=mode,
                           wiki_mode=mode, wiki_write_mode=mode, wiki_action_mode=mode,
                           directory_mode=mode, project_admin_mode=mode, project_delete_mode=mode,
                           overview_mode=mode, activity_mode=mode, preference_write_mode=mode, my_page_mode=mode,
                           forum_mode=mode, forum_write_mode=mode,
                           news_mode=mode, document_mode=mode, file_mode=mode, attachment_mode=mode,
                           file_write_mode=mode, document_attachment_mode=mode,
                           search_mode=mode, catalog_mode=mode, user_index_mode=mode, custom_field_mode=mode)
          # Inspect the authorized report before the optional PDF worker. The Python suite runs the worker.
          if any(path.startswith("/issues/") and path.endswith(".pdf") for path in sys.argv[7:]):
              import python_core_issue_pdf
              python_core_issue_pdf._render = lambda payload: json.dumps(payload["issue_pdf"]).encode()
          output = []
          headers = [(b"host", b"www.example.com")]
          if credentials:
              headers.extend((k.lower().encode(), v.encode()) for k, v in credentials.items())
          if sys.argv[4]:
              headers.append((b"accept-language", sys.argv[4].encode()))
          for index, target in enumerate(sys.argv[7:]):
              path, _, query = target.partition("?")
              request_headers = headers.copy()
              if browser and cookie:
                  request_headers.append((b"cookie", cookie))
              method, body = "GET", b""
              if writes:
                  method, params = writes[index]
                  if method in ("GET", "HEAD") and params:
                      request_headers.extend((k.lower().encode(), v.encode()) for k, v in params.items())
                  elif params is not None:
                      if browser and (path == "/issues/preview" or path.endswith(("/issues", "/uploads")) or
                                      "/wiki/" in path and path.endswith(("/edit", "/preview")) or
                                      path.startswith("/issues/") and path.endswith("/edit")):
                          action = "preview" if path.endswith("/preview") else "save"
                          if path.endswith("/uploads"):
                              action = "upload"
                          csrf = response.decode().split(f'data-{action}-token="')[1].split('"')[0]
                          request_headers.extend([(b"origin", b"https://www.example.com"), (b"x-csrf-token", csrf.encode())])
                          if action == "upload":
                              body, media = params.encode(), b"application/octet-stream"
                          else:
                              body, media = json.dumps(params).encode(), b"application/json"
                      elif browser:
                          form = response.decode()
                          if "/quoted" in path:
                              form = form.split(f'<form method="post" action="{target}">')[1].split("</form>")[0]
                              params["revision"] = form.split('name="revision" value="')[1].split('"')[0]
                          elif path == "/projects" or path.startswith("/journals/") or path.endswith(("/bookmark", "/activity")):
                              form = form.split(f'<form method="post" action="{path}">')[1].split("</form>")[0]
                              params["revision"] = form.split('name="revision" value="')[1].split('"')[0]
                          elif "/wiki/" in path:
                              form = form.split(f'<form method="post" action="{path}">')[1].split("</form>")[0]
                              params["revision"] = form.split('name="revision" value="')[1].split('"')[0]
                          elif (path in ("/watchers", "/watchers/watch") or path.endswith("/reaction") or
                                path.startswith("/issues/") and "/watchers" in path):
                              form = form.split(f'<form method="post" action="{html.escape(target)}">')[1].split("</form>")[0]
                              params["revision"] = form.split('name="revision" value="')[1].split('"')[0]
                              if 'name="_method" value="delete"' in form:
                                  params["_method"] = "delete"
                          elif path.endswith("/relations") or path.startswith("/relations/"):
                              form = form.split(f'action="{path}"')[1].split("</form>")[0]
                              keys = ("revision", "issue_id", "_method") if path.startswith("/relations/") else ("revision",)
                              for key in keys:
                                  params[key] = form.split(f'name="{key}" value="')[1].split('"')[0]
                          elif path.endswith("/issues/gantt/preferences"):
                              form = form.split(f'action="{path}"')[1].split("</form>")[0]
                              for key in ("revision", "view"):
                                  params[key] = html.unescape(form.split(f'name="{key}" value="')[1].split('"')[0])
                          elif "/time_entries" in path or path.endswith(("/queries", "/bulk_update")):
                              form = form.split(f'action="{path}"')[1].split("</form>")[0]
                              if 'name="revision"' in form:
                                  params["revision"] = form.split('name="revision" value="')[1].split('"')[0]
                          elif "/issues/sprints" in path or "/issues/board/limits/" in path or path.endswith("/sprint"):
                              form = form.split(f'action="{path}"')[1].split("</form>")[0]
                              if 'name="_method" value="patch"' in form:
                                  params["_method"] = "patch"
                                  params["revision"] = form.split('name="revision" value="')[1].split('"')[0]
                          elif ("/boards" in path or "/news" in path or "/documents" in path or
                                "/email_addresses" in path or "/memberships" in path or
                                path.startswith(("/versions/", "/issue_categories/")) or
                                path.endswith(("/versions", "/close_completed", "/issue_categories")) or
                                path.startswith("/projects/") and path.count("/") == 2 or
                                path in ("/my/page", "/my/add_block", "/my/remove_block", "/my/order_blocks")):
                              forms = form.split(f'<form method="post" action="{target}">')[1:]
                              verb = params.get("_method")
                              form = next(part.split("</form>")[0] for part in forms
                                          if not verb or f'name="_method" value="{verb}"' in part.split("</form>")[0])
                              params["revision"] = form.split('name="revision" value="')[1].split('"')[0]
                          csrf = form.split('name="authenticity_token" value="')[1].split('"')[0]
                          body = urlencode(dict(params, authenticity_token=csrf), doseq=True).encode()
                          media = b"application/x-www-form-urlencoded"
                          request_headers.append((b"origin", b"https://www.example.com"))
                      elif path == "/imports":
                          kind = "IssueImport" if isinstance(params, dict) else "TimeEntryImport"
                          if isinstance(params, dict):
                              params = params["issues"]
                          body = (f'--testboundary\\r\\nContent-Disposition: form-data; name="type"\\r\\n\\r\\n{kind}\\r\\n'
                                  '--testboundary\\r\\nContent-Disposition: form-data; name="project_id"\\r\\n\\r\\n1\\r\\n'
                                  '--testboundary\\r\\nContent-Disposition: form-data; name="file"; filename="time.csv"\\r\\n\\r\\n'
                                  + params + '\\r\\n--testboundary--\\r\\n').encode()
                          media = b"multipart/form-data; boundary=testboundary"
                          request_headers.append((b"origin", b"https://www.example.com"))
                      elif path.startswith("/imports/current/"):
                          path = output[-1]["headers"]["location"]
                          with closing(sqlite3.connect(database)) as db:
                              stored = db.execute("SELECT settings FROM imports ORDER BY id DESC LIMIT 1").fetchone()
                          revision = json.loads(stored[0])["revision"]
                          body = urlencode(dict(params, revision=revision, next="1")).encode()
                          media = b"application/x-www-form-urlencoded"
                          request_headers.append((b"origin", b"https://www.example.com"))
                      elif run_deletion and not path.endswith((".json", ".xml")):
                          if output:
                              params = dict(params, revision=output[-1]["deletion_revision"])
                          body = urlencode(params, doseq=True).encode()
                          media = b"application/x-www-form-urlencoded"
                          request_headers.append((b"origin", b"https://www.example.com"))
                      elif (path.startswith(("/roles", "/workflows", "/trackers", "/issue_statuses", "/custom_fields", "/enumerations", "/versions/", "/issue_categories/")) or path.startswith("/projects/") and (path.count("/") == 2 or path.endswith(("/enumerations", "/versions", "/versions/close_completed", "/issue_categories")))) and not path.endswith((".json", ".xml")):
                          body = urlencode(dict(params, revision=output[-1]["settings_revision"]), doseq=True).encode()
                          media = b"application/x-www-form-urlencoded"
                          request_headers.append((b"origin", b"https://www.example.com"))
                      elif "/issues/sprints" in path or "/issues/board/limits/" in path or path.endswith("/sprint"):
                          body = urlencode(params).encode()
                          media = b"application/x-www-form-urlencoded"
                          request_headers.append((b"origin", b"https://www.example.com"))
                      elif output and path.endswith(("/close", "/reopen", "/archive", "/unarchive")) and path.startswith("/projects/"):
                          menu = output[-1].get("dashboard_html") or output[-1]["directory_body"]
                          form = menu.split(f'action="{path}"')[1].split("</form>")[0]
                          revision = form.split('name="revision" value="')[1].split('"')[0]
                          body = urlencode(dict(params, revision=revision)).encode()
                          media = b"application/x-www-form-urlencoded"
                          request_headers.append((b"origin", b"https://www.example.com"))
                      elif path in ("/projects", "/projects/ecookbook/copy"):
                          body = urlencode(dict(params, revision=output[-1]["directory_revision"]), doseq=True).encode()
                          media = b"application/x-www-form-urlencoded"
                          request_headers.append((b"origin", b"https://www.example.com"))
                      elif output and ("/email_addresses" in path or path in ("/my/account", "/my/page", "/my/add_block", "/my/order_blocks", "/my/remove_block")):
                          revision = output[-1]["dashboard_html"].split('name="revision" value="')[1].split('"')[0]
                          body = urlencode(dict(params, revision=revision), doseq=True).encode()
                          media = b"application/x-www-form-urlencoded"
                          request_headers.append((b"origin", b"https://www.example.com"))
                      elif output and path.endswith("/issues/gantt/preferences"):
                          form = output[-1]["issue_html"].split('<form class="defaults"', 1)[1].split("</form>", 1)[0]
                          fields = {key: html.unescape(form.split(f'name="{key}" value="')[1].split('"')[0])
                                    for key in ("revision", "view")}
                          body = urlencode(fields).encode()
                          media = b"application/x-www-form-urlencoded"
                          request_headers.append((b"origin", b"https://www.example.com"))
                      elif output and "dashboard_revision" in output[-1] and path.endswith(("/bookmark", "/activity")):
                          body = urlencode(dict(params, revision=output[-1]["dashboard_revision"])).encode()
                          media = b"application/x-www-form-urlencoded"
                          request_headers.append((b"origin", b"https://www.example.com"))
                      elif output and "forum_revision" in output[-1]:
                          body = urlencode(dict(params, revision=output[-1]["forum_revision"]), doseq=True).encode()
                          media = b"application/x-www-form-urlencoded"
                          request_headers.append((b"origin", b"https://www.example.com"))
                      elif output and "content_revision" in output[-1]:
                          body = urlencode(dict(params, revision=output[-1]["content_revision"]), doseq=True).encode()
                          media = b"application/x-www-form-urlencoded"
                          request_headers.append((b"origin", b"https://www.example.com"))
                      elif path == "/groups" or path.startswith("/groups/") and not path.endswith((".json", ".xml")):
                          body = urlencode(dict(params, revision=output[-1]["group_revision"]), doseq=True).encode()
                          media = b"application/x-www-form-urlencoded"
                          request_headers.append((b"origin", b"https://www.example.com"))
                      elif "/memberships" in path and not path.endswith((".json", ".xml")):
                          body = urlencode(dict(params, revision=output[-1]["member_revision"]), doseq=True).encode()
                          media = b"application/x-www-form-urlencoded"
                          request_headers.append((b"origin", b"https://www.example.com"))
                      elif path == "/users" or path.startswith("/users/") and path[7:].isdigit():
                          body = urlencode(dict(params, revision=output[-1]["user_revision"]), doseq=True).encode()
                          media = b"application/x-www-form-urlencoded"
                          request_headers.append((b"origin", b"https://www.example.com"))
                      elif path.startswith("/users/bulk_"):
                          if path == "/users/bulk_destroy" and "confirm" in params:
                              params = dict(params, revision=output[-1]["user_revision"])
                          body, media = urlencode(params, doseq=True).encode(), b"application/x-www-form-urlencoded"
                          request_headers.append((b"origin", b"https://www.example.com"))
                      elif path.endswith(("/queries", "/bulk_update", "/time_entries", "/time_entries/new", "/time_entries/destroy")):
                          body, media = urlencode(params, doseq=True).encode(), b"application/x-www-form-urlencoded"
                          request_headers.append((b"origin", b"https://www.example.com"))
                      elif path.startswith("/uploads."):
                          body, media = params.encode(), b"application/octet-stream"
                      else:
                          body, media = json.dumps(params).encode(), b"application/json"
                      request_headers.extend([(b"content-type", media),
                                              (b"content-length", str(len(body)).encode())])
              messages = []
              async def receive():
                  return {"type": "http.request", "body": body}
              async def send(event):
                  messages.append(event)
              await app({"type": "http", "path": unquote(path), "raw_path": path.encode(),
                         "query_string": query.encode(),
                         "scheme": "https" if credentials or browser else "http", "method": method,
                         "headers": request_headers}, receive, send)
              start, *parts = messages
              assert not parts[-1].get("more_body")
              response = b"".join(part["body"] for part in parts)
              result = dict(status=start["status"], headers={k.decode(): v.decode() for k, v in start["headers"]})
              if browser and "set-cookie" in result["headers"]:
                  value = result["headers"].pop("set-cookie").encode()
                  cookie = None if b"Max-Age=0" in value else value.split(b";", 1)[0]
              if path.endswith("/news.atom"):
                  result["news_atom"] = response.decode()
              if browser and path in ("/", "/robots.txt"):
                  result["welcome"] = response.decode()
              if (path.startswith(("/news/", "/documents/")) or path.endswith(("/news", "/documents", "/news/new", "/documents/new"))) and b"<!doctype html>" in response:
                  result["content_html"] = response.decode()
                  if 'name="revision" value="' in result["content_html"]:
                      result["content_revision"] = result["content_html"].split('name="revision" value="')[1].split('"')[0]
              if path in ("/projects/new", "/projects/ecookbook/copy") and b'name="revision" value="' in response:
                  result["directory_revision"] = response.decode().split('name="revision" value="')[1].split('"')[0]
              if (path == "/projects/1" or path.endswith("/activity")) and b'name="revision" value="' in response:
                  result["dashboard_revision"] = response.decode().split('name="revision" value="')[1].split('"')[0]
              if "/boards" in path and b"<!doctype html>" in response:
                  result["forum_html"] = response.decode()
                  if 'name="revision" value="' in result["forum_html"]:
                      result["forum_revision"] = result["forum_html"].split('name="revision" value="')[1].split('"')[0]
              if path == "/roles/permissions.csv":
                  result["role_csv"] = base64.b64encode(response).decode()
              elif (path.startswith(("/roles", "/workflows", "/trackers", "/issue_statuses", "/custom_fields", "/enumerations", "/versions/", "/issue_categories/")) or path.startswith("/projects/") and ("/settings/" in path or path.endswith(("/versions/new", "/issue_categories/new")))) and b'name="revision" value="' in response:
                  result["settings_revision"] = response.decode().split('name="revision" value="')[1].split('"')[0]
              if path.startswith("/groups") and not path.endswith((".json", ".xml")) and result["status"] == 200:
                  result["group_html"] = response.decode()
                  if 'name="revision" value="' in result["group_html"]:
                      result["group_revision"] = result["group_html"].split('name="revision" value="')[1].split('"')[0]
              if (path in ("/users/bulk_destroy", "/users/new") or path.startswith("/users/") and path.endswith("/edit")) and result["status"] == 200:
                  if 'name="revision" value="' in response.decode():
                      result["user_revision"] = response.decode().split('name="revision" value="')[1].split('"')[0]
              if "/memberships" in path and path.endswith(("/new", "/edit")) and result["status"] == 200:
                  result["member_revision"] = response.decode().split('name="revision" value="')[1].split('"')[0]
              if browser and path.endswith("/auto_complete") and result["status"] == 200:
                  result["suggestions"] = json.loads(response)
              if browser and path.endswith("/search") and result["status"] == 200:
                  result["search_html"] = response.decode()
              if browser and wiki:
                  # Inspect the queue without starting a delivery worker when REST is disabled.
                  with closing(sqlite3.connect(database)) as db:
                      result["wiki_notices"] = db.execute("SELECT COUNT(*) FROM python_wiki_notifications").fetchone()[0]
              elif creation or updating or wiki:
                  result["notification_mail"] = []
                  result["issue_summaries"] = []
                  result["notification_headers"] = []
                  queues = (python_core_wiki_mail.queue,) if wiki else (python_core_issue_mail.updates, python_core_issue_mail.queue)
                  for queue in queues:
                      while claim := queue.claim(database):
                          _, email = claim
                          assert email is not None
                          result["notification_mail"].append([str(email["To"]), str(email["Subject"])])
                          fields = ("List-Id", "X-Mailer", "X-Redmine-Host", "X-Redmine-Site",
                                    "X-Auto-Response-Suppress", "Auto-Submitted")
                          result["notification_headers"].append([
                              str(email["To"]), str(email["Message-ID"]).strip("<>"),
                              str(email["References"]).strip("<>") if email["References"] else None,
                              email["From"].addresses[0].display_name, *(str(email[key]) for key in fields)])
                          if not wiki:
                              html_part = email.get_body(("html",))
                              result["issue_summaries"].append([email.get_body(("plain",)).get_content(),
                                                                html_part.get_content() if html_part else None,
                                                                email.get("X-Redmine-Issue-Assignee")])
              if notices:
                  result["notices"] = []
                  while claim := python_core_content_mail.queue.claim(database):
                      _, email = claim
                      assert email is not None
                      lines = email.get_body(("plain",)).get_content().splitlines()
                      result["notices"].append(dict(
                          recipient=str(email["To"]), subject=str(email["Subject"]),
                          text=[line.strip() for line in lines if line.strip()],
                          html=email.get_body(("html",)).get_content(),
                          message_id=str(email["Message-ID"]).strip("<>"),
                          references=str(email.get("References", "")).strip("<>")))
                  result["notices"].sort(key=lambda item: item["recipient"])
              if binary and "/files." in path and start["status"] == 204:
                  _, email = python_core_file_mail._claim(database)
                  notice = email.get_body(("plain",)).get_content().splitlines()
                  result.update(recipient=str(email["To"]), subject=str(email["Subject"]),
                                notice=[line.strip() for line in notice if line.strip()])
                  assert python_core_file_mail._claim(database) is None
              if run_deletion and start["status"] == 200:
                  result["directory_body"] = response.decode()
                  result["deletion_revision"] = response.decode().split('name="revision" value="')[1].split('"')[0]
              if run_deletion and start["status"] == 302:
                  assert python_core_project_jobs.run_next(database)
                  assert not python_core_project_jobs.run_next(database)
              if run_deletion and start["status"] == 204:
                  try:
                      assert python_core_project_jobs.run_next(database, files if binary else None)
                      result["deletion_failed"] = False
                  except python_core_project_jobs.DeletionFailed:
                      result["deletion_failed"] = True
                  assert not python_core_project_jobs.run_next(database)
                  _, email = python_core_project_mail._claim(database)
                  result.update(recipient=str(email["To"]), subject=str(email["Subject"]),
                                notice=email.get_body(("plain",)).get_content().splitlines()[0])
              if binary:
                  result["disk_digests"] = sorted(hashlib.sha256(p.read_bytes()).hexdigest()
                                                  for p in files.rglob("*")
                                                  if p.is_file() and p.name != python_core_storage.MARKER)
              if writes:
                  with closing(sqlite3.connect(database)) as db:
                      if hooks:
                          result["hooks"] = db.execute(
                              "SELECT webhook_id,CAST(payload AS TEXT) FROM python_webhook_deliveries ORDER BY id"
                          ).fetchall()
                      if stored_state:
                          result["stored_state"] = [db.execute(sql).fetchall() for sql in stored_state]
                      if path.startswith("/groups"):
                          result["groups"] = [
                              [gid, kind, name, bool(required), status, bool(admin)]
                              for gid, kind, name, required, status, admin in db.execute(
                                  "SELECT id,type,lastname,twofa_required,status,admin FROM users WHERE type LIKE 'Group%' ORDER BY id"
                              )
                          ]
                          result["links"] = db.execute("SELECT group_id,user_id FROM groups_users ORDER BY 1,2").fetchall()
                          result["values"] = db.execute(
                              "SELECT customized_id,custom_field_id,value FROM custom_values "
                              "WHERE customized_type='Principal' ORDER BY customized_id,custom_field_id,id"
                          ).fetchall()
                          result["issues"] = db.execute("SELECT id,assigned_to_id,lock_version FROM issues ORDER BY id").fetchall()
                          result["subscriptions"] = db.execute("SELECT id,user_id FROM watchers ORDER BY id").fetchall()
                      if "/memberships" in path or path.startswith("/groups"):
                          result["members"] = [
                              [mid, pid, uid, bool(mail)] for mid, pid, uid, mail in db.execute(
                                  "SELECT id,project_id,user_id,mail_notification FROM members ORDER BY id"
                              )
                          ]
                          result["grants"] = db.execute(
                              "SELECT id,member_id,role_id,inherited_from FROM member_roles ORDER BY id"
                          ).fetchall()
                          result["defaults"] = db.execute("SELECT id,default_assigned_to_id FROM projects ORDER BY id").fetchall()
                          result["assignees"] = db.execute("SELECT id,assigned_to_id FROM issue_categories ORDER BY id").fetchall()
                      elif "/time_entries" in path or path.startswith("/imports/"):
                          result["entries"] = db.execute(
                              "SELECT id,project_id,issue_id,user_id,author_id,activity_id,hours,comments,spent_on,"
                              "tyear,tmonth,tweek FROM time_entries ORDER BY id"
                          ).fetchall()
                          result["values"] = db.execute(
                              "SELECT customized_id,custom_field_id,value FROM custom_values "
                              "WHERE customized_type='TimeEntry' ORDER BY customized_id,custom_field_id,id"
                          ).fetchall()
                      elif "/relations" in path:
                          result["relations"] = db.execute(
                              "SELECT id,issue_from_id,issue_to_id,relation_type,delay FROM issue_relations ORDER BY id"
                          ).fetchall()
                          result["issues"] = db.execute(
                              "SELECT id,start_date,due_date,lock_version FROM issues ORDER BY id"
                          ).fetchall()
                          result["values"] = db.execute(
                              "SELECT customized_id,custom_field_id,value FROM custom_values "
                              "WHERE customized_type='Issue' ORDER BY customized_id,custom_field_id,id"
                          ).fetchall()
                          result["details"] = db.execute(
                              "SELECT d.journal_id,j.journalized_id,j.user_id,d.property,d.prop_key,d.old_value,d.value "
                              "FROM journal_details d JOIN journals j ON j.id=d.journal_id "
                              "WHERE j.journalized_type='Issue' ORDER BY d.id"
                          ).fetchall()
                      elif "/versions" in path:
                          result["versions"] = db.execute(
                              "SELECT id,project_id,name,description,effective_date,status,sharing,wiki_page_title "
                              "FROM versions ORDER BY id"
                          ).fetchall()
                          result["values"] = db.execute(
                              "SELECT customized_id,custom_field_id,value FROM custom_values "
                              "WHERE customized_type='Version' ORDER BY customized_id,custom_field_id,id"
                          ).fetchall()
                          result["defaults"] = db.execute("SELECT id,default_version_id FROM projects ORDER BY id").fetchall()
                          result["issues"] = db.execute("SELECT id,fixed_version_id,lock_version FROM issues ORDER BY id").fetchall()
                          result["details"] = db.execute(
                              "SELECT j.journalized_id,j.user_id,d.old_value,d.value FROM journal_details d "
                              "JOIN journals j ON j.id=d.journal_id WHERE d.prop_key='fixed_version_id' ORDER BY d.id"
                          ).fetchall()
                      elif "issue_categories" in path:
                          result["categories"] = db.execute(
                              "SELECT id,project_id,name,assigned_to_id FROM issue_categories ORDER BY id"
                          ).fetchall()
                          result["issues"] = db.execute("SELECT id,category_id,lock_version FROM issues ORDER BY id").fetchall()
                      if "issue_categories" not in path and "/time_entries" not in path:
                          result["watchers"] = db.execute(
                              "SELECT watchable_id,user_id FROM watchers WHERE watchable_type='Issue' ORDER BY 1,2"
                          ).fetchall()
              if credentials or browser and "/time_entries" in path:
                  result["digest"] = hashlib.sha256(response).hexdigest()
                  if path in ("/projects", "/projects.csv", "/projects.atom", "/projects/new", "/admin/projects", "/projects/autocomplete.js", "/projects/ecookbook/copy"):
                      result["directory_body"] = response.decode()
                  if "/email_addresses" in path or path in ("/my", "/my/account", "/my/page", "/projects/ecookbook") or path.endswith(("/activity", "/activity.atom")):
                      result["dashboard_html"] = response.decode()
                  if path.startswith("/issues/") and path.endswith(".pdf") and result["status"] == 200:
                      result["issue_report"] = json.loads(response)
                  if "/issues" in path and path.endswith(".atom"):
                      result["issue_atom"] = response.decode()
                  if (path.startswith("/issues/") and path[8:].isdigit() or path == "/issues/1/edit" or
                          path.endswith(("/issues", "/issues/board", "/issues/backlog", "/issues/gantt", "/issues/calendar", "/issues/new", "/copy", "/bulk_edit", "/bulk_update", "/context_menu"))):
                      result["issue_html"] = response.decode()
                  if path.endswith(("/roadmap", "/files")) or path.startswith("/versions/") and path[10:].isdigit():
                      result["release_html"] = response.decode()
                  if path.endswith("/memberships.csv"):
                      result["member_csv"] = base64.b64encode(response).decode()
                  if path == "/users.csv":
                      result["user_csv"] = base64.b64encode(response).decode()
                  if path.endswith(("/time_entries/report.csv", "/time_entries.csv")):
                      result["time_csv"] = base64.b64encode(response).decode()
                  elif "/time_entries" in path and not path.endswith((".xml", ".json")):
                      result["time_html"] = response.decode()
                  if path.endswith("/issues.csv"):
                      result["issue_csv"] = base64.b64encode(response).decode()
                  if path.endswith("/wiki/Another_page"):
                      result["wiki_html"] = response.decode()
                  if path.endswith("/wiki/date_index"):
                      result["index_html"] = response.decode()
                  if path.endswith("/wiki/export.zip"):
                      result["archive"] = base64.b64encode(response).decode()
                  if path.endswith("/preview"):
                      result["preview"] = response.decode()
                  if "/wiki/" in path and path.endswith(("/history.json", "/diff.json", "/annotate.json", "/edit.json")) and response:
                      result["data"] = json.loads(response)
              elif browser and (path.startswith("/attachments/download/") or path.endswith("/uploads")):
                  result["digest"] = hashlib.sha256(response).hexdigest()
              elif browser and "/issues/report/" in path and path.endswith(".csv"):
                  result["issue_csv"] = base64.b64encode(response).decode()
              elif browser and path == "/issues/preview":
                  result["preview"] = response.decode()
              elif browser and (path.endswith(("/quoted", "/diff", "/issues/report", "/issues", "/issues/gantt", "/issues/calendar", "/issues/board", "/issues/backlog")) or
                                path.startswith("/issues/") and path[8:].isdigit()):
                  result["issue_html"] = response.decode()
              elif not browser:
                  result["body"] = response.decode()
              output.append(result)
          print(json.dumps(output))

      with tempfile.TemporaryDirectory() as directory:
          asyncio.run(run(directory))
    PYTHON
    thumbnails = 'none'
    if paths.any? {|path| path.include?('attachments') || path.include?('/files.')} && Redmine::Thumbnail.convert_available?
      thumbnails = Redmine::Thumbnail.gs_available? ? 'images_and_pdf' : 'images'
    end
    output, error, status = Open3.capture3(
      'python3', '-I', '-S', '-B', '-c', script, Rails.root.join('tools').to_s, database.to_s,
      thumbnails, language.to_s, File.expand_path(Attachment.storage_path),
      Redmine::Configuration['avatar_server_url'], *paths,
      :stdin_data => JSON.generate([auth_headers, writes, Time.current.to_i, stored_state, run_deletion,
                                    run_deletion || stored_state == PROJECT_STATE,
                                    run_deletion || [CONTENT_STATE, ISSUE_STATE, TIME_STATE, VERSION_STATE, WIKI_STATE].include?(stored_state),
                                    seed,
                                    stored_state == VERSION_STATE])
    )
    assert status.success?, error.lines.last
    JSON.parse(output)
  end
end
