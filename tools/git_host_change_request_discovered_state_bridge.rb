# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'json'
require 'redmine/git_host/change_request_discovered_state_bridge'

begin
  bridge = Redmine::GitHost::ChangeRequestDiscoveredStateBridge
  source = bridge::SOURCE
  decimal = ->(value) { value.match?(/\A[1-9][0-9]{0,18}\z/) && value.to_i <= source::MAX_ID }
  raise bridge::Refused unless ARGV.all? { |arg| arg.bytesize <= 4096 } &&
                               [1, 4, 5].all? { |index| decimal.call(ARGV[index].to_s) } &&
                               source.valid_run_id?(ARGV[2]) && source.valid_run_id?(ARGV[3]) &&
                               ARGV[2] != ARGV[3] && source::SHA256.match?(ARGV[12].to_s)

  metadata = {
    connection_id: ARGV[1].to_i, project_id: ARGV[5].to_i,
    provider: ARGV[6], provider_instance: ARGV[7],
    external_repository_id: ARGV[8], repository_path: ARGV[9],
    external_project_id: ARGV[10] == '-' ? nil : ARGV[10], token_file: ARGV[11]
  }
  result = if ARGV.length == 13 && ARGV[0] == 'lookup'
             bridge.lookup(metadata, ARGV[2], ARGV[3], ARGV[4].to_i, ARGV[12])
           elsif ARGV.length == 16 && ARGV[0] == 'persist' &&
                 bridge::STATES.include?(ARGV[13]) && source::SHA256.match?(ARGV[15])
             bridge.persist(metadata, ARGV[2], ARGV[3], ARGV[4].to_i,
                            ARGV[13], ARGV[14], ARGV[12], ARGV[15])
           else
             raise bridge::Refused
           end
  puts JSON.generate(result)
rescue StandardError
  puts JSON.generate(status: 'unavailable')
  exit 1
end
