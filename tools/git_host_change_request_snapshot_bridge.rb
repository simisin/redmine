# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'json'
require 'redmine/git_host/change_request_provider_snapshot_bridge'

begin
  bridge = Redmine::GitHost::ChangeRequestProviderSnapshotBridge
  decimal = ->(value, zero) { value.match?(/\A(?:0|[1-9][0-9]{0,18})\z/) && value.to_i <= bridge::MAX_ID && (zero || value != '0') }
  metadata = lambda do
    {
      connection_id: ARGV[1].to_i, project_id: ARGV[3].to_i,
      provider: ARGV[4], provider_instance: ARGV[5],
      external_repository_id: ARGV[6], repository_path: ARGV[7],
      external_project_id: ARGV[8] == '-' ? nil : ARGV[8]
    }
  end
  result = if ARGV.size == 10 && ARGV[0] == 'lookup' &&
              decimal.call(ARGV[1], false) && bridge.valid_run_id?(ARGV[2]) &&
              decimal.call(ARGV[3], false) && bridge::SHA256.match?(ARGV[9]) &&
              ARGV.all? { |arg| arg.bytesize <= 512 }
             bridge.lookup(metadata.call, ARGV[2], ARGV[9])
           elsif ARGV.size == 14 && ARGV[0] == 'persist' &&
                 decimal.call(ARGV[1], false) && bridge.valid_run_id?(ARGV[2]) &&
                 decimal.call(ARGV[3], false) && decimal.call(ARGV[9], true) &&
                 %w[0 1].include?(ARGV[10]) && ARGV.all? { |arg| arg.bytesize <= 512 }
             bridge.persist(metadata.call, ARGV[2], ARGV[9].to_i, ARGV[10] == '1',
                            bridge.parse_rows(ARGV[12]), ARGV[11], ARGV[13])
           else
             raise bridge::Refused
           end
  puts JSON.generate(result)
rescue StandardError
  puts JSON.generate(status: 'unavailable')
  exit 1
end
