# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

# Run in a separate test process. Never open the verified return for writing.
require 'fileutils'
require 'pathname'

abort 'Expected the test environment' unless ENV['RAILS_ENV'] == 'test'
File.umask(0o077)
root = Pathname.new(ARGV.fetch(0)).realpath
returned = root.join('returned')
trial = root.join('rehearsal')
trial.mkdir(0o700)
database = trial.join('redmine.sqlite3')
FileUtils.copy_file(returned.join('redmine.sqlite3'), database)
FileUtils.cp_r(returned.join('files'), trial)
ENV['DATABASE_URL'] = "sqlite3:#{database}"
require_relative '../../config/environment'

config = ActiveRecord::Base.connection_db_config
abort 'Wrong rehearsal database' unless Rails.env.test? && config.adapter == 'sqlite3' && File.identical?(database, config.database)
Attachment.storage_path = trial.join('files').to_s
ActionMailer::Base.perform_deliveries = false
ActiveJob::Base.queue_adapter = :test

issue, upload, user = ARGV.drop(1).map {|value| Integer(value)}
headers = {'X-Redmine-API-Key' => $stdin.read}
path = "/issues/#{issue}.json"
download = "/attachments/download/#{upload}/return.txt"
guest = ActionDispatch::Integration::Session.new(Rails.application)
guest.get path
abort 'Private issue accessible' unless [401, 403, 404].include?(guest.response.status)
guest.get download
login_redirect = guest.response.status == 302 && URI.parse(guest.response.location).path == '/login'
abort 'Private upload accessible' unless login_redirect || [401, 403, 404].include?(guest.response.status)

client = ActionDispatch::Integration::Session.new(Rails.application)
client.get '/users/current.json', :headers => headers
abort 'Authentication failed' unless client.response.status == 200 && client.response.parsed_body.dig('user', 'id') == user
client.get path, :params => {:include => 'journals,attachments'}, :headers => headers
abort 'Issue unavailable' unless client.response.status == 200
record = client.response.parsed_body.fetch('issue')
abort 'Missing edit' unless record['subject'] == 'Edited in Python'
journal = record.fetch('journals').last
abort 'Missing history' unless journal['notes'] == 'Return trial' && journal.dig('user', 'id') == user
abort 'Missing attachment' unless record.fetch('attachments').any? {|item| item['id'] == upload && item['filename'] == 'return.txt'}
client.get download, :headers => headers
abort 'Download failed' unless client.response.status == 200 && client.response.body == 'New attachment'
client.put path, :params => {:issue => {:subject => 'Edited in Rails', :notes => 'Rehearsal'}}, :headers => headers, :as => :json
abort 'Update failed' unless client.response.status == 204
ActiveRecord::Base.connection_pool.disconnect!
puts 'Rails return verified'
