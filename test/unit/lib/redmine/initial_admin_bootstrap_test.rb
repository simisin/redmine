# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../../test_helper'
require_relative '../../../../db/migrate/20261212020000_rotate_default_administrator_password'
require 'redmine/initial_admin_bootstrap'
require 'stringio'

class Redmine::InitialAdminBootstrapTest < ActiveSupport::TestCase
  class Terminal
    attr_reader :hidden_reads

    def initialize(lines, tty: true)
      @lines = lines
      @tty = tty
      @hidden_reads = 0
    end

    def tty?
      @tty
    end

    def gets
      @lines.shift
    end

    def noecho
      @hidden_reads += 1
      yield self
    end
  end

  def test_password_input_requires_terminal_and_hidden_confirmation
    password = 'Unique bootstrap secret 2026!'
    input = Terminal.new(["RESET ADMIN\n", "#{password}\n", "#{password}\n"])
    output = StringIO.new

    assert_equal password, Redmine::InitialAdminBootstrap.read_password(input: input, output: output)
    assert_equal 2, input.hidden_reads
    assert_not_includes output.string, password

    input = Terminal.new(["RESET ADMIN\n", "#{password}\n"], tty: false)
    assert_raises(Redmine::InitialAdminBootstrap::Error) do
      Redmine::InitialAdminBootstrap.read_password(input: input, output: StringIO.new)
    end
    assert_equal 0, input.hidden_reads
  end

  def test_password_input_rejects_mismatch_weak_and_cancelled_confirmation
    [["RESET ADMIN\n", "first secret 2026!\n", "second secret 2026!\n"],
     ["RESET ADMIN\n", "short\n", "short\n"],
     ["NO\n"]].each do |lines|
      assert_raises(Redmine::InitialAdminBootstrap::Error) do
        Redmine::InitialAdminBootstrap.read_password(input: Terminal.new(lines), output: StringIO.new)
      end
    end
  end

  def test_operator_reset_revokes_only_administrator_tokens
    administrator = User.find_by!(login: 'admin')
    other_user = User.find(2)
    admin_token = Token.create!(user: administrator, action: 'api')
    other_token = Token.create!(user: other_user, action: 'api')
    password = 'Unique bootstrap secret 2026!'

    Redmine::InitialAdminBootstrap.reset!(password)

    assert administrator.reload.check_password?(password)
    assert_not administrator.check_password?('admin')
    assert administrator.must_change_passwd?
    assert_nil Token.find_by(id: admin_token.id)
    assert_not_nil Token.find_by(id: other_token.id)
  end

  def test_invalid_operator_password_preserves_account_and_tokens
    administrator = User.find_by!(login: 'admin')
    previous = administrator.attributes
    admin_token = Token.create!(user: administrator, action: 'api')

    assert_raises(Redmine::InitialAdminBootstrap::Error) do
      Redmine::InitialAdminBootstrap.reset!('bad')
    end

    assert_equal previous, administrator.reload.attributes
    assert_not_nil Token.find_by(id: admin_token.id)
  end

  def test_rotation_migration_revokes_default_and_preserves_other_accounts
    administrator = User.find_by!(login: 'admin')
    other_user = User.find(2)
    assert administrator.check_password?('admin')
    previous_other = other_user.attributes
    admin_token = Token.create!(user: administrator, action: 'api')
    other_token = Token.create!(user: other_user, action: 'api')
    application = Doorkeeper::Application.create!(
      name: 'Bootstrap Test', redirect_uri: 'http://localhost/callback', scopes: 'view_issues'
    )
    admin_access = Doorkeeper::AccessToken.create!(
      application_id: application.id, resource_owner_id: administrator.id,
      scopes: 'view_issues', expires_in: 7200
    )
    other_access = Doorkeeper::AccessToken.create!(
      application_id: application.id, resource_owner_id: other_user.id,
      scopes: 'view_issues', expires_in: 7200
    )
    admin_grant = Doorkeeper::AccessGrant.create!(
      application_id: application.id, resource_owner_id: administrator.id,
      redirect_uri: application.redirect_uri, scopes: 'view_issues', expires_in: 600
    )

    with_settings password_required_char_classes: Setting::PASSWORD_CHAR_CLASSES.keys do
      RotateDefaultAdministratorPassword.new.up
    end

    administrator.reload
    assert_not administrator.check_password?('admin')
    assert administrator.must_change_passwd?
    assert_nil Token.find_by(id: admin_token.id)
    assert_not_nil Token.find_by(id: other_token.id)
    assert_nil Doorkeeper::AccessToken.find_by(id: admin_access.id)
    assert_not_nil Doorkeeper::AccessToken.find_by(id: other_access.id)
    assert_nil Doorkeeper::AccessGrant.find_by(id: admin_grant.id)
    assert_equal previous_other, other_user.reload.attributes
  end

  def test_rotation_migration_preserves_already_secured_administrator
    administrator = User.find_by!(login: 'admin')
    administrator.password = 'Already changed secret 2026!'
    administrator.password_confirmation = administrator.password
    administrator.save!
    previous = administrator.reload.attributes
    admin_token = Token.create!(user: administrator, action: 'api')

    RotateDefaultAdministratorPassword.new.up

    assert_equal previous, administrator.reload.attributes
    assert_not_nil Token.find_by(id: admin_token.id)
  end
end
