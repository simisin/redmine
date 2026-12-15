# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'json'
require 'redmine/git_host/push_head_apply_bridge'

begin
  bridge = Redmine::GitHost::PushHeadApplyBridge
  decimal = lambda do |text|
    text.is_a?(String) && text.match?(/\A[1-9][0-9]{0,18}\z/) && text.to_i <= bridge::MAX_ID
  end
  raise bridge::Refused unless ARGV.all? do |arg|
    arg.is_a?(String) && arg.valid_encoding? && arg.ascii_only? &&
      arg.bytesize.between?(1, 4096) && !arg.each_byte.any? { |byte| byte < 32 || byte == 127 }
  end

  result = case [ARGV[0], ARGV.length]
           when ['receipt', 4]
             raise bridge::Refused unless bridge::UUID4.match?(ARGV[1]) &&
                                          decimal.call(ARGV[2]) && decimal.call(ARGV[3])

             bridge.receipt(ARGV[1], ARGV[2].to_i, ARGV[3].to_i)
           when ['preflight', 4]
             raise bridge::Refused unless bridge::UUID4.match?(ARGV[1]) &&
                                          decimal.call(ARGV[2]) && decimal.call(ARGV[3])

             bridge.preflight(ARGV[1], ARGV[2].to_i, ARGV[3].to_i)
           when ['reconcile_receipt', 3]
             raise bridge::Refused unless bridge::UUID4.match?(ARGV[1]) && decimal.call(ARGV[2])

             bridge.reconcile_receipt(ARGV[1], ARGV[2].to_i)
           when ['reconcile_preflight', 3]
             raise bridge::Refused unless bridge::UUID4.match?(ARGV[1]) && decimal.call(ARGV[2])

             bridge.reconcile_preflight(ARGV[1], ARGV[2].to_i)
           when ['apply', 2]
             data = JSON.parse(ARGV[1], max_nesting: 4)
             raise bridge::Refused unless data.is_a?(Hash) && data.keys.sort == bridge::APPLY_KEYS.sort &&
                                          JSON.generate(data.sort.to_h) == ARGV[1]

             bridge.apply(data)
           when ['reconcile_commit', 2]
             data = JSON.parse(ARGV[1], max_nesting: 8)
             keys = %w[ticket_id application_id fresh_audit_id provider_uid provider_gid
                       observed proof_run_id proof_fingerprint proof_record_sha256 archive_id
                       archive_sha256 observation_output_sha256]
             sha_keys = %w[proof_fingerprint proof_record_sha256 archive_sha256
                           observation_output_sha256]
             valid = data.is_a?(Hash) && data.keys.sort == keys.sort &&
                     bridge.policy_canonical_json(data) == ARGV[1] &&
                     %w[ticket_id proof_run_id].all? do |key|
                       data[key].instance_of?(String) && bridge::UUID4.match?(data[key])
                     end
             valid &&= %w[application_id fresh_audit_id].all? { |key| bridge.valid_id?(data[key]) }
             valid &&= %w[provider_uid provider_gid].all? do |key|
               data[key].instance_of?(Integer) && data[key].between?(1, (2**31) - 1)
             end
             valid &&= sha_keys.all? do |key|
               data[key].instance_of?(String) && bridge::SHA256.match?(data[key])
             end
             valid &&= data['archive_id'].is_a?(String) &&
                        /\A#{Regexp.escape(data['proof_run_id'].to_s)}-[0-9a-f]{32}\z/.
                          match?(data['archive_id'])
             valid &&= data['observed'].is_a?(Hash)
             raise bridge::Refused unless valid

             bridge.reconcile_commit(data)
           when ['target', 2]
             raise bridge::Refused unless decimal.call(ARGV[1])

             bridge.target(ARGV[1].to_i)
           when ['import', 3]
             raise bridge::Refused unless decimal.call(ARGV[1]) && bridge::SHA1.match?(ARGV[2])

             bridge.import(ARGV[1].to_i, ARGV[2])
           when ['fail', 3]
             raise bridge::Refused unless decimal.call(ARGV[1])

             bridge.fail_application(ARGV[1].to_i, ARGV[2])
           else
             raise bridge::Refused
           end
  puts JSON.generate(result)
rescue StandardError
  puts JSON.generate(status: 'unavailable')
  exit 1
end
