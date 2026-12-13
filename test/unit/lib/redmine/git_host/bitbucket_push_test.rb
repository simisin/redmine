# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../../../test_helper'
require_relative '../../../../../lib/redmine/git_host/bitbucket_push'

class Redmine::GitHost::BitbucketPushTest < ActiveSupport::TestCase
  REPOSITORY_ID = '{673a6070-3421-46c9-9d48-90745f7bfe8e}'
  BEFORE = 'a' * 40
  AFTER = 'b' * 40

  setup do
    @connection = Struct.new(:provider_instance, :external_repository_id).new('bitbucket.org', REPOSITORY_ID)
    @headers = [['X-Event-Key', 'repo:push']]
    @safe_ref = ->(ref) { ref.is_a?(String) && ref.match?(/\Arefs\/heads\/[A-Za-z0-9][A-Za-z0-9._\/-]*\z/) }
  end

  def test_accepts_a_single_branch_update_and_creation
    result = normalize(body)
    assert_equal({sync_status: 'pending', ref: 'refs/heads/main', before_sha: BEFORE, after_sha: AFTER}, result)

    created = body
    change = created['push']['changes'].first
    change['created'] = true
    change['old'] = nil
    assert_equal({sync_status: 'pending', ref: 'refs/heads/main', before_sha: '0' * 40, after_sha: AFTER}, normalize(created))
  end

  def test_rejects_wrong_repository_and_unsafe_links
    wrong = body
    wrong['repository']['uuid'] = '{00000000-3421-46c9-9d48-90745f7bfe8e}'
    assert_equal :wrong_repository, normalize(wrong)

    unsafe = body
    unsafe['repository']['links']['html']['href'] = 'https://bitbucket.org@example.com/workspace/repo'
    assert_equal :wrong_repository, normalize(unsafe)

    dot_segment = body
    dot_segment['repository']['full_name'] = './repo'
    dot_segment['repository']['links']['html']['href'] = 'https://bitbucket.org/./repo'
    assert_equal :wrong_repository, normalize(dot_segment)
  end

  def test_ignores_unrelated_events_without_repository_metadata
    @headers = [['X-Event-Key', 'pullrequest:created']]
    assert_nil normalize({'pullrequest' => {'id' => 1}})
  end

  def test_ignores_forced_deleted_tag_and_multi_ref_pushes
    forced = body
    forced['push']['changes'][0]['forced'] = true
    assert_nil normalize(forced)

    deleted = body
    deleted['push']['changes'][0]['closed'] = true
    deleted['push']['changes'][0]['new'] = nil
    assert_nil normalize(deleted)

    tag = body
    tag['push']['changes'][0]['new']['type'] = 'tag'
    assert_nil normalize(tag)

    multiple = body
    multiple['push']['changes'] << multiple['push']['changes'][0].dup
    assert_nil normalize(multiple)
  end

  def test_rejects_malformed_old_sha_and_branch
    missing_old = body
    missing_old['push']['changes'][0]['old']['target']['hash'] = nil
    assert_equal :invalid, normalize(missing_old)

    zero_target = body
    zero_target['push']['changes'][0]['new']['target']['hash'] = '0' * 40
    assert_equal :invalid, normalize(zero_target)

    unsafe = body
    unsafe['push']['changes'][0]['new']['name'] = '../escape'
    assert_equal :invalid, normalize(unsafe)
  end

  private

  def normalize(document)
    Redmine::GitHost::BitbucketPush.normalize(@connection, @headers, document, safe_ref: @safe_ref)
  end

  def body
    {
      'repository' => {
        'uuid' => REPOSITORY_ID, 'scm' => 'git', 'full_name' => 'workspace/repo',
        'links' => {'html' => {'href' => 'https://bitbucket.org/workspace/repo'}}
      },
      'push' => {'changes' => [{
        'created' => false, 'closed' => false, 'forced' => false,
        'new' => {'type' => 'branch', 'name' => 'main', 'target' => {'hash' => AFTER}},
        'old' => {'type' => 'branch', 'name' => 'main', 'target' => {'hash' => BEFORE}}
      }]}
    }
  end
end
