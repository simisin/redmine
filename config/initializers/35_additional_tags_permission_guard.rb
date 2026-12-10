# frozen_string_literal: true

Rails.application.config.to_prepare do
  if Redmine::Plugin.installed?(:additional_tags)
    Redmine::PluginCompatibility::AdditionalTagsPermissionGuard.install!
  end
end
