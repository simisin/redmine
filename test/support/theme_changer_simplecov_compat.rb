# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

raise 'Theme Changer coverage adapter is test-only' unless ENV['RAILS_ENV'] == 'test' &&
                                                        ENV['REDMINE_THEME_CHANGER_TEST_COMPAT'] == '1'

require 'simplecov'

raise 'Unsupported SimpleCov version' unless Gem.loaded_specs.fetch('simplecov').version.to_s == '1.3.2'

multi_formatter = SimpleCov::Formatter::MultiFormatter
raise 'Unsupported SimpleCov formatter API' if multi_formatter.respond_to?(:[]) ||
                                               multi_formatter.method(:new).parameters != [[:opt, :formatters]]

# Keep generated coverage outside the pinned plugin source tree.
SimpleCov.coverage_path = File.join(File.expand_path('../..', __dir__), 'tmp', 'theme_changer_coverage')

multi_formatter.define_singleton_method(:[]) { |*formatters| new(formatters) }
