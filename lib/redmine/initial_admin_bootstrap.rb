# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'io/console'

module Redmine
  module InitialAdminBootstrap
    class Error < StandardError; end

    MIN_PASSWORD_LENGTH = 20
    MAX_PASSWORD_BYTES = 4096
    CONFIRMATION = 'RESET ADMIN'

    module_function

    def read_password(input: $stdin, output: $stderr)
      raise Error, 'An interactive terminal is required' unless input.tty? && input.respond_to?(:noecho)

      output.print "Type #{CONFIRMATION} to continue: "
      raise Error, 'Administrator reset cancelled' unless input.gets&.chomp == CONFIRMATION

      output.print 'New administrator password: '
      first = input.noecho(&:gets)
      output.puts
      output.print 'Confirm administrator password: '
      second = input.noecho(&:gets)
      output.puts
      raise Error, 'Administrator reset cancelled' unless first && second

      first = first.chomp
      second = second.chomp
      raise Error, 'Passwords do not match' unless first == second

      first.force_encoding(Encoding::UTF_8)
      unless first.valid_encoding? && first.bytesize.between?(MIN_PASSWORD_LENGTH, MAX_PASSWORD_BYTES) &&
             !first.match?(/[\x00\r\n]/)
        raise Error, 'Password must be valid UTF-8 and between 20 and 4096 bytes without line breaks'
      end

      first
    rescue IOError, SystemCallError
      raise Error, 'Secure terminal input failed'
    end

    def reset!(password)
      User.transaction do
        administrator = User.where(login: 'admin', admin: true, status: User::STATUS_ACTIVE,
                                   auth_source_id: nil).lock.first
        raise Error, 'The local administrator account is unavailable' unless administrator

        administrator.password = password
        administrator.password_confirmation = password
        administrator.must_change_passwd = true
        administrator.save!
        Token.where(user_id: administrator.id).delete_all
        Doorkeeper::AccessToken.where(resource_owner_id: administrator.id).delete_all
        Doorkeeper::AccessGrant.where(resource_owner_id: administrator.id).delete_all
      end
    rescue ActiveRecord::RecordInvalid
      raise Error, 'Administrator password does not satisfy account policy'
    end
  end
end
