# frozen_string_literal: true

Rails.application.config.to_prepare do
  if Redmine::Plugin.installed?(:redmine_auto_assign)
    Redmine::PluginCompatibility::AutoAssignIssueGuard.install!
  end
end
