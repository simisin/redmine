# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

module Redmine
  module ReferenceListProfile
    def self.hooks_match?
      expected_hooks = [Redmine::Hook::ViewListener,
                        Redmine::PluginCompatibility::MegaCalendarIssueGuard::HeadHook]
      listeners = Redmine::Hook.listeners
      listeners.instance_of?(Array) && [[], expected_hooks].include?(listeners.map(&:class))
    end

    def self.current?
      return false unless hooks_match?

      stack = Rails.application.middleware.to_a
      return false unless Redmine::TrackerXmlOwnerGuard.middleware_profile_matches?(
        Rails.env.to_s, stack.map {|middleware| middleware.klass.name}
      )

      transformers = stack.filter_map do |middleware|
        name = middleware.klass.name
        [name, middleware.args, middleware.block.nil?] if
          name&.match?(/(ETag|Deflater|Compression|ContentLength|ConditionalGet|Head)\z/)
      end
      transformers == Redmine::TrackerXmlOwnerGuard::EXPECTED_RESPONSE_MIDDLEWARE
    end
  end
end
