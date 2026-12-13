# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'digest'
require 'redmine/issue_priorities_json_owner_guard'
require 'redmine/role_detail_xml_owner_guard'

module Redmine
  module IssuePrioritiesXmlOwnerGuard
    CONTROLLER_SHA256 = 'e52cd0bcc1a49049b7115f5653669ecde75731518256bcfd2964a28283a86188'
    SOURCE_SHA256 = {
      'config/application.rb' => '6cdc7384c24f20230c56fd9333fb0b632dffda279939a788c8fb24cc0e403288',
      'config/initializers/inflections.rb' => 'a7355bed3b2b87186405c433cd1aa0c78b0d2746c570193bf65e2a0acf389366',
      'app/views/enumerations/index.api.rsb' => 'd4070c8a3a4ea9702e73a12dc991a4c8a7aac96278b33265134031d1fbdc24ba',
      'lib/redmine/views/builders/xml.rb' => 'a8d09c813a45635fe6730f96f2884107ba14a1c10d07beee4baae70368463273',
      'lib/redmine/role_detail_xml_owner_guard.rb' => 'a2ad9332d13ca4272674093f80e49698f7a5ef9f8f8cff94fb97d576833c23e2'
    }.freeze
    INFLECTOR_SHA256 = {
      'lib/active_support/core_ext/string/inflections.rb' => 'a268ec6e21c007b775f1cc9c9a28d219e3ea3987e84963c791038b9bbe3dd283',
      'lib/active_support/inflector/methods.rb' => '5d18bda3d601d773b1e281f4fd8f3b9f158b2eb52783efc7024b2afb82b2f3c6'
    }.freeze

    def self.current?(controller)
      controller_file = Rails.root.join('app/controllers/enumerations_controller.rb').to_s
      return false unless Digest::SHA256.file(controller_file).hexdigest == CONTROLLER_SHA256
      return false unless SOURCE_SHA256.all? do |path, digest|
        Digest::SHA256.file(Rails.root.join(path)).hexdigest == digest
      end
      return false unless Redmine::IssuePrioritiesJsonOwnerGuard.current?(controller)

      active_support = Gem.loaded_specs['activesupport']
      actionpack = Gem.loaded_specs['actionpack']
      rack_session = Gem.loaded_specs['rack-session']
      return false unless active_support&.version.to_s == '8.1.4.1' &&
                          actionpack&.version.to_s == '8.1.4.1' &&
                          rack_session&.version.to_s == '2.1.2'
      return false unless INFLECTOR_SHA256.all? do |path, digest|
        Digest::SHA256.file(File.join(active_support.full_gem_path, path)).hexdigest == digest
      end

      return false unless Redmine::RoleDetailXmlOwnerGuard::GEM_SOURCE_SHA256.all? do |path, digest|
        Digest::SHA256.file(File.join(actionpack.full_gem_path, path)).hexdigest == digest
      end

      session_file = File.join(rack_session.full_gem_path, 'lib/rack/session/abstract/id.rb')
      return false unless Digest::SHA256.file(session_file).hexdigest ==
                          Redmine::RoleDetailXmlOwnerGuard::RACK_SESSION_SHA256

      string_inflections = File.join(active_support.full_gem_path,
                                     'lib/active_support/core_ext/string/inflections.rb')
      inflector_methods = File.join(active_support.full_gem_path,
                                    'lib/active_support/inflector/methods.rb')
      return false unless [:underscore, :pluralize].all? do |name|
        string_method = String.instance_method(name)
        inflector_method = ActiveSupport::Inflector.method(name)
        string_method.owner == String && string_method.source_location&.first == string_inflections &&
          inflector_method.owner == ActiveSupport::Inflector &&
          inflector_method.source_location&.first == inflector_methods
      end
      return false unless IssuePriority.name == 'IssuePriority' &&
                          IssuePriority.name.underscore == 'issue_priority' &&
                          IssuePriority.name.underscore.pluralize == 'issue_priorities'

      methods = [
        [EnumerationsController, :index, EnumerationsController, controller_file],
        [EnumerationsController, :track_python_issue_priorities_xml_sql, EnumerationsController, controller_file],
        [EnumerationsController, :python_issue_priorities_xml_preflight?, EnumerationsController, controller_file],
        [ApplicationController, :api_session, ApplicationController,
         Rails.root.join('app/controllers/application_controller.rb').to_s],
        [ApplicationController, :record_project_usage, ApplicationController,
         Rails.root.join('app/controllers/application_controller.rb').to_s],
        [EnumerationsController, :head, ActionController::Head,
         File.join(actionpack.full_gem_path, 'lib/action_controller/metal/head.rb')],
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

      empty = Redmine::Views::Builders::Xml.new(controller.request, controller.response)
      empty.array(IssuePriority.name.underscore.pluralize) {nil}
      return false unless empty.output ==
                          '<?xml version="1.0" encoding="UTF-8"?><issue_priorities type="array"></issue_priorities>'

      sample = Redmine::Views::Builders::Xml.new(controller.request, controller.response)
      sample.array(IssuePriority.name.underscore.pluralize) do
        sample.__send__(IssuePriority.name.underscore) do
          sample.id(1)
          sample.name('日本語 & <Ready> "quoted" Ω 😀')
          sample.is_default(true)
          sample.active(false)
        end
      end
      sample.output == '<?xml version="1.0" encoding="UTF-8"?><issue_priorities type="array">' \
                       '<issue_priority><id>1</id><name>日本語 &amp; &lt;Ready&gt; "quoted" Ω 😀</name>' \
                       '<is_default>true</is_default><active>false</active></issue_priority></issue_priorities>'
    rescue ArgumentError, EncodingError, IOError, NameError, SystemCallError, TypeError
      false
    end
  end
end
