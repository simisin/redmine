# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'stringio'

module Redmine
  module GitHost
    class BodyGate
      MAX_BODY_BYTES = 1024 * 1024
      MAX_MANAGEMENT_BODY_BYTES = 8 * 1024
      MAX_ISSUE_LINK_BODY_BYTES = 1024
      MAX_ID = (2**63) - 1
      BOUNDED_BODY_KEY = 'redmine.git_host.bounded_body'
      RECEIPT_PATH = %r{\A/projects/[^/]+/git_host_connections/[^/]+/deliveries\z}
      CONNECTIONS_PATH = %r{\A/projects/[^/]+/git_host_connections\z}
      CONNECTION_PATH = %r{\A/projects/[^/]+/git_host_connections/[0-9]+\z}
      CHANGE_REQUESTS_PATH = %r{\A/projects/[^/]+/git_host_connections/[0-9]+/change_requests\z}
      CHANGE_REQUEST_OBSERVATION_PATH = %r{\A/projects/[^/]+/git_host_connections/[0-9]+/change_requests/[1-9][0-9]{0,18}/observation\z}
      RECONCILIATION_EVIDENCE_PATH = %r{
        \A/projects/(?<project>[a-z0-9][a-z0-9_-]{0,99})
        /git_host_connections/(?<connection>[1-9][0-9]{0,18})
        /change_requests/(?<number>[1-9][0-9]{0,18})/reconciliation_evidence\z
      }x
      ISSUE_LINK_PATH = %r{\A/projects/(?<project>[a-z0-9_-]{1,100})/issues/(?<issue>[1-9][0-9]{0,18})/git_host_change_requests\z}

      def self.issue_link_path(path)
        match = ISSUE_LINK_PATH.match(path)
        return unless match && !match[:project].match?(/\A[0-9]+\z/) && match[:issue].to_i <= MAX_ID

        match
      end

      def self.reconciliation_evidence_path(path)
        match = RECONCILIATION_EVIDENCE_PATH.match(path)
        return unless match && match[:connection].to_i <= MAX_ID && match[:number].to_i <= MAX_ID

        match
      end

      def self.limit_for(method, path)
        return MAX_BODY_BYTES if method == 'POST' && path.match?(RECEIPT_PATH)
        return MAX_MANAGEMENT_BODY_BYTES if method == 'POST' && path.match?(CONNECTIONS_PATH)
        return 0 if method == 'GET' && path.match?(CONNECTIONS_PATH)
        return 0 if method == 'GET' && path.match?(CHANGE_REQUESTS_PATH)
        return 0 if method == 'GET' && path.match?(CHANGE_REQUEST_OBSERVATION_PATH)
        return 0 if method == 'GET' && reconciliation_evidence_path(path)
        return 0 if method == 'GET' && issue_link_path(path)
        return MAX_ISSUE_LINK_BODY_BYTES if method == 'POST' && issue_link_path(path)
        return 0 if method == 'DELETE' && path.match?(CONNECTION_PATH)

        nil
      end

      def initialize(app)
        @app = app
      end

      def call(env)
        limit = self.class.limit_for(env['REQUEST_METHOD'], env['PATH_INFO'].to_s.b)
        return @app.call(env) unless limit

        declared_length = env['CONTENT_LENGTH']
        return response(400) unless valid_declared_length?(declared_length)
        return response(413) if declared_length && declared_length.to_i > limit

        input = env['rack.input']
        return response(400) unless input.respond_to?(:read)

        body = read_bounded_body(input, limit)
        return response(400) unless body.is_a?(String)
        return response(413) if body.bytesize > limit
        return response(400) if declared_length && body.bytesize != declared_length.to_i

        env[BOUNDED_BODY_KEY] = body
        env['rack.input'] = StringIO.new(body)
        @app.call(env)
      end

      private

      def valid_declared_length?(value)
        value.nil? || (value.is_a?(String) && value.bytesize <= 20 && value.b.match?(/\A[0-9]+\z/))
      end

      def read_bounded_body(input, limit)
        body = String.new(encoding: Encoding::BINARY)
        while body.bytesize <= limit
          chunk = input.read(limit + 1 - body.bytesize)
          return unless chunk.nil? || chunk.is_a?(String)
          break if chunk.nil?
          break if chunk.empty?

          body << chunk.b
        end
        body
      rescue IOError, SystemCallError
        nil
      end

      def response(status)
        [status, {'content-type' => 'text/plain', 'content-length' => '0', 'cache-control' => 'no-store'}, []]
      end
    end
  end
end
