# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'json'
require 'redmine/git_host/push_head_audit_bridge'

begin
  bridge = Redmine::GitHost::PushHeadAuditBridge
  decimal = ->(value) { value.match?(/\A[1-9][0-9]{0,18}\z/) && value.to_i <= bridge::MAX_ID }
  identity = lambda do |values|
    raise bridge::Refused unless bridge.valid_identity?(values[0], values[1], values[2], values[3].to_i) &&
                                 decimal.call(values[3])

    [values[0], values[1], values[2], values[3].to_i]
  end
  raise bridge::Refused unless ARGV.all? do |arg|
    arg.is_a?(String) && arg.valid_encoding? && arg.ascii_only? &&
      arg.bytesize.between?(1, 4096) && !arg.each_byte.any? { |byte| byte < 32 || byte == 127 }
  end

  result = case [ARGV[0], ARGV.length]
           when ['reserve', 5]
             bridge.reserve(*identity.call(ARGV[1, 4]))
           when ['receipt', 5]
             bridge.receipt(*identity.call(ARGV[1, 4]))
           when ['abort', 6]
             raise bridge::Refused unless decimal.call(ARGV[5])

             bridge.abort(*identity.call(ARGV[1, 4]), ARGV[5].to_i)
           when ['final', 6]
             data = JSON.parse(ARGV[5], max_nesting: 4)
             raise bridge::Refused unless data.is_a?(Hash) && data.keys.sort == bridge::FINAL_KEYS.sort

             valid_values = data.values.all? do |value|
               value.nil? || value == true || value == false ||
                 value.is_a?(Integer) || (value.is_a?(String) && value.ascii_only?)
             end
             raise bridge::Refused unless valid_values && JSON.generate(data.sort.to_h) == ARGV[5]

             bridge.final_insert(*identity.call(ARGV[1, 4]), data)
           else
             raise bridge::Refused
           end
  puts JSON.generate(result)
rescue StandardError
  puts JSON.generate(status: 'unavailable')
  exit 1
end
