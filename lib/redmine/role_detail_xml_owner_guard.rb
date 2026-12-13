# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'digest'
require 'redmine/roles_xml_owner_guard'

module Redmine
  module RoleDetailXmlOwnerGuard
    CONTROLLER_SHA256 = 'a28590284596ee7a17be656877e031f6aab71c4f821da2c074e7e792acfe5418'
    SOURCE_SHA256 = {
      'app/views/roles/show.api.rsb' => '7677bb038ae30e74084c28d22f32b4ee1a269af4d4ae9e5d29fd2963485c6519', # gitleaks:allow -- public source SHA-256
      'lib/redmine/roles_xml_owner_guard.rb' => 'deefb8abb9788fdf292ae5093531db0160fa127215cf4b7f52cd1a306edba927'
    }.freeze
    GEM_SOURCE_SHA256 = {
      'lib/action_controller/metal/head.rb' => 'e9e816eb46a110fa1e2fc4a94d669c64389b6290d55b9b824a2d028d37f2f361',
      'lib/action_controller/metal/request_forgery_protection.rb' => '01af4e9a30bc81f78ead041c27f8571c9f01a68f94d6c9450abd2e594209d051',
      'lib/action_dispatch/middleware/session/cookie_store.rb' => '2da8d8904ffe74ad8fbb003d01cdc5c58fc09fa027c33c1984a655e96614a70e',
      'lib/action_dispatch/middleware/cookies.rb' => 'bc2b700841a3b2e2349aeba2aa26f00be639333981c77b737d6cefba3faf9abf'
    }.freeze
    RACK_SESSION_SHA256 = '10de3fff7c5b1d7ed925a3906bea0a159dbc3c7dce5f2e48786dd23acc0c5932'

    def self.current?(controller)
      controller_file = Rails.root.join('app/controllers/roles_controller.rb').to_s
      return false unless Digest::SHA256.file(controller_file).hexdigest == CONTROLLER_SHA256
      return false unless SOURCE_SHA256.all? do |path, digest|
        Digest::SHA256.file(Rails.root.join(path)).hexdigest == digest
      end
      return false unless Redmine::RolesXmlOwnerGuard.current?(controller)
      return false unless Role::ISSUES_VISIBILITY_OPTIONS.map(&:first) == %w[all default own] &&
                          Role::TIME_ENTRIES_VISIBILITY_OPTIONS.map(&:first) == %w[all own] &&
                          Role::USERS_VISIBILITY_OPTIONS.map(&:first) == %w[all members_of_visible_projects]

      actionpack = Gem.loaded_specs['actionpack']
      rack_session = Gem.loaded_specs['rack-session']
      return false unless actionpack&.version.to_s == '8.1.4.1' &&
                          rack_session&.version.to_s == '2.1.2' &&
                          GEM_SOURCE_SHA256.all? do |path, digest|
                            Digest::SHA256.file(File.join(actionpack.full_gem_path, path)).hexdigest == digest
                          end

      session_file = File.join(rack_session.full_gem_path, 'lib/rack/session/abstract/id.rb')
      return false unless Digest::SHA256.file(session_file).hexdigest == RACK_SESSION_SHA256

      methods = [
        [RolesController, :show, RolesController, controller_file],
        [RolesController, :find_role, RolesController, controller_file],
        [RolesController, :python_role_detail_preflight?, RolesController, controller_file],
        [RolesController, :python_role_detail_xml_preflight?, RolesController, controller_file],
        [RolesController, :track_python_role_detail_xml_sql, RolesController, controller_file],
        [Role, :name, Role, Rails.root.join('app/models/role.rb').to_s],
        [ApplicationController, :record_project_usage, ApplicationController, Rails.root.join('app/controllers/application_controller.rb').to_s],
        [ApplicationController, :api_session, ApplicationController, Rails.root.join('app/controllers/application_controller.rb').to_s],
        [ApplicationController, :session_expiration, ApplicationController, Rails.root.join('app/controllers/application_controller.rb').to_s],
        [RolesController, :head, ActionController::Head, File.join(actionpack.full_gem_path, 'lib/action_controller/metal/head.rb')],
        [ApplicationController, :verify_same_origin_request, ActionController::RequestForgeryProtection,
         File.join(actionpack.full_gem_path, 'lib/action_controller/metal/request_forgery_protection.rb')],
        [ActionDispatch::Session::CookieStore, :call, Rack::Session::Abstract::Persisted, session_file],
        [Rack::Session::Abstract::Persisted, :commit_session, Rack::Session::Abstract::Persisted, session_file],
        [ActionDispatch::Session::CookieStore, :write_session, ActionDispatch::Session::CookieStore,
         File.join(actionpack.full_gem_path, 'lib/action_dispatch/middleware/session/cookie_store.rb')],
        [ActionDispatch::Cookies, :call, ActionDispatch::Cookies,
         File.join(actionpack.full_gem_path, 'lib/action_dispatch/middleware/cookies.rb')]
      ]
      return false unless methods.all? do |klass, name, owner, file|
        method = klass.instance_method(name)
        method.owner == owner && method.source_location&.first == file
      end

      coder = Role::PermissionsAttributeCoder.method(:load)
      return false unless coder.owner == Role::PermissionsAttributeCoder.singleton_class &&
                          coder.source_location&.first == Rails.root.join('app/models/role.rb').to_s

      sample = Redmine::Views::Builders::Xml.new(controller.request, controller.response)
      sample.role do
        sample.id(1)
        sample.name('日本語 & <Role> "quoted" Ω 😀')
        sample.assignable(true)
        sample.issues_visibility('all')
        sample.time_entries_visibility('own')
        sample.users_visibility('members_of_visible_projects')
        sample.array(:permissions) {sample.permission('view_issues')}
      end
      return false unless sample.output ==
                          '<?xml version="1.0" encoding="UTF-8"?><role><id>1</id>' \
                          '<name>日本語 &amp; &lt;Role&gt; "quoted" Ω 😀</name><assignable>true</assignable>' \
                          '<issues_visibility>all</issues_visibility><time_entries_visibility>own</time_entries_visibility>' \
                          '<users_visibility>members_of_visible_projects</users_visibility>' \
                          '<permissions type="array"><permission>view_issues</permission></permissions></role>'

      empty = Redmine::Views::Builders::Xml.new(controller.request, controller.response)
      empty.role {empty.array(:permissions) {nil}}
      empty.output ==
        '<?xml version="1.0" encoding="UTF-8"?><role><permissions type="array"></permissions></role>'
    rescue NameError, IOError, SystemCallError, TypeError
      false
    end
  end
end
