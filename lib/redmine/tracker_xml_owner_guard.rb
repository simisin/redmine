# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'digest'
require 'rack/etag'
require 'redmine/reference_list_profile'
require 'redmine/views/builders'

module Redmine
  module TrackerXmlOwnerGuard
    CONTROLLER_SHA256 = '5b1ae4554903acb34f9945540622c64da3d5bfef91333ebad98ea91bc87e20b2'
    SOURCE_SHA256 = {
      'lib/redmine/reference_list_profile.rb' => 'd05e2fce0d8e7558f77109cbb2ec88873791e7fe142f9f0e2ff0b7187a98b690',
      'app/controllers/application_controller.rb' => 'fac0335e0a8c9f9d282d11d23f89c7335ba4e9a87348c012ed33a3276996bbd7',
      'app/models/tracker.rb' => '9fa3fcab4a71af532914f65af964a98d5129b85e703bc4730354db86ee6e104f',
      'app/models/issue_status.rb' => '14990adb7b02b091117f3121f5948092bf95ebb625101da2fbe7e1ede1f9ec08',
      'app/models/anonymous_user.rb' => '59ff50ff55861ffb4be7c55947050ae54aba30bdb8a23f7967f8d3e71af7c24d',
      'app/models/user.rb' => '5d5d7c2a8d25421392107007c4daca50f88ff43c6b2d824aef60096f7c70cef1',
      'app/models/setting.rb' => 'e63d0bd1c8a9f7631018d52219583e340435c5689494a901d9f16c4ad13e04f2',
      'app/views/trackers/index.api.rsb' => '02fdb4f0f890d19b8ad64113fdda06884d4f8158b5e5b0fba8e2d5f28d254fbc', # gitleaks:allow -- public source SHA-256
      'lib/redmine/plugin_loader.rb' => '2985dd12a247836c7f33fe486441cf6716f0cf07c0d8f2c7d993ef2d25699ac2',
      'lib/redmine/plugin.rb' => '72445250fc4dd92761d783d815047755192a5c99f2602628caaed666d204fee4',
      'lib/redmine/views/api_template_handler.rb' => '845549c27cf86acc68f0b8bdde7282e7a68a1e11fcb6baa77e21b506c213fbbc', # gitleaks:allow -- public source SHA-256
      'lib/redmine/views/builders.rb' => '7df3dd257f0c5ecdb2af6edcd14e9dff56945bb4e84bc8a1edb266786d53fe97',
      'lib/redmine/views/builders/xml.rb' => 'a8d09c813a45635fe6730f96f2884107ba14a1c10d07beee4baae70368463273',
      'lib/redmine/sudo_mode.rb' => '67b387c23c01b5f9b38eb34a797c66334c4a068bd3c595a34bb4ad0da83a2b21'
    }.freeze
    BUILDER_VERSION = '3.3.0'
    BUILDER_XMLBASE_SHA256 = '2cea1cc311a12a4e4e0d06e384d47703ee3dd5f5c18685ff9e6ffafd4f680567'
    BUILDER_XMLMARKUP_SHA256 = 'a35514046456661d618a9595ae36f13ee451ac68b07ba862b5ef1b96410a3aee'
    BUILDER_XCHAR_SHA256 = '7b0b25c8e5ea4177984afb14e9b821687760b74078b0165f7ed30c65bd02d9fc'
    RACK_VERSION = '3.2.9'
    RAILS_VERSION = '8.1.4.1'
    RACK_ETAG_SHA256 = '10c8723fc6ba62aa36de744528b327603ef8f329ed5acf87cd96b5a62bb00937'
    RACK_RESPONSE_TRANSFORMS = [
      [Rack::ContentLength, 'lib/rack/content_length.rb', '3c60e3d13da315acf2a2c575d4823c29278255fac9df97c738d7a8a741fff042'],
      [Rack::ConditionalGet, 'lib/rack/conditional_get.rb', 'c6f275795b780a8f18c753b91722f4ed2876a359598b0d14ddc640dd4a1bf1a4'],
      [Rack::Head, 'lib/rack/head.rb', 'de722968f132af7729e6ad5781cca21a54783d7b688cc874cce7549c6afc609f']
    ].freeze
    EXPECTED_MIDDLEWARE_NAMES = %w[
      Redmine::GitHost::BodyGate Redmine::GitHost::TrustedIngress Rack::ContentLength
      Rack::Sendfile ActionDispatch::Static Propshaft::Server ActionDispatch::Executor
      ActiveSupport::Cache::Strategy::LocalCache Rack::Runtime Rack::MethodOverride
      ActionDispatch::RequestId ActionDispatch::RemoteIp Rails::Rack::Logger
      ActionDispatch::ShowExceptions ActionDispatch::DebugExceptions
      ActionDispatch::ActionableExceptions ActionDispatch::Callbacks ActionDispatch::Cookies
      ActionDispatch::Session::CookieStore ActionDispatch::Flash
      ActionDispatch::ContentSecurityPolicy::Middleware Rack::Head Rack::ConditionalGet
      Rack::ETag Rack::TempfileReaper
    ].freeze
    EXPECTED_PRODUCTION_MIDDLEWARE_NAMES = %w[
      Redmine::GitHost::BodyGate Redmine::GitHost::TrustedIngress Rack::ContentLength
      Rack::Sendfile ActionDispatch::Static ActionDispatch::Executor
      Rack::Runtime Rack::MethodOverride ActionDispatch::RequestId
      ActionDispatch::RemoteIp Rails::Rack::Logger ActionDispatch::ShowExceptions
      ActionDispatch::DebugExceptions ActionDispatch::Callbacks ActionDispatch::Cookies
      ActionDispatch::Session::CookieStore ActionDispatch::Flash
      ActionDispatch::ContentSecurityPolicy::Middleware Rack::Head Rack::ConditionalGet
      Rack::ETag Rack::TempfileReaper
    ].freeze
    EXPECTED_RESPONSE_MIDDLEWARE = [
      ['Rack::ContentLength', [], true],
      ['Rack::Head', [], true],
      ['Rack::ConditionalGet', [], true],
      ['Rack::ETag', ['no-cache'], true]
    ].freeze
    CORE_FIELDS = %w[
      assigned_to_id category_id fixed_version_id parent_issue_id start_date due_date
      estimated_hours done_ratio description priority_id
    ].freeze
    EXPECTED_CALLBACKS = [
      [:around, :track_python_tracker_json_sql],
      [:around, :track_python_tracker_xml_sql],
      [:before, :guard_wiki_extensions_emoticon],
      [:around, :track_python_users_detail_sql],
      [:before, :guard_python_users_detail_builtins],
      [:around, :track_python_empty_search_sql],
      [:around, :track_python_queries_index_sql],
      [:before, :guard_python_queries_index_builtins],
      [:before, :verify_authenticity_token],
      [:after, :verify_same_origin_request],
      [:before, :api_session],
      [:before, :session_expiration],
      [:before, :user_setup],
      [:before, :check_if_login_required],
      [:before, :set_localization],
      [:before, :check_password_change],
      [:before, :check_twofa_activation],
      [:after, :record_project_usage],
      [:around, :sudo_mode],
      [:before, :require_admin],
      [:before, :require_admin_or_api_request]
    ].freeze

    def self.middleware_profile_matches?(environment, names)
      expected = case environment
                 when 'test' then EXPECTED_MIDDLEWARE_NAMES
                 when 'production' then EXPECTED_PRODUCTION_MIDDLEWARE_NAMES
                 else return false
                 end
      names.instance_of?(Array) && names == expected
    end

    def self.current?(controller)
      return false unless Redmine::ReferenceListProfile.hooks_match?

      controller_file = Rails.root.join('app/controllers/trackers_controller.rb').to_s
      return false unless Digest::SHA256.file(controller_file).hexdigest == CONTROLLER_SHA256
      return false unless SOURCE_SHA256.all? do |file, digest|
        Digest::SHA256.file(Rails.root.join(file)).hexdigest == digest
      end

      spec = Gem.loaded_specs['builder']
      return false unless spec&.version.to_s == BUILDER_VERSION

      rack = Gem.loaded_specs['rack']
      return false unless rack&.version.to_s == RACK_VERSION &&
                          Gem.loaded_specs['rails']&.version.to_s == RAILS_VERSION &&
                          Gem.loaded_specs['actionpack']&.version.to_s == RAILS_VERSION

      rack_etag = File.join(rack.full_gem_path, 'lib/rack/etag.rb')
      return false unless Digest::SHA256.file(rack_etag).hexdigest == RACK_ETAG_SHA256

      xmlbase = File.join(spec.full_gem_path, 'lib/builder/xmlbase.rb')
      xmlmarkup = File.join(spec.full_gem_path, 'lib/builder/xmlmarkup.rb')
      xchar = File.join(spec.full_gem_path, 'lib/builder/xchar.rb')
      return false unless Digest::SHA256.file(xmlbase).hexdigest == BUILDER_XMLBASE_SHA256 &&
                          Digest::SHA256.file(xmlmarkup).hexdigest == BUILDER_XMLMARKUP_SHA256 &&
                          Digest::SHA256.file(xchar).hexdigest == BUILDER_XCHAR_SHA256

      gem_methods = [
        [Builder::XmlBase, :tag!, Builder::XmlBase, xmlbase],
        [Builder::XmlBase, :initialize, Builder::XmlBase, xmlbase],
        [Builder::XmlBase, :explicit_nil_handling?, Builder::XmlBase, xmlbase],
        [Builder::XmlBase, :text!, Builder::XmlBase, xmlbase],
        [Builder::XmlBase, :_escape, Builder::XmlBase, xmlbase],
        [Builder::XmlBase, :_escape_attribute, Builder::XmlBase, xmlbase],
        [Builder::XmlBase, :_newline, Builder::XmlBase, xmlbase],
        [Builder::XmlBase, :_indent, Builder::XmlBase, xmlbase],
        [Builder::XmlBase, :_nested_structures, Builder::XmlBase, xmlbase],
        [Builder::XmlBase, :method_missing, Builder::XmlBase, xmlbase],
        [Builder::XmlBase, :cache_method_call, Builder::XmlBase, xmlbase],
        [Builder::XmlMarkup, :initialize, Builder::XmlMarkup, xmlmarkup],
        [Builder::XmlMarkup, :instruct!, Builder::XmlMarkup, xmlmarkup],
        [Builder::XmlMarkup, :_text, Builder::XmlMarkup, xmlmarkup],
        [Builder::XmlMarkup, :_special, Builder::XmlMarkup, xmlmarkup],
        [Builder::XmlMarkup, :_start_tag, Builder::XmlMarkup, xmlmarkup],
        [Builder::XmlMarkup, :_end_tag, Builder::XmlMarkup, xmlmarkup],
        [Builder::XmlMarkup, :_insert_attributes, Builder::XmlMarkup, xmlmarkup],
        [Builder::XmlMarkup, :_attr_value, Builder::XmlMarkup, xmlmarkup],
        [Builder::XmlMarkup, :_ensure_no_block, Builder::XmlMarkup, xmlmarkup]
      ]
      return false unless gem_methods.all? do |klass, name, owner, file|
        method = klass.instance_method(name)
        method.owner == owner && method.source_location&.first == file
      end
      return false unless Builder::XChar.method(:encode).owner == Builder::XChar.singleton_class &&
                          Builder::XChar.method(:encode).source_location&.first == xchar
      return false unless Builder::XChar.method(:unicode).owner == Builder::XChar.singleton_class &&
                          Builder::XChar.method(:unicode).source_location&.first == xchar &&
                          Builder::XmlBase.cache_method_calls == true

      return false unless Tracker::CORE_FIELDS == CORE_FIELDS && Tracker::CORE_FIELDS.frozen?

      return false unless [:initialize, :call, :etag_status?, :skip_caching?, :digest_body].all? do |name|
        method = Rack::ETag.instance_method(name)
        method.owner == Rack::ETag && method.source_location&.first == rack_etag
      end
      return false unless RACK_RESPONSE_TRANSFORMS.all? do |klass, relative, digest|
        source = File.join(rack.full_gem_path, relative)
        Digest::SHA256.file(source).hexdigest == digest && [:initialize, :call].all? do |name|
          method = klass.instance_method(name)
          method.owner == klass && method.source_location&.first == source
        end
      end

      middleware_stack = Rails.application.middleware.to_a
      profile_method = method(:middleware_profile_matches?)
      return false unless profile_method.owner == singleton_class &&
                          profile_method.source_location&.first ==
                            Rails.root.join('lib/redmine/tracker_xml_owner_guard.rb').to_s &&
                          middleware_profile_matches?(
                            Rails.env.to_s,
                            middleware_stack.map {|middleware| middleware.klass.name}
                          )

      transformers = middleware_stack.filter_map do |middleware|
        name = middleware.klass.name
        [name, middleware.args, middleware.block.nil?] if
          name&.match?(/(ETag|Deflater|Compression|ContentLength|ConditionalGet|Head)\z/)
      end
      return false unless transformers == EXPECTED_RESPONSE_MIDDLEWARE

      empty = Redmine::Views::Builders::Xml.new(controller.request, controller.response)
      empty.array(:trackers) {nil}
      return false unless empty.output == '<?xml version="1.0" encoding="UTF-8"?>' \
                                          '<trackers type="array"></trackers>'

      sample = Redmine::Views::Builders::Xml.new(controller.request, controller.response)
      sample.array(:trackers) do
        sample.tracker do
          sample.id(1)
          sample.name('日本語 & <B>')
          sample.default_status(id: 2, name: "A\" & <B>\n\r\t")
          sample.description(nil)
          sample.array(:enabled_standard_fields) do
            sample.field('assigned_to_id')
          end
        end
        sample.tracker do
          sample.id(3)
          sample.name('Empty fields')
          sample.description('')
          sample.array(:enabled_standard_fields) {nil}
        end
      end
      expected = '<?xml version="1.0" encoding="UTF-8"?><trackers type="array">' \
                 '<tracker><id>1</id><name>日本語 &amp; &lt;B&gt;</name>' \
                 "<default_status id=\"2\" name=\"A&quot; &amp; &lt;B&gt;&#10;&#13;\t\"/>" \
                 '<description/><enabled_standard_fields type="array">' \
                 '<field>assigned_to_id</field></enabled_standard_fields></tracker>' \
                 '<tracker><id>3</id><name>Empty fields</name><description></description>' \
                 '<enabled_standard_fields type="array"></enabled_standard_fields></tracker></trackers>'
      return false unless sample.output == expected

      status, headers, body = Rack::ETag.new(
        ->(_env) {[200, {'content-type' => 'application/xml'}, ['<trackers type="array"></trackers>']]}
      ).call({})
      return false unless status == 200 && body == ['<trackers type="array"></trackers>'] &&
                          headers['etag'] == 'W/"bcd8ac558a2776ff5f8b32313202a085"' &&
                          headers['cache-control'] == 'max-age=0, private, must-revalidate'

      methods = [
        [TrackersController, :index, TrackersController, controller_file],
        [TrackersController, :python_tracker_json_preflight?, TrackersController, controller_file],
        [TrackersController, :track_python_tracker_json_sql, TrackersController, controller_file],
        [TrackersController, :python_tracker_xml_preflight?, TrackersController, controller_file],
        [TrackersController, :track_python_tracker_xml_sql, TrackersController, controller_file],
        [ApplicationController, :find_current_user, ApplicationController, Rails.root.join('app/controllers/application_controller.rb').to_s],
        [ApplicationController, :user_setup, ApplicationController, Rails.root.join('app/controllers/application_controller.rb').to_s],
        [ApplicationController, :api_session, ApplicationController, Rails.root.join('app/controllers/application_controller.rb').to_s],
        [ApplicationController, :check_if_login_required, ApplicationController, Rails.root.join('app/controllers/application_controller.rb').to_s],
        [ApplicationController, :require_admin, ApplicationController, Rails.root.join('app/controllers/application_controller.rb').to_s],
        [ApplicationController, :require_admin_or_api_request, ApplicationController, Rails.root.join('app/controllers/application_controller.rb').to_s],
        [ApplicationController, :record_project_usage, ApplicationController, Rails.root.join('app/controllers/application_controller.rb').to_s],
        [Tracker, :core_fields, Tracker, Rails.root.join('app/models/tracker.rb').to_s],
        [Tracker, :disabled_core_fields, Tracker, Rails.root.join('app/models/tracker.rb').to_s],
        [Redmine::Views::Builders::Xml, :tag!, Redmine::Views::Builders::Xml, Rails.root.join('lib/redmine/views/builders/xml.rb').to_s],
        [Redmine::Views::Builders::Xml, :array, Redmine::Views::Builders::Xml, Rails.root.join('lib/redmine/views/builders/xml.rb').to_s],
        [Redmine::Views::Builders::Xml, :output, Redmine::Views::Builders::Xml, Rails.root.join('lib/redmine/views/builders/xml.rb').to_s]
      ]
      return false unless methods.all? do |klass, name, owner, file|
        method = klass.instance_method(name)
        method.owner == owner && method.source_location&.first == file
      end
      return false unless Redmine::Views::Builders.method(:for).owner ==
                          Redmine::Views::Builders.singleton_class &&
                          Redmine::Views::Builders.method(:for).source_location&.first ==
                            Rails.root.join('lib/redmine/views/builders.rb').to_s &&
                          Redmine::Views::ApiTemplateHandler.method(:call).owner ==
                            Redmine::Views::ApiTemplateHandler.singleton_class &&
                          Redmine::Views::ApiTemplateHandler.method(:call).source_location&.first ==
                            Rails.root.join('lib/redmine/views/api_template_handler.rb').to_s
      return false unless Redmine::PluginLoader.method(:directories).owner ==
                          Redmine::PluginLoader.singleton_class &&
                          Redmine::PluginLoader.method(:directories).source_location&.first ==
                            Rails.root.join('lib/redmine/plugin_loader.rb').to_s &&
                          Redmine::Plugin.method(:registered_plugins).owner ==
                            Redmine::Plugin.singleton_class &&
                          Redmine::Plugin.method(:registered_plugins).source_location&.first ==
                            Rails.root.join('lib/redmine/plugin.rb').to_s

      callbacks = controller.class._process_action_callbacks.map {|callback| [callback.kind, callback.filter]}
      callbacks == EXPECTED_CALLBACKS && !Redmine::SudoMode.was_used?
    rescue NameError, IOError, SystemCallError, TypeError
      false
    end
  end
end
