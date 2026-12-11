# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'json'
require 'redmine/git_host/change_request_readback_bridge'

begin
  valid_id = ->(value) { value.match?(/\A[1-9][0-9]{0,18}\z/) && value.to_i <= Redmine::GitHost::ChangeRequestReadbackBridge::MAX_ID }
  valid_cursor = ->(value) { value.match?(/\A(?:0|[1-9][0-9]{0,18})\z/) && value.to_i <= Redmine::GitHost::ChangeRequestReadbackBridge::MAX_ID }
  result = if ARGV.size == 2 && ARGV.all? { |value| valid_id.call(value) }
             Redmine::GitHost::ChangeRequestReadbackBridge.details(ARGV[0].to_i, ARGV[1].to_i)
           elsif ARGV.size == 2 && ARGV[0] == 'binding' && valid_id.call(ARGV[1])
             Redmine::GitHost::ChangeRequestReadbackBridge.binding_details(ARGV[1].to_i)
           elsif ARGV.size == 3 && ARGV[0] == 'sync_binding' && valid_id.call(ARGV[1]) && valid_id.call(ARGV[2])
             Redmine::GitHost::ChangeRequestReadbackBridge.sync_binding(ARGV[1].to_i, ARGV[2].to_i)
           elsif ARGV.size == 3 && ARGV[0] == 'observed' && valid_id.call(ARGV[1])
             raw_numbers = ARGV[2] == '-' ? [] : ARGV[2].split(',', -1)
             raise ArgumentError unless raw_numbers.length <= 10 && raw_numbers.all? { |value| valid_id.call(value) }

             Redmine::GitHost::ChangeRequestReadbackBridge.observed_numbers(ARGV[1].to_i, raw_numbers.map(&:to_i))
           elsif ARGV.size == 3 && ARGV[0] == 'known_page' && valid_id.call(ARGV[1]) && valid_cursor.call(ARGV[2])
             Redmine::GitHost::ChangeRequestReadbackBridge.known_page(ARGV[1].to_i, ARGV[2].to_i)
           else
             raise ArgumentError
           end
  puts JSON.generate(result)
rescue StandardError
  puts JSON.generate(status: 'unavailable')
  exit 1
end
