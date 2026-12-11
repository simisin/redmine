# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../../../test_helper'
require 'base64'
require 'stringio'
require 'redmine/git_host/change_request_observation'

class Redmine::GitHost::ChangeRequestIngressTest < ActiveSupport::TestCase
  BITBUCKET_ID = '{673a6070-3421-46c9-9d48-90745f7bfe8e}'
  AZURE_ID = 'f5f5f5f5-aaaa-bbbb-cccc-d6d6d6d6d6d6'
  GITLAB_KEY = 'synthetic-gitlab-change-request-key'
  EVENT_TIME = '2026-12-10T01:02:03Z'

  setup do
    @project = Project.find('ecookbook')
    @receiver = Redmine::GitHost::BodyGate.new(Redmine::GitHost::Ingress.new)
  end

  def test_github_pull_request_is_journaled_once_without_changing_issues
    connection = sync_connection('github', '12345', 'github.com', 'github-secret')
    payload = github_payload
    body = JSON.generate(payload)
    headers = github_headers(body, 'gh-pr-1')
    issue_count = Issue.count

    assert_equal 202, deliver(connection, body, headers).first
    event = connection.change_request_events.sole
    refresh = GitHostChangeRequestRefreshRequest.where(git_host_connection_id: connection.id).sole
    assert_equal [7, 'Fix issue #5', 'open', 'opened', 'https://github.com/example/sync/pull/7'],
                 [event.number, event.title, event.state, event.action, event.url]
    assert_equal [event.id, 7, Redmine::GitHost::DbIdentity.sha256(connection)],
                 [refresh.git_host_change_request_event_id, refresh.number, refresh.db_identity_sha256]
    assert_match GitHostChangeRequestRefreshRequest::UUID_V4, refresh.run_id
    assert_equal 'ignored', event.git_host_delivery.sync_status
    assert_equal issue_count, Issue.count

    assert_equal 200, deliver(connection, body, headers).first
    assert_equal 200, deliver(connection, body, github_headers(body, 'gh-pr-2')).first
    assert_equal 1, connection.change_request_events.count
    assert_equal 1, connection.deliveries.count
    assert_equal 1, GitHostChangeRequestRefreshRequest.where(git_host_connection_id: connection.id).count

    changed = github_payload
    changed['repository']['id'] = 67890
    wrong_body = JSON.generate(changed)
    assert_equal 403, deliver(connection, wrong_body, github_headers(wrong_body, 'gh-pr-wrong')).first
    assert_equal 1, connection.change_request_events.count
  end

  def test_gitlab_merge_request_is_journaled_and_bound_to_project
    connection = sync_connection('gitlab', '12345', 'gitlab.example.test', gitlab_secret)
    body = JSON.generate(gitlab_payload)

    assert_equal 202, deliver(connection, body, gitlab_headers(body, 'gl-mr-1')).first
    event = connection.change_request_events.sole
    assert_equal event.id, GitHostChangeRequestRefreshRequest.where(git_host_connection_id: connection.id)
                                                     .sole.git_host_change_request_event_id
    assert_equal [8, 'Merge update', 'merged', 'merged', 'https://gitlab.example.test/group/sync/-/merge_requests/8'],
                 [event.number, event.title, event.state, event.action, event.url]

    changed = gitlab_payload
    changed['project']['id'] = 12346
    wrong_body = JSON.generate(changed)
    assert_equal 400, deliver(connection, wrong_body, gitlab_headers(wrong_body, 'gl-mr-2')).first

    changed['project_id'] = 12346
    wrong_body = JSON.generate(changed)
    assert_equal 403, deliver(connection, wrong_body, gitlab_headers(wrong_body, 'gl-mr-3')).first
    assert_equal 1, connection.change_request_events.count
  end

  def test_out_of_order_github_events_remain_separate_receipts
    connection = sync_connection('github', '12345', 'github.com', 'github-secret')
    recent = github_payload
    recent['action'] = 'edited'
    recent['pull_request']['title'] = 'New title'
    recent['pull_request']['updated_at'] = '2026-12-10T04:00:00Z'
    recent_body = JSON.generate(recent)
    assert_equal 202, deliver(connection, recent_body, github_headers(recent_body, 'recent')).first

    old_body = JSON.generate(github_payload)
    assert_equal 202, deliver(connection, old_body, github_headers(old_body, 'old')).first

    assert_equal ['New title', 'Fix issue #5'], connection.change_request_events.order(:id).pluck(:title)
    assert_equal 2, connection.change_request_events.count
  end

  def test_bitbucket_pull_request_is_journaled_and_wrong_repository_is_rejected
    connection = sync_connection('bitbucket', BITBUCKET_ID, 'bitbucket.org', 'bitbucket-secret')
    body = JSON.generate(bitbucket_payload)

    assert_equal 202, deliver(connection, body, bitbucket_headers(body, 'bb-pr-1')).first
    event = connection.change_request_events.sole
    assert_equal event.id, GitHostChangeRequestRefreshRequest.where(git_host_connection_id: connection.id)
                                                     .sole.git_host_change_request_event_id
    assert_equal [9, 'Ship release', 'merged', 'merged', 'https://bitbucket.org/workspace/repo/pull-requests/9'],
                 [event.number, event.title, event.state, event.action, event.url]

    changed = bitbucket_payload
    changed['repository']['uuid'] = '{00000000-3421-46c9-9d48-90745f7bfe8e}'
    wrong_body = JSON.generate(changed)
    assert_equal 403, deliver(connection, wrong_body, bitbucket_headers(wrong_body, 'bb-pr-2')).first
    assert_equal 1, connection.change_request_events.count
  end

  def test_azure_pull_request_is_journaled_and_wrong_repository_is_rejected
    connection = sync_connection('azure_devops', AZURE_ID, 'dev.azure.com/example', 'user:azure-secret')
    body = JSON.generate(azure_payload)

    assert_equal 202, deliver(connection, body, azure_headers).first
    event = connection.change_request_events.sole
    assert_equal event.id, GitHostChangeRequestRefreshRequest.where(git_host_connection_id: connection.id)
                                                     .sole.git_host_change_request_event_id
    assert_equal [10, 'Azure change', 'open', 'opened', 'https://dev.azure.com/example/project/_git/repo/pullrequest/10'],
                 [event.number, event.title, event.state, event.action, event.url]

    changed = azure_payload
    changed['id'] = 'bbbbbbbb-cccc-dddd-eeee-ffffffffffff'
    changed['resource']['repository']['id'] = '00000000-aaaa-bbbb-cccc-d6d6d6d6d6d6'
    assert_equal 403, deliver(connection, JSON.generate(changed), azure_headers).first
    assert_equal 1, connection.change_request_events.count
  end

  def test_invalid_known_event_and_unsupported_event_cannot_create_journal_row
    connection = sync_connection('github', '12345', 'github.com', 'github-secret')
    invalid = github_payload
    invalid['pull_request']['title'] = "bad\0title"
    body = JSON.generate(invalid)
    assert_equal 400, deliver(connection, body, github_headers(body, 'invalid')).first
    assert_equal 0, connection.deliveries.count

    invalid['pull_request']['title'] = ' '
    body = JSON.generate(invalid)
    assert_equal 400, deliver(connection, body, github_headers(body, 'blank-title')).first
    assert_equal 0, connection.deliveries.count

    assert_equal 202, deliver(connection, 'other event', github_headers('other event', 'unknown', 'issues')).first
    assert_equal 'ignored', connection.deliveries.sole.sync_status
    assert_equal 0, connection.change_request_events.count
    assert_equal 0, GitHostChangeRequestRefreshRequest.where(git_host_connection_id: connection.id).count
  end

  def test_receipt_only_connection_keeps_change_request_as_ignored_receipt
    connection = GitHostConnection.new(project: @project, provider: 'github')
    connection.secret = 'receipt-secret'
    connection.save!
    body = JSON.generate(github_payload)

    assert_equal 202, deliver(connection, body, github_headers(body, 'receipt-only', 'pull_request', secret: 'receipt-secret')).first
    assert_equal 0, connection.change_request_events.count
    assert_equal 'ignored', connection.deliveries.sole.sync_status
    assert_equal 0, GitHostChangeRequestRefreshRequest.where(git_host_connection_id: connection.id).count
  end

  def test_push_receipt_does_not_enqueue_change_request_refresh
    connection = sync_connection('github', '12345', 'github.com', 'github-secret')
    payload = {
      'repository' => {'id' => 12345, 'full_name' => 'example/sync', 'html_url' => 'https://github.com/example/sync'},
      'deleted' => false, 'forced' => false, 'ref' => 'refs/heads/main', 'after' => 'a' * 40
    }
    body = JSON.generate(payload)
    assert_equal 202, deliver(connection, body, github_headers(body, 'push-only', 'push')).first
    assert_equal 1, connection.deliveries.count
    assert_equal 0, connection.change_request_events.count
    assert_equal 0, GitHostChangeRequestRefreshRequest.where(git_host_connection_id: connection.id).count
  end

  def test_queue_insert_failure_rolls_back_signed_delivery_and_event
    connection = sync_connection('github', '12345', 'github.com', 'github-secret')
    body = JSON.generate(github_payload)
    with_queue_failure do
      assert_raises(RuntimeError) { deliver(connection, body, github_headers(body, 'queue-failure')) }
    end
    assert_equal 0, connection.deliveries.count
    assert_equal 0, connection.change_request_events.count
    assert_equal 0, GitHostChangeRequestRefreshRequest.where(git_host_connection_id: connection.id).count
  end

  def test_observation_orders_signed_events_and_rejects_same_time_conflicts_on_all_hosts
    {
      'github' => ['12345', 'github.com', 'github-secret', 7],
      'gitlab' => ['12345', 'gitlab.example.test', gitlab_secret, 8],
      'bitbucket' => [BITBUCKET_ID, 'bitbucket.org', 'bitbucket-secret', 9],
      'azure_devops' => [AZURE_ID, 'dev.azure.com/example', 'user:azure-secret', 10]
    }.each do |provider, (external_id, instance, secret, number)|
      connection = sync_connection(provider, external_id, instance, secret)
      recent_body, recent_headers = observation_fixture(provider, 'latest', '2026-12-10T04:00:00Z', :updated)
      old_body, old_headers = observation_fixture(provider, 'old', '2026-12-10T01:00:00Z', :created)
      same_body, same_headers = observation_fixture(provider, 'latest', '2026-12-10T04:00:00Z', :created)
      conflict_body, conflict_headers = observation_fixture(provider, 'conflict', '2026-12-10T04:00:00Z', :updated)

      assert_equal 202, deliver(connection, recent_body, recent_headers).first, provider
      assert_equal 202, deliver(connection, old_body, old_headers).first, provider
      assert_equal 202, deliver(connection, same_body, same_headers).first, provider
      observation = Redmine::GitHost::ChangeRequestObservation.resolve(connection, number)
      assert_equal 'observed', observation[:status], provider
      assert_equal 'latest', observation[:title], provider
      assert_equal false, observation[:authoritative], provider
      assert_equal 3, connection.change_request_events.count, provider

      assert_equal 202, deliver(connection, conflict_body, conflict_headers).first, provider
      observation = Redmine::GitHost::ChangeRequestObservation.resolve(connection, number)
      assert_equal 'conflict', observation[:status], provider
      assert_equal false, observation[:authoritative], provider
      assert_not observation.key?(:state), provider
      assert_not observation.key?(:title), provider
      assert_not observation.key?(:url), provider
    end
  end

  def test_observation_caps_identical_equal_timestamp_events
    connection = sync_connection('github', '12345', 'github.com', 'github-secret')
    timestamp = Time.iso8601('2026-12-10T04:00:00Z')

    101.times do |index|
      digest = Digest::SHA256.hexdigest(index.to_s)
      delivery = connection.deliveries.create!(
        delivery_id: "observation-cap-#{index}", body_sha256: digest,
        replay_key: "body:#{digest}", received_at: Time.current
      )
      connection.change_request_events.create!(
        git_host_delivery: delivery, number: 7, title: 'same', state: 'open', action: 'updated',
        url: 'https://github.com/example/sync/pull/7', event_at: timestamp
      )
      next unless index == 99

      assert_equal 'observed', Redmine::GitHost::ChangeRequestObservation.resolve(connection, 7)[:status]
    end

    observation = Redmine::GitHost::ChangeRequestObservation.resolve(connection, 7)
    assert_equal 'indeterminate', observation[:status]
    assert_equal false, observation[:authoritative]
    assert_not observation.key?(:state)
  end

  private

  def with_queue_failure
    target = GitHostChangeRequestRefreshRequest.singleton_class
    original = target.instance_method(:create!)
    target.send(:define_method, :create!) { |**_attributes| raise 'synthetic queue failure' }
    yield
  ensure
    target.send(:define_method, :create!, original)
  end

  def sync_connection(provider, external_id, instance, secret)
    repository = Repository::Git.create!(project: @project, identifier: "#{provider}-pr", url: "/tmp/#{provider}-pr.git")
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
      'action_dispatch.request.path_parameters' => {project_id: @project.identifier, public_id: connection.public_id},
      'REQUEST_METHOD' => 'POST',
      'PATH_INFO' => "/projects/#{@project.identifier}/git_host_connections/#{connection.public_id}/deliveries",
      'rack.input' => StringIO.new(body),
      'CONTENT_LENGTH' => body.bytesize.to_s,
      Redmine::GitHost::Ingress::RAW_HEADERS_KEY => headers,
      Redmine::GitHost::Ingress::TLS_VERIFIED_KEY => true
    )
  end

  def github_headers(body, id, event = 'pull_request', secret: 'github-secret')
    signature = "sha256=#{OpenSSL::HMAC.hexdigest('SHA256', secret, body)}"
    [['X-Hub-Signature-256', signature], ['X-GitHub-Delivery', id], ['X-GitHub-Event', event]]
  end

  def github_payload
    {
      'action' => 'opened', 'number' => 7,
      'repository' => {'id' => 12345, 'full_name' => 'example/sync', 'html_url' => 'https://github.com/example/sync'},
      'pull_request' => {'number' => 7, 'title' => 'Fix issue #5', 'state' => 'open', 'merged' => false, 'updated_at' => EVENT_TIME}
    }
  end

  def gitlab_secret
    'whsec_' + Base64.strict_encode64(GITLAB_KEY)
  end

  def gitlab_headers(body, id)
    timestamp = Time.now.to_i.to_s
    signature = Base64.strict_encode64(OpenSSL::HMAC.digest('SHA256', GITLAB_KEY, "#{id}.#{timestamp}.#{body}"))
    [['webhook-id', id], ['webhook-timestamp', timestamp], ['webhook-signature', "v1,#{signature}"],
     ['X-Gitlab-Event', 'Merge Request Hook']]
  end

  def gitlab_payload
    {
      'object_kind' => 'merge_request', 'event_type' => 'merge_request', 'project_id' => 12345,
      'project' => {'id' => 12345, 'path_with_namespace' => 'group/sync', 'web_url' => 'https://gitlab.example.test/group/sync'},
      'object_attributes' => {'iid' => 8, 'title' => 'Merge update', 'state' => 'merged', 'action' => 'merge', 'updated_at' => EVENT_TIME}
    }
  end

  def bitbucket_headers(body, id, event = 'pullrequest:fulfilled')
    signature = "sha256=#{OpenSSL::HMAC.hexdigest('SHA256', 'bitbucket-secret', body)}"
    [['X-Hub-Signature', signature], ['X-Request-UUID', id], ['X-Event-Key', event]]
  end

  def bitbucket_payload
    {
      'repository' => {'uuid' => BITBUCKET_ID, 'scm' => 'git', 'full_name' => 'workspace/repo',
                       'links' => {'html' => {'href' => 'https://bitbucket.org/workspace/repo'}}},
      'pullrequest' => {'id' => 9, 'title' => 'Ship release', 'state' => 'MERGED', 'updated_on' => EVENT_TIME}
    }
  end

  def azure_headers
    [['Authorization', "Basic #{Base64.strict_encode64('user:azure-secret')}"]]
  end

  def azure_payload
    {
      'id' => 'aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee', 'eventType' => 'git.pullrequest.created',
      'publisherId' => 'tfs', 'createdDate' => EVENT_TIME,
      'resource' => {'repository' => {'id' => AZURE_ID, 'remoteUrl' => 'https://dev.azure.com/example/project/_git/repo'},
                     'pullRequestId' => 10, 'title' => 'Azure change', 'status' => 'active'},
      'resourceContainers' => {'account' => {'baseUrl' => 'https://dev.azure.com/example/'}}
    }
  end

  def observation_fixture(provider, title, event_time, phase)
    case provider
    when 'github'
      payload = github_payload
      payload['action'] = phase == :created ? 'opened' : 'edited'
      payload['pull_request']['title'] = title
      payload['pull_request']['updated_at'] = event_time
      body = JSON.generate(payload)
      [body, github_headers(body, "gh-observation-#{phase}-#{title}")]
    when 'gitlab'
      payload = gitlab_payload
      payload['object_attributes']['state'] = 'opened'
      payload['object_attributes']['action'] = phase == :created ? 'open' : 'update'
      payload['object_attributes']['title'] = title
      payload['object_attributes']['updated_at'] = event_time
      body = JSON.generate(payload)
      [body, gitlab_headers(body, "gl-observation-#{phase}-#{title}")]
    when 'bitbucket'
      payload = bitbucket_payload
      payload['pullrequest']['state'] = 'OPEN'
      payload['pullrequest']['title'] = title
      payload['pullrequest']['updated_on'] = event_time
      payload['pullrequest']['description'] = 'Created event' if phase == :created
      body = JSON.generate(payload)
      event = phase == :created ? 'pullrequest:created' : 'pullrequest:updated'
      [body, bitbucket_headers(body, "bb-observation-#{phase}-#{title}", event)]
    when 'azure_devops'
      payload = azure_payload
      payload['id'] = SecureRandom.uuid
      payload['eventType'] = phase == :created ? 'git.pullrequest.created' : 'git.pullrequest.updated'
      payload['resource']['title'] = title
      payload['createdDate'] = event_time
      [JSON.generate(payload), azure_headers]
    end
  end
end
