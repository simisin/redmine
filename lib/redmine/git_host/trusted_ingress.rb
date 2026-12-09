# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'base64'
require 'digest'
require 'json'
require 'openssl'

module Redmine
  module GitHost
    class TrustedIngress
      ENVELOPE_HEADER = 'HTTP_X_REDMINE_GIT_HOST_ENVELOPE'
      SIGNATURE_HEADER = 'HTTP_X_REDMINE_GIT_HOST_SIGNATURE'
      MAX_ENVELOPE_BYTES = 24 * 1024
      MAX_RAW_HEADER_BYTES = 8 * 1024
      CLOCK_SKEW_SECONDS = 60
      REQUIRED_FIELDS = %w[api_key_sha256 body_sha256 headers issued_at method nonce path query version].freeze

      def initialize(app, key_file: ENV['REDMINE_GIT_HOST_INGRESS_KEY_FILE'])
        @app = app
        @key = load_key(key_file) if key_file && !key_file.empty?
      end

      def call(env)
        limit = BodyGate.limit_for(env['REQUEST_METHOD'], env['PATH_INFO'].to_s.b)
        return @app.call(env) unless limit

        env.delete(Ingress::RAW_HEADERS_KEY)
        env.delete(Ingress::TLS_VERIFIED_KEY)
        return unavailable unless @key

        encoded = env.delete(ENVELOPE_HEADER)
        signature = env.delete(SIGNATURE_HEADER)
        body = env[BodyGate::BOUNDED_BODY_KEY]
        return unavailable unless body.is_a?(String) && body.bytesize <= limit

        payload = authenticated_payload(encoded, signature)
        return unavailable unless valid_request?(payload, env, body)

        headers = decode_headers(payload['headers'])
        return unavailable unless headers
        return unavailable unless valid_api_key_binding?(payload, env, headers)

        env.delete('HTTP_COOKIE')
        env.delete('HTTP_AUTHORIZATION')
        env.delete('HTTP_X_REDMINE_SWITCH_USER')
        env[Ingress::RAW_HEADERS_KEY] = headers
        env[Ingress::TLS_VERIFIED_KEY] = true
        @app.call(env)
      end

      private

      def load_key(path)
        File.open(path, File::RDONLY | File::NOFOLLOW) do |source|
          stat = source.stat
          raise ArgumentError, 'Git host ingress key must be a private file owned by the process' unless stat.file? && stat.uid == Process.euid && (stat.mode & 0o077).zero?
          raise ArgumentError, 'Git host ingress key length is invalid' unless (32..4096).cover?(stat.size)

          source.read.b
        end
      end

      def authenticated_payload(encoded, signature)
        return unless encoded.is_a?(String) && encoded.bytesize <= MAX_ENVELOPE_BYTES
        return unless encoded.match?(/\A[A-Za-z0-9_-]+\z/)
        return unless signature.is_a?(String) && signature.match?(/\A[0-9a-f]{64}\z/)

        wire = Base64.urlsafe_decode64(encoded)
        return if wire.bytesize < 28

        expected = OpenSSL::HMAC.hexdigest('SHA256', @key, wire)
        return unless OpenSSL.fixed_length_secure_compare(expected, signature)

        cipher = OpenSSL::Cipher.new('aes-256-gcm')
        cipher.decrypt
        cipher.key = Digest::SHA256.digest("redmine-git-host-envelope-v1\0".b + @key)
        cipher.iv = wire.byteslice(0, 12)
        cipher.auth_tag = wire.byteslice(-16, 16)
        raw = cipher.update(wire.byteslice(12, wire.bytesize - 28)) + cipher.final
        JSON.parse(raw, max_nesting: 8)
      rescue ArgumentError, JSON::ParserError, OpenSSL::Cipher::CipherError
        nil
      end

      def valid_request?(payload, env, body)
        return false unless payload.is_a?(Hash) && payload.keys.sort == REQUIRED_FIELDS
        return false unless payload['version'] == 1 && payload['method'] == env['REQUEST_METHOD']
        return false unless payload['path'] == env['PATH_INFO'] && payload['query'] == env['QUERY_STRING'].to_s
        return false unless payload['issued_at'].is_a?(Integer) && (Time.now.to_i - payload['issued_at']).abs <= CLOCK_SKEW_SECONDS
        return false unless payload['nonce'].is_a?(String) && payload['nonce'].match?(/\A[0-9a-f]{32}\z/)

        digest = payload['body_sha256']
        digest.is_a?(String) && digest.match?(/\A[0-9a-f]{64}\z/) &&
          OpenSSL.fixed_length_secure_compare(Digest::SHA256.hexdigest(body), digest)
      end

      def decode_headers(pairs)
        return unless pairs.is_a?(Array) && pairs.size <= WebhookVerification::MAX_HEADERS

        total = 0
        seen = {}
        output = []
        valid = pairs.all? do |pair|
          next false unless pair.is_a?(Array) && pair.size == 2

          name = decode_bytes(pair[0])
          value = decode_bytes(pair[1])
          next false unless name && value && name.match?(/\A[a-z0-9-]+\z/i)
          next false if value.bytesize > WebhookVerification::MAX_HEADER_BYTES || value.match?(/[\r\n]/)

          total += name.bytesize + value.bytesize
          next false if total > MAX_RAW_HEADER_BYTES || seen[name.downcase]

          seen[name.downcase] = true
          output << [name, value]
          true
        end
        output if valid
      end

      def decode_bytes(value)
        return unless value.is_a?(String) && value.match?(/\A[A-Za-z0-9_-]*\z/)

        Base64.urlsafe_decode64(value)
      rescue ArgumentError
        nil
      end

      def valid_api_key_binding?(payload, env, headers)
        if env['PATH_INFO'].to_s.b.match?(BodyGate::RECEIPT_PATH)
          payload['api_key_sha256'].nil?
        else
          key = env['HTTP_X_REDMINE_API_KEY']
          digest = payload['api_key_sha256']
          return false unless headers.empty? && key.is_a?(String) && digest.is_a?(String) && digest.match?(/\A[0-9a-f]{64}\z/)

          OpenSSL.fixed_length_secure_compare(Digest::SHA256.hexdigest(key), digest)
        end
      end

      def unavailable
        [503, {'content-type' => 'text/plain', 'content-length' => '0', 'cache-control' => 'no-store'}, []]
      end
    end
  end
end
