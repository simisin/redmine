# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'
require 'tmpdir'
require 'fileutils'

class Redmine::ApiTest::PythonIssueRelationsIndexXmlRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  OWNER_HEADER = 'X-Redmine-Python-Issue-Relations-Index-Xml-Preflight'
  OWNER_TOKEN = 'synthetic-issue-relations-index-xml-token-2026'
  PUBLIC_HOST = 'redmine.example.test'
  EXPECTED_HOOK_CLASSES = [Redmine::Hook::ViewListener,
                           Redmine::PluginCompatibility::MegaCalendarIssueGuard::HeadHook].freeze

  def setup
    super
    keys = %w[REDMINE_PYTHON_FRONT_ISSUE_RELATIONS_INDEX_XML_OWNER
              REDMINE_PYTHON_FRONT_ISSUE_RELATIONS_INDEX_XML_OWNER_TOKEN
              REDMINE_PYTHON_FRONT_ISSUE_RELATIONS_INDEX_XML_PUBLIC_HOST TZ]
    @saved_env = keys.index_with {|key| ENV[key]}
    ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATIONS_INDEX_XML_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATIONS_INDEX_XML_OWNER_TOKEN'] = OWNER_TOKEN
    ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATIONS_INDEX_XML_PUBLIC_HOST'] = PUBLIC_HOST
    ENV['TZ'] = 'UTC'
    if ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
      database = File.expand_path(ActiveRecord::Base.connection_db_config.database, Rails.root)
      @sqlite_keeper = SQLite3::Database.new(database)
      @sqlite_keeper.execute('PRAGMA journal_mode')
    end
    User.current = nil
    Redmine::PluginLoader.stubs(:directories).returns([])
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    @hook_classes = Redmine::Hook.listeners.map(&:class)
    Redmine::Hook.clear_listeners
    EXPECTED_HOOK_CLASSES.each {|klass| Redmine::Hook.add_listener(klass)}
    @admin = User.find(1)
    @api_key = SecureRandom.hex(20)
    @token_id = Token.maximum(:id).to_i + 1_100_000
    # The Rails test clock is frozen at suite startup; the Python child uses wall time.
    token_time = Time.at(Process.clock_gettime(Process::CLOCK_REALTIME)).utc
    Token.insert_all!([{id: @token_id, user_id: @admin.id, action: 'api',
                        value: @api_key, created_on: token_time,
                        updated_on: token_time}])
    @first_id = IssueRelation.maximum(:id).to_i + 1_100_000
    IssueRelation.insert_all!([
                                {id: @first_id, issue_from_id: 1, issue_to_id: 2,
                                 relation_type: 'blocks', delay: nil},
                                {id: @first_id + 1, issue_from_id: 3, issue_to_id: 1,
                                 relation_type: 'relates', delay: 2}
                              ])
  end

  def teardown
    IssueRelation.where(:id => @extra_ids).delete_all if @extra_ids
    Issue.where(:id => @extra_issue_ids).delete_all if @extra_issue_ids
    IssueRelation.where(:id => [@first_id, @first_id + 1]).delete_all if @first_id
    Token.where(:id => @token_id).delete_all if @token_id
    Redmine::Hook.clear_listeners
    @hook_classes&.each {|klass| Redmine::Hook.add_listener(klass)}
    @saved_env&.each {|key, value| value.nil? ? ENV.delete(key) : ENV[key] = value}
    @sqlite_keeper&.close
    User.current = nil
    super
  end

  def rack_request(path = '/issues/1/relations.xml', marked: true, extra_headers: {})
    User.current = nil
    env = Rack::MockRequest.env_for("https://#{PUBLIC_HOST}#{path}", :method => 'GET')
    env.delete('HTTP_COOKIE')
    headers = {
      'Accept-Encoding' => 'identity', 'Host' => PUBLIC_HOST,
      'X-Redmine-API-Key' => @api_key,
      'X-Forwarded-For' => '127.0.0.1', 'X-Forwarded-Host' => PUBLIC_HOST,
      'X-Forwarded-Port' => '443', 'X-Forwarded-Proto' => 'https'
    }
    headers[OWNER_HEADER] = OWNER_TOKEN if marked
    headers.merge!(extra_headers)
    headers.each do |name, value|
      if name == 'Content-Length'
        env['CONTENT_LENGTH'] = value
      elsif name != 'Host'
        env["HTTP_#{name.upcase.tr('-', '_')}"] = value
      end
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

  def python_body_from_approval(headers)
    database = File.expand_path(ActiveRecord::Base.connection_db_config.database, Rails.root)
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_issue_relations_index_xml_route import issue_relations_index_xml
      sys.stdout.buffer.write(issue_relations_index_xml(
          Path(sys.argv[2]), issue_id=int(sys.argv[3]),
          project_id=int(sys.argv[4]), admin_id=int(sys.argv[5]),
          token_id=int(sys.argv[6]), api_key=sys.argv[7].encode('ascii'),
          expected_digest=sys.argv[8]))
    PYTHON
    rendered, _errors, status = Open3.capture3(
      {'TZ' => 'UTC'}, '/usr/bin/python3', '-I', '-S', '-c', script,
      Rails.root.join('tools').to_s, database,
      header(headers, 'X-Redmine-Python-Issue-Relations-Index-Xml-Issue-ID'),
      header(headers, 'X-Redmine-Python-Issue-Relations-Index-Xml-Project-ID'),
      header(headers, 'X-Redmine-Python-Issue-Relations-Index-Xml-Admin-ID'),
      header(headers, 'X-Redmine-Python-Issue-Relations-Index-Xml-Token-ID'),
      @api_key,
      header(headers, 'X-Redmine-Python-Issue-Relations-Index-Xml-Digest')
    )
    assert status.success?, 'Python relation XML renderer failed'
    rendered.b
  end

  test 'eligible relation index matches native XML bytes and order' do
    skip 'The relation XML owner supports SQLite only' unless
      ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    with_settings(:rest_api_enabled => '1') do
      native_status, native_headers, native = rack_request(marked: false)
      status, headers, body = rack_request
      assert ![native_headers.to_s, native, headers.to_s, body].any? {|part| part.include?(@api_key)},
             'API key leaked in relation XML response'
      assert_equal 200, native_status
      assert_equal 204, status
      assert_equal 'approved', header(headers, OWNER_HEADER)
      assert_equal 'private, no-store', header(headers, 'Cache-Control')
      assert_empty body
      rendered = python_body_from_approval(headers)
      assert !rendered.include?(@api_key), 'API key leaked in Python XML response'
      assert_equal native, rendered
    end
  end

  test 'unsupported request and plugin keep native Rails response' do
    with_settings(:rest_api_enabled => '1') do
      [{'X-Redmine-Switch-User' => 'admin'},
       {'Authorization' => 'Basic synthetic'},
       {'If-Schedule-Tag-Match' => 'synthetic'},
       {'Accept-Encoding' => 'gzip'},
       {'Content-Length' => '00'},
       {'Transfer-Encoding' => 'chunked'}].each do |extra|
        _status, headers, = rack_request(extra_headers: extra)
        assert_nil header(headers, OWNER_HEADER), "Unsupported header admitted: #{extra.keys.join(',')}"
      end
      Redmine::PluginLoader.stubs(:directories).returns(['synthetic-plugin'])
      _status, headers, = rack_request
      assert_nil header(headers, OWNER_HEADER)
    end
  end

  test 'missing SQLite WAL sidecar keeps the first request native' do
    skip 'The relation XML owner supports SQLite only' unless
      ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    with_settings(:rest_api_enabled => '1') do
      controller = IssueRelationsController.new
      Dir.mktmpdir('relation-index-xml-db-') do |directory|
        path = File.join(directory, 'missing-sidecar.sqlite3')
        database = SQLite3::Database.new(path)
        begin
          database.execute('PRAGMA journal_mode=WAL')
          FileUtils.rm_f("#{path}-shm")
          assert !File.exist?("#{path}-shm"), 'Synthetic SQLite SHM sidecar remains'
          assert_equal false, controller.send(:python_issue_relations_index_xml_database_ready?, path)
          config = Struct.new(:database).new(path)
          ActiveRecord::Base.stubs(:connection_db_config).returns(config)
          status, headers, = rack_request
          assert_equal 200, status
          assert_nil header(headers, OWNER_HEADER)
        ensure
          database.close
        end
      end
    end
  end

  test 'warm token, SQLite, public visibility and source guard are required' do
    with_settings(:rest_api_enabled => '1') do
      Token.where(:id => @token_id).update_all(:updated_on => nil)
      _status, headers, = rack_request
      assert_nil header(headers, OWNER_HEADER)
      Token.where(:id => @token_id).update_all(:updated_on => 61.seconds.ago)
      _status, headers, = rack_request
      assert_nil header(headers, OWNER_HEADER)
      Token.where(:id => @token_id).update_all(:updated_on => Time.now.utc)

      %w[PostgreSQL Mysql2 Trilogy].each do |adapter|
        ActiveRecord::Base.connection.stubs(:adapter_name).returns(adapter)
        status, headers, = rack_request
        assert_equal 200, status
        assert_nil header(headers, OWNER_HEADER)
      end
      ActiveRecord::Base.connection.unstub(:adapter_name)

      begin
        Issue.where(:id => 2).update_all(:is_private => true)
        status, headers, = rack_request
        assert_equal 200, status
        assert_nil header(headers, OWNER_HEADER)
      ensure
        Issue.where(:id => 2).update_all(:is_private => false)
      end
      Digest::SHA256.stubs(:file).returns(Struct.new(:hexdigest).new('0' * 64))
      status, headers, = rack_request
      assert_equal 200, status
      assert_nil header(headers, OWNER_HEADER)
    end
  end

  test 'exact 256 relation boundary is eligible and 257 stays native' do
    skip 'The relation XML owner supports SQLite only' unless
      ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    with_settings(:rest_api_enabled => '1') do
      @extra_ids = (1..254).map {|index| @first_id + 1 + index}
      first_issue_id = Issue.maximum(:id).to_i + 1_100_000
      @extra_issue_ids = (0..254).map {|index| first_issue_id + index}
      Issue.insert_all!(@extra_issue_ids.map do |identifier|
        {id: identifier, tracker_id: 1, project_id: 1,
         subject: 'Synthetic relation endpoint', status_id: 1,
         priority_id: 4, author_id: @admin.id,
         root_id: identifier, lft: 1, rgt: 2, is_private: false}
      end)
      IssueRelation.insert_all!(@extra_ids.zip(@extra_issue_ids).map do |identifier, endpoint_id|
        {id: identifier, issue_from_id: 1, issue_to_id: endpoint_id,
         relation_type: 'blocks', delay: nil}
      end)
      assert_equal 256, Issue.find(1).relations.size
      assert_equal 256, Issue.find(1).relations.count {|relation|
        relation.other_issue(Issue.find(1))&.visible?(@admin)
      }
      native_status, = rack_request(marked: false)
      assert_equal 200, native_status
      status, headers, = rack_request
      assert_equal 204, status
      assert_equal 'approved', header(headers, OWNER_HEADER)

      last = @extra_ids.last + 1
      @extra_ids << last
      IssueRelation.insert_all!([{id: last, issue_from_id: 1,
                                  issue_to_id: @extra_issue_ids.last,
                                  relation_type: 'blocks', delay: nil}])
      status, headers, = rack_request
      assert_equal 200, status
      assert_nil header(headers, OWNER_HEADER)
    end
  end

  test 'a project preference write after approval removes private marker' do
    skip 'The relation XML owner supports SQLite only' unless
      ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    with_settings(:rest_api_enabled => '1') do
      original = @admin.pref[:recently_used_project_ids]
      begin
        bookmarked = Redmine::ProjectJumpBox.new(@admin).bookmark?(Project.find(1))
        @admin.pref[:recently_used_project_ids] = bookmarked ? '1' : ''
        @admin.pref.save!
        before = User.find(1).pref[:recently_used_project_ids]
        status, headers, = rack_request
        after = User.find(1).pref[:recently_used_project_ids]
        assert_not_equal before, after
        assert_equal 204, status
        assert_nil header(headers, OWNER_HEADER)

        status, headers, = rack_request
        assert_equal 204, status
        assert_equal 'approved', header(headers, OWNER_HEADER)
      ensure
        @admin.pref[:recently_used_project_ids] = original
        @admin.pref.save!
      end
    end
  end

  test 'runtime index template override keeps Ruby ownership' do
    with_settings(:rest_api_enabled => '1') do
      original = IssueRelationsController.view_paths
      Dir.mktmpdir('relation-xml-view-') do |directory|
        FileUtils.mkdir_p(File.join(directory, 'issue_relations'))
        File.write(File.join(directory, 'issue_relations/index.api.rsb'), 'api.array :relations')
        begin
          IssueRelationsController.prepend_view_path(directory)
          status, headers, = rack_request
          assert_equal 200, status
          assert_nil header(headers, OWNER_HEADER)
        ensure
          IssueRelationsController.view_paths = original
        end
      end
    end
  end

  test 'runtime callback addition keeps Ruby ownership' do
    with_settings(:rest_api_enabled => '1') do
      callback = ->(_controller) {}
      IssueRelationsController.set_callback(:process_action, :before, callback)
      begin
        status, headers, = rack_request
        assert_equal 200, status
        assert_nil header(headers, OWNER_HEADER)
      ensure
        IssueRelationsController.skip_callback(:process_action, :before, callback)
      end
    end
  end
end
