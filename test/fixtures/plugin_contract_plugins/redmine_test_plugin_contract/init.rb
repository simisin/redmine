# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

Redmine::Plugin.register :redmine_test_plugin_contract do
  name 'Test plugin redmine_test_plugin_contract'
  author 'Redmine test suite'
  description 'Exercises the Ruby plugin route and hook contract'
  version '0.0.1'
end

require_relative 'app/controllers/plugin_contract_issues_controller'

unless defined?(RedmineTestPluginContractListener)
  class RedmineTestPluginContractListener < Redmine::Hook::Listener
    def controller_issues_new_before_save(context)
      issue = context.fetch(:issue)
      issue.subject = 'Changed by plugin hook' if issue.subject == 'Plugin hook contract'
    end
  end
end

unless Redmine::Hook.listeners.any?(RedmineTestPluginContractListener)
  Redmine::Hook.add_listener(RedmineTestPluginContractListener)
end
