# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'json'
require 'open3'
require 'pathname'

class Redmine::ApiTest::PythonAttachmentMetadataOwnerTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  TOKEN = 'attachment-metadata-owner-token-1234567890'
  ORIGIN = 'http://www.example.com'
  PREFIX = 'X-Redmine-Python-Attachment-Metadata-'
  SETTING_NAMES = %w[login_required rest_api_enabled user_format].freeze

  def setup
    super
    @saved_env = %w[TZ REDMINE_PYTHON_FRONT_ATTACHMENT_METADATA_CERTIFY
                    REDMINE_PYTHON_FRONT_ATTACHMENT_METADATA_CERTIFY_TOKEN
                    REDMINE_PYTHON_FRONT_ATTACHMENT_METADATA_CERTIFY_ORIGIN].index_with do |name|
      ENV[name]
    end
    ENV['TZ'] = 'UTC'
    ENV['REDMINE_PYTHON_FRONT_ATTACHMENT_METADATA_CERTIFY'] = '1'
    ENV['REDMINE_PYTHON_FRONT_ATTACHMENT_METADATA_CERTIFY_TOKEN'] = TOKEN
    ENV['REDMINE_PYTHON_FRONT_ATTACHMENT_METADATA_CERTIFY_ORIGIN'] = ORIGIN
    Redmine::Hook.stubs(:listeners).returns([])
    Redmine::PluginLoader.stubs(:directories).returns([])
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    set_fixtures_attachments_directory
    User.current = nil
  end

  def teardown
    @saved_env.each {|name, value| value.nil? ? ENV.delete(name) : ENV[name] = value}
    User.current = nil
    set_tmp_attachments_directory
    super
  end

  test 'one public project ZIP receives two matching private approvals and Python bytes' do
    require_sqlite
    with_certification_settings do
      with_project do
        reset!
        get attachment_path
        assert_response :ok
        normal = response.body.b
        assert_equal 'max-age=0, private, must-revalidate', response.headers['Cache-Control']
        reset!
        get attachment_path, headers: marker_headers
        assert_response :no_content
        assert_equal '', response.body
        assert_equal 'private, no-store', response.headers['Cache-Control']
        assert_nil response.headers['Set-Cookie']
        first = approval_headers
        rendered, errors, status = certified_process(first)
        assert status.success?, errors
        assert_equal normal, rendered.b
        reset!
        get attachment_path, headers: marker_headers
        assert_response :no_content
        assert_equal first, approval_headers
      end
    end
  end

  test 'invalid marker and plugin presence retain Rails response' do
    require_sqlite
    with_certification_settings do
      with_project do
        normal = normal_fingerprint
        reset!
        get attachment_path, headers: {"#{PREFIX}Preflight" => 'wrong'}
        assert_equal normal, fingerprint
        Redmine::PluginLoader.stubs(:directories).returns([Pathname.new('/tmp/loaded-plugin')])
        reset!
        get attachment_path, headers: marker_headers
        assert_equal normal, fingerprint
        Redmine::PluginLoader.stubs(:directories).returns([])
        Redmine::Hook.stubs(:listeners).returns([Object.new])
        reset!
        get attachment_path, headers: marker_headers
        assert_equal normal, fingerprint
      end
    end
  end

  test 'private versioned missing and query requests never receive approval' do
    require_sqlite
    with_certification_settings do
      with_project(public: false) do
        reset!
        get attachment_path, headers: marker_headers
        assert_not_equal 204, response.status
      end
      with_project(version: true) do
        expected = normal_fingerprint
        reset!
        get attachment_path, headers: marker_headers
        assert_equal expected, fingerprint
      end
      with_project do
        reset!
        get "#{attachment_path}?extra=1", headers: marker_headers
        assert_response :ok
        reset!
        get "/attachments/#{@attachment_id + 1}.json", headers: marker_headers
        assert_not_equal 204, response.status
      end
    end
  end

  test 'a request callback write refuses private approval' do
    require_sqlite
    with_certification_settings do
      with_project do
        project_id = @project_id
        writer = proc do
          ActiveRecord::Base.connection.execute(
            "UPDATE projects SET name = 'Changed' WHERE id = #{project_id}"
          )
        end
        AttachmentsController.set_callback(:process_action, :before, writer,
                                           if: proc {request.headers["#{PREFIX}Preflight"] == TOKEN})
        reset!
        get attachment_path, headers: marker_headers
        assert_response :ok
      ensure
        AttachmentsController.skip_callback(:process_action, :before, writer) if writer
      end
    end
  end

  test 'changed controller source refuses private approval' do
    require_sqlite
    with_certification_settings do
      with_project do
        expected = normal_fingerprint
        Digest::SHA256.stubs(:file).returns(Struct.new(:hexdigest).new('0' * 64))
        reset!
        get attachment_path, headers: marker_headers
        assert_equal expected, fingerprint
      end
    end
  end

  test 'canonical front forwarding is approved and a changed forwarding field falls back' do
    require_sqlite
    with_certification_settings do
      with_project do
        ENV['REDMINE_PYTHON_FRONT_ATTACHMENT_METADATA_CERTIFY_ORIGIN'] = 'https://redmine.example.test'
        forwarded = {
          'Host' => 'redmine.example.test',
          'X-Forwarded-Proto' => 'https',
          'X-Forwarded-Host' => 'redmine.example.test',
          'X-Forwarded-Port' => '443',
          'X-Forwarded-For' => '127.0.0.1'
        }
        reset!
        get attachment_path, headers: marker_headers.merge(forwarded)
        assert_response :no_content
        assert_equal 'https://redmine.example.test', response.headers["#{PREFIX}Origin"]
        reset!
        get attachment_path, headers: marker_headers.merge(forwarded).merge(
          'X-Forwarded-Host' => 'wrong.example.test'
        )
        assert_not_equal 204, response.status
      end
    end
  end

  private

  def require_sqlite
    skip 'Attachment metadata owner requires SQLite' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
  end

  def with_certification_settings
    original_role = Role.unscoped.find_by(builtin: Role::BUILTIN_ANONYMOUS)
    role = original_role || Role.anonymous
    role_row = if original_role
                 Role.connection.select_one("SELECT permissions, settings FROM roles WHERE id = #{Integer(role.id)}")
               end
    settings_rows = Setting.connection.select_all(
      "SELECT id, name, value, updated_on FROM settings WHERE name IN " \
      "('login_required', 'rest_api_enabled', 'user_format')"
    ).to_a
    role.add_permission!(:view_files)
    Setting.login_required = '0'
    Setting.rest_api_enabled = '1'
    Setting.user_format = 'firstname_lastname'
    yield
  ensure
    if original_role && role_row
      permissions = Role.connection.quote(role_row.fetch('permissions'))
      settings = Role.connection.quote(role_row.fetch('settings'))
      Role.connection.execute(
        "UPDATE roles SET permissions = #{permissions}, settings = #{settings} " \
        "WHERE id = #{Integer(role.id)}"
      )
    elsif role
      Role.unscoped.where(id: role.id).delete_all
    end
    if settings_rows
      original_names = settings_rows.map {|row| row.fetch('name')}
      Setting.where(name: SETTING_NAMES - original_names).delete_all
      settings_rows.each do |row|
        value = Setting.connection.quote(row.fetch('value'))
        updated_on = Setting.connection.quote(row.fetch('updated_on'))
        Setting.connection.execute(
          "UPDATE settings SET value = #{value}, updated_on = #{updated_on} " \
          "WHERE id = #{Integer(row.fetch('id'))}"
        )
      end
      Setting.clear_cache
    end
  end

  def with_project(public: true, version: false)
    @project_id = Project.unscoped.maximum(:id).to_i + 1_000_000
    @attachment_id = Attachment.unscoped.maximum(:id).to_i + 1_000_000
    Project.insert_all!([{id: @project_id, name: 'Python attachment owner',
                          identifier: "python-attachment-owner-#{@project_id}",
                          status: Project::STATUS_ACTIVE, is_public: public, parent_id: nil}])
    EnabledModule.insert_all!([{project_id: @project_id, name: 'files'}])
    if version
      @version_id = Version.maximum(:id).to_i + 1_000_000
      Version.insert_all!([{id: @version_id, project_id: @project_id, name: 'v1'}])
    end
    Attachment.insert_all!([{
                             id: @attachment_id, container_type: 'Project', container_id: @project_id,
      filename: 'archive.zip', disk_filename: '060719210727_archive.zip',
      disk_directory: '2006/07', filesize: 157, content_type: 'application/zip',
      description: 'Sea & <tag> 日本語', digest: 'a' * 40, downloads: 0,
      author_id: 2, created_on: Time.utc(2026, 12, 13)
                           }])
    yield
  ensure
    Attachment.unscoped.where(id: @attachment_id).delete_all if @attachment_id
    Version.where(id: @version_id).delete_all if @version_id
    EnabledModule.where(project_id: @project_id).delete_all if @project_id
    Project.unscoped.where(id: @project_id).delete_all if @project_id
    @version_id = nil
  end

  def attachment_path
    "/attachments/#{@attachment_id}.json"
  end

  def marker_headers
    {"#{PREFIX}Preflight" => TOKEN}
  end

  def approval_headers
    %w[Preflight Attachment-ID Project-ID Anonymous-ID Role-ID Origin Digest].to_h do |field|
      ["#{PREFIX}#{field}", response.headers["#{PREFIX}#{field}"]]
    end
  end

  def certified_process(approval)
    database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
    database = Rails.root.join(database) unless database.absolute?
    script = <<~PYTHON
      import json
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_attachment_metadata_shadow import attachment_metadata_certified_json
      sys.stdout.buffer.write(attachment_metadata_certified_json(
          Path(sys.argv[2]), int(sys.argv[3]), sys.argv[4], json.load(sys.stdin)))
    PYTHON
    Open3.capture3(
      {'TZ' => 'UTC', 'PYTHONUTF8' => '1', 'PYTHONDONTWRITEBYTECODE' => '1'},
      '/usr/bin/python3', '-I', '-S', '-c', script,
      Rails.root.join('tools').to_s, database.to_s, @attachment_id.to_s, ORIGIN,
      stdin_data: JSON.generate(approval)
    )
  end

  def fingerprint
    [response.status, response.body.b, response.headers['ETag'],
     response.headers['Cache-Control'], response.headers['Set-Cookie']]
  end

  def normal_fingerprint
    reset!
    get attachment_path
    assert_response :ok
    fingerprint
  end
end
