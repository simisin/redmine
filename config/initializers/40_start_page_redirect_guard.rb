# frozen_string_literal: true

Rails.application.config.to_prepare do
  if Redmine::Plugin.installed?(:redmine_startpage)
    Redmine::PluginCompatibility::StartPageRedirectGuard.install!
  end
end
