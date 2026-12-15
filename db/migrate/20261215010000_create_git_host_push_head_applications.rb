# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class CreateGitHostPushHeadApplications < ActiveRecord::Migration[8.0]
  IMMUTABLE = %w[run_id git_host_connection_id repository_id ref checkpoint_sha
                 observed_head_sha provider_observed_at policy_deployment_id
                 policy_generation policy_sha256 provider_uid binding_digest intent_digest
                 observation_fingerprint target_digest recorded_at created_at
                 audit_binding_config_sha256 audit_binding_file_identity_sha256
                 audit_mirror_config_sha256 audit_mirror_file_identity_sha256
                 provider_binding_config_sha256 provider_binding_file_identity_sha256
                 provider_mirror_config_sha256 provider_mirror_file_identity_sha256].freeze
  TEXT_IMMUTABLE = (IMMUTABLE - %w[git_host_connection_id repository_id
                                   provider_observed_at policy_generation provider_uid
                                   recorded_at created_at]).freeze
  TABLE = 'git_host_push_head_applications'

  def up
    adapter_family
    audit_run_id = mysql_run_id_metadata('git_host_push_head_audit_runs') if adapter_family == :mysql
    create_table :git_host_push_head_apply_policies do |t|
      t.integer :git_host_connection_id, null: false
      t.string :deployment_id, limit: 36, null: false
      t.bigint :generation, null: false
      t.string :policy_sha256, limit: 64, null: false
      t.boolean :enabled, null: false, default: false
      t.timestamps
    end
    add_index :git_host_push_head_apply_policies, :git_host_connection_id, unique: true,
              name: 'index_git_host_apply_policies_on_connection'
    add_foreign_key :git_host_push_head_apply_policies, :git_host_connections, on_delete: :restrict
    add_check_constraint :git_host_push_head_apply_policies, 'generation > 0 AND generation <= 9223372036854775807',
                         name: 'git_host_apply_policy_generation'

    create_table TABLE do |t|
      run_id_options = {limit: 36, null: false}
      if audit_run_id
        run_id_options[:charset] = audit_run_id[:charset]
        run_id_options[:collation] = audit_run_id[:collation]
      end
      t.string :run_id, **run_id_options
      t.integer :git_host_connection_id, null: false
      t.integer :repository_id, null: false
      t.string :ref, limit: 255, null: false
      t.string :checkpoint_sha, limit: 40, null: false
      t.string :observed_head_sha, limit: 40, null: false
      t.datetime :provider_observed_at, null: false
      t.datetime :recorded_at, null: false
      t.string :policy_deployment_id, limit: 36, null: false
      t.bigint :policy_generation, null: false
      t.string :policy_sha256, limit: 64, null: false
      t.integer :provider_uid, null: false
      t.string :binding_digest, limit: 64, null: false
      %w[audit_binding_config_sha256 audit_binding_file_identity_sha256
         audit_mirror_config_sha256 audit_mirror_file_identity_sha256
         provider_binding_config_sha256 provider_binding_file_identity_sha256
         provider_mirror_config_sha256 provider_mirror_file_identity_sha256].each do |name|
        t.string name, limit: 64, null: false
      end
      t.string :intent_digest, limit: 64, null: false
      t.string :observation_fingerprint, limit: 64, null: false
      t.string :target_digest, limit: 64, null: false
      t.string :status, limit: 12, null: false
      t.integer :attempt_count, null: false, default: 0
      t.string :last_error_code, limit: 32
      t.datetime :processed_at
      t.timestamps
    end
    add_index TABLE, :run_id, unique: true, name: 'index_git_host_applications_on_run_id'
    add_index TABLE, :target_digest, unique: true, name: 'index_git_host_applications_on_target'
    add_index TABLE, [:git_host_connection_id, :status], name: 'index_git_host_applications_on_work'
    add_foreign_key TABLE, :git_host_connections, on_delete: :restrict
    add_foreign_key TABLE, :repositories, on_delete: :restrict
    if audit_run_id
      raise ActiveRecord::MigrationError, 'Git-host application run ID column drift' unless
        mysql_run_id_metadata('git_host_push_head_audit_runs') == audit_run_id &&
        mysql_run_id_metadata(TABLE) == audit_run_id
    end
    add_foreign_key TABLE, :git_host_push_head_audit_runs, column: :run_id,
                    primary_key: :run_id, on_delete: :restrict
    add_check_constraint TABLE, "status IN ('pending', 'completed', 'blocked', 'failed')",
                         name: 'git_host_application_status'
    add_check_constraint TABLE, 'policy_generation > 0 AND policy_generation <= 9223372036854775807',
                         name: 'git_host_application_generation'
    add_check_constraint TABLE, 'provider_uid > 0 AND provider_uid < 2147483648',
                         name: 'git_host_application_provider_uid'
    add_check_constraint TABLE, 'attempt_count >= 0 AND attempt_count <= 3',
                         name: 'git_host_application_attempts'
    add_check_constraint TABLE, sha_check_sql, name: 'git_host_application_nonzero_shas'
    install_guards
  end

  def down
    remove_guards
    drop_table TABLE
    drop_table :git_host_push_head_apply_policies
  end

  private

  def adapter_family
    case connection.adapter_name
    when 'SQLite' then :sqlite
    when 'PostgreSQL' then :postgresql
    when 'Mysql2', 'Trilogy' then :mysql
    else raise ActiveRecord::MigrationError, 'Unsupported Git-host application adapter'
    end
  end

  def mysql_run_id_metadata(table)
    raise ActiveRecord::MigrationError, 'Unexpected Git-host run ID table' unless
      ['git_host_push_head_audit_runs', TABLE].include?(table)

    rows = connection.select_rows(
      "SELECT DATA_TYPE, CHARACTER_MAXIMUM_LENGTH, CHARACTER_SET_NAME, COLLATION_NAME " \
      "FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE() " \
      "AND TABLE_NAME = '#{table}' AND COLUMN_NAME = 'run_id'"
    )
    raise ActiveRecord::MigrationError, 'Git-host run ID metadata unavailable' unless rows.length == 1

    type, raw_length, charset, collation = rows.first
    length = Integer(raw_length, exception: false)
    valid_identifier = /\A[a-zA-Z0-9_]+\z/
    unless type == 'varchar' && length == 36 &&
           charset.is_a?(String) && valid_identifier.match?(charset) &&
           collation.is_a?(String) && valid_identifier.match?(collation) &&
           collation.start_with?("#{charset}_")
      raise ActiveRecord::MigrationError, 'Git-host run ID metadata invalid'
    end

    {type: type, length: length, charset: charset, collation: collation}
  end

  def sha_check_sql
    checks = %w[checkpoint_sha observed_head_sha].map do |column|
      shape = case adapter_family
              when :sqlite
                "length(#{column}) = 40 AND #{column} NOT GLOB '*[^0-9a-f]*'"
              when :postgresql
                "#{column} ~ '^[0-9a-f]{40}$'"
              when :mysql
                "REGEXP_LIKE(#{column}, '^[0-9a-f]{40}$', 'c')"
              end
      "(#{shape} AND #{column} <> '#{'0' * 40}')"
    end
    checks.join(' AND ')
  end

  def install_guards
    case adapter_family
    when :sqlite
      condition = IMMUTABLE.map { |column| "NEW.#{column} IS NOT OLD.#{column}" }.join(' OR ')
      execute "CREATE TRIGGER git_host_app_immutable BEFORE UPDATE ON #{TABLE} " \
              "WHEN #{condition} BEGIN SELECT RAISE(ABORT, 'application target immutable'); END"
      execute "CREATE TRIGGER git_host_app_no_delete BEFORE DELETE ON #{TABLE} " \
              "BEGIN SELECT RAISE(ABORT, 'application deletion forbidden'); END"
    when :postgresql
      condition = IMMUTABLE.map { |column| "NEW.#{column} IS DISTINCT FROM OLD.#{column}" }.join(' OR ')
      execute "CREATE FUNCTION git_host_app_immutable_fn() RETURNS trigger LANGUAGE plpgsql AS $$ " \
              "BEGIN IF #{condition} THEN RAISE EXCEPTION 'application target immutable'; END IF; RETURN NEW; END $$"
      execute "CREATE TRIGGER git_host_app_immutable BEFORE UPDATE ON #{TABLE} " \
              'FOR EACH ROW EXECUTE FUNCTION git_host_app_immutable_fn()'
      execute "CREATE FUNCTION git_host_app_no_delete_fn() RETURNS trigger LANGUAGE plpgsql AS $$ " \
              "BEGIN RAISE EXCEPTION 'application deletion forbidden'; END $$"
      execute "CREATE TRIGGER git_host_app_no_delete BEFORE DELETE ON #{TABLE} " \
              'FOR EACH ROW EXECUTE FUNCTION git_host_app_no_delete_fn()'
    when :mysql
      condition = IMMUTABLE.map do |column|
        if TEXT_IMMUTABLE.include?(column)
          "NOT (CAST(NEW.#{column} AS BINARY) <=> CAST(OLD.#{column} AS BINARY))"
        else
          "NOT (NEW.#{column} <=> OLD.#{column})"
        end
      end.join(' OR ')
      execute "CREATE TRIGGER git_host_app_immutable BEFORE UPDATE ON #{TABLE} FOR EACH ROW " \
              "BEGIN IF #{condition} THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'application target immutable'; END IF; END"
      execute "CREATE TRIGGER git_host_app_no_delete BEFORE DELETE ON #{TABLE} FOR EACH ROW " \
              "BEGIN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'application deletion forbidden'; END"
    end
  end

  def remove_guards
    case adapter_family
    when :sqlite, :mysql
      execute 'DROP TRIGGER git_host_app_immutable'
      execute 'DROP TRIGGER git_host_app_no_delete'
    when :postgresql
      execute "DROP TRIGGER git_host_app_immutable ON #{TABLE}"
      execute "DROP TRIGGER git_host_app_no_delete ON #{TABLE}"
      execute 'DROP FUNCTION git_host_app_immutable_fn()'
      execute 'DROP FUNCTION git_host_app_no_delete_fn()'
    end
  end
end
