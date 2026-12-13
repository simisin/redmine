# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'json'
require 'open3'
require 'pathname'

class Redmine::ApiTest::PythonFilesIndexCertificationTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  TOKEN = 'files-index-certification-token-1234567890'
  ORIGIN = 'http://www.example.com'
  PREFIX = 'X-Redmine-Python-Files-Index-'
  SETTING_NAMES = %w[login_required rest_api_enabled user_format].freeze

  def setup
    super
    @saved_env = %w[TZ REDMINE_PYTHON_FRONT_FILES_INDEX_CERTIFY
                    REDMINE_PYTHON_FRONT_FILES_INDEX_CERTIFY_TOKEN
                    REDMINE_PYTHON_FRONT_FILES_INDEX_CERTIFY_ORIGIN].index_with do |name|
      ENV[name]
    end
    ENV['TZ'] = 'UTC'
    ENV['REDMINE_PYTHON_FRONT_FILES_INDEX_CERTIFY'] = '1'
    ENV['REDMINE_PYTHON_FRONT_FILES_INDEX_CERTIFY_TOKEN'] = TOKEN
    ENV['REDMINE_PYTHON_FRONT_FILES_INDEX_CERTIFY_ORIGIN'] = ORIGIN
    Redmine::Hook.stubs(:listeners).returns([])
    Redmine::PluginLoader.stubs(:directories).returns([])
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    User.current = nil
  end

  def teardown
    @saved_env.each do |name, value|
      value.nil? ? ENV.delete(name) : ENV[name] = value
    end
    User.current = nil
    super
  end

  test 'zero one and twenty five files receive private approval matching Rails bytes' do
    require_sqlite_certification
    with_certification_settings do
      [0, 1, 25].each do |count|
        with_project(file_count: count) do
          normal = normal_response
          reset!
          get files_path, headers: marker_headers
          assert_response :no_content
          assert_equal '', response.body
          assert_equal 'private, no-store', response.headers['Cache-Control']
          assert_nil response.headers['ETag']
          assert_nil response.headers['Set-Cookie']
          assert_equal @attachment_ids.join(','), response.headers["#{PREFIX}IDs"]
          assert_equal count.to_s, response.headers["#{PREFIX}Count"]
          assert_equal ORIGIN, response.headers["#{PREFIX}Origin"]
          assert_equal normal, certified_bytes
        end
      end
    end
  end

  test 'a twenty sixth file and a project version preserve the Rails response' do
    require_sqlite_certification
    with_certification_settings do
      with_project(file_count: 26) {assert_fallback_parity}
      with_project(version: true) {assert_fallback_parity}
      with_project(file_count: 1) do
        Attachment.where(id: @attachment_ids.first).update_all(
          filename: 'sample_00.png', content_type: 'image/png'
        )
        assert_fallback_parity
      end
      with_project(file_count: 25) do
        Attachment.where(id: @attachment_ids).update_all(description: '&' * 4096)
        assert_fallback_parity
      end
    end
  end

  test 'invalid token plugin listener and private project use Rails' do
    require_sqlite_certification
    with_certification_settings do
      with_project(file_count: 1) do
        assert_fallback_parity('X-Redmine-Python-Files-Index-Preflight' => 'wrong')
        Redmine::Hook.stubs(:listeners).returns([Object.new])
        assert_fallback_parity
        Redmine::Hook.stubs(:listeners).returns([])
        Redmine::PluginLoader.stubs(:directories).returns([Pathname.new('/tmp/redmine-test-plugin')])
        assert_fallback_parity
        Redmine::PluginLoader.stubs(:directories).returns([])
        Redmine::Plugin.stubs(:registered_plugins).returns({synthetic: Object.new})
        assert_fallback_parity
        Redmine::Plugin.stubs(:registered_plugins).returns({})
      end
      with_project(public: false) do
        reset!
        get files_path, headers: marker_headers
        assert_not_equal 204, response.status
      end
    end
  end

  test 'origin and saved sort state preserve the normal Rails response' do
    require_sqlite_certification
    with_certification_settings do
      with_project(file_count: 2) do
        ENV['REDMINE_PYTHON_FRONT_FILES_INDEX_CERTIFY_ORIGIN'] = 'https://other.example.com'
        assert_fallback_parity
        ENV['REDMINE_PYTHON_FRONT_FILES_INDEX_CERTIFY_ORIGIN'] = ORIGIN

        reset!
        get files_path, headers: {'Host' => 'other.example.com'}
        host_response = response_fingerprint
        reset!
        get files_path, headers: marker_headers.merge('Host' => 'other.example.com')
        assert_equal host_response, response_fingerprint

        reset!
        get "#{files_path}?sort=downloads:desc"
        expected = response_fingerprint
        reset!
        sorter = proc {session[:files_index_sort] = 'downloads:desc'}
        FilesController.set_callback(:process_action, :before, sorter,
                                     if: proc {request.headers["#{PREFIX}Preflight"] == TOKEN})
        get files_path, headers: marker_headers
        assert_equal expected, response_fingerprint
      ensure
        FilesController.skip_callback(:process_action, :before, sorter) if sorter
      end
    end
  end

  test 'anonymous permission revocation and a request SQL write refuse approval' do
    require_sqlite_certification
    with_certification_settings do
      with_project(file_count: 1) do
        Role.anonymous.remove_permission!(:view_files)
        reset!
        get files_path, headers: marker_headers
        assert_not_equal 204, response.status
        Role.anonymous.add_permission!(:view_files)

        project_id = @project_id
        writes = 0
        writer = proc do
          writes += 1
          ActiveRecord::Base.connection.execute(
            "UPDATE projects SET name = name WHERE id = #{Integer(project_id)}"
          )
        end
        FilesController.set_callback(:process_action, :before, writer,
                                     if: proc {request.headers["#{PREFIX}Preflight"] == TOKEN})
        assert_fallback_parity
        assert_equal 1, writes
      ensure
        FilesController.skip_callback(:process_action, :before, writer) if writer
      end
    end
  end

  test 'credential cookie conditional and forwarded requests preserve Rails' do
    require_sqlite_certification
    with_certification_settings do
      with_project(file_count: 1) do
        [
          {'Authorization' => 'Bearer invalid'},
          {'Cookie' => 'redmine_test=invalid'},
          {'If-None-Match' => '"other"'},
          {'Forwarded' => 'host=other.example.com'},
          {'X-Forwarded-Host' => 'other.example.com'}
        ].each do |extra|
          assert_fallback_parity(marker_headers.merge(extra))
        end
      end
    end
  end

  test 'canonical TLS front forwarding approves and altered forwarding falls back' do
    require_sqlite_certification
    with_certification_settings do
      with_project(file_count: 1) do
        ENV['REDMINE_PYTHON_FRONT_FILES_INDEX_CERTIFY_ORIGIN'] = 'https://www.example.com'
        forwarded = {
          'Host' => 'www.example.com', 'X-Forwarded-Proto' => 'https',
          'X-Forwarded-Host' => 'www.example.com', 'X-Forwarded-Port' => '443',
          'X-Forwarded-For' => '192.0.2.2'
        }
        reset!
        get files_path, headers: marker_headers.merge(forwarded)
        assert_response :no_content
        assert_equal 'https://www.example.com', response.headers["#{PREFIX}Origin"]
        assert_fallback_parity(marker_headers.merge(forwarded, 'X-Forwarded-Prefix' => '/wrong'))
        assert_fallback_parity(marker_headers.merge(forwarded, 'X-Forwarded-For' => '192.0.2.2, 192.0.2.3'))
      end
    end
  end

  test 'other adapters keep the ordinary Rails response for a marked request' do
    skip 'SQLite has a separate positive certification test' if
      ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    @project_id = 1
    reset!
    get files_path
    ordinary = response_fingerprint
    reset!
    get files_path, headers: marker_headers
    assert_equal ordinary, response_fingerprint
  end

  test 'a loaded plugin callback runs once on ordinary and marked Rails fallback' do
    require_sqlite_certification
    with_certification_settings do
      with_project(file_count: 1) do
        calls = 0
        callback = proc {calls += 1}
        FilesController.set_callback(:process_action, :before, callback)
        Redmine::PluginLoader.stubs(:directories).returns([Pathname.new('/tmp/redmine-test-plugin')])
        reset!
        get files_path
        ordinary = response_fingerprint
        assert_equal 1, calls
        calls = 0
        reset!
        get files_path, headers: marker_headers
        assert_equal ordinary, response_fingerprint
        assert_equal 1, calls
      ensure
        FilesController.skip_callback(:process_action, :before, callback) if callback
      end
    end
  end

  test 'overridden project usage after action keeps the Rails response' do
    require_sqlite_certification
    with_certification_settings do
      with_project(file_count: 1) do
        FilesController.any_instance.stubs(:record_project_usage).returns(true)
        assert_fallback_parity
      end
    end
  end

  test 'overridden anonymous logged method keeps the Rails response' do
    require_sqlite_certification
    with_certification_settings do
      with_project(file_count: 1) do
        AnonymousUser.any_instance.stubs(:logged?).returns(false)
        assert_fallback_parity
      end
    end
  end

  test 'an added writing after action keeps the Rails response' do
    require_sqlite_certification
    with_certification_settings do
      with_project(file_count: 1) do
        project_id = @project_id
        writes = 0
        writer = proc do
          writes += 1
          ActiveRecord::Base.connection.execute(
            "UPDATE projects SET name = name WHERE id = #{Integer(project_id)}"
          )
        end
        FilesController.set_callback(:process_action, :after, writer,
                                     if: proc {request.headers["#{PREFIX}Preflight"] == TOKEN})
        assert_fallback_parity
        assert_equal 1, writes
      ensure
        FilesController.skip_callback(:process_action, :after, writer) if writer
      end
    end
  end

  test 'an added post-yield writing around action keeps the Rails response' do
    require_sqlite_certification
    with_certification_settings do
      with_project(file_count: 1) do
        project_id = @project_id
        writes = 0
        writer = proc do |_controller, action|
          action.call
          writes += 1
          ActiveRecord::Base.connection.execute(
            "UPDATE projects SET name = name WHERE id = #{Integer(project_id)}"
          )
        end
        FilesController.set_callback(:process_action, :around, writer,
                                     if: proc {request.headers["#{PREFIX}Preflight"] == TOKEN})
        assert_fallback_parity
        assert_equal 1, writes
      ensure
        FilesController.skip_callback(:process_action, :around, writer) if writer
      end
    end
  end

  test 'sudo use that begins after early checks cannot receive approval' do
    require_sqlite_certification
    with_certification_settings do
      with_project(file_count: 1) do
        normal = normal_response
        original = FilesController.instance_method(:python_files_index_digest)
        FilesController.send(:define_method, :python_files_index_digest) do |values|
          Redmine::SudoMode::CurrentSudoMode.was_used = true
          original.bind_call(self, values)
        end
        FilesController.send(:private, :python_files_index_digest)
        reset!
        get files_path, headers: marker_headers
        assert_response :ok
        assert_equal normal, response.body.b
        assert_equal 'filename', session['files_index_sort']
      ensure
        if original
          FilesController.send(:define_method, :python_files_index_digest, original)
          FilesController.send(:private, :python_files_index_digest)
        end
        Redmine::SudoMode::CurrentSudoMode.reset
      end
    end
  end

  test 'changed attachment policy and origin are refused by Python' do
    require_sqlite_certification
    with_certification_settings do
      with_project(file_count: 1) do
        reset!
        get files_path, headers: marker_headers
        assert_response :no_content
        approval = approval_headers
        assert_equal ORIGIN, approval["#{PREFIX}Origin"]

        Attachment.where(id: @attachment_ids.first).update_all(description: 'Changed')
        rendered, errors, status = certified_process(approval)
        assert_not status.success?
        assert_empty rendered
        assert_includes errors, 'Approved files changed'

        Attachment.where(id: @attachment_ids.first).update_all(description: 'Sea & <tag> 日本語')
        role = Role.anonymous
        Role.connection.execute(
          "UPDATE roles SET permissions = '--- no_view_files' WHERE id = #{Integer(role.id)}"
        )
        rendered, errors, status = certified_process(approval)
        assert_not status.success?
        assert_empty rendered
        assert_includes errors, 'Approved files changed'

        rendered, errors, status = certified_process(approval, origin: 'https://other.example.com')
        assert_not status.success?
        assert_empty rendered
        assert_includes errors, 'approval origin is invalid'
      end
    end
  end

  test 'noninteger stored file metadata cannot receive approval' do
    require_sqlite_certification
    with_certification_settings do
      with_project(file_count: 1) do
        Attachment.connection.execute(
          "UPDATE attachments SET filesize = '320x' WHERE id = #{Integer(@attachment_ids.first)}"
        )
        assert_equal 320, Attachment.find(@attachment_ids.first).filesize
        assert_fallback_parity
      end
    end
  end

  private

  def require_sqlite_certification
    skip 'The files index certification uses SQLite only' unless
      ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
  end

  def with_certification_settings
    role = nil
    original_role = Role.unscoped.find_by(builtin: Role::BUILTIN_ANONYMOUS)
    role = original_role || Role.anonymous
    role_row = nil
    settings_rows = nil
    role_captured = false
    settings_captured = false
    if original_role
      role_row = Role.connection.select_one(
        "SELECT permissions, settings FROM roles WHERE id = #{Integer(role.id)}"
      )
      role_captured = true
    end
    settings_rows = Setting.connection.select_all(
      "SELECT id, name, value, updated_on FROM settings " \
      "WHERE name IN ('login_required', 'rest_api_enabled', 'user_format')"
    ).to_a
    settings_captured = true
    role.add_permission!(:view_files)
    Setting.login_required = '0'
    Setting.rest_api_enabled = '1'
    Setting.user_format = 'firstname_lastname'
    yield
  ensure
    if original_role
      if role && role_captured
        permissions = Role.connection.quote(role_row.fetch('permissions'))
        settings = Role.connection.quote(role_row.fetch('settings'))
        Role.connection.execute(
          "UPDATE roles SET permissions = #{permissions}, settings = #{settings} " \
          "WHERE id = #{Integer(role.id)}"
        )
      end
    elsif role
      Role.unscoped.where(id: role.id).delete_all
    end
    if settings_captured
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

  def with_project(file_count: 0, public: true, version: false)
    @attachment_ids = []
    @project_id = Project.unscoped.maximum(:id).to_i + 1_000_000
    project_created = false
    module_created = false
    version_created = false
    Project.insert_all!([{id: @project_id, name: 'Python files certification',
                          identifier: "python-files-cert-#{@project_id}",
                          status: Project::STATUS_ACTIVE, is_public: public, parent_id: nil}])
    project_created = true
    EnabledModule.insert_all!([{project_id: @project_id, name: 'files'}])
    module_created = true
    if version
      @version_id = Version.maximum(:id).to_i + 1_000_000
      Version.insert_all!([{id: @version_id, project_id: @project_id, name: 'v1'}])
      version_created = true
    end
    if file_count.positive?
      first_id = Attachment.maximum(:id).to_i + 1_000_000
      rows = Array.new(file_count) do |index|
        {
          id: first_id + index, container_type: 'Project', container_id: @project_id,
          filename: format('sample_%02d.zip', index), disk_filename: '', filesize: 320,
          content_type: 'application/octet-stream',
          description: index.zero? ? 'Sea & <tag> 日本語' : nil,
          digest: 'a' * 32, downloads: 0, author_id: 2,
          created_on: Time.utc(2026, 12, 13)
        }
      end
      Attachment.insert_all!(rows)
      @attachment_ids = rows.map {|row| row.fetch(:id)}
    end
    yield
  ensure
    Attachment.where(id: @attachment_ids).delete_all if @attachment_ids&.any?
    Version.where(id: @version_id).delete_all if version_created
    EnabledModule.where(project_id: @project_id).delete_all if module_created
    Project.unscoped.where(id: @project_id).delete_all if project_created
  end

  def files_path
    "/projects/#{@project_id}/files.json"
  end

  def marker_headers
    {"#{PREFIX}Preflight" => TOKEN}
  end

  def normal_response(headers = {})
    reset!
    get files_path, headers: headers
    assert_response :ok
    response.body.b
  end

  def response_fingerprint
    [response.status, response.body.b, response.headers['ETag'],
     response.headers['Cache-Control'], response.headers['Set-Cookie']]
  end

  def assert_fallback_parity(headers = marker_headers)
    normal_response(headers.except("#{PREFIX}Preflight"))
    expected = response_fingerprint
    reset!
    get files_path, headers: headers
    assert_equal expected, response_fingerprint
  end

  def approval_headers
    %w[Preflight IDs Count Project-ID Anonymous-ID Role-ID Origin Digest].to_h do |field|
      ["#{PREFIX}#{field}", response.headers["#{PREFIX}#{field}"]]
    end
  end

  def certified_process(approval, origin: ORIGIN)
    database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
    database = Rails.root.join(database) unless database.absolute?
    script = <<~PYTHON
      import json
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_files_index_shadow import files_index_certified_json
      sys.stdout.buffer.write(files_index_certified_json(
          Path(sys.argv[2]), int(sys.argv[3]), sys.argv[4], json.load(sys.stdin)))
    PYTHON
    Open3.capture3(
      {'TZ' => 'UTC', 'PYTHONUTF8' => '1', 'PYTHONDONTWRITEBYTECODE' => '1'},
      '/usr/bin/python3', '-I', '-S', '-c', script,
      Rails.root.join('tools').to_s, database.to_s, @project_id.to_s, origin,
      stdin_data: JSON.generate(approval)
    )
  end

  def certified_bytes
    rendered, errors, status = certified_process(approval_headers)
    assert status.success?, errors
    rendered.b
  end
end
