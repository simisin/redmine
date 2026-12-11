# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'json'
require 'redmine/git_host/change_request_discovery_snapshot_bridge'

begin
  bridge = Redmine::GitHost::ChangeRequestDiscoverySnapshotBridge
  decimal = ->(value) { value.match?(/\A[1-9][0-9]{0,18}\z/) && value.to_i <= bridge::MAX_ID }
  metadata = lambda do
    {
      connection_id: ARGV[1].to_i, project_id: ARGV[3].to_i,
      provider: ARGV[4], provider_instance: ARGV[5],
      external_repository_id: ARGV[6], repository_path: ARGV[7],
      external_project_id: ARGV[8] == '-' ? nil : ARGV[8], token_file: ARGV[9]
    }
  end
  raise bridge::Refused unless ARGV.all? { |arg| arg.bytesize <= 4096 } &&
                               decimal.call(ARGV[1].to_s) && decimal.call(ARGV[3].to_s) &&
                               bridge.valid_run_id?(ARGV[2])

  result = if ARGV.size == 12 && ARGV[0] == 'lookup' &&
              bridge::STATES.include?(ARGV[10]) && bridge::SHA256.match?(ARGV[11])
             bridge.lookup(metadata.call, ARGV[2], ARGV[10], ARGV[11])
           elsif ARGV.size == 13 && ARGV[0] == 'lookup' && ARGV[12] == '2' &&
                 ARGV[10] == 'open' && bridge::SHA256.match?(ARGV[11])
             bridge.lookup(metadata.call, ARGV[2], ARGV[10], ARGV[11], pages: 2)
           elsif ARGV.size == 16 && ARGV[0] == 'persist' &&
                 bridge::STATES.include?(ARGV[10]) && ARGV[11].match?(/\A(?:0|10|[1-9])\z/) &&
                 bridge::SHA256.match?(ARGV[13]) && bridge::SHA256.match?(ARGV[15])
             bridge.persist(metadata.call, ARGV[2], ARGV[10], ARGV[11].to_i,
                            ARGV[12], bridge.parse_rows(ARGV[14]), ARGV[13], ARGV[15])
           elsif ARGV.size == 19 && ARGV[0] == 'persist' && ARGV[10] == 'open' &&
                 ARGV[11].match?(/\A(?:0|10|[1-9])\z/) && ARGV[16] == '2' &&
                 ARGV[17].match?(/\A(?:0|10|[1-9])\z/) &&
                 bridge::SHA256.match?(ARGV[13]) && bridge::SHA256.match?(ARGV[15]) &&
                 bridge::SHA256.match?(ARGV[18])
             bridge.persist(metadata.call, ARGV[2], ARGV[10], ARGV[11].to_i,
                            ARGV[12], bridge.parse_rows(ARGV[14], pages: 2), ARGV[13], ARGV[15],
                            pages: 2, second_count: ARGV[17].to_i, continuation_digest: ARGV[18])
           else
             raise bridge::Refused
           end
  puts JSON.generate(result)
rescue StandardError
  puts JSON.generate(status: 'unavailable')
  exit 1
end
