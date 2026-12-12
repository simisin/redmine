# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'
require 'pathname'

class Redmine::ApiTest::PythonTimeEntryDetailRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false
  OWNER_HEADER = 'X-Redmine-Python-Time-Entry-Detail-Preflight'
  OWNER_TOKEN = 'synthetic-time-entry-detail-token-for-tests'

  def setup
    Setting.stubs(:rest_api_enabled=)
    Setting.stubs(:rest_api_enabled?).returns(true)
    Setting.stubs(:user_format).returns(:firstname_lastname)
    super
  end

  test 'ordinary detail JSON matches independent Python bytes' do
    require_sqlite_candidate
    with_rest_api_setting do
      with_entry do |entry|
        assert_python_match(entry)
        entry.update_columns(:issue_id => nil, :hours => 23.0 / 60, :comments => nil)
        assert_python_match(entry.reload)
        entry.update_columns(:comments => "日本語 & <>\u2028")
        assert_python_match(entry.reload)
      end
    end
  end

  test 'preflight requires canonical authorized plugin free entry' do
    require_sqlite_candidate
    with_rest_api_setting do
      with_entry do |entry|
        with_owner_token do
          with_empty_plugin_registry do
            headers = credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
            get "/time_entries/#{entry.id}.json", :headers => headers
            assert_response :no_content
            assert_equal 'approved', response.headers[OWNER_HEADER]
            assert_equal entry.id.to_s, response.headers['X-Redmine-Python-Time-Entry-Detail-Entry-ID']
            assert_match(/\A[0-9a-f]{64}\z/, response.headers['X-Redmine-Python-Time-Entry-Detail-Digest'])

            get "/time_entries/#{entry.id}.json", :headers => credentials('jsmith').merge(OWNER_HEADER => OWNER_TOKEN)
            assert_nil response.headers[OWNER_HEADER]
            get "/time_entries/#{entry.id}.json", :headers => {OWNER_HEADER => OWNER_TOKEN}
            assert_nil response.headers[OWNER_HEADER]
            get '/time_entries/999999.json', :headers => headers
            assert_response :not_found

            ["/time_entries/0#{entry.id}.json", "/time_entries/#{entry.id}.json?include=issue",
             "/time_entries/#{entry.id}.json?unused=1"].each do |path|
              get path, :headers => headers
              assert_nil response.headers[OWNER_HEADER]
            end
            get "/time_entries/#{entry.id}.xml", :headers => headers
            assert_nil response.headers[OWNER_HEADER]
            post "/time_entries/#{entry.id}.json", :headers => headers
            assert_nil response.headers[OWNER_HEADER]
            get "/time_entries/#{entry.id}.json", :headers => headers.merge('Range' => 'bytes=0-1')
            assert_nil response.headers[OWNER_HEADER]
            get "/time_entries/#{entry.id}.json", :headers => headers.merge('X-Redmine-Nometa' => '1')
            assert_nil response.headers[OWNER_HEADER]
            [0, 7].each do |position|
              body = StringIO.new('payload')
              body.seek(position)
              get "/time_entries/#{entry.id}.json", :headers => headers,
                  :env => {'rack.input' => body, 'CONTENT_LENGTH' => '0'}
              assert_nil response.headers[OWNER_HEADER]
              assert_equal position, body.pos
            end
            reader, writer = IO.pipe
            writer.close
            begin
              get "/time_entries/#{entry.id}.json", :headers => headers,
                  :env => {'rack.input' => reader, 'CONTENT_LENGTH' => '0'}
              assert_response :success
              assert_equal entry.id, response.parsed_body.fetch('time_entry').fetch('id')
              assert_nil response.headers[OWNER_HEADER]
            ensure
              reader.close
            end

            TimeEntryCustomField.stubs(:exists?).returns(true)
            get "/time_entries/#{entry.id}.json", :headers => headers
            assert_nil response.headers[OWNER_HEADER]
            TimeEntryCustomField.unstub(:exists?)
            CustomValue.insert_all!([{:customized_type => 'TimeEntry', :customized_id => entry.id,
                                      :custom_field_id => 10, :value => 'x'}])
            get "/time_entries/#{entry.id}.json", :headers => headers
            assert_nil response.headers[OWNER_HEADER]
            CustomValue.where(:customized_type => 'TimeEntry', :customized_id => entry.id).delete_all

            Setting.stubs(:user_format).returns(:lastname_firstname)
            get "/time_entries/#{entry.id}.json", :headers => headers
            assert_nil response.headers[OWNER_HEADER]
            Setting.stubs(:user_format).returns(:firstname_lastname)

            project = Project.find(1)
            status = project.status
            begin
              project.update_columns(:status => Project::STATUS_CLOSED)
              get "/time_entries/#{entry.id}.json", :headers => headers
              assert_nil response.headers[OWNER_HEADER]
            ensure
              project.update_columns(:status => status)
            end

            Redmine::PluginLoader.stubs(:directories).returns([Rails.root.join('plugins', 'synthetic')])
            get "/time_entries/#{entry.id}.json", :headers => headers
            assert_nil response.headers[OWNER_HEADER]
          end
          Redmine::Plugin.stubs(:registered_plugins).returns({:synthetic => Object.new})
          get "/time_entries/#{entry.id}.json", :headers => credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
          assert_nil response.headers[OWNER_HEADER]
        end
      end
    end
  end

  test 'non SQLite adapters retain the ordinary Rails response' do
    require_sqlite_candidate
    with_rest_api_setting do
      with_entry do |entry|
        with_owner_token do
          with_empty_plugin_registry do
            %w[PostgreSQL Mysql2 Trilogy].each do |adapter|
              ActiveRecord::Base.connection.stubs(:adapter_name).returns(adapter)
              get "/time_entries/#{entry.id}.json",
                  :headers => credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
              assert_response :success
              assert_nil response.headers[OWNER_HEADER]
            end
          end
        end
      end
    end
  end

  private

  def require_sqlite_candidate
    skip 'The Python time-entry detail owner supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    skip 'The Python time-entry detail owner requires UTC' unless ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero?
  end

  def with_owner_token
    previous = [ENV['REDMINE_PYTHON_FRONT_TIME_ENTRY_DETAIL_OWNER'],
                ENV['REDMINE_PYTHON_FRONT_TIME_ENTRY_DETAIL_OWNER_TOKEN']]
    ENV['REDMINE_PYTHON_FRONT_TIME_ENTRY_DETAIL_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_TIME_ENTRY_DETAIL_OWNER_TOKEN'] = OWNER_TOKEN
    yield
  ensure
    ENV['REDMINE_PYTHON_FRONT_TIME_ENTRY_DETAIL_OWNER'] = previous&.[](0)
    ENV['REDMINE_PYTHON_FRONT_TIME_ENTRY_DETAIL_OWNER_TOKEN'] = previous&.[](1)
  end

  def with_empty_plugin_registry
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    Redmine::PluginLoader.stubs(:directories).returns([])
    yield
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

  def with_entry
    fields = TimeEntryCustomField.all.map(&:attributes)
    TimeEntryCustomField.delete_all
    entry = TimeEntry.create!(:project => Project.find(1), :issue => Issue.find(1),
                              :user => User.find_by_login('jsmith'), :author => User.find_by_login('admin'),
                              :activity => TimeEntryActivity.find(9), :hours => 7.65,
                              :spent_on => Date.new(2026, 12, 11), :comments => 'Initial')
    entry.update_columns(:created_on => Time.utc(2026, 12, 11),
                         :updated_on => Time.utc(2026, 12, 11, 1))
    yield entry.reload
  ensure
    if entry
      CustomValue.where(:customized_type => 'TimeEntry', :customized_id => entry.id).delete_all
      TimeEntry.where(:id => entry.id).delete_all
    end
    CustomField.insert_all!(fields) if fields.present?
  end

  def assert_python_match(entry)
    with_owner_token do
      with_empty_plugin_registry do
        headers = credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
        get "/time_entries/#{entry.id}.json", :headers => headers
        assert_response :no_content
        digest = response.headers.fetch('X-Redmine-Python-Time-Entry-Detail-Digest')
        get "/time_entries/#{entry.id}.json", :headers => credentials('admin')
        assert_response :success
        assert_equal 'application/json', response.media_type
        assert_equal 'application/json; charset=utf-8', response.headers['Content-Type']
        database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
        database = Rails.root.join(database) unless database.absolute?
        script = <<~PYTHON
          import sys
          from pathlib import Path
          sys.path.insert(0, sys.argv[1])
          from python_time_entry_detail_route import time_entry_detail_json
          sys.stdout.buffer.write(time_entry_detail_json(
              Path(sys.argv[2]), int(sys.argv[3]), expected_project_id=int(sys.argv[4]),
              expected_admin_id=int(sys.argv[5]), expected_digest=sys.argv[6]))
        PYTHON
        environment = {
          'PATH' => ENV.fetch('PATH', '/usr/bin:/bin'), 'PYTHONUTF8' => '1',
          'PYTHONDONTWRITEBYTECODE' => '1', 'TZ' => 'UTC'
        }
        candidate, error, status = Open3.capture3(
          environment, 'python3', '-c', script, Rails.root.join('tools').to_s,
          database.to_s, entry.id.to_s, entry.project_id.to_s,
          User.find_by_login('admin').id.to_s, digest,
          :chdir => Rails.root.to_s, :unsetenv_others => true
        )
        assert status.success?, "Python time-entry detail failed (exit #{status.exitstatus}): #{error.lines.last}"
        assert_equal response.body, candidate, 'Python time-entry detail differs from Rails bytes'
      end
    end
  end
end
