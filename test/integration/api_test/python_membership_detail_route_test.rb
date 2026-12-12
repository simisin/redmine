# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'
require 'pathname'

class Redmine::ApiTest::PythonMembershipDetailRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false
  OWNER_HEADER = 'X-Redmine-Python-Membership-Detail-Preflight'
  OWNER_TOKEN = 'synthetic-membership-detail-token-for-tests'

  def setup
    Setting.stubs(:rest_api_enabled=)
    Setting.stubs(:rest_api_enabled?).returns(true)
    Setting.stubs(:user_format).returns(:firstname_lastname)
    super
  end

  test 'ordinary detail JSON matches independent Python bytes' do
    require_sqlite_candidate
    with_rest_api_setting do
      member = Member.find(2)
      assert_python_match(member)
      user = member.principal
      previous = [user.firstname, user.lastname]
      begin
        user.update_columns(:firstname => '日本語 & <>', :lastname => "Tester\u2028")
        assert_python_match(member.reload)
      ensure
        user.update_columns(:firstname => previous[0], :lastname => previous[1])
      end
    end
  end

  test 'preflight requires canonical authorized plugin free direct user membership' do
    require_sqlite_candidate
    with_rest_api_setting do
      member = Member.find(2)
      with_owner_token do
        with_empty_plugin_registry do
          headers = credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
          get "/memberships/#{member.id}.json", :headers => headers
          assert_response :no_content
          assert_equal 'approved', response.headers[OWNER_HEADER]
          assert_equal member.id.to_s, response.headers['X-Redmine-Python-Membership-Detail-Member-ID']
          assert_match(/\A[0-9a-f]{64}\z/, response.headers['X-Redmine-Python-Membership-Detail-Digest'])

          get "/memberships/#{member.id}.json", :headers => credentials('jsmith').merge(OWNER_HEADER => OWNER_TOKEN)
          assert_nil response.headers[OWNER_HEADER]
          get "/memberships/#{member.id}.json", :headers => {OWNER_HEADER => OWNER_TOKEN}
          assert_nil response.headers[OWNER_HEADER]
          get '/memberships/999999.json', :headers => headers
          assert_response :not_found

          ["/memberships/0#{member.id}.json", "/memberships/#{member.id}.json?include=roles",
           "/memberships/#{member.id}.json?unused=1"].each do |path|
            get path, :headers => headers
            assert_nil response.headers[OWNER_HEADER]
          end
          get "/memberships/#{member.id}.xml", :headers => headers
          assert_nil response.headers[OWNER_HEADER]
          get "/memberships/#{member.id}", :headers => headers
          assert_nil response.headers[OWNER_HEADER]
          post "/memberships/#{member.id}.json", :headers => headers
          assert_nil response.headers[OWNER_HEADER]
          get "/memberships/#{member.id}.json", :headers => headers.merge('If-None-Match' => '"old"')
          assert_nil response.headers[OWNER_HEADER]
          get "/memberships/#{member.id}.json", :headers => headers.merge('Range' => 'bytes=0-1')
          assert_nil response.headers[OWNER_HEADER]
          get "/memberships/#{member.id}.json", :headers => headers.merge('X-Redmine-Nometa' => '1')
          assert_nil response.headers[OWNER_HEADER]

          [0, 7].each do |position|
            body = StringIO.new('payload')
            body.seek(position)
            get "/memberships/#{member.id}.json", :headers => headers,
                :env => {'rack.input' => body, 'CONTENT_LENGTH' => '0'}
            assert_nil response.headers[OWNER_HEADER]
            assert_equal position, body.pos
          end
          reader, writer = IO.pipe
          writer.close
          begin
            get "/memberships/#{member.id}.json", :headers => headers,
                :env => {'rack.input' => reader, 'CONTENT_LENGTH' => '0'}
            assert_response :success
            assert_equal member.id, response.parsed_body.fetch('membership').fetch('id')
            assert_nil response.headers[OWNER_HEADER]
          ensure
            reader.close
          end

          [4, 6, 7, 9].each do |excluded_id|
            get "/memberships/#{excluded_id}.json", :headers => headers
            assert_nil response.headers[OWNER_HEADER]
          end
          Setting.stubs(:user_format).returns(:lastname_firstname)
          get "/memberships/#{member.id}.json", :headers => headers
          assert_nil response.headers[OWNER_HEADER]
          Setting.stubs(:user_format).returns(:firstname_lastname)

          project = member.project
          old_status, old_public = project.status, project.is_public
          begin
            project.update_columns(:status => Project::STATUS_CLOSED)
            get "/memberships/#{member.id}.json", :headers => headers
            assert_nil response.headers[OWNER_HEADER]
            project.update_columns(:status => old_status, :is_public => false)
            get "/memberships/#{member.id}.json", :headers => headers
            assert_nil response.headers[OWNER_HEADER]
          ensure
            project.update_columns(:status => old_status, :is_public => old_public)
          end

          Redmine::PluginLoader.stubs(:directories).returns([Rails.root.join('plugins', 'synthetic')])
          get "/memberships/#{member.id}.json", :headers => headers
          assert_nil response.headers[OWNER_HEADER]
        end
        Redmine::Plugin.stubs(:registered_plugins).returns({:synthetic => Object.new})
        get "/memberships/#{member.id}.json", :headers => credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
        assert_nil response.headers[OWNER_HEADER]
      end
    end
  end

  test 'non SQLite adapters retain the ordinary Rails response' do
    require_sqlite_candidate
    with_rest_api_setting do
      with_owner_token do
        with_empty_plugin_registry do
          %w[PostgreSQL Mysql2 Trilogy].each do |adapter|
            ActiveRecord::Base.connection.stubs(:adapter_name).returns(adapter)
            get '/memberships/2.json', :headers => credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
            assert_response :success
            assert_nil response.headers[OWNER_HEADER]
          end
        end
      end
    end
  end

  private

  def require_sqlite_candidate
    skip 'The Python membership detail owner supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    skip 'The Python membership detail owner requires UTC' unless ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero?
  end

  def with_owner_token
    previous = [ENV['REDMINE_PYTHON_FRONT_MEMBERSHIP_DETAIL_OWNER'],
                ENV['REDMINE_PYTHON_FRONT_MEMBERSHIP_DETAIL_OWNER_TOKEN']]
    ENV['REDMINE_PYTHON_FRONT_MEMBERSHIP_DETAIL_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_MEMBERSHIP_DETAIL_OWNER_TOKEN'] = OWNER_TOKEN
    yield
  ensure
    ENV['REDMINE_PYTHON_FRONT_MEMBERSHIP_DETAIL_OWNER'] = previous&.[](0)
    ENV['REDMINE_PYTHON_FRONT_MEMBERSHIP_DETAIL_OWNER_TOKEN'] = previous&.[](1)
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

  def assert_python_match(member)
    with_owner_token do
      with_empty_plugin_registry do
        get "/memberships/#{member.id}.json", :headers => credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
        assert_response :no_content
        digest = response.headers.fetch('X-Redmine-Python-Membership-Detail-Digest')
        get "/memberships/#{member.id}.json", :headers => credentials('admin')
        assert_response :success
        assert_equal 'application/json; charset=utf-8', response.headers['Content-Type']
        database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
        database = Rails.root.join(database) unless database.absolute?
        script = <<~PYTHON
          import sys
          from pathlib import Path
          sys.path.insert(0, sys.argv[1])
          from python_membership_detail_route import membership_detail_json
          sys.stdout.buffer.write(membership_detail_json(
              Path(sys.argv[2]), int(sys.argv[3]), expected_project_id=int(sys.argv[4]),
              expected_admin_id=int(sys.argv[5]), expected_digest=sys.argv[6]))
        PYTHON
        environment = {
          'PATH' => ENV.fetch('PATH', '/usr/bin:/bin'), 'PYTHONUTF8' => '1',
          'PYTHONDONTWRITEBYTECODE' => '1', 'TZ' => 'UTC'
        }
        candidate, error, status = Open3.capture3(
          environment, 'python3', '-c', script, Rails.root.join('tools').to_s,
          database.to_s, member.id.to_s, member.project_id.to_s,
          User.find_by_login('admin').id.to_s, digest,
          :chdir => Rails.root.to_s, :unsetenv_others => true
        )
        assert status.success?, "Python membership detail failed (exit #{status.exitstatus}): #{error.lines.last}"
        assert_equal response.body, candidate, 'Python membership detail differs from Rails bytes'
      end
    end
  end
end
