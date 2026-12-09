# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'base64'
require 'openssl'

module Redmine
  module GitHost
    module WebhookVerification
      MAX_BODY_BYTES = 25 * 1024 * 1024
      MAX_HEADERS = 64
      MAX_HEADER_BYTES = 4096
      MAX_TOTAL_HEADER_BYTES = 32 * 1024
      TIMESTAMP_TOLERANCE_SECONDS = 300

      module_function

      # The caller must select the provider and supply raw header pairs and body bytes.
      def verify(provider:, secret:, body:, headers:, now: Time.now.to_i, tls_verified: false)
        return false unless valid_input?(secret, body)

        normalized_headers = normalize_headers(headers)
        return false unless normalized_headers

        case provider
        when :github
          verify_hex_hmac(secret, body, normalized_headers['x-hub-signature-256'])
        when :gitlab
          verify_gitlab(secret, body, normalized_headers, now)
        when :bitbucket
          verify_hex_hmac(secret, body, normalized_headers['x-hub-signature'])
        when :azure_devops
          verify_azure_devops(secret, normalized_headers['authorization'], tls_verified)
        else
          false
        end
      end

      def valid_input?(secret, body)
        secret.is_a?(String) && !secret.empty? && secret.bytesize <= MAX_HEADER_BYTES &&
          body.is_a?(String) && body.bytesize <= MAX_BODY_BYTES
      end
      private_class_method :valid_input?

      def normalize_headers(headers)
        return unless (headers.is_a?(Hash) || headers.is_a?(Array)) && headers.size <= MAX_HEADERS

        total_bytes = 0
        headers.each_with_object({}) do |pair, normalized|
          break unless pair.is_a?(Array) && pair.size == 2

          name, value = pair
          break unless name.is_a?(String) && name.ascii_only? && name.match?(/\A[a-z0-9-]+\z/i)
          break unless value.is_a?(String) && value.bytesize <= MAX_HEADER_BYTES
          break if value.b.match?(/[\r\n]/)

          total_bytes += name.bytesize + value.bytesize
          break if total_bytes > MAX_TOTAL_HEADER_BYTES

          key = name.downcase
          break if normalized.key?(key)

          normalized[key] = value
        end
      end
      private_class_method :normalize_headers

      def verify_hex_hmac(secret, body, received)
        return false unless received.is_a?(String) && received.b.match?(/\Asha256=[0-9a-f]{64}\z/)

        expected = "sha256=#{OpenSSL::HMAC.hexdigest('SHA256', secret, body)}"
        secure_equal?(expected, received)
      end
      private_class_method :verify_hex_hmac

      def verify_gitlab(token, body, headers, now)
        return false unless token.start_with?('whsec_')

        key = Base64.strict_decode64(token.delete_prefix('whsec_'))
        return false if key.empty?

        message_id = headers['webhook-id']
        timestamp = headers['webhook-timestamp']
        signatures = headers['webhook-signature']
        return false unless message_id.is_a?(String) && message_id.b.match?(/\A[!-~]{1,128}\z/)
        return false unless timestamp.is_a?(String) && timestamp.b.match?(/\A[0-9]{1,12}\z/)
        return false unless now.is_a?(Integer) && (now - timestamp.to_i).abs <= TIMESTAMP_TOLERANCE_SECONDS
        return false unless signatures.is_a?(String) && signatures.b.match?(/\Av1,[A-Za-z0-9+\/=]{44}(?: v1,[A-Za-z0-9+\/=]{44}){0,7}\z/)

        message = message_id.b + '.' + timestamp.b + '.' + body.b
        expected = "v1,#{Base64.strict_encode64(OpenSSL::HMAC.digest('SHA256', key, message))}"
        signatures.split.any? { |signature| secure_equal?(expected, signature) }
      rescue ArgumentError
        false
      end
      private_class_method :verify_gitlab

      def verify_azure_devops(secret, authorization, tls_verified)
        return false unless tls_verified == true

        username, password = secret.split(':', 2)
        return false if username.to_s.empty? || password.to_s.empty?
        return false unless authorization.is_a?(String)

        expected = "Basic #{Base64.strict_encode64(secret)}"
        secure_equal?(expected, authorization)
      end
      private_class_method :verify_azure_devops

      def secure_equal?(expected, received)
        expected.bytesize == received.bytesize && OpenSSL.fixed_length_secure_compare(expected, received)
      end
      private_class_method :secure_equal?
    end
  end
end
