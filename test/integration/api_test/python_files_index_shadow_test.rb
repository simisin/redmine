# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'digest'
require 'open3'
require 'pathname'

class Redmine::ApiTest::PythonFilesIndexShadowTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  def setup
    super
    @saved_tz = ENV['TZ']
    ENV['TZ'] = 'UTC'
    User.current = nil
  end

  def teardown
    @saved_tz.nil? ? ENV.delete('TZ') : ENV['TZ'] = @saved_tz
    User.current = nil
    super
  end

  test 'empty public project files page matches Python bytes' do
    require_sqlite_shadow
    with_shadow_settings do
      with_shadow_project do
        get files_path
        assert_response :ok
        assert_equal [], response.parsed_body.fetch('files')
        assert_rails_cache_headers
        assert_shadow_matches(response.body.b)
      end
    end
  end

  test 'one project file matches Rails bytes and stale metadata is rejected' do
    require_sqlite_shadow
    with_shadow_settings do
      with_shadow_project(with_file: true) do
        get files_path
        assert_response :ok
        files = response.parsed_body.fetch('files')
        assert_equal [@attachment_id], files.map {|file| file.fetch('id')}
        assert_equal 'Sea & <tag> 日本語', files.first.fetch('description')
        assert_equal "#{request.base_url}/attachments/download/#{@attachment_id}/sample_file.zip",
                     files.first.fetch('content_url')
        assert_rails_cache_headers
        rails_body = response.body.b
        assert_shadow_matches(rails_body)

        Attachment.where(id: @attachment_id).update_all(description: 'Changed after Rails response')
        rendered, errors, status = shadow_process(rails_body)
        assert_not status.success?
        assert_empty rendered
        assert_includes errors, 'Python files differ from Rails'
      end
    end
  end

  test 'private project denial remains with Rails' do
    require_sqlite_shadow
    with_shadow_settings do
      with_shadow_project(public: false) do
        get files_path
        assert_not_equal 200, response.status
      end
    end
  end

  test 'failed permission read leaves the existing anonymous role untouched' do
    require_sqlite_shadow
    role = Role.unscoped.find_by!(builtin: Role::BUILTIN_ANONYMOUS)
    query = "SELECT permissions FROM roles WHERE id = #{Integer(role.id)}"
    original = Role.connection.select_one(query).fetch('permissions')
    Role.connection.stubs(:select_value).raises(RuntimeError, 'synthetic permission read failure')

    yielded = false
    assert_raises(RuntimeError) {with_shadow_settings {yielded = true}}
    assert_not yielded
    assert_equal original, Role.connection.select_one(query).fetch('permissions')
  end

  private

  def require_sqlite_shadow
    skip 'The files index shadow uses SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
  end

  def with_shadow_settings(&)
    original_role = Role.unscoped.find_by(builtin: Role::BUILTIN_ANONYMOUS)
    role = original_role || Role.anonymous
    raw_permissions = nil
    permissions_captured = false
    if original_role
      raw_permissions = Role.connection.select_value(
        "SELECT permissions FROM roles WHERE id = #{Integer(role.id)}"
      )
      permissions_captured = true
    end
    role.add_permission!(:view_files)
    with_settings(rest_api_enabled: '1', login_required: '0', user_format: 'firstname_lastname', &)
  ensure
    if original_role
      if role && permissions_captured
        quoted = Role.connection.quote(raw_permissions)
        Role.connection.execute("UPDATE roles SET permissions = #{quoted} WHERE id = #{Integer(role.id)}")
      end
    elsif role
      Role.unscoped.where(id: role.id).delete_all
    end
  end

  def with_shadow_project(with_file: false, public: true)
    @project_id = Project.unscoped.maximum(:id).to_i + 1_000_000
    @attachment_id = Attachment.maximum(:id).to_i + 1_000_000
    Project.insert_all!([{id: @project_id, name: 'Python files shadow',
                          identifier: "python-files-shadow-#{@project_id}",
                          status: Project::STATUS_ACTIVE, is_public: public, parent_id: nil}])
    EnabledModule.insert_all!([{project_id: @project_id, name: 'files'}])
    if with_file
      attachment_attributes = {
        id: @attachment_id, container_type: 'Project', container_id: @project_id,
        filename: 'sample_file.zip', disk_filename: '', filesize: 320,
        content_type: 'application/octet-stream', description: 'Sea & <tag> 日本語',
        digest: 'a' * 32, downloads: 0, author_id: 2,
        created_on: Time.utc(2026, 12, 13)
      }
      Attachment.insert_all!([attachment_attributes])
    end
    yield
  ensure
    Attachment.where(id: @attachment_id).delete_all if @attachment_id
    EnabledModule.where(project_id: @project_id).delete_all if @project_id
    Project.unscoped.where(id: @project_id).delete_all if @project_id
  end

  def files_path
    "/projects/#{@project_id}/files.json"
  end

  def assert_rails_cache_headers
    body = response.body.b
    assert_equal 'max-age=0, private, must-revalidate', response.headers['Cache-Control']
    assert_equal %(W/"#{Digest::SHA256.hexdigest(body)[0, 32]}"), response.headers['ETag']
    assert_nil response.headers['Set-Cookie']
  end

  def shadow_process(body)
    database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
    database = Rails.root.join(database) unless database.absolute?
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_files_index_shadow import files_index_shadow_json
      sys.stdout.buffer.write(files_index_shadow_json(
          Path(sys.argv[2]), int(sys.argv[3]), sys.argv[4], sys.stdin.buffer.read()))
    PYTHON
    Open3.capture3(
      {'TZ' => 'UTC', 'PYTHONUTF8' => '1', 'PYTHONDONTWRITEBYTECODE' => '1'},
      '/usr/bin/python3', '-I', '-S', '-c', script,
      Rails.root.join('tools').to_s, database.to_s, @project_id.to_s, request.base_url,
      stdin_data: body.dup.force_encoding(Encoding::UTF_8)
    )
  end

  def assert_shadow_matches(body)
    rendered, errors, status = shadow_process(body)
    assert status.success?, errors
    assert_equal body, rendered.b
  end
end
