# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'
require 'pathname'
require 'securerandom'

class Redmine::ApiTest::PythonMembershipsIndexRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false
  OWNER_HEADER = 'X-Redmine-Python-Memberships-Index-Preflight'
  OWNER_TOKEN = 'synthetic-memberships-index-token-for-tests'

  def setup
    Setting.stubs(:rest_api_enabled=)
    Setting.stubs(:rest_api_enabled?).returns(true)
    Setting.stubs(:user_format).returns(:firstname_lastname)
    super
  end

  test 'default first page matches independent Python bytes for zero one 25 and 26 members' do
    require_sqlite_candidate
    with_rest_api_setting do
      [0, 1, 25, 26].each do |count|
        with_ordinary_members(count) do |project|
          assert_python_match(project, count)
        end
      end
    end
  end

  test 'preflight requires canonical authorized plugin free default page' do
    require_sqlite_candidate
    with_rest_api_setting do
      with_ordinary_members(1) do |project|
        path = "/projects/#{project.id}/memberships.json"
        with_owner_token do
          with_empty_plugin_registry do
            headers = credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
            get path, :headers => headers
            assert_response :no_content
            assert_equal 'approved', response.headers[OWNER_HEADER]
            assert_equal project.id.to_s, response.headers['X-Redmine-Python-Memberships-Index-Project-ID']
            assert_match(/\A[0-9a-f]{64}\z/, response.headers['X-Redmine-Python-Memberships-Index-Digest'])

            get path, :headers => credentials('jsmith').merge(OWNER_HEADER => OWNER_TOKEN)
            assert_nil response.headers[OWNER_HEADER]
            get path, :headers => {OWNER_HEADER => OWNER_TOKEN}
            assert_nil response.headers[OWNER_HEADER]

            ["/projects/0#{project.id}/memberships.json", "#{path}?limit=1",
             "#{path}?offset=1", "#{path}?page=2", "#{path}?nometa=1"].each do |excluded|
              get excluded, :headers => headers
              assert_nil response.headers[OWNER_HEADER]
            end
            get "/projects/#{project.identifier}/memberships.json", :headers => headers
            assert_nil response.headers[OWNER_HEADER]
            get "/projects/#{project.id}/memberships.xml", :headers => headers
            assert_nil response.headers[OWNER_HEADER]
            post path, :headers => headers
            assert_nil response.headers[OWNER_HEADER]
            get path, :headers => headers.merge('If-None-Match' => '"old"')
            assert_nil response.headers[OWNER_HEADER]
            get path, :headers => headers.merge('Range' => 'bytes=0-1')
            assert_nil response.headers[OWNER_HEADER]
            get path, :headers => headers.merge('X-Redmine-Nometa' => '1')
            assert_nil response.headers[OWNER_HEADER]

            [0, 7].each do |position|
              body = StringIO.new('payload')
              body.seek(position)
              get path, :headers => headers,
                  :env => {'rack.input' => body, 'CONTENT_LENGTH' => '0'}
              assert_nil response.headers[OWNER_HEADER]
              assert_equal position, body.pos
            end
            reader, writer = IO.pipe
            writer.close
            begin
              get path, :headers => headers,
                  :env => {'rack.input' => reader, 'CONTENT_LENGTH' => '0'}
              assert_response :success
              assert_equal 1, response.parsed_body.fetch('memberships').length
              assert_nil response.headers[OWNER_HEADER]
            ensure
              reader.close
            end

            Setting.stubs(:user_format).returns(:lastname_firstname)
            get path, :headers => headers
            assert_nil response.headers[OWNER_HEADER]
            Setting.stubs(:user_format).returns(:firstname_lastname)

            old_status, old_public = project.status, project.is_public
            begin
              project.update_columns(:status => Project::STATUS_CLOSED)
              get path, :headers => headers
              assert_nil response.headers[OWNER_HEADER]
              project.update_columns(:status => old_status, :is_public => false)
              get path, :headers => headers
              assert_nil response.headers[OWNER_HEADER]
            ensure
              project.update_columns(:status => old_status, :is_public => old_public)
            end

            Redmine::PluginLoader.stubs(:directories).returns([Rails.root.join('plugins', 'synthetic')])
            get path, :headers => headers
            assert_nil response.headers[OWNER_HEADER]
          end
          Redmine::Plugin.stubs(:registered_plugins).returns({:synthetic => Object.new})
          get path, :headers => credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
          assert_nil response.headers[OWNER_HEADER]
        end
      end
    end
  end

  test 'unsupported member shapes and non SQLite adapters retain Rails' do
    require_sqlite_candidate
    with_rest_api_setting do
      with_owner_token do
        with_empty_plugin_registry do
          headers = credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
          get '/projects/1/memberships.json', :headers => headers
          assert_response :success
          assert_nil response.headers[OWNER_HEADER]

          project = Project.find(2)
          previous = project.is_public
          begin
            project.update_columns(:is_public => true)
            get '/projects/2/memberships.json', :headers => headers
            assert_response :success
            assert_nil response.headers[OWNER_HEADER]
          ensure
            project.update_columns(:is_public => previous)
          end

          %w[PostgreSQL Mysql2 Trilogy].each do |adapter|
            ActiveRecord::Base.connection.stubs(:adapter_name).returns(adapter)
            get '/projects/3/memberships.json', :headers => headers
            assert_response :success
            assert_nil response.headers[OWNER_HEADER]
          end
        end
      end
    end
  end

  test 'returned page role changes and locked users retain Rails' do
    require_sqlite_candidate
    with_rest_api_setting do
      with_ordinary_members(1) do |project|
        path = "/projects/#{project.id}/memberships.json"
        member = Member.where(:project_id => project.id).first
        member_role = member.member_roles.first
        user = member.principal
        with_owner_token do
          with_empty_plugin_registry do
            headers = credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
            old_status = user.status
            begin
              user.update_columns(:status => User::STATUS_LOCKED)
              get path, :headers => headers
              assert_response :success
              assert_nil response.headers[OWNER_HEADER]
            ensure
              user.update_columns(:status => old_status)
            end

            old_inherited_from = member_role.inherited_from
            begin
              member_role.update_columns(:inherited_from => 999)
              get path, :headers => headers
              assert_response :success
              assert_nil response.headers[OWNER_HEADER]
            ensure
              member_role.update_columns(:inherited_from => old_inherited_from)
            end

            second_role = nil
            begin
              second_role = MemberRole.create!(:member => member, :role => Role.find(1))
              get path, :headers => headers
              assert_response :success
              assert_nil response.headers[OWNER_HEADER]
            ensure
              MemberRole.where(:id => second_role&.id).delete_all if second_role
            end
          end
        end
      end
    end
  end

  private

  def require_sqlite_candidate
    skip 'The Python membership index owner supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    skip 'The Python membership index owner requires UTC' unless ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero?
  end

  def with_owner_token
    previous = [ENV['REDMINE_PYTHON_FRONT_MEMBERSHIPS_INDEX_OWNER'],
                ENV['REDMINE_PYTHON_FRONT_MEMBERSHIPS_INDEX_OWNER_TOKEN']]
    ENV['REDMINE_PYTHON_FRONT_MEMBERSHIPS_INDEX_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_MEMBERSHIPS_INDEX_OWNER_TOKEN'] = OWNER_TOKEN
    yield
  ensure
    ENV['REDMINE_PYTHON_FRONT_MEMBERSHIPS_INDEX_OWNER'] = previous&.[](0)
    ENV['REDMINE_PYTHON_FRONT_MEMBERSHIPS_INDEX_OWNER_TOKEN'] = previous&.[](1)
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

  def with_ordinary_members(count)
    project = Project.find(3)
    assert_equal 0, Member.where(:project_id => project.id).count
    user_ids = []
    member_ids = []
    begin
      count.times do |index|
        suffix = SecureRandom.hex(6)
        user = User.create!(
          :login => "python-index-#{suffix}", :firstname => (index.zero? ? '日本語 & <>' : 'First'),
          :lastname => (index.zero? ? "Tester\u2028" : 'Tester'),
          :mail => "python-index-#{suffix}@example.test", :password => 'test-password-123'
        )
        user_ids << user.id
        member = Member.create!(:project => project, :principal => user, :role_ids => [2])
        member_ids << member.id
      end
      yield project
    ensure
      MemberRole.where(:member_id => member_ids).delete_all
      Member.where(:id => member_ids).delete_all
      User.where(:id => user_ids).delete_all
    end
  end

  def assert_python_match(project, count)
    with_owner_token do
      with_empty_plugin_registry do
        path = "/projects/#{project.id}/memberships.json"
        get path, :headers => credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
        assert_response :no_content
        digest = response.headers.fetch('X-Redmine-Python-Memberships-Index-Digest')
        get path, :headers => credentials('admin')
        assert_response :success
        assert_equal 'application/json; charset=utf-8', response.headers['Content-Type']
        parsed = response.parsed_body
        assert_equal count, parsed.fetch('total_count')
        assert_equal 0, parsed.fetch('offset')
        assert_equal 25, parsed.fetch('limit')
        assert_equal [count, 25].min, parsed.fetch('memberships').length
        ids = parsed.fetch('memberships').map {|member| member.fetch('id')}
        assert_equal ids.sort, ids

        database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
        database = Rails.root.join(database) unless database.absolute?
        script = <<~PYTHON
          import sys
          from pathlib import Path
          sys.path.insert(0, sys.argv[1])
          from python_memberships_index_route import memberships_index_json
          sys.stdout.buffer.write(memberships_index_json(
              Path(sys.argv[2]), int(sys.argv[3]), expected_admin_id=int(sys.argv[4]),
              expected_digest=sys.argv[5]))
        PYTHON
        environment = {
          'PATH' => ENV.fetch('PATH', '/usr/bin:/bin'), 'PYTHONUTF8' => '1',
          'PYTHONDONTWRITEBYTECODE' => '1', 'TZ' => 'UTC'
        }
        candidate, error, status = Open3.capture3(
          environment, 'python3', '-c', script, Rails.root.join('tools').to_s,
          database.to_s, project.id.to_s, User.find_by_login('admin').id.to_s, digest,
          :chdir => Rails.root.to_s, :unsetenv_others => true
        )
        assert status.success?, "Python membership index failed (exit #{status.exitstatus}): #{error.lines.last}"
        assert_equal response.body, candidate, 'Python membership index differs from Rails bytes'
      end
    end
  end
end
