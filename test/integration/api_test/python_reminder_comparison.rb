# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

module PythonReminderComparison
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

  private

  def reminder_links(html)
    Nokogiri::HTML.fragment(html).css('a').map {|link| [link['href'], link.text]}
  end

  def reminder_messages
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
    script = <<~PYTHON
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
    output, error, status = Open3.capture3(
      settings, *python, '-I', '-B', '-c', script, Rails.root.join('tools').to_s, Time.current.to_i.to_s
    )
    assert status.success?, error.lines.last
    JSON.parse(output)
  end
end
