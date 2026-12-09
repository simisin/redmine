# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'digest'
require 'json'

module Redmine
  module RouteInventory
    SCHEMA_VERSION = 1

    module_function

    def export(route_set = Rails.application.routes)
      routes = []
      collect_routes(route_set, [], routes, [])
      {
        'schema_version' => SCHEMA_VERSION,
        'redmine_version' => Redmine::VERSION.to_s,
        'rails_version' => Rails.version,
        'routes' => routes
      }
    end

    def collect_routes(route_set, mount_chain, rows, ancestry)
      raise ArgumentError, 'recursive mounted route set' if ancestry.include?(route_set.object_id)

      next_ancestry = ancestry + [route_set.object_id]
      route_set.routes.each_with_index do |route, ordinal|
        defaults = route.defaults
        controller = safe_route_value(defaults[:controller])
        action = safe_route_value(defaults[:action])
        nested = nested_route_set(route.app)
        controller = action = nil if nested
        kind = if nested
                 'mount'
               elsif controller
                 'controller'
               else
                 'opaque'
               end
        path = route.path.spec.to_s
        verb = route.verb.to_s
        name = safe_route_value(route.name)
        route_id = Digest::SHA256.hexdigest(
          JSON.generate([mount_chain, ordinal, verb, path, name, controller, action])
        )[0, 32]
        rows << {
          'id' => route_id,
          'mount_chain' => mount_chain,
          'ordinal' => ordinal,
          'verb' => verb,
          'path' => path,
          'name' => name,
          'controller' => controller,
          'action' => action,
          'kind' => kind
        }
        collect_routes(nested, mount_chain + [route_id], rows, next_ancestry) if nested
      end
    end

    def nested_route_set(app)
      seen = []
      while app && !seen.include?(app.object_id)
        return app if app.is_a?(ActionDispatch::Routing::RouteSet)

        seen << app.object_id
        app = app.respond_to?(:app) ? app.app : nil
      end
      nil
    end

    def safe_route_value(value)
      return unless value.is_a?(String) || value.is_a?(Symbol)

      rendered = value.to_s
      rendered unless rendered.empty?
    end
  end
end
