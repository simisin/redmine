# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class RotateDefaultAdministratorPassword < ActiveRecord::Migration[8.0]
  def up
    User.transaction do
      administrator = User.where(login: 'admin', admin: true, status: User::STATUS_ACTIVE,
                                 auth_source_id: nil).lock.first
      next unless administrator&.check_password?('admin')

      length = [Setting.password_min_length.to_i + 2, 64].max
      administrator.random_password(length)
      administrator.must_change_passwd = true
      administrator.save!
      Token.where(user_id: administrator.id).delete_all
      Doorkeeper::AccessToken.where(resource_owner_id: administrator.id).delete_all
      Doorkeeper::AccessGrant.where(resource_owner_id: administrator.id).delete_all
    end
  end

  def down
    raise ActiveRecord::IrreversibleMigration, 'A default administrator password cannot be restored'
  end
end
