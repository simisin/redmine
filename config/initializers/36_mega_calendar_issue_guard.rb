# frozen_string_literal: true

Rails.application.config.to_prepare do
  if Redmine::Plugin.installed?(:mega_calendar)
    Redmine::PluginCompatibility::MegaCalendarIssueGuard.install!
  end
end
