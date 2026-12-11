# frozen_string_literal: true

# Redmine - project management software
# Copyright (C) 2026 Redmine contributors
#
# This program is free software; you can redistribute it and/or
# modify it under the terms of the GNU General Public License
# as published by the Free Software Foundation; either version 2
# of the License, or (at your option) any later version.

require_relative '../../../../test_helper'
require 'redmine/plugin_compatibility/start_page_redirect_guard'
require 'tmpdir'

class StartPageRedirectGuardTest < ActiveSupport::TestCase
  Guard = Redmine::PluginCompatibility::StartPageRedirectGuard

  def test_absent_plugin_does_not_change_welcome_controller
    Redmine::Plugin.stubs(:installed?).with(:redmine_startpage).returns(false)
    before = WelcomeController.ancestors.dup

    Guard.install!

    assert_equal before, WelcomeController.ancestors
  end

  def test_inactive_setting_leaves_the_canonical_host_gate_idle
    controller = Class.new do
      attr_reader :response_status

      def head(status)
        @response_status = status
      end

      prepend Guard::ControllerMethods
    end.new
    Guard.stubs(:verify_runtime!).returns(true)
    Guard.stubs(:active?).returns(false)
    Setting.stubs(:host_name).returns('')

    controller.require_start_page_canonical_origin

    assert_nil controller.response_status
  end

  def test_changed_plugin_source_fails_closed
    Dir.mktmpdir('start-page-guard') do |root|
      plugin_dir = File.join(root, 'redmine_startpage')
      FileUtils.mkdir_p(plugin_dir)
      File.write(File.join(plugin_dir, 'init.rb'), 'synthetic fixture')
      Redmine::PluginLoader.stubs(:directory).returns(root)
      Redmine::Plugin.stubs(:find).with(:redmine_startpage).returns(
        Struct.new(:version, :directory).new(Guard::PLUGIN_VERSION, plugin_dir)
      )

      assert_raises(Guard::SourceMismatch) { Guard.send(:verify_source!) }
    end
  end

  def test_source_symlink_fails_closed
    Dir.mktmpdir('start-page-guard') do |root|
      File.symlink('missing', File.join(root, 'unexpected'))

      assert_raises(Guard::SourceMismatch) { Guard.send(:source_closure, root) }
    end
  end

  def test_only_index_callback_condition_is_accepted
    controller = Class.new(ApplicationController) do
      before_action :for_index, only: :index
      before_action :for_update, only: :update
    end
    callbacks = controller._process_action_callbacks
    index_callback = callbacks.find { |callback| callback.filter == :for_index }
    update_callback = callbacks.find { |callback| callback.filter == :for_update }

    assert Guard.send(:index_only?, index_callback)
    assert_not Guard.send(:index_only?, update_callback)
  end

  def test_canonical_origin_uses_admin_settings_and_mount
    Setting.stubs(:protocol).returns('https')
    Setting.stubs(:host_name).returns('app.test:8443/redmine')
    Redmine::Utils.stubs(:relative_url_root).returns('/redmine')

    origin = Guard.canonical_origin!

    assert_equal ['https', 'app.test', 8443, '/redmine'], origin.to_a
  end

  def test_missing_or_ambiguous_canonical_settings_fail_closed
    Setting.stubs(:protocol).returns('http')
    Redmine::Utils.stubs(:relative_url_root).returns('')
    Setting.stubs(:host_name).returns('')
    assert_raises(Guard::Rejected) { Guard.canonical_origin! }

    Setting.stubs(:host_name).returns('app.test?other=1')
    assert_raises(Guard::Rejected) { Guard.canonical_origin! }
  end

  def test_raw_and_forwarded_request_host_must_match_canonical_origin
    origin = Guard::Origin.new(scheme: 'http', host: 'app.test', port: 80, mount: '')
    good = ActionDispatch::Request.new(Rack::MockRequest.env_for('http://app.test/', 'HTTP_HOST' => 'app.test'))
    assert_nil Guard.verify_request_origin!(good, origin)

    raw_mismatch = ActionDispatch::Request.new(Rack::MockRequest.env_for('http://localhost/', 'HTTP_HOST' => 'localhost'))
    assert_raises(Guard::Rejected) { Guard.verify_request_origin!(raw_mismatch, origin) }

    forwarded_mismatch = ActionDispatch::Request.new(
      Rack::MockRequest.env_for('http://app.test/',
                                'HTTP_HOST' => 'app.test', 'HTTP_X_FORWARDED_HOST' => 'localhost')
    )
    assert_raises(Guard::Rejected) { Guard.verify_request_origin!(forwarded_mismatch, origin) }
  end

  def test_single_matching_forwarded_headers_are_accepted
    origin = Guard::Origin.new(scheme: 'http', host: 'app.test', port: 80, mount: '')
    request = ActionDispatch::Request.new(
      Rack::MockRequest.env_for('http://app.test/',
                                    'HTTP_HOST' => 'app.test',
                                    'HTTP_X_FORWARDED_HOST' => 'app.test',
                                    'HTTP_X_FORWARDED_PROTO' => 'http',
                                    'HTTP_FORWARDED' => 'for=127.0.0.1;host=app.test;proto=http')
    )

    assert_nil Guard.verify_request_origin!(request, origin)
  end

  def test_ambiguous_forwarded_headers_fail_closed
    origin = Guard::Origin.new(scheme: 'http', host: 'app.test', port: 80, mount: '')
    request = ActionDispatch::Request.new(
      Rack::MockRequest.env_for('http://app.test/',
                                'HTTP_HOST' => 'app.test', 'HTTP_X_FORWARDED_HOST' => 'app.test, localhost')
    )

    assert_raises(Guard::Rejected) { Guard.verify_request_origin!(request, origin) }
  end

  def test_safe_location_is_bounded_by_canonical_origin_and_mount
    origin = Guard::Origin.new(scheme: 'http', host: 'app.test', port: 80, mount: '/redmine')
    location = 'http://app.test/redmine/projects'

    assert_equal location, Guard.safe_location!(location, origin)
    assert_raises(Guard::Rejected) { Guard.safe_location!('http://app.test/projects', origin) }
    assert_raises(Guard::Rejected) do
      Guard.safe_location!(location, origin.dup.tap { |changed| changed.port = 3000 })
    end
  end

  def test_verified_location_is_delegated_once_with_response_options
    controller = Class.new do
      attr_reader :request

      def initialize
        @request = Object.new
      end

      def _compute_redirect_to_location(_request, options)
        options
      end

      def redirect_to(options = {}, response_options = {})
        [options, response_options]
      end

      prepend Guard::ControllerMethods
    end.new
    controller.instance_variable_set(:@start_page_redirect_scope, true)
    origin = Guard::Origin.new(scheme: 'http', host: 'app.test', port: 80, mount: '')
    Guard.stubs(:canonical_origin!).returns(origin)
    Guard.stubs(:verify_request_origin!).with(controller.request, origin).returns(nil)

    assert_equal ['http://app.test/projects', {status: 303}],
                 controller.redirect_to('http://app.test/projects', {status: 303})
  end

  def test_callback_scope_is_cleared_after_exception
    controller = Class.new do
      def redirect_to_configured_startpage
        raise 'test control'
      end

      prepend Guard::ControllerMethods
    end.new
    Guard.stubs(:verify_runtime!).returns(true)
    Guard.stubs(:active?).returns(false)

    assert_raises(RuntimeError) { controller.redirect_to_configured_startpage }
    assert_equal false, controller.instance_variable_get(:@start_page_redirect_scope)
  end
end
