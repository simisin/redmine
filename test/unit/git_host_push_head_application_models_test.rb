# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../test_helper'
require 'redmine/git_host/push_head_apply_bridge'
require Rails.root.join('db/migrate/20261215010000_create_git_host_push_head_applications').to_s

# Rails schema loads do not serialize triggers; restore only this migration's test guards.
unless Redmine::GitHost::PushHeadApplyBridge.guards_installed?
  CreateGitHostPushHeadApplications.new.send(:install_guards)
end
raise 'Stage C test database guards unavailable' unless Redmine::GitHost::PushHeadApplyBridge.guards_installed?

class GitHostPushHeadApplicationModelsTest < ActiveSupport::TestCase
  setup do
    @repository = Repository::Git.create!(project: Project.find('ecookbook'),
                                          identifier: "apply-model-#{SecureRandom.hex(4)}",
                                          url: '/tmp/apply-model-test.git')
    @connection = GitHostConnection.new(project: @repository.project, provider: 'github')
    @connection.secret = 'synthetic-apply-model-secret'
    @connection.save!
    @run_id = "a#{SecureRandom.uuid[1..]}"
    GitHostPushHeadAuditRun.create!(
      run_id: @run_id, deployment_id: SecureRandom.uuid,
      git_host_connection: @connection, repository: @repository,
      policy_generation: 1, provider: 'github', ref: 'refs/heads/main',
      request_fingerprint: 'a' * 64, binding_digest: 'b' * 64,
      binding_config_sha256: 'c' * 64, mirror_config_sha256: 'd' * 64,
      binding_file_identity_sha256: 'e' * 64, mirror_file_identity_sha256: 'f' * 64,
      checkpoint_sha: '1' * 40, provider_head_sha: '2' * 40,
      work_present: false, classification: 'head_diverged_at_read',
      checked_at: Time.current, config_checked_at: Time.current,
      recorded_at: Time.current, authoritative: false
    )
    @application = GitHostPushHeadApplication.create!(
      run_id: @run_id, git_host_connection: @connection, repository: @repository,
      ref: 'refs/heads/main', checkpoint_sha: 'a' * 40,
      observed_head_sha: 'b' * 40, provider_observed_at: Time.current,
      recorded_at: Time.current, policy_deployment_id: "a#{SecureRandom.uuid[1..]}",
      policy_generation: 1, policy_sha256: 'c' * 64, provider_uid: 2001,
      binding_digest: 'd' * 64, intent_digest: 'e' * 64,
      audit_binding_config_sha256: 'c' * 64,
      audit_binding_file_identity_sha256: 'e' * 64,
      audit_mirror_config_sha256: 'd' * 64,
      audit_mirror_file_identity_sha256: 'f' * 64,
      provider_binding_config_sha256: 'a' * 64,
      provider_binding_file_identity_sha256: 'c' * 64,
      provider_mirror_config_sha256: 'a' * 64,
      provider_mirror_file_identity_sha256: 'b' * 64,
      observation_fingerprint: 'f' * 64, target_digest: 'a' * 64,
      status: 'pending', attempt_count: 0
    )
  end

  def test_database_rejects_direct_target_update_and_delete_but_allows_status
    db = ActiveRecord::Base.connection
    CreateGitHostPushHeadApplications::IMMUTABLE.each do |column|
      original = @application.public_send(column)
      changed = if column.end_with?('_at')
                  Time.utc(2000, 1, 1)
                elsif original.is_a?(Integer)
                  original + 1
                else
                  "#{original.start_with?('f') ? 'e' : 'f'}#{original[1..]}"
                end
      error = assert_raises(ActiveRecord::StatementInvalid) do
        ActiveRecord::Base.transaction(requires_new: true) do
          db.execute("UPDATE git_host_push_head_applications SET #{column} = #{db.quote(changed)} " \
                     "WHERE id = #{@application.id}")
        end
      end
      assert_match(/application target immutable/, error.message)
    end
    assert_equal 'refs/heads/main', @application.reload.ref
    assert_raises(ActiveRecord::StatementInvalid) do
      ActiveRecord::Base.transaction(requires_new: true) do
        db.execute("DELETE FROM git_host_push_head_applications WHERE id = #{@application.id}")
      end
    end
    assert GitHostPushHeadApplication.exists?(@application.id)
    @application.update!(status: 'blocked', attempt_count: 1, last_error_code: 'policy_changed')
    assert_equal 'blocked', @application.reload.status
  end

  def test_database_rejects_collation_equivalent_target_updates
    db = ActiveRecord::Base.connection
    CreateGitHostPushHeadApplications::TEXT_IMMUTABLE.each do |column|
      original = @application.public_send(column)
      position = original.index(/[a-z]/)
      assert_not_nil position, "fixture must contain lowercase text in #{column}"
      changed = original.dup
      changed[position] = changed[position].upcase
      assert_immutable_direct_update(db, column, changed)
    end
    assert_immutable_direct_update(db, 'ref', 'refs/heads/Main')
    assert_immutable_direct_update(db, 'ref', 'refs/heads/maín')
    assert_immutable_direct_update(db, 'ref', 'refs/heads/main ')
  end

  def test_database_rejects_nonhex_and_nonlowercase_sha_on_direct_insert
    audit = GitHostPushHeadAuditRun.find_by!(run_id: @run_id).dup
    audit.run_id = SecureRandom.uuid
    audit.save!
    db = ActiveRecord::Base.connection
    table = 'git_host_push_head_applications'
    columns = db.columns(table).map(&:name) - ['id']
    name_list = columns.map { |name| db.quote_column_name(name) }.join(', ')
    invalid = ['g' * 40, 'A' * 40, '0' * 40, 'a' * 39, 'a' * 41]
    invalid.product(%w[checkpoint_sha observed_head_sha]).each do |value, column|
      expressions = columns.map do |name|
        case name
        when 'run_id' then db.quote(audit.run_id)
        when 'target_digest' then db.quote('e' * 64)
        when column then db.quote(value)
        else db.quote_column_name(name)
        end
      end
      sql = "INSERT INTO #{table} (#{name_list}) SELECT #{expressions.join(', ')} " \
            "FROM #{table} WHERE id = #{@application.id}"
      assert_raises(ActiveRecord::StatementInvalid) do
        ActiveRecord::Base.transaction(requires_new: true) { db.execute(sql) }
      end
      assert_equal 0, GitHostPushHeadApplication.where(run_id: audit.run_id).count
    end
  end

  def test_application_run_id_foreign_key_matches_audit_column_and_rejects_orphan
    db = ActiveRecord::Base.connection
    assert GitHostPushHeadApplication.exists?(run_id: @run_id)
    if %w[Mysql2 Trilogy].include?(db.adapter_name)
      migration = CreateGitHostPushHeadApplications.new
      referenced = migration.send(:mysql_run_id_metadata, 'git_host_push_head_audit_runs')
      child = migration.send(:mysql_run_id_metadata, 'git_host_push_head_applications')
      assert_equal referenced, child
      assert_equal 'varchar', child[:type]
      assert_equal 36, child[:length]
    end

    orphan_run_id = SecureRandom.uuid
    assert_not GitHostPushHeadAuditRun.exists?(run_id: orphan_run_id)
    table = 'git_host_push_head_applications'
    columns = db.columns(table).map(&:name) - ['id']
    names = columns.map { |name| db.quote_column_name(name) }.join(', ')
    values = columns.map do |name|
      case name
      when 'run_id' then db.quote(orphan_run_id)
      when 'target_digest' then db.quote('e' * 64)
      else db.quote_column_name(name)
      end
    end
    assert_raises(ActiveRecord::StatementInvalid) do
      ActiveRecord::Base.transaction(requires_new: true) do
        db.execute("INSERT INTO #{table} (#{names}) SELECT #{values.join(', ')} " \
                   "FROM #{table} WHERE id = #{@application.id}")
      end
    end
    assert_not GitHostPushHeadApplication.exists?(run_id: orphan_run_id)
  end

  def test_policy_default_off_and_generation_must_increase_for_any_change
    policy = GitHostPushHeadApplyPolicy.create!(
      git_host_connection: @connection, deployment_id: SecureRandom.uuid,
      generation: 1, policy_sha256: '8' * 64
    )
    assert_equal false, policy.enabled?
    assert_not policy.update(enabled: true)
    assert policy.update(generation: 2, enabled: true)
    assert_not policy.update(enabled: false)
    assert policy.update(generation: 3, enabled: false)
  end

  private

  def assert_immutable_direct_update(db, column, changed)
    original = @application.public_send(column)
    error = assert_raises(ActiveRecord::StatementInvalid) do
      ActiveRecord::Base.transaction(requires_new: true) do
        db.execute("UPDATE git_host_push_head_applications SET #{column} = #{db.quote(changed)} " \
                   "WHERE id = #{@application.id}")
      end
    end
    assert_match(/application target immutable/, error.message)
    assert_equal original, @application.reload.public_send(column)
  end
end
