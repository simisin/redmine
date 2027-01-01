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

  def test_incoming_mail_issue_fields_match_rails_on_creation_and_reply
    unless ActiveRecord::Base.connection_db_config.adapter == 'sqlite3' ||
        (ENV['REDMINE_SERVER_TEST_INCOMING_READER'] && ENV['REDMINE_SERVER_TEST_INCOMING_WRITER'])
      skip 'Requires dedicated mail roles'
    end

    sender = User.find(2)
    sender.update_column(:admin, true)
    shared = Version.create!(:project => Project.find(2), :name => 'Mail release', :sharing => 'system')
    field = IssueCustomField.create!(:name => 'Mail platforms', :field_format => 'list', :is_for_all => true,
                                     :multiple => true, :possible_values => ['Web', 'Web, mobile', 'CLI'],
                                     :tracker_ids => [1])
    release = IssueCustomField.create!(:name => 'Mail release', :field_format => 'version', :is_for_all => true,
                                       :tracker_ids => [1])
    key = SecureRandom.hex(20)
    with_settings :mail_handler_api_enabled => '1', :mail_handler_api_key => key, :rest_api_enabled => '0',
                  :notified_events => [], :webhooks_enabled => '0', :user_format => 'firstname_lastname' do
      create = "From: #{sender.mail}\r\nSubject: Field selection\r\n\r\nProject: ecookbook\r\n" \
               "Tracker: Bug\r\nAssigned to: #{sender.name}\r\nTarget version: #{shared.name}\r\n" \
               "Mail platforms: web, mobile, CLI\r\nMail release: #{shared.name}\r\nDetails"
      reply = "From: #{sender.mail}\r\nSubject: [#ISSUE]\r\n\r\nAssignee: #{User.find(3).mail}\r\n" \
              "Mail platforms: CLI\r\nMail release: 1.0\r\nRevised"
      options = {:allow_override => 'all', :no_notification => '1'}
      issue = MailHandler.receive(create, options)
      assert_kind_of Issue, issue
      snapshot = lambda do
        issue.reload
        [issue.assigned_to_id, issue.fixed_version_id, issue.custom_field_value(field).sort,
         issue.custom_field_value(release), issue.description.strip]
      end
      initial = snapshot.call
      assert_equal [sender.id, shared.id, ['CLI', 'Web, mobile'], shared.id.to_s, 'Details'], initial
      journal = MailHandler.receive(reply.sub('ISSUE', issue.id.to_s), options)
      assert_kind_of Journal, journal
      updated = snapshot.call
      assert_equal [3, shared.id, ['CLI'], '2', 'Details'], updated
      assert_equal [initial, updated, journal.notes.strip], mail_fields([key, create, reply, field.id, release.id])
    end
  ensure
    User.current = nil
    field&.destroy!
    release&.destroy!
    shared&.destroy!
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

  def run_incoming_script(payload, script)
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
      #{script}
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
          run(database, json.load(sys.stdin))
    PYTHON
  end

  def archived_replies(payload)
    run_incoming_script(payload, <<~PYTHON)
      def run(database, payload):
          directory, key, sender, ids = payload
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

  def mail_fields(payload)
    run_incoming_script(payload, <<~PYTHON)
      def run(database, payload):
          key, create, reply, field, release = payload
          service = Incoming(database, "relay.example")
          results = []
          for creating in (True, False):
              message = create if creating else reply.replace("ISSUE", str(iid))
              form = urlencode({"key": key, "email": message, "allow_override": "all", "no_notification": "1"})
              assert service.dispatch(True, form.encode(), []) == (201, b"")
              with service.transaction() as db:
                  iid, uid, vid, description = db.execute(
                      "SELECT id,assigned_to_id,fixed_version_id,description FROM issues "
                      "WHERE subject=? ORDER BY id DESC LIMIT 1", ("Field selection",)).fetchone()
                  rows = db.execute("SELECT custom_field_id,value FROM custom_values WHERE customized_type='Issue' "
                                    "AND customized_id=? AND custom_field_id IN (?,?)", (iid, field, release)).fetchall()
                  results.append([uid, vid, sorted(v for fid, v in rows if fid == field),
                                  next(v for fid, v in rows if fid == release), description.strip()])
                  if not creating:
                      results.append(db.execute("SELECT notes FROM journals WHERE journalized_type='Issue' "
                                                "AND journalized_id=? ORDER BY id DESC LIMIT 1", (iid,)).fetchone()[0].strip())
          print(json.dumps(results))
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
