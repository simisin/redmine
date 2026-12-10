# frozen_string_literal: true

# Redmine - project management software
# Copyright (C) 2026  Redmine contributors
#
# This program is free software; you can redistribute it and/or
# modify it under the terms of the GNU General Public License
# as published by the Free Software Foundation; either version 2
# of the License, or (at your option) any later version.

require 'digest'

module Redmine
  module PluginCompatibility
    module AdditionalTagsPermissionGuard
      MAX_ISSUES = 200
      AUTHORIZATION_BUDGET = 5.0
      PLUGIN_VERSION = '4.6.0'
      SOURCE_DIGESTS = {
        'init.rb' => 'b743a79498f29b91381b1d820d09fe3847dff9bee27edbb5b6dde4c8827fe784',
        'lib/additional_tags.rb' => '7c5e73a96ddd8e8df1fb5bde8f2ca51f23a672db85fc5d3302782192abe86a17',
        'config/routes.rb' => 'dcde455c6baffbd325c52b80441a840948f903d21c343158c613b907366bcaac',
        'app/controllers/issue_tags_controller.rb' => 'd5b11bf11598d13338d34fec231dcb1738f64e6606afc87dc637139461e2d45a'
      }.freeze

      class SourceMismatch < StandardError; end
      class AuthorizationBudgetExceeded < StandardError; end
      class TooManyIssues < StandardError; end

      class << self
        def install!
          return unless Redmine::Plugin.installed?(:additional_tags)

          plugin = Redmine::Plugin.find(:additional_tags)
          if plugin.version.to_s != PLUGIN_VERSION
            Rails.logger.warn('Additional Tags compatibility guard: unsupported plugin version')
            return
          end

          controller_file = verified_controller_file!(plugin)
          controller = 'IssueTagsController'.constantize
          verify_controller!(controller, controller_file)
          controller.prepend(ControllerMethods) unless controller.ancestors.first == ControllerMethods
          verify_callback_order!(controller)
          Rails.application.config.x.additional_tags_permission_guard = PLUGIN_VERSION
        end

        def verified_controller_file!(plugin)
          loader_dir = File.expand_path(Redmine::PluginLoader.directory.to_s)
          plugin_dir = File.join(loader_dir, 'additional_tags')
          raise SourceMismatch, 'Unexpected plugin directory' unless plugin.directory.to_s == plugin_dir
          raise SourceMismatch, 'Plugin directory is a symlink' if File.symlink?(plugin_dir)
          raise SourceMismatch, 'Plugin directory is outside the loader' unless
            File.realpath(plugin_dir) == File.join(File.realpath(loader_dir), 'additional_tags')

          SOURCE_DIGESTS.each do |relative, expected|
            path = plugin_path!(plugin_dir, relative)
            raise SourceMismatch, "Source mismatch: #{relative}" unless Digest::SHA256.file(path).hexdigest == expected
          end
          plugin_path!(plugin_dir, 'app/controllers/issue_tags_controller.rb')
        rescue Errno::ENOENT, Errno::EACCES => e
          raise SourceMismatch, "Plugin source unavailable: #{e.class.name}"
        end

        def plugin_path!(plugin_dir, relative)
          path = plugin_dir
          relative.split('/').each do |part|
            path = File.join(path, part)
            raise SourceMismatch, "Symlink in plugin source: #{relative}" if File.symlink?(path)
          end
          raise SourceMismatch, "Source file unavailable: #{relative}" unless File.file?(path)
          raise SourceMismatch, "Source escapes plugin: #{relative}" unless
            File.realpath(path).start_with?("#{File.realpath(plugin_dir)}/")

          path
        end

        def verify_controller!(controller, controller_file)
          update_method = controller.instance_method(:update)
          update_method = update_method.super_method if update_method.owner == ControllerMethods
          source = update_method&.source_location&.first
          raise SourceMismatch, 'Unexpected issue-tags update method' unless
            source && File.realpath(source) == File.realpath(controller_file)

          callbacks = controller._process_action_callbacks.select do |callback|
            callback.kind == :before && callback.filter == :find_issues
          end
          raise SourceMismatch, 'Issue lookup callback is missing or duplicated' unless callbacks.size == 1
        rescue Errno::ENOENT
          raise SourceMismatch, 'Issue-tags controller source unavailable'
        end

        def verify_callback_order!(controller)
          filters = controller._process_action_callbacks.select { |callback| callback.kind == :before }.map(&:filter)
          required = [:api_session, :session_expiration, :user_setup, :check_if_login_required,
                      :set_localization, :check_password_change, :check_twofa_activation, :find_issues]
          positions = required.map { |filter| filters.index(filter) }
          raise SourceMismatch, 'Issue-tags callback order changed' if positions.any?(&:nil?) || positions != positions.sort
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
        def update
          requested_ids = guarded_requested_ids!
          actor = User.current
          raise ::Unauthorized unless actor&.logged?
          raise ::Unauthorized unless @issues.is_a?(Array) && @issues.any?
          raise ::Unauthorized unless @issues.map(&:id).sort == requested_ids.sort

          result = nil
          Issue.transaction do
            started = Process.clock_gettime(Process::CLOCK_MONOTONIC)
            locked = {}
            requested_ids.sort.each do |id|
              guard_budget!(started)
              issue = Issue.lock('FOR UPDATE NOWAIT').find_by(id: id)
              guard_budget!(started)
              raise ::Unauthorized unless issue

              locked[id] = issue
            end

            @issues = @issues.map { |issue| locked.fetch(issue.id) }
            @projects = @issues.map(&:project).uniq
            @project = @projects.one? ? @projects.first : nil
            raise ::Unauthorized if @projects.any?(&:nil?)
            raise ::Unauthorized unless @issues.all? { |issue| issue.visible?(actor) }
            raise ::Unauthorized unless @projects.all? { |project| actor.allowed_to?(:edit_issue_tags, project) }

            guard_budget!(started)

            flash.delete(:notice)
            flash.delete(:error)
            result = super
            raise ActiveRecord::Rollback unless guarded_update_succeeded?
          end
          result
        rescue AuthorizationBudgetExceeded
          head :service_unavailable
        rescue TooManyIssues
          head :content_too_large
        rescue ActiveRecord::StatementInvalid => e
          raise unless AdditionalTagsPermissionGuard.lock_unavailable?(e)

          head :service_unavailable
        end

        private

        def find_issues
          return super unless action_name == 'update'
          return unless require_login

          raw = params[:id] || params[:ids]
          count = raw.is_a?(Array) ? raw.length : 1
          return head :content_too_large if count > MAX_ISSUES
          return super if raw.nil? || raw == []

          guarded_requested_ids!
          super
        end

        def guarded_requested_ids!
          raw = params[:id] || params[:ids]
          values = params[:id] ? [raw] : raw
          raise ::Unauthorized unless values.is_a?(Array) && values.any?
          raise TooManyIssues if values.size > MAX_ISSUES
          raise ::Unauthorized unless values.all? do |value|
            value.is_a?(String) && value.bytesize <= 19 && /\A[1-9][0-9]*\z/.match?(value)
          end

          ids = values.map(&:to_i)
          raise ::Unauthorized unless ids.uniq.size == ids.size

          id_bytes = Issue.columns_hash.fetch(Issue.primary_key).limit || 8
          maximum = (1 << (id_bytes * 8 - 1)) - 1
          raise ::Unauthorized unless ids.all? { |id| id <= maximum }

          ids
        end

        def guard_budget!(started)
          elapsed = Process.clock_gettime(Process::CLOCK_MONOTONIC) - started
          raise AuthorizationBudgetExceeded if elapsed > AUTHORIZATION_BUDGET
        end

        def guarded_update_succeeded?
          flash[:notice] == t(:notice_tags_added) && flash[:error].blank? &&
            performed? && [200, 302, 303].include?(response.status)
        end
      end
    end
  end
end
