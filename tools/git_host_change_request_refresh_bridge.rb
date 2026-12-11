# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'json'
require 'redmine/git_host/change_request_refresh_bridge'

begin
  bridge = Redmine::GitHost::ChangeRequestRefreshBridge
  decimal = ->(value) { value.match?(/\A[1-9][0-9]{0,18}\z/) && value.to_i <= bridge::MAX_ID }
  result = case ARGV
           in ['next', connection_id] if decimal.call(connection_id)
             bridge.next_request(connection_id.to_i)
           in ['complete', connection_id, request_id, run_id] if decimal.call(connection_id) && decimal.call(request_id)
             bridge.complete(connection_id.to_i, request_id.to_i, run_id)
           in ['fail', connection_id, request_id, run_id, code] if decimal.call(connection_id) && decimal.call(request_id)
             bridge.fail_request(connection_id.to_i, request_id.to_i, run_id, code)
           in ['retry_failed', connection_id, request_id, old_run_id, new_run_id,
               project_id, provider, instance, external_id] if decimal.call(connection_id) && decimal.call(request_id) && decimal.call(project_id)
             bridge.retry_failed(connection_id.to_i, request_id.to_i, old_run_id, new_run_id,
                                 project_id: project_id.to_i, provider: provider,
                                 provider_instance: instance, external_repository_id: external_id)
           in ['inspect_failed', connection_id, request_id,
               project_id, provider, instance, external_id] if decimal.call(connection_id) && decimal.call(request_id) && decimal.call(project_id)
             bridge.inspect_failed(connection_id.to_i, request_id.to_i,
                                   project_id: project_id.to_i, provider: provider,
                                   provider_instance: instance, external_repository_id: external_id)
           else
             raise bridge::Refused
           end
  puts JSON.generate(result)
rescue StandardError
  puts JSON.generate(status: 'unavailable')
  exit 1
end
