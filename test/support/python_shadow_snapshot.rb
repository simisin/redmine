# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'digest'
require 'json'
require 'open3'
require 'pathname'
require 'tmpdir'

module PythonShadowSnapshot
  PROJECT_COLUMNS = %w[id name identifier description homepage status is_public inherit_members].freeze
  ISSUE_COLUMNS = %w[
    id subject description start_date due_date done_ratio is_private estimated_hours
    project_id tracker_id status_id priority_id author_id assigned_to_id
  ].freeze
  MAX_ROW_SNAPSHOT_BYTES = 1024 * 1024

  private

  def assert_python_shadow_matches(record_id, script_name:, id_option:, snapshot_format: :auto)
    assert record_id.instance_of?(Integer) && record_id.positive?, 'Shadow record ID is invalid'
    assert response.successful?, 'Rails API must authorize the record before shadow comparison'
    table, resource, model, columns = shadow_metadata(script_name, id_option)
    payload = JSON.parse(response.body)
    record = payload[resource] if payload.is_a?(Hash)
    assert record.is_a?(Hash) && record['id'] == record_id, 'Rails API record does not match the requested ID'

    sqlite = ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    assert [:auto, :row, :sqlite].include?(snapshot_format), 'Unknown shadow snapshot format'
    assert sqlite || snapshot_format != :sqlite, 'SQLite serialization is unavailable for this adapter'
    use_sqlite = sqlite && snapshot_format != :row

    Dir.mktmpdir('redmine-python-shadow-') do |directory|
      snapshot = File.join(directory, use_sqlite ? 'snapshot.sqlite3' : 'row.json')
      source_before = nil
      if use_sqlite
        database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
        database = Rails.root.join(database) unless database.absolute?
        source_before = database_files_state(database)
      end
      File.open(snapshot, File::WRONLY | File::CREAT | File::EXCL, 0o600) do |file|
        file.binmode
        snapshot_data = if use_sqlite
                          ActiveRecord::Base.connection.raw_connection.serialize
                        else
                          portable_row_snapshot(record_id, table, model, columns)
                        end
        file.write(snapshot_data)
      end
      assert_equal 0o700, File.stat(directory).mode & 0o777, 'Snapshot directory is not private'
      assert_equal 0o600, File.stat(snapshot).mode & 0o777, 'Snapshot file is not private'
      python_environment = {
        'PATH' => ENV.fetch('PATH', '/usr/bin:/bin'),
        'PYTHONUTF8' => '1',
        'PYTHONDONTWRITEBYTECODE' => '1'
      }
      _output, _errors, status = Open3.capture3(
        python_environment,
        'python3',
        Rails.root.join('tools', script_name).to_s,
        use_sqlite ? '--sqlite-snapshot' : '--row-snapshot', snapshot,
        id_option, record_id.to_s,
        :stdin_data => response.body,
        :chdir => Rails.root.to_s,
        :unsetenv_others => true
      )
      assert source_before == database_files_state(database), 'Python changed a live SQLite file' if use_sqlite
      assert status.success?, "Python shadow comparison failed (exit #{status.exitstatus})"
    end
  rescue JSON::ParserError
    assert false, 'Rails API response is not valid JSON'
  end

  def shadow_metadata(script_name, id_option)
    case [script_name, id_option]
    when ['compare_project_shadow.py', '--project-id']
      ['projects', 'project', Project, PROJECT_COLUMNS]
    when ['compare_issue_shadow.py', '--issue-id']
      ['issues', 'issue', Issue, ISSUE_COLUMNS]
    else
      assert false, 'Unknown Python shadow comparison'
    end
  end

  def portable_row_snapshot(record_id, table, model, columns)
    values = model.unscoped.where(id: record_id).pick(*columns)
    assert values.is_a?(Array) && values.size == columns.size, 'Shadow database row is unavailable'
    row = columns.zip(values).to_h
    boolean_columns = table == 'projects' ? %w[is_public inherit_members] : %w[is_private]
    boolean_columns.each do |column|
      assert [true, false].include?(row[column]), 'Shadow boolean field is invalid'
    end
    if table == 'issues'
      %w[start_date due_date].each do |column|
        assert row[column].nil? || row[column].is_a?(Date), 'Shadow date field is invalid'
        row[column] = row[column]&.iso8601
      end
      row['estimated_hours'] = row['estimated_hours']&.to_f
    end
    serialized = JSON.generate(version: 1, table: table, id: record_id, row: row)
    assert serialized.bytesize <= MAX_ROW_SNAPSHOT_BYTES, 'Shadow row exceeds its size limit'
    serialized
  end

  def database_files_state(database)
    [database.to_s, "#{database}-wal", "#{database}-shm"].to_h do |path|
      if File.exist?(path)
        stat = File.stat(path)
        [path, [Digest::SHA256.file(path).hexdigest, stat.mtime, stat.size]]
      else
        [path, nil]
      end
    end
  end
end
