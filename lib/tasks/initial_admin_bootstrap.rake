# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../redmine/initial_admin_bootstrap'

namespace :redmine do
  namespace :admin do
    desc 'Set the local administrator password from a secure interactive terminal'
    task reset_bootstrap_password: :environment do
      begin
        password = Redmine::InitialAdminBootstrap.read_password
        Redmine::InitialAdminBootstrap.reset!(password)
        $stderr.puts 'Administrator password was reset; change it after the next sign-in.'
      rescue Redmine::InitialAdminBootstrap::Error => e
        abort e.message
      ensure
        password&.clear
      end
    end
  end
end
