# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'
require 'pathname'

class Redmine::ApiTest::PythonVersionDetailRouteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false
  OWNER_HEADER = 'X-Redmine-Python-Version-Detail-Preflight'
  OWNER_TOKEN = 'synthetic-version-detail-token-for-tests'

  def setup
    Setting.stubs(:rest_api_enabled=)
    Setting.stubs(:rest_api_enabled?).returns(true)
    super
  end

  test 'ordinary version JSON matches independent Python bytes' do
    require_sqlite_candidate
    with_rest_api_setting do
      with_empty_version do |version|
        get "/versions/#{version.id}.json", :headers => credentials('admin')
        assert_response :success
        assert_equal version.id, response.parsed_body.fetch('version').fetch('id')
        assert_python_version_match(version)

        version.update_columns(:name => "Release 日本語 & <>\u2028", :description => nil,
                               :effective_date => nil, :wiki_page_title => nil)
        get "/versions/#{version.id}.json", :headers => credentials('admin')
        assert_response :success
        assert_python_version_match(version.reload)
      end
    end
  end

  test 'preflight requires an authorized canonical plugin free version' do
    require_sqlite_candidate
    with_rest_api_setting do
      with_empty_version do |version|
        with_owner_token do
          with_empty_plugin_registry do
            headers = credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
            get "/versions/#{version.id}.json", :headers => headers
            assert_response :no_content
            assert_equal 'approved', response.headers[OWNER_HEADER]
            assert_equal version.id.to_s, response.headers['X-Redmine-Python-Version-Detail-Version-ID']
            assert_equal version.project_id.to_s, response.headers['X-Redmine-Python-Version-Detail-Project-ID']
            assert_match(/\A[0-9a-f]{64}\z/, response.headers['X-Redmine-Python-Version-Detail-Digest'])

            get "/versions/#{version.id}.json", :headers => credentials('jsmith').merge(OWNER_HEADER => OWNER_TOKEN)
            assert_nil response.headers[OWNER_HEADER]
            get "/versions/#{version.id}.json", :headers => {OWNER_HEADER => OWNER_TOKEN}
            assert_nil response.headers[OWNER_HEADER]
            get '/versions/999999.json', :headers => headers
            assert_response :not_found

            ["/versions/0#{version.id}.json", "/versions/#{version.id}.json?include=issues",
             "/versions/#{version.id}.json?unused=1"].each do |path|
              get path, :headers => headers
              assert_nil response.headers[OWNER_HEADER]
            end
            get "/versions/#{version.id}.xml", :headers => headers
            assert_nil response.headers[OWNER_HEADER]
            get "/versions/#{version.id}", :headers => headers
            assert_nil response.headers[OWNER_HEADER]
            post "/versions/#{version.id}.json", :headers => headers
            assert_nil response.headers[OWNER_HEADER]
            get "/versions/#{version.id}.json", :headers => headers.merge('If-None-Match' => '"old"')
            assert_nil response.headers[OWNER_HEADER]
            get "/versions/#{version.id}.json", :headers => headers.merge('X-Redmine-Nometa' => '1')
            assert_nil response.headers[OWNER_HEADER]
            [0, 7].each do |position|
              body = StringIO.new('payload')
              body.seek(position)
              get "/versions/#{version.id}.json", :headers => headers,
                  :env => {'rack.input' => body, 'CONTENT_LENGTH' => '0'}
              assert_nil response.headers[OWNER_HEADER]
              assert_equal position, body.pos
            end
            reader, writer = IO.pipe
            writer.close
            begin
              get "/versions/#{version.id}.json", :headers => headers,
                  :env => {'rack.input' => reader, 'CONTENT_LENGTH' => '0'}
              assert_response :success
              assert_equal version.id, response.parsed_body.fetch('version').fetch('id')
              assert_nil response.headers[OWNER_HEADER]
            ensure
              reader.close
            end

            issue = nil
            begin
              issue = Issue.create!(:project => Project.find(1), :tracker => Tracker.first,
                                    :subject => 'Version owner boundary', :author => User.find(1),
                                    :status => IssueStatus.first, :fixed_version => version)
              get "/versions/#{version.id}.json", :headers => headers
              assert_nil response.headers[OWNER_HEADER]
            ensure
              Issue.where(:id => issue.id).delete_all if issue
            end
            VersionCustomField.stubs(:exists?).returns(true)
            get "/versions/#{version.id}.json", :headers => headers
            assert_nil response.headers[OWNER_HEADER]
            VersionCustomField.unstub(:exists?)
          end

          Redmine::Plugin.stubs(:registered_plugins).returns({:synthetic => Object.new})
          get "/versions/#{version.id}.json", :headers => credentials('admin').merge(OWNER_HEADER => OWNER_TOKEN)
          assert_nil response.headers[OWNER_HEADER]
        end
      end
    end
  end

  test 'non SQLite adapters keep the ordinary Rails detail response' do
    require_sqlite_candidate
    with_rest_api_setting do
      with_empty_version do |version|
        with_owner_token do
          with_empty_plugin_registry do
            %w[PostgreSQL Mysql2 Trilogy].each do |adapter|
              ActiveRecord::Base.connection.stubs(:adapter_name).returns(adapter)
              get "/versions/#{version.id}.json",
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
    skip 'The Python version detail owner supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    skip 'The Python version detail owner requires UTC' unless ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero?
  end

  def with_owner_token
    previous = [ENV['REDMINE_PYTHON_FRONT_VERSION_DETAIL_OWNER'],
                ENV['REDMINE_PYTHON_FRONT_VERSION_DETAIL_OWNER_TOKEN']]
    ENV['REDMINE_PYTHON_FRONT_VERSION_DETAIL_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_VERSION_DETAIL_OWNER_TOKEN'] = OWNER_TOKEN
    yield
  ensure
    ENV['REDMINE_PYTHON_FRONT_VERSION_DETAIL_OWNER'] = previous&.[](0)
    ENV['REDMINE_PYTHON_FRONT_VERSION_DETAIL_OWNER_TOKEN'] = previous&.[](1)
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

  def with_empty_version
    version = Version.create!(:project => Project.find(1), :name => 'Python detail release',
                              :description => 'Description', :status => 'open',
                              :effective_date => Date.new(2026, 12, 31), :sharing => 'none',
                              :wiki_page_title => 'Roadmap')
    version.update_columns(:created_on => Time.utc(2026, 12, 11),
                           :updated_on => Time.utc(2026, 12, 11, 1))
    yield version.reload
  ensure
    version&.destroy
  end

  def assert_python_version_match(version)
    project = version.project
    admin = User.find_by_login('admin')
    values = [version.id, project.id, project.name, project.status, 1,
              project.enabled_module('issue_tracking').id,
              project.enabled_module('time_tracking').id,
              admin.id, version.name, version.description, version.status,
              version.effective_date&.iso8601, version.sharing, version.wiki_page_title,
              '0.0', '0.0', version.created_on&.utc&.iso8601,
              version.updated_on&.utc&.iso8601]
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
      from python_versions_route import version_detail_json
      sys.stdout.buffer.write(version_detail_json(
          Path(sys.argv[2]), int(sys.argv[3]), expected_project_id=int(sys.argv[4]),
          expected_admin_id=int(sys.argv[5]), expected_digest=sys.argv[6]))
    PYTHON
    environment = {
      'PATH' => ENV.fetch('PATH', '/usr/bin:/bin'), 'PYTHONUTF8' => '1',
      'PYTHONDONTWRITEBYTECODE' => '1', 'TZ' => 'UTC'
    }
    candidate, error, status = Open3.capture3(
      environment, 'python3', '-c', script, Rails.root.join('tools').to_s,
      database.to_s, version.id.to_s, project.id.to_s, admin.id.to_s, digest,
      :chdir => Rails.root.to_s, :unsetenv_others => true
    )
    assert status.success?, "Python version detail failed (exit #{status.exitstatus}): #{error.lines.last}"
    assert_equal response.body, candidate, 'Python version detail differs from Rails bytes'
  end
end
