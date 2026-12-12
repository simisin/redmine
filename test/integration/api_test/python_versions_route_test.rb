# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'
require 'pathname'

class Redmine::ApiTest::PythonVersionsRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false
  OWNER_HEADER = 'X-Redmine-Python-Versions-Preflight'
  OWNER_TOKEN = 'synthetic-versions-owner-token-for-tests'

  def setup
    Setting.stubs(:rest_api_enabled=)
    Setting.stubs(:rest_api_enabled?).returns(true)
    super
  end

  test 'ordinary versions JSON matches committed Python snapshot bytes' do
    require_sqlite_candidate
    with_simple_sharing do
      with_rest_api_setting do
        get '/projects/ecookbook/versions.json', :headers => credentials('admin')
        assert_response :success
        assert_equal [1, 2, 3], response.parsed_body.fetch('versions').map {|version| version.fetch('id')}
        assert_python_versions_match(Project.find(1))

        version = Version.find(2)
        original = [version.name, version.description, version.effective_date, version.wiki_page_title]
        begin
          version.update_columns(:name => "Release 日本語 & <>\u2028",
                                 :description => nil, :effective_date => nil, :wiki_page_title => nil)
          get '/projects/ecookbook/versions.json', :headers => credentials('admin')
          assert_response :success
          assert_python_versions_match(Project.find(1))
        ensure
          version.update_columns(:name => original[0], :description => original[1],
                                 :effective_date => original[2], :wiki_page_title => original[3])
        end
      end
    end
  end

  test 'empty project versions JSON matches independent Python bytes' do
    require_sqlite_candidate
    with_simple_sharing do
      with_rest_api_setting do
        project = Project.create!(:name => 'Empty Milestones', :identifier => '1a',
                                  :is_public => true)
        project.enable_module!('issue_tracking')
        get '/projects/1a/versions.json', :headers => credentials('admin')
        assert_response :success
        assert_equal [], response.parsed_body.fetch('versions')
        assert_python_versions_match(project)
      ensure
        project&.destroy
      end
    end
  end

  test 'authorized admin preflight and plugin denial preserve Rails access' do
    require_sqlite_candidate
    with_simple_sharing do
      with_rest_api_setting do
        with_owner_token do
          Redmine::Plugin.stubs(:registered_plugins).returns({})
          Redmine::PluginLoader.stubs(:directories).returns([])
          headers = credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
          get '/projects/ecookbook/versions.json', :headers => headers
          assert_response :no_content
          assert_equal 'approved', response.headers[OWNER_HEADER]
          assert_equal '1', response.headers['X-Redmine-Python-Versions-Project-ID']
          assert_equal User.find_by_login('admin').id.to_s, response.headers['X-Redmine-Python-Versions-Admin-ID']
          assert_match(/\A[0-9a-f]{64}\z/, response.headers['X-Redmine-Python-Versions-Digest'])

          get '/projects/ecookbook/versions.json', :headers => credentials('jsmith').merge(OWNER_HEADER => OWNER_TOKEN)
          assert_not_equal 204, response.status
          get '/projects/ecookbook/versions.json', :headers => {OWNER_HEADER => OWNER_TOKEN}
          assert_not_equal 204, response.status
          get '/projects/999999/versions.json', :headers => headers
          assert_response :not_found

          Redmine::Plugin.stubs(:registered_plugins).returns({:synthetic => Object.new})
          get '/projects/ecookbook/versions.json', :headers => headers
          assert_response :success
          assert_nil response.headers[OWNER_HEADER]
          Redmine::Plugin.stubs(:registered_plugins).returns({})
          Redmine::PluginLoader.stubs(:directories).returns(['synthetic'])
          get '/projects/ecookbook/versions.json', :headers => headers
          assert_response :success
          assert_nil response.headers[OWNER_HEADER]
        end
      end
    end
  end

  test 'aliases unsupported headers body and nonascending Rails list fall back' do
    require_sqlite_candidate
    with_simple_sharing do
      with_rest_api_setting do
        with_owner_token do
          Redmine::Plugin.stubs(:registered_plugins).returns({})
          Redmine::PluginLoader.stubs(:directories).returns([])
          headers = credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
          ['/projects/1/versions.json', '/projects/ecookbook/versions.json?unused=1',
           '/projects/e%63ookbook/versions.json'].each do |path|
            get path, :headers => headers
            assert_not_equal 204, response.status
          end
          get '/projects/ecookbook/versions.json', :headers => headers.merge('If-None-Match' => '"old"')
          assert_not_equal 204, response.status
          get '/projects/ecookbook/versions.json', :headers => headers.merge('X-Redmine-Nometa' => '1')
          assert_not_equal 204, response.status
          [0, 7].each do |position|
            body = StringIO.new('payload')
            body.seek(position)
            get '/projects/ecookbook/versions.json', :headers => headers,
                :env => {'rack.input' => body, 'CONTENT_LENGTH' => '0'}
            assert_not_equal 204, response.status
            assert_equal position, body.pos
          end
          reader, writer = IO.pipe
          writer.close
          begin
            get '/projects/ecookbook/versions.json', :headers => headers,
                :env => {'rack.input' => reader, 'CONTENT_LENGTH' => '0'}
            assert_response :success
            assert_equal [1, 2, 3], response.parsed_body.fetch('versions').map {|version| version.fetch('id')}
            assert_nil response.headers[OWNER_HEADER]
          ensure
            reader.close
          end
          Project.any_instance.stubs(:shared_versions).returns(Version.where(:project_id => 1).order(:id => :desc))
          get '/projects/ecookbook/versions.json', :headers => headers
          assert_response :success
          assert_nil response.headers[OWNER_HEADER]
        end
      end
    end
  end

  test 'sharing custom fields and disabled REST remain Rails-owned' do
    require_sqlite_candidate
    with_rest_api_setting do
      with_owner_token do
        Redmine::Plugin.stubs(:registered_plugins).returns({})
        Redmine::PluginLoader.stubs(:directories).returns([])
        headers = credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
        get '/projects/ecookbook/versions.json', :headers => headers
        assert_response :success
        assert_nil response.headers[OWNER_HEADER]
        with_simple_sharing do
          VersionCustomField.stubs(:exists?).returns(true)
          get '/projects/ecookbook/versions.json', :headers => headers
          assert_response :success
          assert_nil response.headers[OWNER_HEADER]
          VersionCustomField.unstub(:exists?)
          Setting.stubs(:rest_api_enabled?).returns(false)
          get '/projects/ecookbook/versions.json', :headers => headers
          assert_not_equal 204, response.status
        end
      end
    end
  end

  test 'non-SQLite adapters keep ordinary Rails response' do
    skip 'SQLite owner can be approved here' if ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    with_owner_token do
      Redmine::Plugin.stubs(:registered_plugins).returns({})
      Redmine::PluginLoader.stubs(:directories).returns([])
      get '/projects/ecookbook/versions.json',
          :headers => credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
      assert_response :success
      assert_nil response.headers[OWNER_HEADER]
    end
  end

  test 'non-SQLite adapter names cannot authorize the Python owner' do
    require_sqlite_candidate
    with_simple_sharing do
      with_rest_api_setting do
        with_owner_token do
          Redmine::Plugin.stubs(:registered_plugins).returns({})
          Redmine::PluginLoader.stubs(:directories).returns([])
          headers = credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
          %w[PostgreSQL Mysql2 Trilogy].each do |adapter|
            ActiveRecord::Base.connection.stubs(:adapter_name).returns(adapter)
            get '/projects/ecookbook/versions.json', :headers => headers
            assert_response :success
            assert_nil response.headers[OWNER_HEADER]
          end
        end
      end
    end
  end

  private

  def require_sqlite_candidate
    skip 'The Python versions owner supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    skip 'The Python versions owner requires UTC' unless ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero?
  end

  def with_owner_token
    previous = [ENV['REDMINE_PYTHON_FRONT_VERSIONS_OWNER'],
                ENV['REDMINE_PYTHON_FRONT_VERSIONS_OWNER_TOKEN']]
    ENV['REDMINE_PYTHON_FRONT_VERSIONS_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_VERSIONS_OWNER_TOKEN'] = OWNER_TOKEN
    yield
  ensure
    ENV['REDMINE_PYTHON_FRONT_VERSIONS_OWNER'] = previous&.[](0)
    ENV['REDMINE_PYTHON_FRONT_VERSIONS_OWNER_TOKEN'] = previous&.[](1)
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

  def with_simple_sharing
    previous = Version.where.not(:sharing => 'none').pluck(:id, :sharing)
    Version.where(:id => previous.map(&:first)).update_all(:sharing => 'none')
    yield
  ensure
    previous&.each do |id, sharing|
      Version.where(:id => id).update_all(:sharing => sharing)
    end
  end

  def assert_python_versions_match(project)
    versions = project.shared_versions.to_a
    assert_equal versions.map(&:id).sort, versions.map(&:id)
    admin = User.find_by_login('admin')
    module_id = project.enabled_module('issue_tracking').id
    values = [project.id, project.identifier, project.name, project.status,
              module_id, admin.id, versions.length]
    versions.each do |version|
      values.push(version.id, project.id, version.name, version.description,
                  version.status, version.effective_date&.iso8601,
                  version.sharing, version.wiki_page_title,
                  version.created_on&.utc&.iso8601, version.updated_on&.utc&.iso8601)
    end
    digest = Digest::SHA256.hexdigest(values.map do |value|
      case value
      when nil then 'N'.b
      when Integer then "I#{value}:".b
      when String
        encoded = value.encode(Encoding::UTF_8).b
        "S#{encoded.bytesize}:".b + encoded
      end
    end.join)
    database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
    database = Rails.root.join(database) unless database.absolute?
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_versions_route import versions_json
      sys.stdout.buffer.write(versions_json(
          Path(sys.argv[2]), sys.argv[3], expected_project_id=int(sys.argv[4]),
          expected_admin_id=int(sys.argv[5]), expected_digest=sys.argv[6]))
    PYTHON
    environment = {
      'PATH' => ENV.fetch('PATH', '/usr/bin:/bin'), 'PYTHONUTF8' => '1',
      'PYTHONDONTWRITEBYTECODE' => '1', 'TZ' => 'UTC'
    }
    candidate, error, status = Open3.capture3(
      environment, 'python3', '-c', script, Rails.root.join('tools').to_s,
      database.to_s, project.identifier, project.id.to_s, admin.id.to_s, digest,
      :chdir => Rails.root.to_s, :unsetenv_others => true
    )
    assert status.success?, "Python versions renderer failed (exit #{status.exitstatus}): #{error.lines.last}"
    assert_equal response.body, candidate, 'Python versions JSON differs from Rails bytes'
  end
end
