# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'json'
require 'redmine/git_host/change_request_readback_bridge'

begin
  raise ArgumentError unless ARGV.size == 2 && ARGV.all? { |value| value.match?(/\A[1-9][0-9]{0,18}\z/) }

  result = Redmine::GitHost::ChangeRequestReadbackBridge.details(ARGV[0].to_i, ARGV[1].to_i)
  puts JSON.generate(result)
rescue StandardError
  puts JSON.generate(status: 'unavailable')
  exit 1
end
