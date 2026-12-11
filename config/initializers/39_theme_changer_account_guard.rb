# frozen_string_literal: true

Rails.application.config.to_prepare do
  if Redmine::Plugin.installed?(:redmine_theme_changer)
    Redmine::PluginCompatibility::ThemeChangerAccountGuard.install!
  end
end
