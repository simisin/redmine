# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../../../test_helper'
require 'stringio'
require 'tempfile'

class Redmine::GitHost::IngressTest < ActiveSupport::TestCase
  GITHUB_SECRET = "It's a Secret to Everybody"
  GITHUB_BODY = 'Hello, World!'
  GITHUB_SIGNATURE = 'sha256=757107ea0eb2509fc211221cce984b8a37570b6d7586c22c46f4379c8b043e17'
  BITBUCKET_BODY = 'Hello World!'
  BITBUCKET_SIGNATURE = 'sha256=a4771c39fbe90f317c7824e83ddef3caae9cb3d976c214ace1f2937e133263c9'
  GITLAB_TOKEN = 'whsec_' + 'AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8='

  setup do
    @project = Project.find('ecookbook')
    @ingress = Redmine::GitHost::Ingress.new
    @body_gate = Redmine::GitHost::BodyGate.new(@ingress)
  end

  def test_accepts_all_four_providers_without_mutating_issues
    issue_count = Issue.count

    github = connection('github', GITHUB_SECRET)
    assert_equal 202, deliver(github, GITHUB_BODY, github_headers).first

    bitbucket = connection('bitbucket', GITHUB_SECRET)
    assert_equal 202, deliver(bitbucket, BITBUCKET_BODY, bitbucket_headers).first

    gitlab = connection('gitlab', GITLAB_TOKEN)
    assert_equal 202, deliver(gitlab, '{"event":"push"}', gitlab_headers).first

    azure = connection('azure_devops', 'azure:secret')
    assert_equal 202, deliver(azure, '{"id":"event-1","eventType":"git.push"}', [['Authorization', 'Basic YXp1cmU6c2VjcmV0']]).first

    assert_equal issue_count, Issue.count
    assert_equal 4, GitHostDelivery.count
  end

  def test_replay_is_deduplicated_even_if_unsigned_delivery_id_changes
    github = connection('github', GITHUB_SECRET)
    assert_equal 202, deliver(github, GITHUB_BODY, github_headers).first
    assert_equal 200, deliver(github, GITHUB_BODY, github_headers('changed-id')).first
    assert_equal 1, GitHostDelivery.count

    changed_body = 'Hello, World! '
    changed_signature = "sha256=#{OpenSSL::HMAC.hexdigest('SHA256', GITHUB_SECRET, changed_body)}"
    assert_equal 409, deliver(github, changed_body, github_headers('delivery-1', changed_signature)).first
    assert_equal 1, GitHostDelivery.count
  end

  def test_verified_github_push_creates_one_durable_pending_delivery
    repository = Repository::Git.create!(project: @project, identifier: 'webhook-sync', url: '/tmp/webhook-sync.git')
    github = sync_connection(repository)
    body = github_push_body
    headers = signed_github_headers(body, 'sync-delivery-1')

    assert_equal 202, deliver(github, body, headers).first
    delivery = github.deliveries.sole
    assert_equal 'pending', delivery.sync_status
    assert_equal 'refs/heads/main', delivery.ref
    assert_equal 'a' * 40, delivery.after_sha
    assert_equal repository.id, github.reload.repository_id
    assert repository.reload.git_host_reference_only?

    assert_equal 200, deliver(github, body, headers).first
    assert_equal 200, deliver(github, body, signed_github_headers(body, 'sync-delivery-2')).first
    assert_equal 1, github.deliveries.count
  end

  def test_github_sync_rejects_wrong_repository_and_ignores_unsupported_pushes
    repository = Repository::Git.create!(project: @project, identifier: 'webhook-sync', url: '/tmp/webhook-sync.git')
    github = sync_connection(repository)

    wrong = github_push_body(repository_id: 67890)
    assert_equal 403, deliver(github, wrong, signed_github_headers(wrong, 'wrong-repo')).first
    assert_equal 0, github.deliveries.count

    deleted = github_push_body(deleted: true)
    assert_equal 202, deliver(github, deleted, signed_github_headers(deleted, 'deleted')).first
    assert_equal 'ignored', github.deliveries.last.sync_status

    deleted_zero = JSON.parse(deleted)
    deleted_zero['after'] = '0' * 40
    deleted_zero = JSON.generate(deleted_zero)
    assert_equal 202, deliver(github, deleted_zero, signed_github_headers(deleted_zero, 'deleted-zero')).first
    assert_equal 'ignored', github.deliveries.last.sync_status

    forced = github_push_body(forced: true)
    assert_equal 202, deliver(github, forced, signed_github_headers(forced, 'forced')).first
    assert_equal 'ignored', github.deliveries.last.sync_status

    invalid = github_push_body(ref: 'refs/heads/../unsafe')
    assert_equal 400, deliver(github, invalid, signed_github_headers(invalid, 'invalid-ref')).first

    zero_target = JSON.parse(github_push_body)
    zero_target['after'] = '0' * 40
    zero_target = JSON.generate(zero_target)
    assert_equal 400, deliver(github, zero_target, signed_github_headers(zero_target, 'zero-target')).first
    assert_equal 3, github.deliveries.count
  end

  def test_verified_gitlab_push_creates_one_durable_pending_delivery
    repository = Repository::Git.create!(project: @project, identifier: 'gitlab-sync', url: '/tmp/gitlab-sync.git')
    gitlab = sync_connection(
      repository, provider: 'gitlab', instance: 'gitlab.example.test', secret: GITLAB_TOKEN
    )
    body = gitlab_push_body
    headers = gitlab_headers(body, 'gitlab-sync-1', event: 'Push Hook')

    assert_equal 202, deliver(gitlab, body, headers).first
    delivery = gitlab.deliveries.sole
    assert_equal 'pending', delivery.sync_status
    assert_equal 'refs/heads/main', delivery.ref
    assert_equal 'a' * 40, delivery.before_sha
    assert_equal 'b' * 40, delivery.after_sha
    assert repository.reload.git_host_reference_only?

    assert_equal 200, deliver(gitlab, body, headers).first
    changed = gitlab_push_body(after: 'c' * 40)
    assert_equal 409, deliver(gitlab, changed, gitlab_headers(changed, 'gitlab-sync-1', event: 'Push Hook')).first
    assert_equal 1, gitlab.deliveries.count
  end

  def test_gitlab_sync_rejects_wrong_project_and_ignores_deletions_and_tag_events
    repository = Repository::Git.create!(project: @project, identifier: 'gitlab-sync', url: '/tmp/gitlab-sync.git')
    gitlab = sync_connection(
      repository, provider: 'gitlab', instance: 'gitlab.example.test', secret: GITLAB_TOKEN
    )

    wrong_id = gitlab_push_body(project_id: 67890)
    assert_equal 403, deliver(gitlab, wrong_id, gitlab_headers(wrong_id, 'wrong-id', event: 'Push Hook')).first
    wrong_host = gitlab_push_body(web_url: 'https://other.example.test/group/sync')
    assert_equal 403, deliver(gitlab, wrong_host, gitlab_headers(wrong_host, 'wrong-host', event: 'Push Hook')).first
    mismatched_id = gitlab_push_body(top_level_project_id: 67890)
    assert_equal 400, deliver(gitlab, mismatched_id, gitlab_headers(mismatched_id, 'mismatched-id', event: 'Push Hook')).first
    assert_equal 0, gitlab.deliveries.count

    deleted = gitlab_push_body(after: '0' * 40, checkout_sha: nil)
    assert_equal 202, deliver(gitlab, deleted, gitlab_headers(deleted, 'deleted', event: 'Push Hook')).first
    assert_equal 'ignored', gitlab.deliveries.last.sync_status

    tag = gitlab_push_body
    assert_equal 202, deliver(gitlab, tag, gitlab_headers(tag, 'tag', event: 'Tag Push Hook')).first
    assert_equal 'ignored', gitlab.deliveries.last.sync_status

    invalid_ref = gitlab_push_body(ref: 'refs/heads/../unsafe')
    assert_equal 400, deliver(gitlab, invalid_ref, gitlab_headers(invalid_ref, 'bad-ref', event: 'Push Hook')).first
    assert_equal 2, gitlab.deliveries.count
  end

  def test_rejects_invalid_authentication_and_duplicate_raw_headers
    github = connection('github', GITHUB_SECRET)
    assert_equal 401, deliver(github, GITHUB_BODY, github_headers('delivery-1', 'sha256=' + '0' * 64)).first
    assert_equal 401, deliver(github, GITHUB_BODY, github_headers + [['X-Hub-Signature-256', GITHUB_SIGNATURE]]).first
    assert_equal 0, GitHostDelivery.count
  end

  def test_requires_trusted_ingress_signals_and_project_scope
    github = connection('github', GITHUB_SECRET)
    assert_equal 503, deliver(github, GITHUB_BODY, github_headers, raw_headers: nil).first
    assert_equal 503, deliver(github, GITHUB_BODY, github_headers, tls_verified: false).first
    assert_equal 404, deliver(github, GITHUB_BODY, github_headers, project_id: 'subproject1').first
    assert_equal 0, GitHostDelivery.count
  end

  def test_rejects_oversized_body_before_reading_and_after_bounded_read
    github = connection('github', GITHUB_SECRET)
    reader = Object.new
    def reader.read(*)
      raise 'body should not be read'
    end
    assert_equal 413, @body_gate.call(env_for(github, '', github_headers, input: reader, content_length: (Redmine::GitHost::Ingress::MAX_BODY_BYTES + 1).to_s)).first
    assert_equal 400, @body_gate.call(env_for(github, '', github_headers, input: reader, content_length: '9' * 10_000)).first

    body = 'x' * (Redmine::GitHost::Ingress::MAX_BODY_BYTES + 1)
    assert_equal 413, deliver(github, body, github_headers, content_length: nil).first
    assert_equal 503, @ingress.call(env_for(github, GITHUB_BODY, github_headers)).first
    assert_equal 0, GitHostDelivery.count
  end

  def test_body_gate_reads_short_chunks_and_rejects_declared_length_mismatch
    github = connection('github', GITHUB_SECRET)
    input = StringIO.new(GITHUB_BODY)
    input.define_singleton_method(:read) { |length| super([length, 3].min) }

    assert_equal 202, deliver(github, GITHUB_BODY, github_headers, input: input).first
    assert_equal 1, GitHostDelivery.count

    incomplete = StringIO.new(GITHUB_BODY[0...-1])
    assert_equal 400, deliver(github, GITHUB_BODY, github_headers('delivery-2'), input: incomplete).first
    assert_equal 1, GitHostDelivery.count
  end

  def test_route_is_project_scoped
    path = Rails.application.routes.url_helpers.project_git_host_delivery_path(project_id: 'ecookbook', public_id: 'a' * 48)
    assert_equal '/projects/ecookbook/git_host_connections/' + 'a' * 48 + '/deliveries', path
  end

  def test_routed_receipt_uses_the_same_authentication_boundary
    github = connection('github', GITHUB_SECRET)
    path = Rails.application.routes.url_helpers.project_git_host_delivery_path(project_id: @project.identifier, public_id: github.public_id)
    env = Rack::MockRequest.env_for(path, method: 'POST', input: GITHUB_BODY)
    env[Redmine::GitHost::Ingress::RAW_HEADERS_KEY] = github_headers
    env[Redmine::GitHost::Ingress::TLS_VERIFIED_KEY] = true

    assert_equal 503, Rails.application.call(env).first
    assert_equal 0, GitHostDelivery.count

    untrusted = Rack::MockRequest.env_for(path, method: 'POST', input: GITHUB_BODY)
    assert_equal 503, Rails.application.call(untrusted).first
    assert_equal 0, GitHostDelivery.count

    oversized = Rack::MockRequest.env_for(path, method: 'POST', input: '')
    oversized['CONTENT_LENGTH'] = (Redmine::GitHost::Ingress::MAX_BODY_BYTES + 1).to_s
    assert_equal 413, Rails.application.call(oversized).first
  end

  def test_trusted_ingress_restores_raw_headers_only_after_envelope_verification
    github = connection('github', GITHUB_SECRET)
    with_ingress_key do |key_file, key|
      receiver = Redmine::GitHost::BodyGate.new(Redmine::GitHost::TrustedIngress.new(@ingress, key_file: key_file))
      env = env_for(github, GITHUB_BODY, github_headers, raw_headers: nil, tls_verified: false)
      sign_envelope(env, key, headers: github_headers)

      assert_equal 202, receiver.call(env).first
      assert_equal 1, GitHostDelivery.count

      forged = env_for(github, GITHUB_BODY, github_headers)
      sign_envelope(forged, key, headers: github_headers)
      forged[Redmine::GitHost::TrustedIngress::SIGNATURE_HEADER] = '0' * 64
      assert_equal 503, receiver.call(forged).first
      assert_equal 1, GitHostDelivery.count
    end
  end

  def test_trusted_ingress_rejects_forged_signals_without_a_gateway_key
    github = connection('github', GITHUB_SECRET)
    receiver = Redmine::GitHost::BodyGate.new(Redmine::GitHost::TrustedIngress.new(@ingress, key_file: nil))
    env = env_for(github, GITHUB_BODY, github_headers, raw_headers: github_headers, tls_verified: true)

    assert_equal 503, receiver.call(env).first
    assert_equal 0, GitHostDelivery.count
    assert_nil env[Redmine::GitHost::Ingress::RAW_HEADERS_KEY]
    assert_nil env[Redmine::GitHost::Ingress::TLS_VERIFIED_KEY]
  end

  def test_trusted_ingress_binds_envelope_to_body_and_time
    github = connection('github', GITHUB_SECRET)
    with_ingress_key do |key_file, key|
      receiver = Redmine::GitHost::BodyGate.new(Redmine::GitHost::TrustedIngress.new(@ingress, key_file: key_file))
      changed = env_for(github, GITHUB_BODY, github_headers)
      sign_envelope(changed, key, headers: github_headers, body_sha256: Digest::SHA256.hexdigest('other'))
      assert_equal 503, receiver.call(changed).first

      expired = env_for(github, GITHUB_BODY, github_headers)
      sign_envelope(expired, key, headers: github_headers, issued_at: Time.now.to_i - 120)
      assert_equal 503, receiver.call(expired).first
      assert_equal 0, GitHostDelivery.count
    end
  end

  def test_trusted_ingress_binds_management_key_without_forwarding_browser_session
    with_ingress_key do |key_file, key|
      captured = nil
      endpoint = ->(env) { captured = env; [200, {'content-type' => 'text/plain'}, []] }
      receiver = Redmine::GitHost::BodyGate.new(Redmine::GitHost::TrustedIngress.new(endpoint, key_file: key_file))
      path = '/projects/ecookbook/git_host_connections'
      env = Rack::MockRequest.env_for(path, method: 'POST', input: '{}')
      env['HTTP_X_REDMINE_API_KEY'] = 'synthetic-api-key'
      env['HTTP_COOKIE'] = 'session=untrusted'
      sign_envelope(env, key, headers: [], api_key: 'synthetic-api-key')

      assert_equal 200, receiver.call(env).first
      assert_equal true, captured[Redmine::GitHost::Ingress::TLS_VERIFIED_KEY]
      assert_nil captured['HTTP_COOKIE']

      mismatch = Rack::MockRequest.env_for(path, method: 'POST', input: '{}')
      mismatch['HTTP_X_REDMINE_API_KEY'] = 'different-key'
      sign_envelope(mismatch, key, headers: [], api_key: 'synthetic-api-key')
      assert_equal 503, receiver.call(mismatch).first
    end
  end

  def test_management_body_is_bounded_before_rack_controller
    path = '/projects/ecookbook/git_host_connections'
    app = Redmine::GitHost::BodyGate.new(->(_env) { [200, {}, []] })
    too_large = Rack::MockRequest.env_for(path, method: 'POST', input: 'x' * (Redmine::GitHost::BodyGate::MAX_MANAGEMENT_BODY_BYTES + 1))

    assert_equal 413, app.call(too_large).first
  end

  def test_issue_link_path_is_canonical_and_has_a_one_kibibyte_post_limit
    path = '/projects/ecookbook/issues/1/git_host_change_requests'
    gate = Redmine::GitHost::BodyGate
    assert_equal 0, gate.limit_for('GET', path)
    assert_equal 1024, gate.limit_for('POST', path)
    assert_equal 413, gate.new(->(_env) { [200, {}, []] }).call(
      Rack::MockRequest.env_for(path, method: 'POST', input: 'x' * 1025)
    ).first

    [
      '/projects/123/issues/1/git_host_change_requests',
      '/projects/Ecookbook/issues/1/git_host_change_requests',
      '/projects/ecookbook/issues/01/git_host_change_requests',
      '/projects/ecookbook/issues/9223372036854775808/git_host_change_requests',
      '/projects/ecookbook/issues/%2f/git_host_change_requests',
      '/projects/ecookbook//issues/1/git_host_change_requests',
      '/projects/./issues/1/git_host_change_requests',
      "#{path}/"
    ].each do |invalid|
      assert_nil gate.limit_for('GET', invalid), invalid
      assert_nil gate.limit_for('POST', invalid), invalid
    end
  end

  def test_issue_link_route_requires_a_signed_gateway_envelope
    with_ingress_key do |key_file, key|
      captured = nil
      endpoint = ->(env) { captured = env; [200, {'content-type' => 'application/json'}, ['{}']] }
      receiver = Redmine::GitHost::BodyGate.new(Redmine::GitHost::TrustedIngress.new(endpoint, key_file: key_file))
      path = '/projects/ecookbook/issues/1/git_host_change_requests'
      unsigned = Rack::MockRequest.env_for(path, method: 'GET', input: '')
      unsigned['HTTP_X_REDMINE_API_KEY'] = 'synthetic-api-key'
      assert_equal 503, receiver.call(unsigned).first
      assert_nil captured

      signed = Rack::MockRequest.env_for(path, method: 'GET', input: '')
      signed['HTTP_X_REDMINE_API_KEY'] = 'synthetic-api-key'
      sign_envelope(signed, key, headers: [], api_key: 'synthetic-api-key')
      assert_equal 200, receiver.call(signed).first
      assert_equal true, captured[Redmine::GitHost::Ingress::TLS_VERIFIED_KEY]
      assert_equal '', captured[Redmine::GitHost::BodyGate::BOUNDED_BODY_KEY]
    end
  end

  private

  def connection(provider, secret)
    GitHostConnection.new(project: @project, provider: provider).tap do |record|
      record.secret = secret
      record.save!
    end
  end

  def sync_connection(repository, provider: 'github', instance: 'github.com', secret: GITHUB_SECRET)
    GitHostConnection.new(
      project: @project, provider: provider, repository: repository,
      external_repository_id: '12345', provider_instance: instance, sync_enabled: true
    ).tap do |record|
      record.secret = secret
      Redmine::GitHost::RepositoryLock.with_lock(repository.id) { record.save! }
    end
  end

  def github_push_body(repository_id: 12345, ref: 'refs/heads/main', deleted: false, forced: false)
    JSON.generate(
      repository: {id: repository_id, full_name: 'example/sync', html_url: 'https://github.com/example/sync'},
      ref: ref, after: 'a' * 40, deleted: deleted, forced: forced
    )
  end

  def signed_github_headers(body, delivery_id)
    signature = "sha256=#{OpenSSL::HMAC.hexdigest('SHA256', GITHUB_SECRET, body)}"
    [['X-Hub-Signature-256', signature], ['X-GitHub-Delivery', delivery_id], ['X-GitHub-Event', 'push']]
  end

  def gitlab_push_body(project_id: 12345, top_level_project_id: project_id, web_url: 'https://gitlab.example.test/group/sync',
                       ref: 'refs/heads/main', before: 'a' * 40, after: 'b' * 40, checkout_sha: after)
    JSON.generate(
      object_kind: 'push', event_name: 'push', project_id: top_level_project_id,
      project: {id: project_id, path_with_namespace: 'group/sync', web_url: web_url},
      ref: ref, before: before, after: after, checkout_sha: checkout_sha
    )
  end

  def github_headers(id = 'delivery-1', signature = GITHUB_SIGNATURE)
    [['X-Hub-Signature-256', signature], ['X-GitHub-Delivery', id]]
  end

  def bitbucket_headers
    [['X-Hub-Signature', BITBUCKET_SIGNATURE], ['X-Request-UUID', 'request-1']]
  end

  def gitlab_headers(body = '{"event":"push"}', id = 'gitlab-delivery-1', event: nil)
    timestamp = Time.now.to_i.to_s
    key = Base64.strict_decode64(GITLAB_TOKEN.delete_prefix('whsec_'))
    signature = Base64.strict_encode64(OpenSSL::HMAC.digest('SHA256', key, "#{id}.#{timestamp}.#{body}"))
    headers = [['webhook-id', id], ['webhook-timestamp', timestamp], ['webhook-signature', "v1,#{signature}"]]
    headers << ['X-Gitlab-Event', event] if event
    headers
  end

  def deliver(connection, body, headers, **)
    @body_gate.call(env_for(connection, body, headers, **))
  end

  def env_for(connection, body, headers, raw_headers: headers, tls_verified: true, project_id: @project.identifier, input: StringIO.new(body), content_length: body.bytesize.to_s)
    {
      'action_dispatch.request.path_parameters' => {project_id: project_id, public_id: connection.public_id},
      'REQUEST_METHOD' => 'POST',
      'PATH_INFO' => "/projects/#{project_id}/git_host_connections/#{connection.public_id}/deliveries",
      'rack.input' => input,
      'CONTENT_LENGTH' => content_length,
      Redmine::GitHost::Ingress::RAW_HEADERS_KEY => raw_headers,
      Redmine::GitHost::Ingress::TLS_VERIFIED_KEY => tls_verified
    }
  end

  def with_ingress_key
    Tempfile.create('git-host-ingress-key') do |file|
      key = 'k' * 32
      file.binmode
      file.write(key)
      file.flush
      yield file.path, key
    end
  end

  def sign_envelope(env, key, headers:, api_key: nil, body_sha256: nil, issued_at: Time.now.to_i)
    body = env['rack.input'].string
    document = {
      'api_key_sha256' => api_key && Digest::SHA256.hexdigest(api_key),
      'body_sha256' => body_sha256 || Digest::SHA256.hexdigest(body),
      'headers' => headers.map { |name, value| [Base64.urlsafe_encode64(name, padding: false), Base64.urlsafe_encode64(value, padding: false)] },
      'issued_at' => issued_at,
      'method' => env['REQUEST_METHOD'],
      'nonce' => 'a' * 32,
      'path' => env['PATH_INFO'],
      'query' => env['QUERY_STRING'].to_s,
      'version' => 1
    }
    raw = JSON.generate(document)
    cipher = OpenSSL::Cipher.new('aes-256-gcm')
    cipher.encrypt
    cipher.key = Digest::SHA256.digest("redmine-git-host-envelope-v1\0".b + key)
    nonce = SecureRandom.random_bytes(12)
    cipher.iv = nonce
    wire = nonce + cipher.update(raw) + cipher.final + cipher.auth_tag
    env[Redmine::GitHost::TrustedIngress::ENVELOPE_HEADER] = Base64.urlsafe_encode64(wire, padding: false)
    env[Redmine::GitHost::TrustedIngress::SIGNATURE_HEADER] = OpenSSL::HMAC.hexdigest('SHA256', key, wire)
  end
end
