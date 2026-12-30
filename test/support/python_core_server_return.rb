# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

# The parent test has already verified a disposable restore on this local server.
abort 'Expected the test environment' unless ENV['RAILS_ENV'] == 'test'
target = ENV.fetch('REDMINE_RESTORE_TEST_DATABASE')
abort 'Expected an isolated target' unless target.match?(/\A[a-z][a-z0-9_]*_restore_test\z/)
require_relative '../../config/environment'

config = ActiveRecord::Base.connection_db_config
abort 'Unexpected source' unless config.database.end_with?('_test') && config.database != target
abort 'Expected a server' unless %w[postgresql mysql2 trilogy].include?(config.adapter)
ActiveRecord::Base.establish_connection(config.configuration_hash.merge(:database => target))
abort 'Wrong server database' unless ActiveRecord::Base.connection.current_database == target
Attachment.storage_path = File.realpath(ARGV.fetch(0))
ActionMailer::Base.perform_deliveries = false
ActiveJob::Base.queue_adapter = :test
issue, attachment, user, sequence = ARGV.drop(1).map {|value| Integer(value)}
headers = {'X-Redmine-API-Key' => $stdin.read}
path = "/issues/#{issue}.json"
client = ActionDispatch::Integration::Session.new(Rails.application)
client.get path
abort 'Private issue accessible' unless [401, 403, 404].include?(client.response.status)
client.get path, :params => {:include => 'journals'}, :headers => headers
abort 'Issue unavailable' unless client.response.status == 200
record = client.response.parsed_body.fetch('issue')
abort 'Issue edit lost' unless record['subject'] == 'Python 日本語'
journal = record.fetch('journals').last
abort 'Journal lost' unless journal['notes'] == 'Server trial' && journal.dig('user', 'id') == user
client.get "/attachments/download/#{attachment}", :headers => headers
abort 'File mismatch' unless client.response.status == 200 && client.response.body.b == (0...256).to_a.pack('C*')
client.put path, :params => {:issue => {:subject => 'Rails after restore'}}, :headers => headers, :as => :json
abort 'Server write failed' unless client.response.status == 204 && Issue.find(issue).subject == 'Rails after restore'
created = Token.create!(:user_id => user, :action => 'recovery')
abort 'Deleted token ID reused' unless created.id == sequence + 1
puts 'Native Rails return verified'
