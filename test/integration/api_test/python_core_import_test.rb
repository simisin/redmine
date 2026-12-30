# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'
require 'etc'

# Run in isolation with a disposable test database. The Python client must see committed fixtures.
class Redmine::ApiTest::PythonCoreImportTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  test 'offline server import preserves Rails issues and authenticated file downloads' do
    skip 'Requires a disposable server and matching SQLite template' unless ENV['REDMINE_IMPORT_TEST_TEMPLATE']

    config = ActiveRecord::Base.connection_db_config
    assert Rails.env.test?
    assert_match(/_test\z/, config.database)
    assert_includes %w[postgresql mysql2 trilogy], config.adapter
    previous = Attachment.storage_path
    Dir.mktmpdir do |directory|
      root = Pathname.new(directory).realpath
      input = root.join('input')
      input.mkdir(0o700)
      Attachment.storage_path = input.to_s
      # The unrelated fixtures reference files outside this private store.
      Attachment.delete_all
      Setting.login_required = '0'
      User.anonymous
      user = User.generate!
      project = Project.generate!(:enabled_module_names => %w[files])
      User.add_to_project(user, project, Role.generate!(:permissions => [:view_files]))
      token = Token.create!(:user => user, :action => 'api')
      issue = Issue.generate!(:subject => 'Import 日本語', :estimated_hours => 1.25)
      payload = (0...256).to_a.pack('C*')
      file = mock_file_with_options(:original_filename => '移行.pdf', :size => payload.bytesize, :content => payload)
      attachment = Attachment.create!(:author => user, :container => project, :file => file)
      original = attachment.reload.downloads
      removed = Token.create!(:user => user, :action => 'recovery')
      removed.destroy!
      data = import_snapshot(config, root, token, attachment, issue)
      assert_equal 1, data['files']
      assert_equal 256, data['bytes']
      assert_equal attachment.digest, data['download']
      assert_equal original, attachment.reload.downloads
      Attachment.storage_path = root.join('returned', 'files').to_s
      restored = Attachment.instantiate(data['record'])
      assert_equal original + 1, restored.downloads
      assert_equal payload, File.binread(restored.diskfile)
      assert_equal attachment.filename, data['record']['filename']
      assert_equal issue.subject, data['issue'].first
      assert_equal issue.estimated_hours, data['issue'].last
      assert_operator data['sequence'], :>=, removed.id
    end
  ensure
    Attachment.storage_path = previous if previous
  end

  private

  def import_snapshot(config, root, token, attachment, issue)
    options = config.configuration_hash
    postgres = config.adapter == 'postgresql'
    socket = options.fetch(postgres ? :host : :socket)
    reader = ENV['REDMINE_IMPORT_TEST_READER'] || options[:username] || Etc.getpwuid.name
    command = [
      ENV.fetch('REDMINE_IMPORT_TEST_PYTHON'), '-I', '-B', '-c', import_script, Rails.root.join('tools').to_s,
      postgres ? 'postgresql' : 'mysql', ENV.fetch('REDMINE_IMPORT_TEST_TEMPLATE'), root.to_s,
      socket, config.database, reader, attachment.id.to_s, issue.id.to_s
    ]
    output, error, status = Open3.capture3(*command, :stdin_data => token.value)
    assert status.success?, error.lines.last
    JSON.parse(output)
  end

  def import_script
    <<~PYTHON
      import hashlib, json, sqlite3, subprocess, sys
      from contextlib import closing
      from pathlib import Path
      tools, engine, template, directory, socket, database, user, attachment, issue = sys.argv[1:]
      sys.path.insert(0, tools)
      from python_core_downloads import prepare_download
      from python_core_migrate import DATABASE, migrate
      root = Path(directory)
      output = root / "output"
      def run(action):
          return subprocess.run([sys.executable, "-B", str(Path(tools) / "python_core_import.py"), action,
                                 engine, template, root / "input", output, "--socket", socket, "--user", user,
                                 "--database", database], stdout=subprocess.PIPE, stdin=subprocess.DEVNULL)
      copied = run("copy")
      verified = run("verify")
      if copied.returncode or verified.returncode or copied.stdout != verified.stdout:
          sys.exit("Server import or verification failed")
      path = output / "redmine.sqlite3"
      result = prepare_download(path, output / "files", {"id": attachment, "filename": None},
                                "GET", (b"x-redmine-api-key", sys.stdin.buffer.read()), [])
      if result.status != 200:
          sys.exit("Authenticated download failed")
      digest = hashlib.sha256(b"".join(result.chunks)).hexdigest()
      returned = root / "returned"
      exported = migrate(path, output / "files", returned, rails_template=Path(template))
      if migrate(path, output / "files", returned, rails_template=Path(template), verify=True) != exported:
          sys.exit("Return verification failed")
      with closing(sqlite3.connect(returned / DATABASE)) as db:
          if db.execute("SELECT 1 FROM sqlite_schema WHERE name GLOB 'python_*'").fetchone():
              sys.exit("Unexpected standalone schema")
          seq = db.execute("SELECT seq FROM sqlite_sequence WHERE name='tokens'").fetchone()[0]
          item = db.execute("SELECT subject,estimated_hours FROM issues WHERE id=?", (issue,)).fetchone()
          db.row_factory = sqlite3.Row
          record = dict(db.execute("SELECT * FROM attachments WHERE id=?", (attachment,)).fetchone())
      if run("verify").returncode != 1:
          sys.exit("A changed download count was accepted")
      print(json.dumps(dict(json.loads(copied.stdout), record=record, issue=item, sequence=seq,
                            download=digest)))
    PYTHON
  end
end
