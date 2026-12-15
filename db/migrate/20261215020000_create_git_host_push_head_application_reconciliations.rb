# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class CreateGitHostPushHeadApplicationReconciliations < ActiveRecord::Migration[8.0]
  TABLE = 'git_host_push_head_application_reconciliations'
  TRIGGER_UPDATE = 'git_host_reconciliation_no_update'
  TRIGGER_DELETE = 'git_host_reconciliation_no_delete'

  def up
    adapter_family
    create_table TABLE do |t|
      t.bigint :application_id, null: false
      t.bigint :fresh_audit_id, null: false
      t.string :ticket_id, limit: 36, null: false
      t.string :ticket_sha256, limit: 64, null: false
      t.string :proof_run_id, limit: 36, null: false
      t.string :proof_fingerprint, limit: 64, null: false
      t.string :proof_record_sha256, limit: 64, null: false
      t.string :archive_id, limit: 128, null: false
      t.string :archive_sha256, limit: 64, null: false
      t.string :observation_output_sha256, limit: 64, null: false
      t.datetime :provider_observed_at, null: false
      t.string :observed_head_sha, limit: 40, null: false
      t.integer :provider_uid, null: false
      t.integer :provider_gid, null: false
      t.string :binding_digest, limit: 64, null: false
      %w[provider_binding_config_sha256 provider_binding_file_identity_sha256
         provider_mirror_config_sha256 provider_mirror_file_identity_sha256
         provider_binding_metadata_sha256 provider_mirror_metadata_sha256
         provider_token_metadata_sha256].each do |column|
        t.string column, limit: 64, null: false
      end
      t.string :reason_code, limit: 32, null: false
      t.string :operator_id, limit: 64, null: false
      t.string :prior_status, limit: 12, null: false
      t.string :prior_error_code, limit: 32, null: false
      t.integer :prior_attempt_count, null: false
      t.datetime :accepted_at, null: false
      t.datetime :valid_until, null: false
      t.timestamps
    end

    add_foreign_key TABLE, :git_host_push_head_applications,
                    column: :application_id, on_delete: :restrict
    add_foreign_key TABLE, :git_host_push_head_audit_runs,
                    column: :fresh_audit_id, on_delete: :restrict
    add_index TABLE, :ticket_id, unique: true, name: 'index_git_host_reconciliations_on_ticket_id'
    add_index TABLE, :ticket_sha256, unique: true, name: 'index_git_host_reconciliations_on_ticket_sha'
    add_index TABLE, :fresh_audit_id, unique: true, name: 'index_git_host_reconciliations_on_fresh_audit'
    add_index TABLE, :proof_run_id, unique: true, name: 'index_git_host_reconciliations_on_proof_run'
    add_index TABLE, :archive_id, unique: true, name: 'index_git_host_reconciliations_on_archive'
    add_index TABLE, [:application_id, :accepted_at], name: 'index_git_host_reconciliations_on_application_time'
    add_check_constraint TABLE, 'application_id > 0 AND fresh_audit_id > 0',
                         name: 'git_host_reconciliation_references'
    add_check_constraint TABLE, 'provider_uid > 0 AND provider_uid < 2147483648 AND ' \
                                'provider_gid > 0 AND provider_gid < 2147483648',
                         name: 'git_host_reconciliation_provider_identity'
    add_check_constraint TABLE, "prior_status = 'blocked' AND " \
                                "((prior_error_code = 'preimport_retryable' AND " \
                                "reason_code = 'retry_after_transient' AND prior_attempt_count = 3) OR " \
                                "(prior_error_code = 'reconciliation_expired' AND " \
                                "reason_code = 'retry_after_expired_window' AND " \
                                'prior_attempt_count BETWEEN 1 AND 3))',
                         name: 'git_host_reconciliation_reason'
    add_check_constraint TABLE, 'valid_until > accepted_at', name: 'git_host_reconciliation_window'
    install_guards
  end

  def down
    adapter_family
    return unless connection.table_exists?(TABLE)

    if connection.select_value("SELECT 1 FROM #{TABLE} LIMIT 1")
      raise ActiveRecord::MigrationError, 'Cannot discard Git-host reconciliation evidence'
    end

    remove_guards
    drop_table TABLE
  end

  def guards_installed?
    names = case adapter_family
            when :sqlite
              connection.select_values("SELECT name FROM sqlite_master WHERE type = 'trigger' " \
                                       "AND tbl_name = '#{TABLE}'")
            when :postgresql
              connection.select_values("SELECT tgname FROM pg_trigger " \
                                       "WHERE tgrelid = '#{TABLE}'::regclass AND NOT tgisinternal")
            when :mysql
              connection.select_values("SELECT TRIGGER_NAME FROM information_schema.TRIGGERS " \
                                       "WHERE TRIGGER_SCHEMA = DATABASE() AND EVENT_OBJECT_TABLE = '#{TABLE}'")
            end
    [TRIGGER_UPDATE, TRIGGER_DELETE].all? { |name| names.include?(name) }
  end

  private

  def adapter_family
    case connection.adapter_name
    when 'SQLite' then :sqlite
    when 'PostgreSQL' then :postgresql
    when 'Mysql2', 'Trilogy' then :mysql
    else raise ActiveRecord::MigrationError, 'Unsupported Git-host reconciliation adapter'
    end
  end

  def install_guards
    case adapter_family
    when :sqlite
      execute "CREATE TRIGGER #{TRIGGER_UPDATE} BEFORE UPDATE ON #{TABLE} " \
              "BEGIN SELECT RAISE(ABORT, 'reconciliation evidence immutable'); END"
      execute "CREATE TRIGGER #{TRIGGER_DELETE} BEFORE DELETE ON #{TABLE} " \
              "BEGIN SELECT RAISE(ABORT, 'reconciliation evidence immutable'); END"
    when :postgresql
      execute 'CREATE FUNCTION git_host_reconciliation_immutable_fn() RETURNS trigger ' \
              "LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'reconciliation evidence immutable'; END $$"
      execute "CREATE TRIGGER #{TRIGGER_UPDATE} BEFORE UPDATE ON #{TABLE} " \
              'FOR EACH ROW EXECUTE FUNCTION git_host_reconciliation_immutable_fn()'
      execute "CREATE TRIGGER #{TRIGGER_DELETE} BEFORE DELETE ON #{TABLE} " \
              'FOR EACH ROW EXECUTE FUNCTION git_host_reconciliation_immutable_fn()'
    when :mysql
      execute "CREATE TRIGGER #{TRIGGER_UPDATE} BEFORE UPDATE ON #{TABLE} FOR EACH ROW " \
              "BEGIN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'reconciliation evidence immutable'; END"
      execute "CREATE TRIGGER #{TRIGGER_DELETE} BEFORE DELETE ON #{TABLE} FOR EACH ROW " \
              "BEGIN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'reconciliation evidence immutable'; END"
    end
  end

  def remove_guards
    case adapter_family
    when :sqlite, :mysql
      execute "DROP TRIGGER #{TRIGGER_UPDATE}"
      execute "DROP TRIGGER #{TRIGGER_DELETE}"
    when :postgresql
      execute "DROP TRIGGER #{TRIGGER_UPDATE} ON #{TABLE}"
      execute "DROP TRIGGER #{TRIGGER_DELETE} ON #{TABLE}"
      execute 'DROP FUNCTION git_host_reconciliation_immutable_fn()'
    end
  end
end
