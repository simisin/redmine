# frozen_string_literal: true

# Redmine - project management software
# Copyright (C) 2026  Redmine contributors
#
# This program is free software; you can redistribute it and/or
# modify it under the terms of the GNU General Public License
# as published by the Free Software Foundation; either version 2
# of the License, or (at your option) any later version.

require 'digest'
require 'find'
require 'json'
require 'uri'

module Redmine
  module PluginCompatibility
    module MegaCalendarIssueGuard
      PLUGIN_VERSION = '2.0.4'
      SOURCE_ROOT = 'b1c8f424444c740805656cb478488d3f4769855d702609ab2a996c6efd0bea2c'
      SOURCE_FILES = 292
      SOURCE_BYTES = 3_532_138
      CONTROLLER_SOURCE = 'app/controllers/calendar_controller.rb'
      MAX_BODY_BYTES = 4096
      MAX_CSRF_BYTES = 512
      MAX_API_KEY_BYTES = 128

      class SourceMismatch < StandardError; end
      class Denied < StandardError; end
      class MissingIssue < StandardError; end
      class DuplicateJsonField < StandardError; end

      class UniqueJsonObject < Hash
        def []=(key, value)
          raise DuplicateJsonField if key?(key)

          super
        end
      end

      class << self
        def install!
          @active = false
          return unless Redmine::Plugin.installed?(:mega_calendar)

          plugin = Redmine::Plugin.find(:mega_calendar)
          if plugin.version.to_s != PLUGIN_VERSION
            Rails.logger.warn('Mega calendar issue guard: unsupported plugin version')
            return
          end

          controller_file = verified_source!(plugin)
          controller = 'CalendarController'.constantize
          verify_controller!(controller, controller_file)
          controller.prepend(ControllerMethods) unless controller.ancestors.include?(ControllerMethods)
          raise SourceMismatch, 'Unexpected calendar guard order' unless controller.ancestors.first == ControllerMethods

          controller.accept_api_auth(*(controller.accept_api_auth | [:change_issue]))
          verify_callback_order!(controller)
          @active = true
        end

        def active?
          @active == true
        end

        def route_enabled?
          return false unless active? && Redmine::Plugin.installed?(:mega_calendar)

          plugin = Redmine::Plugin.find(:mega_calendar)
          return false unless plugin.version.to_s == PLUGIN_VERSION

          verified_source!(plugin)
          true
        end

        def verified_source!(plugin)
          loader_dir = File.expand_path(Redmine::PluginLoader.directory.to_s)
          plugin_dir = File.join(loader_dir, 'mega_calendar')
          raise SourceMismatch, 'Unexpected plugin directory' unless plugin.directory.to_s == plugin_dir
          raise SourceMismatch, 'Plugin directory is a symlink' if File.symlink?(plugin_dir)
          raise SourceMismatch, 'Plugin directory is outside the loader' unless
            File.realpath(plugin_dir) == File.join(File.realpath(loader_dir), 'mega_calendar')

          source_root, file_count, byte_count = source_closure(plugin_dir)
          raise SourceMismatch, 'Mega calendar source closure changed' unless
            [source_root, file_count, byte_count] == [SOURCE_ROOT, SOURCE_FILES, SOURCE_BYTES]

          controller_file = File.join(plugin_dir, CONTROLLER_SOURCE)
          raise SourceMismatch, 'Calendar controller source unavailable' unless File.file?(controller_file)

          controller_file
        rescue Errno::ENOENT, Errno::EACCES => e
          raise SourceMismatch, "Plugin source unavailable: #{e.class.name}"
        end

        def source_closure(plugin_dir)
          files = []
          Find.find(plugin_dir) do |path|
            next if path == plugin_dir

            relative = path.delete_prefix("#{plugin_dir}/")
            raise SourceMismatch, 'Symlink in plugin source' if File.symlink?(path)

            if relative == '.git'
              raise SourceMismatch, 'Unexpected Git metadata entry' unless File.directory?(path)

              Find.prune
            end
            next if File.directory?(path)
            raise SourceMismatch, 'Unexpected plugin source entry' unless File.file?(path)

            files << [relative, path]
          end

          root = Digest::SHA256.new
          bytes = 0
          files.sort_by { |relative, _| relative.b }.each do |relative, path|
            size = File.size(path)
            bytes += size
            root.update(relative.b)
            root.update("\0")
            root.update(size.to_s)
            root.update("\0")
            root.update(Digest::SHA256.file(path).hexdigest)
            root.update("\n")
          end
          [root.hexdigest, files.length, bytes]
        end

        def verify_controller!(controller, controller_file)
          method = controller.instance_method(:change_issue)
          method = method.super_method while method && method.owner != controller
          source = method&.source_location&.first
          raise SourceMismatch, 'Unexpected calendar issue action' unless
            source && File.realpath(source) == File.realpath(controller_file)

          callbacks = controller._process_action_callbacks.select do |callback|
            callback.kind == :before && callback.filter == :check_plugin_right
          end
          raise SourceMismatch, 'Calendar allowlist callback changed' unless callbacks.one?
        rescue Errno::ENOENT, NameError
          raise SourceMismatch, 'Calendar controller source unavailable'
        end

        def verify_callback_order!(controller)
          filters = controller._process_action_callbacks.select { |callback| callback.kind == :before }.map(&:filter)
          required = [:api_session, :session_expiration, :user_setup, :check_if_login_required,
                      :set_localization, :check_password_change, :check_twofa_activation,
                      :check_plugin_right]
          positions = required.map { |filter| filters.index(filter) }
          raise SourceMismatch, 'Calendar callback order changed' if
            positions.any?(&:nil?) || positions != positions.sort
        end

        def lock_unavailable?(error)
          cause = error.cause
          return false unless cause
          return true if defined?(PG::LockNotAvailable) && cause.is_a?(PG::LockNotAvailable)
          return false unless cause.class.name.start_with?('Trilogy::', 'Mysql2::')

          (cause.respond_to?(:error_code) && cause.error_code == 3572) ||
            (cause.respond_to?(:errno) && cause.errno == 3572)
        end
      end

      module ControllerMethods
        def change_issue
          raise Denied unless MegaCalendarIssueGuard.route_enabled?
          return head :method_not_allowed unless request.patch?

          actor = User.current
          raise Denied unless actor&.logged?
          raise Denied unless actor.active?
          raise Denied unless plugin_allowlisted?(actor)
          raise Denied unless guarded_identity?(actor)

          issue_id = guarded_issue_id!
          result = nil
          Issue.transaction do
            issue = Issue.lock('FOR UPDATE NOWAIT').find_by(id: issue_id)
            raise MissingIssue unless issue
            raise Denied unless issue.project && issue.visible?(actor) && issue.attributes_editable?(actor)

            safe_names = issue.safe_attribute_names(actor)
            raise Denied unless %w[start_date due_date].all? { |name| safe_names.include?(name) }

            result = super
          end
          result
        rescue Denied
          head :forbidden
        rescue MissingIssue
          head :not_found
        rescue ActiveRecord::StatementInvalid => e
          raise unless MegaCalendarIssueGuard.lock_unavailable?(e)

          head :service_unavailable
        end

        private

        def plugin_allowlisted?(actor)
          allowed = Setting.plugin_mega_calendar['allowed_users']
          allowed.is_a?(Array) && allowed.include?(actor.id.to_s)
        end

        def guarded_identity?(actor)
          return false if key_parameter_present?

          if api_request?
            return false unless request.format.json?

            key = request.headers['X-Redmine-API-Key']
            return false unless key.is_a?(String) && key.bytesize.between?(1, MAX_API_KEY_BYTES)
            return false unless Setting.rest_api_enabled?

            owner = User.find_by_api_key(key)
            owner&.active? && owner.id == actor.id
          elsif request.format.html?
            return false if request.headers['X-Redmine-API-Key'].present?

            token = request.x_csrf_token
            token.is_a?(String) && token.bytesize.between?(1, MAX_CSRF_BYTES) &&
              valid_authenticity_token?(session, token)
          else
            false
          end
        end

        def key_parameter_present?
          params.key?(:key) || params.key?('key') ||
            request.query_parameters.key?('key') || request.query_parameters.key?(:key) ||
            request.request_parameters.key?('key') || request.request_parameters.key?(:key)
        end

        def guarded_issue_id!
          body = request.raw_post
          raise Denied unless body.is_a?(String) && body.bytesize.between?(1, MAX_BODY_BYTES)
          raise Denied if request.query_parameters.key?('id') || request.query_parameters.key?(:id)

          posted_id = case request.media_type
                      when 'application/x-www-form-urlencoded'
                        pairs = URI.decode_www_form(body)
                        raise Denied if pairs.map(&:first).uniq.length != pairs.length

                        pairs.to_h['id']
                      when 'application/json'
                        parsed = JSON.parse(body, object_class: UniqueJsonObject)
                        raise Denied unless parsed.is_a?(Hash)

                        parsed['id']
                      else
                        raise Denied
                      end
          raise Denied unless posted_id.is_a?(String) && posted_id.bytesize <= 19
          raise Denied unless /\A[1-9][0-9]*\z/.match?(posted_id)
          raise Denied unless params[:id] == posted_id

          id = posted_id.to_i
          id_bytes = Issue.columns_hash.fetch(Issue.primary_key).limit || 8
          maximum = (1 << (id_bytes * 8 - 1)) - 1
          raise Denied if id > maximum

          id
        rescue URI::InvalidURIError, ArgumentError, JSON::ParserError, DuplicateJsonField
          raise Denied
        end
      end

      class HeadHook < Redmine::Hook::ViewListener
        def view_layouts_base_html_head(context)
          controller = context[:controller]
          return unless controller &&
            ((controller.controller_name == 'calendar' && controller.action_name == 'index') ||
             (controller.controller_name == 'my' && %w[index page].include?(controller.action_name)))
          return unless MegaCalendarIssueGuard.route_enabled?

          path = Rails.application.routes.url_helpers.mega_calendar_issue_compat_path(
            script_name: Redmine::Utils.relative_url_root
          )
          context[:hook_caller].javascript_include_tag(
            'mega_calendar_issue_compat',
            data: {mega_calendar_issue_path: path}
          )
        end
      end
    end
  end
end
