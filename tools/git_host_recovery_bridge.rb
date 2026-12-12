# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'json'
require 'redmine/git_host/recovery_apply'

ENV.keys.grep(/\AGIT_/).each { |key| ENV.delete(key) }
ENV.update(
  'GIT_NO_LAZY_FETCH' => '1', 'GIT_NO_REPLACE_OBJECTS' => '1',
  'GIT_OPTIONAL_LOCKS' => '0', 'GIT_TERMINAL_PROMPT' => '0',
  'GIT_CONFIG_NOSYSTEM' => '1', 'GIT_CONFIG_GLOBAL' => File::NULL,
  'GIT_CONFIG_COUNT' => '1', 'GIT_CONFIG_KEY_0' => 'protocol.allow',
  'GIT_CONFIG_VALUE_0' => 'never'
)

begin
  raise ArgumentError, 'Invalid recovery arguments' unless ARGV.length == 3 && Rails.env.production?

  puts JSON.generate(Redmine::GitHost::RecoveryApply.call(*ARGV))
rescue StandardError
  puts JSON.generate(status: 'failed')
  exit 1
end
