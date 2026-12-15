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
           when ['apply', 2]
             data = JSON.parse(ARGV[1], max_nesting: 4)
             raise bridge::Refused unless data.is_a?(Hash) && data.keys.sort == bridge::APPLY_KEYS.sort &&
                                          JSON.generate(data.sort.to_h) == ARGV[1]

             bridge.apply(data)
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
