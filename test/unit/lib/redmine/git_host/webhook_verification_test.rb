# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../../../test_helper'
require_relative '../../../../../lib/redmine/git_host/webhook_verification'

class Redmine::GitHost::WebhookVerificationTest < ActiveSupport::TestCase
  VERIFIER = Redmine::GitHost::WebhookVerification
  GITLAB_BODY = '{"event":"push"}'
  GITLAB_TOKEN = 'whsec_' + 'AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8='
  GITLAB_TIMESTAMP = '1796774400'
  GITLAB_SIGNATURE = 'v1,ynqyjo0TT36Ahj/erF1R5Se231DGcrEZ3xrcUaP68PU='

  def test_github_official_signature_vector
    options = {
      provider: :github,
      secret: "It's a Secret to Everybody",
      body: 'Hello, World!'
    }
    signature = 'sha256=757107ea0eb2509fc211221cce984b8a37570b6d7586c22c46f4379c8b043e17'

    assert VERIFIER.verify(**options, headers: {'X-Hub-Signature-256' => signature})
    assert VERIFIER.verify(**options, headers: [['X-Hub-Signature-256', signature]])
  end

  def test_bitbucket_official_signature_vector
    assert VERIFIER.verify(
      provider: :bitbucket,
      secret: "It's a Secret to Everybody",
      body: 'Hello World!',
      headers: {'X-Hub-Signature' => 'sha256=a4771c39fbe90f317c7824e83ddef3caae9cb3d976c214ace1f2937e133263c9'}
    )
  end

  def test_gitlab_signed_delivery_with_multiple_candidates
    headers = gitlab_headers('v1,AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA= ' + GITLAB_SIGNATURE)

    assert VERIFIER.verify(provider: :gitlab, secret: GITLAB_TOKEN, body: GITLAB_BODY, headers: headers, now: GITLAB_TIMESTAMP.to_i)
  end

  def test_gitlab_rejects_tampering_and_stale_delivery
    assert_not VERIFIER.verify(provider: :gitlab, secret: GITLAB_TOKEN, body: GITLAB_BODY + ' ', headers: gitlab_headers, now: GITLAB_TIMESTAMP.to_i)
    assert_not VERIFIER.verify(provider: :gitlab, secret: GITLAB_TOKEN, body: GITLAB_BODY, headers: gitlab_headers, now: GITLAB_TIMESTAMP.to_i + 301)
    assert_not VERIFIER.verify(provider: :gitlab, secret: GITLAB_TOKEN, body: GITLAB_BODY, headers: gitlab_headers, now: GITLAB_TIMESTAMP.to_i - 301)
  end

  def test_gitlab_rejects_legacy_secret_header_and_malformed_token
    assert_not VERIFIER.verify(provider: :gitlab, secret: GITLAB_TOKEN, body: GITLAB_BODY, headers: {'X-Gitlab-Token' => GITLAB_TOKEN}, now: GITLAB_TIMESTAMP.to_i)
    assert_not VERIFIER.verify(provider: :gitlab, secret: 'whsec_invalid!', body: GITLAB_BODY, headers: gitlab_headers, now: GITLAB_TIMESTAMP.to_i)
  end

  def test_azure_devops_requires_trusted_tls_and_exact_basic_credentials
    headers = {'Authorization' => 'Basic YXp1cmU6c2VjcmV0'}

    assert VERIFIER.verify(provider: :azure_devops, secret: 'azure:secret', body: '{}', headers: headers, tls_verified: true)
    assert_not VERIFIER.verify(provider: :azure_devops, secret: 'azure:secret', body: '{}', headers: headers)
    assert_not VERIFIER.verify(provider: :azure_devops, secret: 'azure:wrong', body: '{}', headers: headers, tls_verified: true)
    assert_not VERIFIER.verify(provider: :azure_devops, secret: ':secret', body: '{}', headers: headers, tls_verified: true)
  end

  def test_rejects_missing_wrong_algorithm_and_tampered_body
    secret = "It's a Secret to Everybody"
    valid = 'sha256=757107ea0eb2509fc211221cce984b8a37570b6d7586c22c46f4379c8b043e17'

    assert_not VERIFIER.verify(provider: :github, secret: secret, body: 'Hello, World!', headers: {})
    assert_not VERIFIER.verify(provider: :github, secret: secret, body: 'Hello, World!', headers: {'X-Hub-Signature-256' => valid.sub('sha256', 'sha1')})
    assert_not VERIFIER.verify(provider: :github, secret: secret, body: 'Hello, World! ', headers: {'X-Hub-Signature-256' => valid})
  end

  def test_rejects_duplicate_header_aliases_and_unbounded_input
    headers = {
      'X-Hub-Signature-256' => 'sha256=757107ea0eb2509fc211221cce984b8a37570b6d7586c22c46f4379c8b043e17',
      'x-hub-signature-256' => 'sha256=757107ea0eb2509fc211221cce984b8a37570b6d7586c22c46f4379c8b043e17'
    }

    secret = "It's a Secret to Everybody"
    body = 'Hello, World!'
    assert_not VERIFIER.verify(provider: :github, secret: secret, body: body, headers: headers)
    assert_not VERIFIER.verify(provider: :github, secret: secret, body: body, headers: headers.to_a.map(&:dup))
    assert_not VERIFIER.verify(provider: :github, secret: secret, body: body, headers: [headers.first, headers.first])
    assert_not VERIFIER.verify(provider: :github, secret: '', body: 'body', headers: {})
    assert_not VERIFIER.verify(provider: :github, secret: 'secret', body: 'x' * (VERIFIER::MAX_BODY_BYTES + 1), headers: {})
    assert_not VERIFIER.verify(provider: :github, secret: 'secret', body: 'body', headers: {'X-Hub-Signature-256' => "value\nInjected: value"})
    assert_not VERIFIER.verify(provider: :github, secret: 'secret', body: 'body', headers: {'X-Hub-Signature-256' => "\xFF".b.force_encoding('UTF-8')})
    assert_not VERIFIER.verify(provider: :unknown, secret: 'secret', body: 'body', headers: {})
  end

  def test_signature_is_over_raw_body_bytes
    assert VERIFIER.verify(
      provider: :github,
      secret: 'secret',
      body: "\xFF".b,
      headers: {'X-Hub-Signature-256' => 'sha256=877164fcec3e98076451fb62279a6d04f54fb286cd61f72d7ffc3bb000f5badf'}
    )
  end

  private

  def gitlab_headers(signature = GITLAB_SIGNATURE)
    {
      'webhook-id' => 'delivery-123',
      'webhook-timestamp' => GITLAB_TIMESTAMP,
      'webhook-signature' => signature
    }
  end
end
