# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../../../test_helper'
require 'base64'
require 'stringio'

class Redmine::GitHost::CloudPushIngressTest < ActiveSupport::TestCase
  BITBUCKET_ID = '{673a6070-3421-46c9-9d48-90745f7bfe8e}'
  AZURE_ID = 'f5f5f5f5-aaaa-bbbb-cccc-d6d6d6d6d6d6'
  BEFORE = 'a' * 40
  AFTER = 'b' * 40

  setup do
    @project = Project.find('ecookbook')
    @receiver = Redmine::GitHost::BodyGate.new(Redmine::GitHost::Ingress.new)
  end

  def test_bitbucket_push_is_pending_and_idempotent
    connection = sync_connection('bitbucket', BITBUCKET_ID, 'bitbucket.org', 'synthetic-bitbucket-secret')
    body = JSON.generate(bitbucket_payload)
    headers = bitbucket_headers(body)

    assert_equal 202, deliver(connection, body, headers).first
    record = connection.deliveries.sole
    assert_equal 'pending', record.sync_status
    assert_equal 'refs/heads/main', record.ref
    assert_equal BEFORE, record.before_sha
    assert_equal AFTER, record.after_sha
    record.before_sha = nil
    assert_not record.valid?
    record.reload
    assert_equal 200, deliver(connection, body, headers).first
    assert_equal 1, connection.deliveries.count

    different = bitbucket_payload
    different['push']['changes'][0]['new']['target']['hash'] = 'c' * 40
    changed_body = JSON.generate(different)
    assert_equal 409, deliver(connection, changed_body, bitbucket_headers(changed_body)).first
  end

  def test_bitbucket_wrong_repository_is_rejected_and_unsafe_changes_are_ignored
    connection = sync_connection('bitbucket', BITBUCKET_ID, 'bitbucket.org', 'synthetic-bitbucket-secret')
    wrong = bitbucket_payload
    wrong['repository']['uuid'] = '{00000000-3421-46c9-9d48-90745f7bfe8e}'
    wrong_body = JSON.generate(wrong)
    assert_equal 403, deliver(connection, wrong_body, bitbucket_headers(wrong_body)).first
    assert_equal 0, connection.deliveries.count

    forced = bitbucket_payload
    forced['push']['changes'][0]['forced'] = true
    forced_body = JSON.generate(forced)
    assert_equal 202, deliver(connection, forced_body, bitbucket_headers(forced_body, 'forced')).first
    assert_equal 'ignored', connection.deliveries.sole.sync_status

    invalid = bitbucket_payload
    invalid['push']['changes'][0]['new']['name'] = '../escape'
    invalid_body = JSON.generate(invalid)
    assert_equal 400, deliver(connection, invalid_body, bitbucket_headers(invalid_body, 'invalid')).first
  end

  def test_azure_push_is_pending_and_deletion_is_ignored
    connection = sync_connection('azure_devops', AZURE_ID, 'dev.azure.com/example', 'user:synthetic-password')
    body = JSON.generate(azure_payload)
    headers = azure_headers

    assert_equal 202, deliver(connection, body, headers).first
    record = connection.deliveries.sole
    assert_equal 'pending', record.sync_status
    assert_equal BEFORE, record.before_sha
    assert_equal AFTER, record.after_sha
    record.before_sha = nil
    assert_not record.valid?
    record.reload
    assert_equal 200, deliver(connection, body, headers).first

    deleted = azure_payload
    deleted['id'] = 'a0a0a0a0-bbbb-cccc-dddd-e1e1e1e1e1e2'
    deleted['resource']['refUpdates'][0]['newObjectId'] = '0' * 40
    assert_equal 202, deliver(connection, JSON.generate(deleted), headers).first
    assert_equal 'ignored', connection.deliveries.order(:id).last.sync_status
  end

  def test_azure_wrong_identity_and_malformed_ref_are_rejected
    connection = sync_connection('azure_devops', AZURE_ID, 'dev.azure.com/example', 'user:synthetic-password')
    wrong = azure_payload
    wrong['resourceContainers']['account']['baseUrl'] = 'https://dev.azure.com/other/'
    assert_equal 403, deliver(connection, JSON.generate(wrong), azure_headers).first
    assert_equal 0, connection.deliveries.count

    invalid = azure_payload
    invalid['resource']['refUpdates'][0]['name'] = 'refs/heads/../escape'
    assert_equal 400, deliver(connection, JSON.generate(invalid), azure_headers).first
  end

  private

  def sync_connection(provider, external_id, instance, secret)
    repository = Repository::Git.create!(
      project: @project, identifier: "#{provider}-sync", url: "/tmp/#{provider}-sync.git"
    )
    connection = GitHostConnection.new(
      project: @project, provider: provider, repository: repository,
      external_repository_id: external_id, provider_instance: instance, sync_enabled: true
    )
    connection.secret = secret
    Redmine::GitHost::RepositoryLock.with_lock(repository.id) { connection.save! }
    connection
  end

  def deliver(connection, body, headers)
    @receiver.call(
      'action_dispatch.request.path_parameters' => {
        project_id: @project.identifier, public_id: connection.public_id
      },
      'REQUEST_METHOD' => 'POST',
      'PATH_INFO' => "/projects/#{@project.identifier}/git_host_connections/#{connection.public_id}/deliveries",
      'rack.input' => StringIO.new(body),
      'CONTENT_LENGTH' => body.bytesize.to_s,
      Redmine::GitHost::Ingress::RAW_HEADERS_KEY => headers,
      Redmine::GitHost::Ingress::TLS_VERIFIED_KEY => true
    )
  end

  def bitbucket_headers(body, delivery_id = 'bb-delivery-1')
    signature = "sha256=#{OpenSSL::HMAC.hexdigest('SHA256', 'synthetic-bitbucket-secret', body)}"
    [['X-Hub-Signature', signature], ['X-Request-UUID', delivery_id], ['X-Event-Key', 'repo:push']]
  end

  def azure_headers
    [['Authorization', "Basic #{Base64.strict_encode64('user:synthetic-password')}"]]
  end

  def bitbucket_payload
    {
      'repository' => {
        'uuid' => BITBUCKET_ID, 'scm' => 'git', 'full_name' => 'workspace/repo',
        'links' => {'html' => {'href' => 'https://bitbucket.org/workspace/repo'}}
      },
      'push' => {'changes' => [{
        'created' => false, 'closed' => false, 'forced' => false,
        'new' => {'type' => 'branch', 'name' => 'main', 'target' => {'hash' => AFTER}},
        'old' => {'type' => 'branch', 'name' => 'main', 'target' => {'hash' => BEFORE}}
      }]}
    }
  end

  def azure_payload
    {
      'id' => 'a0a0a0a0-bbbb-cccc-dddd-e1e1e1e1e1e1',
      'eventType' => 'git.push', 'publisherId' => 'tfs',
      'resource' => {
        'repository' => {
          'id' => AZURE_ID,
          'remoteUrl' => 'https://dev.azure.com/example/project/_git/repo'
        },
        'refUpdates' => [{
          'name' => 'refs/heads/main', 'oldObjectId' => BEFORE, 'newObjectId' => AFTER
        }]
      },
      'resourceContainers' => {'account' => {'baseUrl' => 'https://dev.azure.com/example/'}}
    }
  end
end
