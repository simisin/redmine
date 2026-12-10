# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'digest'

module Redmine
  module GitHost
    module DbIdentity
      MAX_ID = (2**63) - 1
      VERSION = "redmine-git-host-db-identity-v1\0".b.freeze

      class InvalidIdentity < StandardError; end

      module_function

      def sha256(connection)
        ids = [connection.id, connection.project_id, connection.repository_id]
        raise InvalidIdentity unless ids.all? { |id| id.is_a?(Integer) && id.positive? && id <= MAX_ID }

        strings = [connection.provider, connection.provider_instance, connection.external_repository_id]
        raise InvalidIdentity unless strings.all? do |value|
          value.nil? || (value.is_a?(String) && value.valid_encoding? && value.ascii_only?)
        end
        raise InvalidIdentity unless GitHostConnection::PROVIDERS.include?(connection.provider)

        wire = VERSION.dup
        (ids + strings).each do |value|
          if value.nil?
            wire << 'N'
            next
          end
          raw = value.to_s.b
          wire << (value.is_a?(Integer) ? 'I' : 'S') << raw.bytesize.to_s << ':' << raw
        end
        Digest::SHA256.hexdigest(wire)
      end
    end
  end
end
