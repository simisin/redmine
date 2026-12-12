# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'base64'
require 'digest'
require 'json'
require 'openssl'
require 'redmine/git_host/recovery_configuration'

module Redmine
  module GitHost
    class RecoveryGrant
      class Invalid < StandardError; end

      class UniqueHash < Hash
        def []=(key, value)
          raise Invalid, 'Duplicate recovery JSON key' if key?(key)

          super
        end
      end

      ENVELOPE_KEYS = %w[payload signature version].freeze
      PAYLOAD_KEYS = %w[
        binding_sha256 challenge connection_id deployment_id expires_at external_repository_id
        issued_at key_fingerprint key_id nonce observation_sha256 old_sha project_id provider provider_instance
        ref repository_id snapshot_after_sha256 snapshot_before_sha256 target_sha version
      ].freeze
      SHA = /\A[0-9a-f]{40}\z/
      DIGEST = /\A[0-9a-f]{64}\z/
      UUID = /\A[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\z/
      REF = /\Arefs\/heads\/[A-Za-z0-9][A-Za-z0-9._\/-]{0,200}\z/
      ID_MAX = (2**63) - 1

      attr_reader :payload, :digest, :fingerprint

      def initialize(payload, digest, fingerprint, verifier_identity)
        @payload = payload.freeze
        @digest = digest.freeze
        @fingerprint = fingerprint.freeze
        @verifier_identity = verifier_identity.freeze
      end

      def self.load!(path, expected_digest)
        raise Invalid, 'Invalid grant digest' unless expected_digest.is_a?(String) && DIGEST.match?(expected_digest)

        raw = read_grant(path)
        digest = Digest::SHA256.hexdigest(raw)
        raise Invalid, 'Grant changed' unless digest == expected_digest

        envelope = parse(raw, ENVELOPE_KEYS)
        raise Invalid, 'Invalid grant version' unless envelope['version'] == 1

        payload_bytes = Base64.strict_decode64(envelope.fetch('payload'))
        signature = Base64.strict_decode64(envelope.fetch('signature'))
        raise Invalid, 'Invalid grant size' unless payload_bytes.bytesize.between?(1, 3072) && signature.bytesize == 64

        payload = parse(payload_bytes, PAYLOAD_KEYS)
        raise Invalid, 'Noncanonical grant' unless payload_bytes.ascii_only? && JSON.generate(payload.sort.to_h) == payload_bytes

        verifier, verifier_identity = read_verifier
        validate_payload!(payload, verifier)
        key = OpenSSL::PKey.read(Base64.strict_decode64(verifier.fetch('public_key_spki')))
        raise Invalid, 'Invalid recovery key' unless key.oid == 'ED25519'

        fingerprint = Digest::SHA256.hexdigest(key.public_to_der)
        raise Invalid, 'Wrong recovery key' unless fingerprint == payload['key_fingerprint']
        raise Invalid, 'Invalid recovery signature' unless key.verify(nil, signature, payload_bytes)

        new(payload, digest, fingerprint, verifier_identity)
      rescue ArgumentError, TypeError, JSON::ParserError, OpenSSL::PKey::PKeyError, KeyError
        raise Invalid, 'Invalid recovery grant'
      end

      def verifier_unchanged!
        _, identity = self.class.read_verifier
        raise Invalid, 'Recovery verifier changed' unless identity == @verifier_identity
      end

      def self.read_verifier
        RecoveryConfiguration.read!
      rescue RecoveryConfiguration::Invalid
        raise Invalid, 'Recovery verifier unavailable'
      end

      def self.read_grant(path)
        raise Invalid, 'Invalid grant path' unless path.is_a?(String) && path.start_with?('/') &&
          File.expand_path(path) == path

        parent = File.dirname(path)
        raise Invalid, 'Unsafe grant parent' unless File.realpath(parent) == parent

        stat = File.lstat(parent)
        raise Invalid, 'Unsafe grant parent' unless stat.directory? && stat.uid == Process.euid &&
          (stat.mode & 0o077).zero?

        stat = File.lstat(path)
        raise Invalid, 'Unsafe grant' unless stat.file? && !stat.symlink? && stat.uid == Process.euid &&
          stat.nlink == 1 && (stat.mode & 0o777) == 0o600 && stat.size.between?(1, 4096)

        File.open(path, File::RDONLY | File::NOFOLLOW) do |file|
          current = file.stat
          raise Invalid, 'Grant changed' unless [stat.dev, stat.ino, stat.uid, stat.mode, stat.size] ==
            [current.dev, current.ino, current.uid, current.mode, current.size]

          file.read(4097)
        end
      rescue SystemCallError, IOError
        raise Invalid, 'Recovery grant unavailable'
      end

      def self.parse(raw, keys)
        result = JSON.parse(raw, object_class: UniqueHash, max_nesting: 4)
        raise Invalid, 'Invalid recovery JSON' unless result.is_a?(Hash) && result.keys.sort == keys.sort &&
          raw.ascii_only? && JSON.generate(result.sort.to_h) == raw

        result
      end

      def self.validate_payload!(data, verifier)
        ids = %w[connection_id repository_id project_id]
        raise Invalid, 'Invalid grant ID' unless ids.all? { |key| data[key].is_a?(Integer) && data[key].between?(1, ID_MAX) }
        raise Invalid, 'Invalid grant binding' unless data['version'] == 1 &&
          data['deployment_id'] == verifier['deployment_id'] && data['key_id'] == verifier['key_id'] &&
          DIGEST.match?(data['binding_sha256']) && DIGEST.match?(data['key_fingerprint']) &&
          data['provider'].is_a?(String) && GitHostConnection::PROVIDERS.include?(data['provider']) &&
          data['provider_instance'].is_a?(String) && data['provider_instance'].bytesize.between?(1, 255) &&
          data['external_repository_id'].is_a?(String) && data['external_repository_id'].bytesize.between?(1, 64) &&
          REF.match?(data['ref']) && !data['ref'].include?('..') && !data['ref'].include?('//') &&
          SHA.match?(data['old_sha']) && SHA.match?(data['target_sha']) &&
          data['old_sha'] != '0' * 40 && data['target_sha'] != '0' * 40 && data['old_sha'] != data['target_sha'] &&
          %w[nonce challenge].all? { |key| data[key].is_a?(String) && data[key].match?(/\A[0-9a-f]{32}\z/) } &&
          %w[snapshot_before_sha256 snapshot_after_sha256 observation_sha256].all? { |key| data[key].is_a?(String) && DIGEST.match?(data[key]) }

        issued = data['issued_at']
        expires = data['expires_at']
        now = Time.now.to_i
        raise Invalid, 'Expired recovery grant' unless issued.is_a?(Integer) && expires.is_a?(Integer) &&
          issued <= now + 30 && expires > now && expires > issued && expires - issued <= 300
      end
    end
  end
end
