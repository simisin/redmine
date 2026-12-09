# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../../../test_helper'
require_relative '../../../../../lib/redmine/git_host/azure_push'

class Redmine::GitHost::AzurePushTest < ActiveSupport::TestCase
  REPOSITORY_ID = 'f5f5f5f5-aaaa-bbbb-cccc-d6d6d6d6d6d6'
  BEFORE = 'a' * 40
  AFTER = 'b' * 40

  setup do
    @connection = Struct.new(:provider_instance, :external_repository_id).new('dev.azure.com/example', REPOSITORY_ID)
    @safe_ref = ->(ref) { ref.is_a?(String) && ref.match?(/\Arefs\/heads\/[A-Za-z0-9][A-Za-z0-9._\/-]*\z/) }
  end

  def test_accepts_a_single_branch_update_and_creation
    assert_equal({sync_status: 'pending', ref: 'refs/heads/main', before_sha: BEFORE, after_sha: AFTER}, normalize(body))

    created = body
    created['resource']['refUpdates'][0]['oldObjectId'] = '0' * 40
    assert_equal({sync_status: 'pending', ref: 'refs/heads/main', before_sha: '0' * 40, after_sha: AFTER}, normalize(created))
  end

  def test_rejects_wrong_repository_and_inconsistent_account
    wrong = body
    wrong['resource']['repository']['id'] = '00000000-aaaa-bbbb-cccc-d6d6d6d6d6d6'
    assert_equal :wrong_repository, normalize(wrong)

    wrong_account = body
    wrong_account['resourceContainers']['account']['baseUrl'] = 'https://dev.azure.com/other/'
    assert_equal :wrong_repository, normalize(wrong_account)

    credentials = body
    credentials['resource']['repository']['remoteUrl'] = 'https://user@dev.azure.com/example/project/_git/repo'
    assert_equal :wrong_repository, normalize(credentials)

    extra_slash = body
    extra_slash['resource']['repository']['remoteUrl'] = 'https://dev.azure.com//example/project/_git/repo'
    assert_equal :wrong_repository, normalize(extra_slash)

    extra_slash = body
    extra_slash['resourceContainers']['account']['baseUrl'] = 'https://dev.azure.com//example/'
    assert_equal :wrong_repository, normalize(extra_slash)
  end

  def test_ignores_deletions_multiple_refs_and_other_events
    deleted = body
    deleted['resource']['refUpdates'][0]['newObjectId'] = '0' * 40
    assert_nil normalize(deleted)

    multiple = body
    multiple['resource']['refUpdates'] << multiple['resource']['refUpdates'][0].dup
    assert_nil normalize(multiple)

    event = body
    event['eventType'] = 'git.pullrequest.created'
    assert_nil normalize(event)
  end

  def test_rejects_bad_sha_and_unsafe_branch
    malformed = body
    malformed['resource']['refUpdates'][0]['newObjectId'] = 'bad'
    assert_equal :invalid, normalize(malformed)

    unsafe = body
    unsafe['resource']['refUpdates'][0]['name'] = 'refs/heads/../escape'
    assert_equal :invalid, normalize(unsafe)
  end

  private

  def normalize(document)
    Redmine::GitHost::AzurePush.normalize(@connection, document, safe_ref: @safe_ref)
  end

  def body
    {
      'eventType' => 'git.push',
      'publisherId' => 'tfs',
      'resource' => {
        'repository' => {
          'id' => REPOSITORY_ID,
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
