# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'digest'
require 'open3'

class Redmine::ApiTest::PythonIssueDetailOwnerTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  OWNER_HEADER = 'X-Redmine-Python-Issue-Detail-Preflight'
  OWNER_TOKEN = 'synthetic-issue-detail-owner-token-for-tests'
  PATH = '/issues/8.json'

  def setup
    super
    @saved_env = %w[REDMINE_PYTHON_FRONT_ISSUE_DETAIL_OWNER REDMINE_PYTHON_FRONT_ISSUE_DETAIL_OWNER_TOKEN TZ].index_with {|key| ENV[key]}
    ENV['REDMINE_PYTHON_FRONT_ISSUE_DETAIL_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_ISSUE_DETAIL_OWNER_TOKEN'] = OWNER_TOKEN
    ENV['TZ'] = 'UTC'
    Redmine::PluginLoader.stubs(:directories).returns([])
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    User.current = nil
  end

  def teardown
    @saved_env&.each {|key, value| value.nil? ? ENV.delete(key) : ENV[key] = value}
    User.current = nil
    super
  end

  def require_sqlite_candidate
    skip 'SQLite ownership approval is tested separately' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
  end

  def with_candidate(&)
    saved_fields = IssueCustomField.all.map(&:attributes)
    IssueCustomField.delete_all
    role = Role.anonymous
    saved_permissions = role.permissions.dup
    saved_role_settings = role.settings.deep_dup
    role.remove_permission!(:view_time_entries)
    with_settings(rest_api_enabled: '1', login_required: '0', user_format: 'firstname_lastname', &)
  ensure
    role&.update!(permissions: saved_permissions, settings: saved_role_settings) if saved_permissions
    CustomField.insert_all!(saved_fields) if saved_fields.present?
  end

  def owner_headers
    {OWNER_HEADER => OWNER_TOKEN}
  end

  def python_process_from_approval(approval = response.headers)
    database = File.expand_path(ActiveRecord::Base.connection_db_config.database, Rails.root)
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_issue_detail_route import issue_detail_json
      sys.stdout.buffer.write(issue_detail_json(
          Path(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4]),
          int(sys.argv[5]), int(sys.argv[6]), sys.argv[7]
      ))
    PYTHON
    rendered, errors, status = Open3.capture3(
      {'TZ' => 'UTC'}, '/usr/bin/python3', '-c', script,
      Rails.root.join('tools').to_s, database,
      approval['X-Redmine-Python-Issue-Detail-Issue-ID'],
      approval['X-Redmine-Python-Issue-Detail-Project-ID'],
      approval['X-Redmine-Python-Issue-Detail-Anonymous-ID'],
      approval['X-Redmine-Python-Issue-Detail-Role-ID'],
      approval['X-Redmine-Python-Issue-Detail-Digest']
    )
    [rendered.b, errors, status]
  end

  def python_body_from_approval
    rendered, errors, status = python_process_from_approval
    assert status.success?, errors
    rendered
  end

  def assert_owned_parity(path = PATH)
    get path
    assert_response :ok
    rails_body = response.body.b
    assert_equal 'max-age=0, private, must-revalidate', response.headers['Cache-Control']
    assert_equal %(W/"#{Digest::SHA256.hexdigest(rails_body)[0, 32]}"), response.headers['ETag']

    get path, headers: owner_headers
    assert_response :no_content
    assert_equal 'approved', response.headers[OWNER_HEADER]
    assert_equal 'no-cache', response.headers['Cache-Control']
    assert_nil response.headers['ETag']
    assert_equal rails_body, python_body_from_approval
  end

  test 'anonymous public leaf issue has exact Python JSON' do
    require_sqlite_candidate
    with_candidate {assert_owned_parity}
  end

  test 'project-local category has exact Python JSON and rejects stale approval' do
    require_sqlite_candidate
    with_candidate do
      issue = Issue.find(8)
      category = IssueCategory.create!(project: issue.project, name: '分類 & <tag>')
      issue.update_column(:category_id, category.id)
      begin
        assert_owned_parity
        get PATH, headers: owner_headers
        assert_response :no_content
        approval = %w[
          X-Redmine-Python-Issue-Detail-Issue-ID X-Redmine-Python-Issue-Detail-Project-ID
          X-Redmine-Python-Issue-Detail-Anonymous-ID X-Redmine-Python-Issue-Detail-Role-ID
          X-Redmine-Python-Issue-Detail-Digest
        ].index_with {|name| response.headers[name]}

        category.update_column(:name, 'Changed')
        rendered, errors, status = python_process_from_approval(approval)
        assert_not status.success?
        assert_empty rendered
        assert_includes errors, 'Issue approval changed'

        category.update_column(:name, '分類 & <tag>')
        category.update_column(:project_id, 2)
        get PATH, headers: owner_headers
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
      ensure
        issue.update_column(:category_id, nil)
        category.destroy!
      end
    end
  end

  test 'resolved JSON gem matches a reviewed source and state profile' do
    spec = Gem.loaded_specs.fetch('json')
    defaults = {indent: '', space: '', space_before: '', object_nl: '', array_nl: '',
                allow_nan: false, ascii_only: false, max_nesting: 100, script_safe: false,
                strict: true, depth: 0, buffer_initial_length: 1024, sort_keys: false}
    case spec.version.to_s
    when '2.21.2'
      common_sha256 = '4517bbea2ec577573dae3b065171e9c2fb73c2b47952a0359c7ae13e8c9dafb1'
      state_sha256 = '4eb20f9738d4be3df512b1e7adfef44e6dc72c47167c340b2eb27d1a79ff679f'
    when '3.3.0'
      common_sha256 = 'f8567b712f3bfada3c3a49c5795c98f515a0b0e39f10d46f2982b469526df0de'
      state_sha256 = '103dae0b2e13aa9dd5e9985f83480c3db34522f4a6601b4ccc3b4108de0b4ec3'
      defaults[:rfc8785] = false
      defaults[:allow_duplicate_key] = false
    else
      flunk "Unreviewed JSON gem #{spec.version}"
    end

    assert_equal common_sha256, Digest::SHA256.file(File.join(spec.full_gem_path, 'lib/json/common.rb')).hexdigest
    assert_equal state_sha256,
                 Digest::SHA256.file(File.join(spec.full_gem_path, 'lib/json/ext/generator/state.rb')).hexdigest
    state = ActiveSupport.json_encoder.const_get(:CODER, false).instance_variable_get(:@state)
    assert_equal defaults, state.to_h.except(:as_json)
  end

  test 'Unicode text and dates preserve Rails JSON' do
    require_sqlite_candidate
    with_candidate do
      issue = Issue.find(8)
      saved = issue.attributes.slice('subject', 'description', 'start_date', 'due_date')
      begin
        issue.update_columns(subject: '海 & <tag> "', description: "日本語\u2028説明",
                             start_date: Date.new(2026, 1, 2), due_date: Date.new(2026, 2, 3))
        assert_owned_parity
      ensure
        issue.update_columns(saved)
      end
    end
  end

  test 'private issue and authorized API key stay on Rails' do
    require_sqlite_candidate
    with_candidate do
      issue = Issue.find(8)
      old = issue.is_private
      begin
        issue.update_column(:is_private, true)
        get PATH, headers: owner_headers
        assert_not_equal 204, response.status
        assert_nil response.headers[OWNER_HEADER]
      ensure
        issue.update_column(:is_private, old)
      end
      get PATH, headers: owner_headers.merge('X-Redmine-API-Key' => 'synthetic')
      assert_not_equal 204, response.status
      assert_nil response.headers[OWNER_HEADER]
    end
  end

  test 'query include conditional and identity headers retain Rails response' do
    require_sqlite_candidate
    with_candidate do
      {'If-None-Match' => '"old"', 'Forwarded' => 'for=synthetic',
       'Cookie' => 'sid=synthetic', 'X-Redmine-Nometa' => '1'}.each do |name, value|
        get PATH, headers: owner_headers.merge(name => value)
        assert_not_equal 204, response.status
        assert_nil response.headers[OWNER_HEADER]
      end
      get "#{PATH}?include=journals", headers: owner_headers
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]
    end
  end

  test 'non-nil estimate, optional association and custom fields retain Rails' do
    require_sqlite_candidate
    field = IssueCustomField.first&.attributes
    with_candidate do
      issue = Issue.find(8)
      begin
        issue.update_column(:estimated_hours, 0.5)
        get PATH, headers: owner_headers
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
      ensure
        issue.update_column(:estimated_hours, nil)
      end
      begin
        issue.update_column(:assigned_to_id, 2)
        get PATH, headers: owner_headers
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
      ensure
        issue.update_column(:assigned_to_id, nil)
      end
      if field
        begin
          CustomField.insert_all!([field])
          get PATH, headers: owner_headers
          assert_response :ok
          assert_nil response.headers[OWNER_HEADER]
        ensure
          IssueCustomField.where(id: field['id']).delete_all
        end
      end
    end
  end

  test 'project visibility and status changes retain Rails' do
    require_sqlite_candidate
    with_candidate do
      project = Project.find(1)
      original = project.attributes.slice('is_public', 'status')
      begin
        project.update_column(:is_public, false)
        get PATH, headers: owner_headers
        assert_not_equal 204, response.status
        assert_nil response.headers[OWNER_HEADER]

        project.update_column(:is_public, true)
        project.update_column(:status, Project::STATUS_CLOSED)
        get PATH, headers: owner_headers
        assert_not_equal 204, response.status
        assert_nil response.headers[OWNER_HEADER]
      ensure
        project.update_columns(original)
      end
    end
  end

  test 'parent and child issue changes retain Rails' do
    require_sqlite_candidate
    with_candidate do
      issue = Issue.find(8)
      other_issue = Issue.find(1)
      parent_id = issue.parent_id
      other_parent_id = other_issue.parent_id
      begin
        issue.update_column(:parent_id, other_issue.id)
        get PATH, headers: owner_headers
        assert_not_equal 204, response.status
        assert_nil response.headers[OWNER_HEADER]

        issue.update_column(:parent_id, parent_id)
        other_issue.update_column(:parent_id, issue.id)
        get PATH, headers: owner_headers
        assert_not_equal 204, response.status
        assert_nil response.headers[OWNER_HEADER]
      ensure
        issue.update_column(:parent_id, parent_id)
        other_issue.update_column(:parent_id, other_parent_id)
      end
    end
  end

  test 'role permission and project module changes retain Rails' do
    require_sqlite_candidate
    with_candidate do
      role = Role.anonymous
      begin
        role.add_permission!(:view_time_entries)
        get PATH, headers: owner_headers
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
      ensure
        role.remove_permission!(:view_time_entries)
      end
      role.permissions_all_trackers = {'view_issues' => '0'}
      role.save!
      get PATH, headers: owner_headers
      assert_not_equal 204, response.status
      role.permissions_all_trackers = {'view_issues' => '1'}
      role.save!
      module_row = EnabledModule.find_by!(project_id: 1, name: 'issue_tracking')
      module_row.delete
      get PATH, headers: owner_headers
      assert_not_equal 204, response.status
    ensure
      EnabledModule.create!(project_id: 1, name: 'issue_tracking') unless
        EnabledModule.exists?(project_id: 1, name: 'issue_tracking')
    end
  end

  test 'stale issue and author approvals reject Python and preserve current Rails data' do
    require_sqlite_candidate
    with_candidate do
      get PATH
      assert_response :ok
      get PATH, headers: owner_headers
      assert_response :no_content
      approval = %w[
        X-Redmine-Python-Issue-Detail-Issue-ID X-Redmine-Python-Issue-Detail-Project-ID
        X-Redmine-Python-Issue-Detail-Anonymous-ID X-Redmine-Python-Issue-Detail-Role-ID
        X-Redmine-Python-Issue-Detail-Digest
      ].index_with {|name| response.headers[name]}
      issue = Issue.find(8)
      author = issue.author
      old_subject = issue.subject
      old_firstname = author.firstname
      begin
        issue.update_column(:subject, 'Changed after approval')
        rendered, errors, status = python_process_from_approval(approval)
        assert_not status.success?
        assert_empty rendered
        assert_includes errors, 'Issue approval changed'
        get PATH
        assert_equal 'Changed after approval', response.parsed_body.fetch('issue').fetch('subject')

        issue.update_column(:subject, old_subject)
        author.update_column(:firstname, 'Changed author')
        rendered, errors, status = python_process_from_approval(approval)
        assert_not status.success?
        assert_empty rendered
        assert_includes errors, 'Issue approval changed'
        get PATH
        assert_includes response.parsed_body.fetch('issue').fetch('author').fetch('name'), 'Changed author'
      ensure
        issue.update_column(:subject, old_subject)
        author.update_column(:firstname, old_firstname)
      end
    end
  end

  test 'changed user display format retains ordinary Rails response' do
    require_sqlite_candidate
    with_candidate do
      with_settings(user_format: 'lastname_firstname') do
        get PATH, headers: owner_headers
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
      end
    end
  end

  test 'first anonymous user creation is observed as a write' do
    require_sqlite_candidate
    with_candidate do
      ActiveRecord::Base.transaction do
        AnonymousUser.unscoped.where(lastname: 'Anonymous').delete_all
        User.current = nil
        get PATH, headers: owner_headers
        assert_not_equal 204, response.status
        assert_nil response.headers[OWNER_HEADER]
        assert_equal true, @controller.instance_variable_get(:@python_issue_detail_sql_wrote)
        raise ActiveRecord::Rollback
      end
      User.current = nil
    end
  end

  test 'first anonymous role creation is observed as a write' do
    require_sqlite_candidate
    with_candidate do
      ActiveRecord::Base.transaction do
        Role.where(builtin: Role::BUILTIN_ANONYMOUS).delete_all
        User.current = nil
        get PATH, headers: owner_headers
        assert_not_equal 204, response.status
        assert_nil response.headers[OWNER_HEADER]
        assert_equal true, @controller.instance_variable_get(:@python_issue_detail_sql_wrote)
        raise ActiveRecord::Rollback
      end
      User.current = nil
    end
  end

  test 'author method override and loaded plugin retain Rails rendering' do
    require_sqlite_candidate
    with_candidate do
      User.any_instance.stubs(:name).returns('Synthetic author')
      get PATH, headers: owner_headers
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]
      assert_equal 'Synthetic author', response.parsed_body.fetch('issue').fetch('author').fetch('name')
      Redmine::Plugin.stubs(:registered_plugins).returns({synthetic: Object.new})
      get PATH, headers: owner_headers
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]
    end
  end

  test 'JSON builder override retains altered Rails rendering' do
    require_sqlite_candidate
    with_candidate do
      builder = Redmine::Views::Builders::Structure
      original = builder.instance_method(:method_missing)
      begin
        builder.send(:define_method, :method_missing) do |name, *args, &block|
          args[0] = 'Builder changed subject' if name == :subject
          original.bind_call(self, name, *args, &block)
        end
        get PATH, headers: owner_headers
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
        assert_equal 'Builder changed subject', response.parsed_body.fetch('issue').fetch('subject')
      ensure
        builder.send(:define_method, :method_missing, original)
      end
    end
  end

  test 'API include helper override retains altered Rails fields' do
    require_sqlite_candidate
    with_candidate do
      helper = ApplicationHelper
      original = helper.instance_method(:include_in_api_response?)
      begin
        helper.send(:define_method, :include_in_api_response?) do |name|
          name.to_s == 'attachments' || original.bind_call(self, name)
        end
        get PATH, headers: owner_headers
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
        assert response.parsed_body.fetch('issue').key?('attachments')
      ensure
        helper.send(:define_method, :include_in_api_response?, original)
      end
    end
  end

  test 'JSONP reader override retains altered Rails output' do
    require_sqlite_candidate
    with_candidate do
      builder = Redmine::Views::Builders::Json
      original = builder.instance_method(:jsonp)
      begin
        builder.send(:define_method, :jsonp) {'syntheticCallback'}
        get PATH, headers: owner_headers
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
        assert_equal 'application/javascript', response.media_type
        assert response.body.start_with?('syntheticCallback(')
      ensure
        builder.send(:define_method, :jsonp, original)
      end
    end
  end

  test 'changed JSON escape configuration retains Rails bytes' do
    require_sqlite_candidate
    with_candidate do
      issue = Issue.find(8)
      old_subject = issue.subject
      old_html = ActiveSupport.escape_html_entities_in_json
      old_js = ActiveSupport.escape_js_separators_in_json
      begin
        issue.update_column(:subject, '<owner>')
        ActiveSupport.escape_html_entities_in_json = false
        get PATH, headers: owner_headers
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
        assert_includes response.body, '<owner>'

        ActiveSupport.escape_html_entities_in_json = old_html
        issue.update_column(:subject, "line\u2028separator")
        ActiveSupport.escape_js_separators_in_json = false
        get PATH, headers: owner_headers
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
        assert_includes response.body, "line\u2028separator"
      ensure
        ActiveSupport.escape_html_entities_in_json = old_html
        ActiveSupport.escape_js_separators_in_json = old_js
        issue.update_column(:subject, old_subject)
      end
    end
  end

  test 'custom JSON encoder retains Rails' do
    require_sqlite_candidate
    with_candidate do
      encoder = ActiveSupport.json_encoder
      begin
        ActiveSupport.json_encoder = Class.new(encoder)
        get PATH, headers: owner_headers
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
      ensure
        ActiveSupport.json_encoder = encoder
      end
    end
  end

  test 'JSON source inspection failures retain Rails' do
    require_sqlite_candidate
    with_candidate do
      [IOError, TypeError].each do |error_class|
        original = Digest::SHA256.method(:file)
        begin
          Digest::SHA256.define_singleton_method(:file) do |path, *args|
            raise error_class, 'synthetic source inspection failure' if
              path.to_s.end_with?('/lib/active_support/json/encoding.rb')

            original.call(path, *args)
          end
          get PATH, headers: owner_headers
          assert_response :ok
          assert_nil response.headers[OWNER_HEADER]
        ensure
          Digest::SHA256.define_singleton_method(:file, original)
        end
      end
    end
  end

  test 'Rails view source inspection failures retain Rails' do
    require_sqlite_candidate
    with_candidate do
      [IOError, Errno::EACCES].each do |error_class|
        original = Digest::SHA256.method(:file)
        begin
          Digest::SHA256.define_singleton_method(:file) do |path, *args|
            raise error_class, 'synthetic view inspection failure' if
              path.to_s.end_with?('/app/views/issues/show.api.rsb')

            original.call(path, *args)
          end
          get PATH, headers: owner_headers
          assert_response :ok
          assert_nil response.headers[OWNER_HEADER]
        ensure
          Digest::SHA256.define_singleton_method(:file, original)
        end
      end
    end
  end

  test 'legacy Date JSON format retains Rails bytes' do
    require_sqlite_candidate
    with_candidate do
      issue = Issue.find(8)
      old_date = issue.start_date
      old_format = ActiveSupport.use_standard_json_time_format
      begin
        issue.update_column(:start_date, Date.new(2026, 1, 2))
        ActiveSupport.use_standard_json_time_format = false
        get PATH, headers: owner_headers
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
        assert_equal '2026/01/02', response.parsed_body.fetch('issue').fetch('start_date')
      ensure
        ActiveSupport.use_standard_json_time_format = old_format
        issue.update_column(:start_date, old_date)
      end
    end
  end

  test 'Hash JSON dispatch override retains altered Rails bytes' do
    require_sqlite_candidate
    with_candidate do
      original = Hash.instance_method(:to_json)
      begin
        Hash.send(:define_method, :to_json) do |options = nil|
          json = original.bind_call(self, options)
          key?(:issue) ? json.sub('"subject":', '"injected":"yes","subject":') : json
        end
        get PATH, headers: owner_headers
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
        assert_includes response.body, '"injected":"yes"'
      ensure
        Hash.send(:remove_method, :to_json)
      end
    end
  end

  test 'ActiveSupport JSON dispatch override retains altered Rails bytes' do
    require_sqlite_candidate
    with_candidate do
      original = ActiveSupport::JSON.method(:encode)
      begin
        ActiveSupport::JSON.define_singleton_method(:encode) do |value, options = nil|
          json = original.call(value, options)
          value.is_a?(Hash) && value.key?(:issue) ? json.sub('"subject":', '"injected":"yes","subject":') : json
        end
        get PATH, headers: owner_headers
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
        assert_includes response.body, '"injected":"yes"'
      ensure
        ActiveSupport::JSON.define_singleton_method(:encode, original)
      end
    end
  end

  test 'issue-shaped default encoder override retains altered Rails bytes' do
    require_sqlite_candidate
    with_candidate do
      encoder = ActiveSupport.json_encoder
      original = encoder.instance_method(:encode)
      begin
        encoder.send(:define_method, :encode) do |value|
          json = original.bind_call(self, value)
          if value.is_a?(Hash) && value[:issue].is_a?(Hash) && value[:issue].key?(:id)
            json.sub('"subject":', '"injected":"yes","subject":')
          else
            json
          end
        end
        get PATH, headers: owner_headers
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
        assert_includes response.body, '"injected":"yes"'
      ensure
        encoder.send(:define_method, :encode, original)
      end
    end
  end

  test 'mutated cached JSON encoder retains altered Rails bytes' do
    require_sqlite_candidate
    with_candidate do
      issue = Issue.find(8)
      old_subject = issue.subject
      cached = ActiveSupport::JSON::Encoding.instance_variable_get(:@encoder_without_options)
      old_escape = cached.instance_variable_get(:@escape)
      begin
        issue.update_column(:subject, '<cached>')
        cached.instance_variable_set(:@escape, false)
        get PATH, headers: owner_headers
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
        assert_includes response.body, '<cached>'
      ensure
        cached.instance_variable_set(:@escape, old_escape)
        issue.update_column(:subject, old_subject)
      end
    end
  end

  test 'issue-shaped cached encoder override retains altered Rails bytes' do
    require_sqlite_candidate
    with_candidate do
      cached = ActiveSupport::JSON::Encoding.instance_variable_get(:@encoder_without_options)
      original = cached.method(:encode)
      begin
        cached.define_singleton_method(:encode) do |value|
          json = original.call(value)
          if value.is_a?(Hash) && value[:issue].is_a?(Hash) && value[:issue].key?(:id)
            json.sub('"subject":', '"injected":"yes","subject":')
          else
            json
          end
        end
        get PATH, headers: owner_headers
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
        assert_includes response.body, '"injected":"yes"'
      ensure
        cached.singleton_class.send(:remove_method, :encode)
      end
    end
  end

  test 'issue-shaped JSON coder override retains altered Rails bytes' do
    require_sqlite_candidate
    with_candidate do
      coder = ActiveSupport.json_encoder.const_get(:CODER, false)
      original = coder.method(:dump)
      begin
        coder.define_singleton_method(:dump) do |value, *args|
          json = original.call(value, *args)
          if value.is_a?(Hash) && value[:issue].is_a?(Hash) && value[:issue].key?(:id)
            json.sub('"subject":', '"injected":"yes","subject":')
          else
            json
          end
        end
        get PATH, headers: owner_headers
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
        assert_includes response.body, '"injected":"yes"'
      ensure
        coder.singleton_class.send(:remove_method, :dump)
      end
    end
  end

  test 'nondefault JSON coder state retains Unicode Rails bytes' do
    require_sqlite_candidate
    with_candidate do
      issue = Issue.find(8)
      old_subject = issue.subject
      coder = ActiveSupport.json_encoder.const_get(:CODER, false)
      old_state = coder.instance_variable_get(:@state)
      begin
        issue.update_column(:subject, '日本語')
        coder.instance_variable_set(:@state, JSON::Ext::Generator::State.new(old_state.to_h.merge(ascii_only: true)).freeze)
        get PATH, headers: owner_headers
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
        assert_includes response.body, '\\u65e5\\u672c\\u8a9e'
      ensure
        coder.instance_variable_set(:@state, old_state)
        issue.update_column(:subject, old_subject)
      end
    end
  end

  test 'RFC 8785 JSON coder state retains ordinary Rails bytes' do
    skip 'RFC 8785 is available in JSON 3.3.0' unless Gem.loaded_specs['json']&.version.to_s == '3.3.0'

    require_sqlite_candidate
    with_candidate do
      get PATH
      assert_response :ok
      ordinary_body = response.body.b
      coder = ActiveSupport.json_encoder.const_get(:CODER, false)
      old_state = coder.instance_variable_get(:@state)
      begin
        coder.instance_variable_set(:@state, JSON::Ext::Generator::State.new(old_state.to_h.merge(rfc8785: true)).freeze)
        get PATH, headers: owner_headers
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
        assert_not_equal ordinary_body, response.body.b
      ensure
        coder.instance_variable_set(:@state, old_state)
      end
    end
  end

  test 'anonymous group project override retains Rails' do
    require_sqlite_candidate
    with_candidate do
      membership = Member.create!(project_id: 1, principal: GroupAnonymous.first, roles: [Role.find(1)])
      begin
        User.current = nil
        get PATH
        assert_response :ok
        get PATH, headers: owner_headers
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
        assert_equal false, @controller.instance_variable_get(:@python_issue_detail_sql_wrote)
      ensure
        membership.destroy!
        User.current = nil
      end
    end
  end

  test 'duplicate anonymous principal retains Rails' do
    require_sqlite_candidate
    with_candidate do
      attributes = AnonymousUser.first.attributes.except('id')
      attributes['login'] = 'duplicate-anonymous-for-owner-test'
      AnonymousUser.insert_all!([attributes])
      begin
        User.current = nil
        get PATH
        assert_response :ok
        get PATH, headers: owner_headers
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
        assert_equal false, @controller.instance_variable_get(:@python_issue_detail_sql_wrote)
      ensure
        AnonymousUser.where(login: attributes['login']).delete_all
        User.current = nil
      end
    end
  end

  test 'role row drift after authorization retains Rails' do
    require_sqlite_candidate
    with_candidate do
      get PATH
      assert_response :ok
      connection = Role.connection
      original = connection.method(:select_one)
      altered = false
      begin
        connection.define_singleton_method(:select_one) do |*args, **kwargs|
          row = original.call(*args, **kwargs)
          if args.first.to_s.start_with?('SELECT permissions, settings FROM roles WHERE id =')
            altered = true
            row.merge('permissions' => "--- []\n")
          else
            row
          end
        end
        get PATH, headers: owner_headers
        assert altered
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
        assert_equal false, @controller.instance_variable_get(:@python_issue_detail_sql_wrote)
      ensure
        connection.singleton_class.send(:remove_method, :select_one)
      end
    end
  end

  test 'SQL write during issue lookup rejects ownership' do
    require_sqlite_candidate
    with_candidate do
      triggered = false
      subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
        next if triggered || !payload[:sql].to_s.match?(/\ASELECT\b/i) ||
                !payload[:sql].to_s.include?('issues')

        triggered = true
        Issue.where(id: 8).update_all('updated_on = updated_on')
      end
      begin
        get PATH, headers: owner_headers
        assert triggered
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
      ensure
        ActiveSupport::Notifications.unsubscribe(subscriber)
      end
    end
  end

  test 'non SQLite adapters stay on Rails' do
    skip 'SQLite ownership approval is tested separately' if ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    get PATH, headers: owner_headers
    assert_response :ok
    assert_nil response.headers[OWNER_HEADER]
  end
end
