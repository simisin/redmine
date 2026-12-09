# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../../test_helper'
require_relative '../../../../lib/redmine/route_inventory'

class Redmine::RouteInventoryTest < ActiveSupport::TestCase
  def test_application_routes_are_deterministic_and_include_core_routes
    first = Redmine::RouteInventory.export
    second = Redmine::RouteInventory.export

    assert_equal first, second
    assert_equal 1, first['schema_version']
    assert_equal Redmine::VERSION.to_s, first['redmine_version']
    assert first['routes'].any? { |route| route['controller'] == 'issues' && route['action'] == 'index' }
    assert_equal first['routes'].size, first['routes'].pluck('id').uniq.size
  end

  def test_mounted_routes_are_expanded_and_identical_paths_have_distinct_ids
    nested = ActionDispatch::Routing::RouteSet.new
    nested.draw { get '/articles', :to => 'plugin_articles#index' }

    outer = ActionDispatch::Routing::RouteSet.new
    outer.draw do
      mount nested => '/plugin'
      get '/same', :to => 'issues#index'
      get '/same', :to => 'issues#index'
    end

    rows = Redmine::RouteInventory.export(outer)['routes']
    mount = rows.find { |route| route['kind'] == 'mount' }
    child = rows.find { |route| route['controller'] == 'plugin_articles' }
    duplicates = rows.select { |route| route['path'] == '/same(.:format)' }

    assert mount
    assert child
    assert_equal [mount['id']], child['mount_chain']
    assert_equal 2, duplicates.size
    assert_equal 2, duplicates.pluck('id').uniq.size
  end

  def test_rack_endpoint_is_recorded_without_exposing_app_details
    routes = ActionDispatch::Routing::RouteSet.new
    routes.draw { mount proc { |_env| [200, {}, []] } => '/private' }

    row = Redmine::RouteInventory.export(routes)['routes'].first

    assert_equal 'opaque', row['kind']
    assert_nil row['controller']
    assert_nil row['action']
    assert_equal '/private', row['path']
  end
end
