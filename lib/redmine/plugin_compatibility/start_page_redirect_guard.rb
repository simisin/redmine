# frozen_string_literal: true

# Redmine - project management software
# Copyright (C) 2026 Redmine contributors
#
# This program is free software; you can redistribute it and/or
# modify it under the terms of the GNU General Public License
# as published by the Free Software Foundation; either version 2
# of the License, or (at your option) any later version.

require 'digest'
require 'find'
require 'uri'

module Redmine
  module PluginCompatibility
    module StartPageRedirectGuard
      PLUGIN_VERSION = '0.2.0'
      SOURCE_ROOT = '425b00df799c8941470c256c578283dc5a4f9eb796a63cfeec83608831ad7d3c'
      SOURCE_FILES = 9
      SOURCE_BYTES = 43_431
      INIT_SOURCE = 'init.rb'
      INIT_SHA256 = 'ec442427461fe5c32262833e20ab8c0a3fcd1d9249e8d0e60e20f9edde4331fa'
      CALLBACK_SOURCE = 'lib/welcome_controller_patch.rb'
      CALLBACK_SHA256 = 'de49fe928716ad159101aceabbc13343fd058cf782cecbd8dc6f547819c04a85'
      CORE_SOURCE = 'app/controllers/welcome_controller.rb'
      CORE_SHA256 = 'dab92310aad0b954178409ac60ad6ce5ca74aa36c03f53a1f198a58c80c68973'
      ACTIONPACK_VERSION = '8.1.4.1'
      MAX_FILES = 32
      MAX_BYTES = 128 * 1024
      MAX_ORIGIN_BYTES = 512

      Origin = Struct.new(:scheme, :host, :port, :mount, keyword_init: true)

      class SourceMismatch < StandardError; end
      class Rejected < StandardError; end

      class << self
        def active?
          settings = Setting.plugin_redmine_startpage || {}
          ActiveModel::Type::Boolean.new.cast(settings['startpage_active'])
        end

        def install!
          return unless Redmine::Plugin.installed?(:redmine_startpage)

          verify_source!
          controller = WelcomeController
          guarded = controller.instance_method(:redirect_to_configured_startpage).owner == ControllerMethods
          verify_controller!(controller, guarded: guarded)
          controller.prepend(ControllerMethods) unless guarded
          unless controller._process_action_callbacks.any? { |callback| callback.filter == :require_start_page_canonical_origin }
            controller.prepend_before_action :require_start_page_canonical_origin, only: :index
          end
          verify_controller!(controller, guarded: true)
        end

        def verify_runtime!
          verify_source!
          verify_controller!(WelcomeController, guarded: true)
        end

        def canonical_origin!
          scheme = Setting.protocol.to_s
          raise Rejected, 'Start Page origin unavailable' unless %w[http https].include?(scheme)

          raw = Setting.host_name.to_s
          raise Rejected, 'Start Page origin unavailable' unless raw.bytesize.between?(1, MAX_ORIGIN_BYTES)

          uri = strict_uri(raw.match?(/\Ahttps?:\/\//i) ? raw : "#{scheme}://#{raw}")
          raise Rejected, 'Start Page origin unavailable' unless
            uri.scheme == scheme && uri.query.nil? && uri.fragment.nil?

          mount = mount_path!
          configured_path = uri.path.to_s
          raise Rejected, 'Start Page origin path changed' unless
            configured_path.empty? || configured_path == '/' || configured_path == mount

          Origin.new(scheme: scheme, host: uri.host.downcase, port: uri.port, mount: mount)
        end

        def verify_request_origin!(request, origin)
          require_authority!(request.get_header('HTTP_HOST'), origin)

          forwarded_host = request.get_header('HTTP_X_FORWARDED_HOST')
          require_authority!(forwarded_host, origin) unless forwarded_host.nil?

          forwarded_proto = request.get_header('HTTP_X_FORWARDED_PROTO')
          raise Rejected, 'Start Page request origin changed' if
            forwarded_proto && forwarded_proto != origin.scheme

          forwarded = request.get_header('HTTP_FORWARDED')
          verify_forwarded!(forwarded, origin) unless forwarded.nil?

          effective = strict_uri(request.base_url)
          raise Rejected, 'Start Page request origin changed' unless same_origin?(effective, origin)
        end

        def safe_location!(location, origin)
          raise Rejected, 'Start Page destination rejected' unless
            location.is_a?(String) && location.bytesize.between?(1, 8192) &&
            !location.match?(/[\x00-\x1f\x7f]/)

          uri = strict_uri(location)
          raise Rejected, 'Start Page destination rejected' unless same_origin?(uri, origin)

          path = uri.path.to_s
          raise Rejected, 'Start Page destination rejected' unless path.start_with?('/')
          raise Rejected, 'Start Page destination rejected' if path.include?('\\') ||
            path.match?(/%(?:2e|2f|5c|25)/i) || path.split('/').include?('..') ||
            path.split('/').include?('.')

          mount = origin.mount
          raise Rejected, 'Start Page destination rejected' unless
            mount.empty? || path == mount || path.start_with?("#{mount}/")

          location
        end

        private

        def verify_source!
          plugin = Redmine::Plugin.find(:redmine_startpage)
          raise SourceMismatch, 'Unsupported Start Page version' unless plugin.version.to_s == PLUGIN_VERSION

          loader = File.expand_path(Redmine::PluginLoader.directory.to_s)
          plugin_dir = File.join(loader, 'redmine_startpage')
          raise SourceMismatch, 'Unexpected Start Page directory' unless plugin.directory.to_s == plugin_dir
          raise SourceMismatch, 'Start Page directory is a symlink' if File.symlink?(plugin_dir)
          raise SourceMismatch, 'Start Page directory escapes loader' unless
            File.realpath(plugin_dir) == File.join(File.realpath(loader), 'redmine_startpage')

          raise SourceMismatch, 'Start Page source changed' unless source_closure(plugin_dir) ==
            [SOURCE_ROOT, SOURCE_FILES, SOURCE_BYTES]
          raise SourceMismatch, 'Start Page init changed' unless
            Digest::SHA256.file(File.join(plugin_dir, INIT_SOURCE)).hexdigest == INIT_SHA256
          raise SourceMismatch, 'Start Page callback changed' unless
            Digest::SHA256.file(File.join(plugin_dir, CALLBACK_SOURCE)).hexdigest == CALLBACK_SHA256
          raise SourceMismatch, 'Core welcome action changed' unless
            Digest::SHA256.file(Rails.root.join(CORE_SOURCE)).hexdigest == CORE_SHA256
          raise SourceMismatch, 'Rails redirect contract changed' unless
            Gem.loaded_specs.fetch('actionpack').version.to_s == ACTIONPACK_VERSION &&
            WelcomeController.instance_method(:_compute_redirect_to_location).owner == ActionController::Redirecting
        rescue Errno::ENOENT, Errno::EACCES, KeyError, NameError, TypeError
          raise SourceMismatch, 'Start Page source unavailable'
        end

        def source_closure(plugin_dir)
          entries = []
          Find.find(plugin_dir) do |path|
            next if path == plugin_dir

            relative = path.delete_prefix("#{plugin_dir}/")
            if relative == '.git'
              raise SourceMismatch, 'Unexpected Start Page metadata' unless File.directory?(path) && !File.symlink?(path)

              Find.prune
            end

            raise SourceMismatch, 'Start Page source contains symlink' if File.symlink?(path)
            next if File.directory?(path)
            raise SourceMismatch, 'Unexpected Start Page source entry' unless File.file?(path)

            entries << [relative, path]
            raise SourceMismatch, 'Start Page source limit exceeded' if entries.length > MAX_FILES
          end

          digest = Digest::SHA256.new
          bytes = 0
          entries.sort_by { |relative, _| relative.b }.each do |relative, path|
            size = File.size(path)
            bytes += size
            raise SourceMismatch, 'Start Page source limit exceeded' if bytes > MAX_BYTES

            digest.update(relative.b)
            digest.update("\0")
            digest.update(size.to_s)
            digest.update("\0")
            digest.update(Digest::SHA256.file(path).hexdigest)
            digest.update("\n")
          end
          [digest.hexdigest, entries.length, bytes]
        end

        def verify_controller!(controller, guarded:)
          method = controller.instance_method(:redirect_to_configured_startpage)
          if guarded
            raise SourceMismatch, 'Start Page guard was bypassed' unless
              method.owner == ControllerMethods &&
              controller.instance_method(:redirect_to).owner == ControllerMethods

            method = method.super_method
            redirect_method = controller.instance_method(:redirect_to).super_method
            raise SourceMismatch, 'Rails redirect method changed' unless
              redirect_method&.owner == ActionController::Instrumentation
          end
          callback_file = File.join(Redmine::PluginLoader.directory.to_s, 'redmine_startpage', CALLBACK_SOURCE)
          raise SourceMismatch, 'Start Page callback method changed' unless
            method&.owner == WelcomeControllerPatch &&
            File.realpath(method.source_location&.first) == File.realpath(callback_file)

          callbacks = controller._process_action_callbacks.select { |cb| cb.kind == :before }
          plugin_callbacks = callbacks.select { |cb| cb.filter == :redirect_to_configured_startpage }
          raise SourceMismatch, 'Start Page callback changed' unless
            plugin_callbacks.length == 1 && index_only?(plugin_callbacks.first)

          filters = callbacks.map(&:filter)
          login_index = filters.index(:check_if_login_required)
          plugin_index = filters.index(:redirect_to_configured_startpage)
          raise SourceMismatch, 'Start Page login order changed' unless login_index && login_index < plugin_index

          if guarded
            host_callbacks = callbacks.select { |cb| cb.filter == :require_start_page_canonical_origin }
            host_index = filters.index(:require_start_page_canonical_origin)
            raise SourceMismatch, 'Start Page host gate changed' unless
              host_callbacks.length == 1 && index_only?(host_callbacks.first) && host_index < login_index
          end
        rescue Errno::ENOENT, NameError, TypeError
          raise SourceMismatch, 'Start Page callback unavailable'
        end

        def index_only?(callback)
          conditions = callback.instance_variable_get(:@if)
          exclusions = callback.instance_variable_get(:@unless)
          return false unless conditions.is_a?(Array) && conditions.length == 1 && exclusions == []

          condition = conditions.first
          condition.instance_of?(AbstractController::Callbacks::ActionFilter) &&
            condition.instance_variable_get(:@filters) == [callback.filter] &&
            condition.instance_variable_get(:@conditional_key) == :only &&
            condition.instance_variable_get(:@actions).to_a == ['index']
        end

        def strict_uri(value)
          raise Rejected, 'Start Page URL rejected' unless value.is_a?(String) &&
            value.bytesize.between?(1, MAX_ORIGIN_BYTES * 16) && !value.match?(/[\x00-\x20\x7f]/)

          uri = URI.parse(value)
          raise Rejected, 'Start Page URL rejected' unless
            %w[http https].include?(uri.scheme) && uri.host.present? && uri.userinfo.nil? &&
            uri.port.between?(1, 65_535)

          uri
        rescue URI::InvalidURIError, ArgumentError
          raise Rejected, 'Start Page URL rejected'
        end

        def mount_path!
          mount = Redmine::Utils.relative_url_root.to_s
          return '' if mount.empty? || mount == '/'

          raise Rejected, 'Start Page mount rejected' unless
            mount.start_with?('/') && !mount.end_with?('/') && !mount.include?('//') &&
            !mount.include?('\\') && !mount.include?('%') &&
            mount.split('/').none? { |part| part == '.' || part == '..' }

          mount
        end

        def require_authority!(value, origin)
          raise Rejected, 'Start Page request origin changed' unless
            value.is_a?(String) && value.bytesize.between?(1, MAX_ORIGIN_BYTES) &&
            !value.include?(',') && !value.include?('/')

          uri = strict_uri("#{origin.scheme}://#{value}")
          raise Rejected, 'Start Page request origin changed' unless
            same_origin?(uri, origin) && uri.path.empty? && uri.query.nil? && uri.fragment.nil?
        end

        def verify_forwarded!(value, origin)
          raise Rejected, 'Start Page request origin changed' unless
            value.is_a?(String) && value.bytesize.between?(1, MAX_ORIGIN_BYTES) && !value.include?(',')

          fields = {}
          value.split(';').each do |part|
            key, field_value = part.strip.split('=', 2)
            raise Rejected, 'Start Page request origin changed' unless
              key&.match?(/\A[a-z]+\z/i) && field_value && !fields.key?(key.downcase)

            field_value = field_value[1...-1] if field_value.start_with?('"') && field_value.end_with?('"')
            raise Rejected, 'Start Page request origin changed' if field_value.include?('"') || field_value.include?('\\')

            fields[key.downcase] = field_value
          end
          raise Rejected, 'Start Page request origin changed' unless
            fields['host'] && fields['proto'] == origin.scheme

          require_authority!(fields['host'], origin)
        end

        def same_origin?(uri, origin)
          uri.scheme == origin.scheme && uri.host.downcase == origin.host && uri.port == origin.port
        end
      end

      module ControllerMethods
        def require_start_page_canonical_origin
          StartPageRedirectGuard.verify_runtime!
          return unless StartPageRedirectGuard.active?

          @start_page_canonical_origin = StartPageRedirectGuard.canonical_origin!
          StartPageRedirectGuard.verify_request_origin!(request, @start_page_canonical_origin)
        rescue Rejected
          head :bad_request
        end

        def redirect_to_configured_startpage
          StartPageRedirectGuard.verify_runtime!
          if StartPageRedirectGuard.active?
            @start_page_canonical_origin = StartPageRedirectGuard.canonical_origin!
            StartPageRedirectGuard.verify_request_origin!(request, @start_page_canonical_origin)
          end
          @start_page_redirect_scope = true
          super
        rescue Rejected
          head :bad_request
        ensure
          @start_page_redirect_scope = false
        end

        def redirect_to(options = {}, response_options = {})
          return super unless @start_page_redirect_scope

          location = _compute_redirect_to_location(request, options)
          origin = StartPageRedirectGuard.canonical_origin!
          StartPageRedirectGuard.verify_request_origin!(request, origin)
          StartPageRedirectGuard.safe_location!(location, origin)
          super(location, response_options)
        rescue Rejected
          raise ActionController::UrlGenerationError, 'Start Page destination rejected'
        end
      end
    end
  end
end
