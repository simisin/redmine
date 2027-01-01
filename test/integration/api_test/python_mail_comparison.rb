# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'tmpdir'

module PythonMailComparison
  def test_issue_reminders_match_rails
    with_settings :emails_header => '', :emails_footer => '', :plain_text_mail => '0',
                  :rest_api_enabled => '0', :default_language => 'en' do
      User.find(3).pref.update_attribute(:time_zone, 'UTC')
      User.find(3).update_column(:language, 'en')
      Issue.find(3).update_columns(:subject => 'Task <one> & more', :due_date => Date.current - 5)
      before = ActionMailer::Base.deliveries.size
      Mailer.with_synched_deliveries { Mailer.reminders(:users => [3], :days => 42) }
      deliveries = ActionMailer::Base.deliveries.drop(before)
      assert_equal 1, deliveries.size
      expected = deliveries.first
      actual = reminder_messages
      assert_equal 1, actual.size
      recipients, subject, text, html = actual.first
      assert_equal expected.to, recipients
      assert_equal expected.subject, subject
      assert_equal expected.text_part.decoded.gsub(/\s+/, ' ').strip, text.gsub(/\s+/, ' ').strip
      assert_equal reminder_links(expected.html_part.decoded), reminder_links(html)
      assert_includes html, 'Task &lt;one&gt; &amp; more'
    end
  end

  def test_incoming_mail_accepts_archived_rails_notifications
    unless ActiveRecord::Base.connection_db_config.adapter == 'sqlite3' ||
        (ENV['REDMINE_SERVER_TEST_INCOMING_READER'] && ENV['REDMINE_SERVER_TEST_INCOMING_WRITER'])
      skip 'Requires dedicated mail roles'
    end

    user = User.find(2)
    user.update_column(:admin, true)
    issue = Issue.find(1)
    journal = Journal.create!(:journalized => issue, :user => user, :notes => 'Private', :private_notes => true)
    key = SecureRandom.hex(20)
    with_settings :mail_handler_api_enabled => '1', :mail_handler_api_key => key, :rest_api_enabled => '0',
                  :mail_from => 'Team <sender@example.net>', :host_name => 'tracker.example.net',
                  :webhooks_enabled => '0' do
      Dir.mktmpdir do |directory|
        messages = [Mailer.issue_add(user, issue), Mailer.issue_edit(user, journal)]
        messages.each_with_index do |mail, index|
          File.open(File.join(directory, "#{index}.eml"), 'wb', 0o600) {|file| file.write(mail.encoded)}
        end
        ids = messages.map {|mail| "<#{mail.message_id}>"}
        result = archived_replies([directory, key, user.mail, ids])
        assert_equal [[1, 'Imported reply 0', 0], [1, 'Imported reply 1', 1]], result
      end
    end
  end

  private

  def reminder_links(html)
    Nokogiri::HTML.fragment(html).css('a').map {|link| [link['href'], link.text]}
  end

  def run_mail_script(script, payload=nil)
    config = ActiveRecord::Base.connection_db_config
    if config.adapter == 'sqlite3'
      settings = {'REDMINE_PYTHON_CORE_SQLITE_DB' => Rails.root.join(config.database).to_s}
      python = %w[python3 -S]
    else
      postgres = config.adapter == 'postgresql'
      settings = {
        'REDMINE_PYTHON_CORE_DB_ENGINE' => postgres ? 'postgresql' : 'mysql',
        'REDMINE_PYTHON_CORE_DB_SOCKET' => config.configuration_hash.fetch(postgres ? :host : :socket),
        'REDMINE_PYTHON_CORE_DB_NAME' => config.database,
        'REDMINE_PYTHON_CORE_DB_USER' => ENV.fetch('REDMINE_SERVER_TEST_READER')
      }
      python = [ENV.fetch('REDMINE_SERVER_TEST_PYTHON')]
    end
    if payload && config.adapter != 'sqlite3'
      settings['REDMINE_PYTHON_CORE_DB_USER'] = ENV.fetch('REDMINE_SERVER_TEST_INCOMING_READER')
      settings['REDMINE_PYTHON_CORE_DB_WRITER'] = ENV.fetch('REDMINE_SERVER_TEST_INCOMING_WRITER')
    end
    output, error, status = Open3.capture3(
      settings, *python, '-I', '-B', '-c', script, Rails.root.join('tools').to_s, Time.current.to_i.to_s,
      :stdin_data => JSON.generate(payload)
    )
    assert status.success?, error.lines.last
    JSON.parse(output)
  end

  def archived_replies(payload)
    run_mail_script(<<~PYTHON, payload)
      import json, sqlite3, sys, tempfile
      from contextlib import closing
      from email.message import EmailMessage
      from pathlib import Path
      from urllib.parse import urlencode
      sys.path.insert(0, sys.argv[1])
      from python_core_incoming import Incoming
      from python_core_issue_mail import initialize
      from python_core_server import configured_database
      directory, key, sender, ids = json.load(sys.stdin)
      database = configured_database()
      with tempfile.TemporaryDirectory() as scratch:
          if isinstance(database, Path):
              snapshot = Path(scratch).resolve() / "mail.sqlite3"
              with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as original:
                  with closing(sqlite3.connect(snapshot)) as copy:
                      original.backup(copy)
                      copy.execute("PRAGMA journal_mode=DELETE")
              database = snapshot
              initialize(database)
          service = Incoming(database, "relay.example", rails_archive=Path(directory).resolve())
          for index, parent in enumerate(ids):
              message = EmailMessage()
              message["From"] = sender
              message["Subject"] = "Re: [#2]"
              message["In-Reply-To"] = parent
              message["References"] = " ".join(ids[:index + 1])
              message.set_content(f"Imported reply {index}")
              form = urlencode({"key": key, "email": message.as_string(), "no_notification": "1"})
              assert service.dispatch(True, form.encode(), []) == (201, b"")
          with service.transaction() as db:
              print(json.dumps([list(row) for row in db.execute(
                  "SELECT journalized_id,notes,private_notes FROM journals WHERE notes IN (?,?) ORDER BY id",
                  ("Imported reply 0", "Imported reply 1"))]))
    PYTHON
  end

  def reminder_messages
    run_mail_script(<<~PYTHON)
      import json, sys
      from datetime import UTC, datetime
      sys.path.insert(0, sys.argv[1])
      from python_core_reminders import reminders
      from python_core_server import configured_database
      now = datetime.fromtimestamp(int(sys.argv[2]), UTC)
      messages = reminders(configured_database(), users=[3], days=42, now=now)
      print(json.dumps([[[a.addr_spec for a in m["To"].addresses], m["Subject"],
                         m.get_body(("plain",)).get_content(), m.get_body(("html",)).get_content()]
                        for m in messages]))
    PYTHON
  end
end
