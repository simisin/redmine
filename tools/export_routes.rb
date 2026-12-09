#!/usr/bin/env ruby
# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

# Run with: RAILS_ENV=test bundle exec bin/rails runner tools/export_routes.rb
require_relative '../lib/redmine/route_inventory'

puts JSON.pretty_generate(Redmine::RouteInventory.export)
