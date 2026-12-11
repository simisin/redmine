# frozen_string_literal: true

Rails.application.config.to_prepare do
  if Redmine::Plugin.installed?(:redmine_logs)
    Redmine::PluginCompatibility::RedmineLogsFileGuard.install!
  end
end
