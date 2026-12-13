# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'digest'
require 'rack/etag'
require 'redmine/tracker_xml_owner_guard'
require 'redmine/views/builders'

module Redmine
  module TimeEntryActivitiesJsonOwnerGuard
    CONTROLLER_SHA256 = '4fed910bb9944e710084910062241437df45c1cf4b0b8607c142cc4fe0f3cf3c'
    SOURCE_SHA256 = {
      'app/controllers/application_controller.rb' => 'fac0335e0a8c9f9d282d11d23f89c7335ba4e9a87348c012ed33a3276996bbd7',
      'app/models/enumeration.rb' => '26138dc52c40e76fe1852e91c30a654790bd2b95238b01fe8e2cd3ce6390b6ce',
      'app/models/time_entry_activity.rb' => '33e26d7e4f1c61c84b408ec772566514ab364e62597373c8d92b920ae58df9e9',
      'app/models/time_entry_activity_custom_field.rb' => 'f622fbd7657e79389a1db5f9544cfb6040ecbebef659dbc362c6c5d02ab38302',
      'app/models/custom_field.rb' => '60aeb1375d67480aac3b94561aba2bb0148a89b9aacde4ac0305878909963052',
      'app/models/custom_field_value.rb' => 'bd6741c96d447f92c3ea1f76cc6f7dbb46f6649bf3853b85bd23e140c241b63c',
      'app/models/anonymous_user.rb' => '59ff50ff55861ffb4be7c55947050ae54aba30bdb8a23f7967f8d3e71af7c24d',
      'app/models/user.rb' => '5d5d7c2a8d25421392107007c4daca50f88ff43c6b2d824aef60096f7c70cef1',
      'app/models/setting.rb' => 'e63d0bd1c8a9f7631018d52219583e340435c5689494a901d9f16c4ad13e04f2',
      'app/helpers/custom_fields_helper.rb' => '30d135fe40ed69d9a04373c2f40942b2db9537cdbd96fef65adc4d82ebe88a02',
      'app/views/enumerations/index.api.rsb' => 'd4070c8a3a4ea9702e73a12dc991a4c8a7aac96278b33265134031d1fbdc24ba',
      'lib/plugins/acts_as_customizable/lib/acts_as_customizable.rb' => 'ccf990a00649e91a45943af9dd6a4676b10c50fcfe7bdeace9b61bbea42fed41',
      'lib/redmine/sudo_mode.rb' => '67b387c23c01b5f9b38eb34a797c66334c4a068bd3c595a34bb4ad0da83a2b21',
      'lib/redmine/plugin_loader.rb' => '2985dd12a247836c7f33fe486441cf6716f0cf07c0d8f2c7d993ef2d25699ac2',
      'lib/redmine/plugin.rb' => '72445250fc4dd92761d783d815047755192a5c99f2602628caaed666d204fee4',
      'lib/redmine/subclass_factory.rb' => 'c1d4679e772d1932cb6d8f7ad1ca4012d3ba351be08c298ddd9341a49ee562f6',
      'lib/redmine/views/api_template_handler.rb' => '845549c27cf86acc68f0b8bdde7282e7a68a1e11fcb6baa77e21b506c213fbbc',
      'lib/redmine/views/builders.rb' => '7df3dd257f0c5ecdb2af6edcd14e9dff56945bb4e84bc8a1edb266786d53fe97',
      'lib/redmine/views/builders/json.rb' => '119d4369ff99807077bc78684be8270d61d88e10ae302405a5697f8a7dee5fd9',
      'lib/redmine/views/builders/structure.rb' => '33fd36e7993d53b0adff93b1c65790befeb625bfbe372a79adb75499bb88981b',
      'lib/redmine/issue_priorities_json_owner_guard.rb' => 'fba939079a9090c3532856e0e94eb9d5ec682552a693ae3c9bf9c6f7611de31f',
      'lib/redmine/document_categories_json_owner_guard.rb' => 'cfba5ae3d44f3523bb7e9380aba73232af3d550e6898ebf1a1539b230e4c0d21',
      'lib/redmine/tracker_xml_owner_guard.rb' => 'aa4e434f38b5ddd605e97d34611150c4f0ec53c25a31f7dc49ea18c419c73169'
    }.freeze
    ACTIVE_SUPPORT_JSON_SHA256 = {
      'lib/active_support/json/encoding.rb' => '429aa42e84467324d7bdef291fc6e1e695dceb2882a3826e43170a6a4fef765f',
      'lib/active_support/core_ext/object/json.rb' => 'fb318589f6f1c6fe97bbafaf0b2e93528f53aa518f359fc83ffeda01521cae1c'
    }.freeze
    JSON_COMMON_SHA256 = 'f8567b712f3bfada3c3a49c5795c98f515a0b0e39f10d46f2982b469526df0de'
    JSON_STATE_SHA256 = '103dae0b2e13aa9dd5e9985f83480c3db34522f4a6601b4ccc3b4108de0b4ec3'
    ACTIVE_RECORD_QUERYING_SHA256 = '1b04b14115fd59910be8bd3ac817535eb232dcb75c64b649591c49f089d1a604'
    REQUEST_FORGERY_SHA256 = '01af4e9a30bc81f78ead041c27f8571c9f01a68f94d6c9450abd2e594209d051'
    EXPECTED_CALLBACKS = [
      [:around, :track_python_time_entry_activities_json_sql],
      [:around, :track_python_document_categories_json_sql],
      [:around, :track_python_issue_priorities_json_sql],
      [:around, :track_python_time_entry_activities_xml_sql],
      [:around, :track_python_document_categories_xml_sql],
      [:around, :track_python_issue_priorities_xml_sql],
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
      [:before, :require_admin_or_api_request],
      [:before, :build_new_enumeration],
      [:before, :find_enumeration]
    ].freeze

    def self.current?(controller)
      controller_file = Rails.root.join('app/controllers/enumerations_controller.rb').to_s
      return false unless Digest::SHA256.file(controller_file).hexdigest == CONTROLLER_SHA256
      return false unless SOURCE_SHA256.all? do |file, digest|
        Digest::SHA256.file(Rails.root.join(file)).hexdigest == digest
      end
      return false unless controller.class._process_action_callbacks.map {|callback| [callback.kind, callback.filter]} ==
                          EXPECTED_CALLBACKS
      return false if Redmine::SudoMode.was_used?

      specs = %w[rails actionpack activerecord activesupport]
      return false unless specs.all? {|name| Gem.loaded_specs[name]&.version.to_s == '8.1.4.1'}

      rack = Gem.loaded_specs['rack']
      json_spec = Gem.loaded_specs['json']
      return false unless rack&.version.to_s == '3.2.9' && json_spec&.version.to_s == '3.3.0'

      active_record = Gem.loaded_specs['activerecord']
      active_support = Gem.loaded_specs['activesupport']
      actionpack = Gem.loaded_specs['actionpack']

      querying = File.join(active_record.full_gem_path, 'lib/active_record/querying.rb')
      forgery = File.join(actionpack.full_gem_path, 'lib/action_controller/metal/request_forgery_protection.rb')
      json_common = File.join(json_spec.full_gem_path, 'lib/json/common.rb')
      json_state = File.join(json_spec.full_gem_path, 'lib/json/ext/generator/state.rb')
      rack_etag = File.join(rack.full_gem_path, 'lib/rack/etag.rb')
      return false unless Digest::SHA256.file(querying).hexdigest == ACTIVE_RECORD_QUERYING_SHA256 &&
                          Digest::SHA256.file(forgery).hexdigest == REQUEST_FORGERY_SHA256 &&
                          Digest::SHA256.file(json_common).hexdigest == JSON_COMMON_SHA256 &&
                          Digest::SHA256.file(json_state).hexdigest == JSON_STATE_SHA256 &&
                          Digest::SHA256.file(rack_etag).hexdigest == Redmine::TrackerXmlOwnerGuard::RACK_ETAG_SHA256
      return false unless ACTIVE_SUPPORT_JSON_SHA256.all? do |file, digest|
        Digest::SHA256.file(File.join(active_support.full_gem_path, file)).hexdigest == digest
      end

      application = Rails.root.join('app/controllers/application_controller.rb').to_s
      helper = Rails.root.join('app/helpers/custom_fields_helper.rb').to_s
      customizable = Rails.root.join('lib/plugins/acts_as_customizable/lib/acts_as_customizable.rb').to_s
      sudo = Rails.root.join('lib/redmine/sudo_mode.rb').to_s
      structure = Rails.root.join('lib/redmine/views/builders/structure.rb').to_s
      json = Rails.root.join('lib/redmine/views/builders/json.rb').to_s
      methods = [
        [EnumerationsController, :index, EnumerationsController, controller_file],
        [EnumerationsController, :python_time_entry_activities_preflight?, EnumerationsController, controller_file],
        [EnumerationsController, :track_python_time_entry_activities_json_sql, EnumerationsController, controller_file],
        [ApplicationController, :find_current_user, ApplicationController, application],
        [ApplicationController, :user_setup, ApplicationController, application],
        [ApplicationController, :api_session, ApplicationController, application],
        [ApplicationController, :check_if_login_required, ApplicationController, application],
        [ApplicationController, :require_admin, ApplicationController, application],
        [ApplicationController, :require_admin_or_api_request, ApplicationController, application],
        [ApplicationController, :record_project_usage, ApplicationController, application],
        [EnumerationsController, :verify_same_origin_request, ActionController::RequestForgeryProtection, forgery],
        [EnumerationsController, :sudo_mode, Redmine::SudoMode::Controller, sudo],
        [CustomFieldsHelper, :render_api_custom_values, CustomFieldsHelper, helper],
        [Redmine::Acts::Customizable::InstanceMethods, :available_custom_fields,
         Redmine::Acts::Customizable::InstanceMethods, customizable],
        [Redmine::Acts::Customizable::InstanceMethods, :custom_field_values,
         Redmine::Acts::Customizable::InstanceMethods, customizable],
        [Redmine::Acts::Customizable::InstanceMethods, :visible_custom_field_values,
         Redmine::Acts::Customizable::InstanceMethods, customizable],
        [Redmine::Views::Builders::Structure, :array, Redmine::Views::Builders::Structure, structure],
        [Redmine::Views::Builders::Structure, :method_missing, Redmine::Views::Builders::Structure, structure],
        [Redmine::Views::Builders::Json, :initialize, Redmine::Views::Builders::Json, json],
        [Redmine::Views::Builders::Json, :output, Redmine::Views::Builders::Json, json]
      ]
      return false unless methods.all? do |klass, name, owner, file|
        method = klass.instance_method(name)
        method.owner == owner && method.source_location&.first == file
      end
      return false unless [:available_custom_fields, :custom_field_values, :visible_custom_field_values].all? do |name|
        TimeEntryActivity.instance_method(name).owner == Redmine::Acts::Customizable::InstanceMethods
      end
      return false unless Enumeration.method(:get_subclass).owner == Redmine::SubclassFactory::ClassMethods &&
                          Enumeration.method(:get_subclass).source_location&.first ==
                            Rails.root.join('lib/redmine/subclass_factory.rb').to_s &&
                          TimeEntryActivity.method(:default).owner == TimeEntryActivity.singleton_class &&
                          TimeEntryActivity.method(:default).source_location&.first ==
                            Rails.root.join('app/models/time_entry_activity.rb').to_s &&
                          TimeEntryActivityCustomField.method(:exists?).owner == ActiveRecord::Querying &&
                          TimeEntryActivityCustomField.method(:exists?).source_location&.first == querying &&
                          Redmine::SudoMode.method(:was_used?).owner == Redmine::SudoMode.singleton_class &&
                          Redmine::SudoMode.method(:was_used?).source_location&.first == sudo &&
                          Redmine::PluginLoader.method(:directories).owner == Redmine::PluginLoader.singleton_class &&
                          Redmine::PluginLoader.method(:directories).source_location&.first ==
                            Rails.root.join('lib/redmine/plugin_loader.rb').to_s &&
                          Redmine::Plugin.method(:registered_plugins).owner == Redmine::Plugin.singleton_class &&
                          Redmine::Plugin.method(:registered_plugins).source_location&.first ==
                            Rails.root.join('lib/redmine/plugin.rb').to_s

      builders = Rails.root.join('lib/redmine/views/builders.rb').to_s
      handler = Rails.root.join('lib/redmine/views/api_template_handler.rb').to_s
      return false unless Redmine::Views::Builders.method(:for).owner ==
                          Redmine::Views::Builders.singleton_class &&
                          Redmine::Views::Builders.method(:for).source_location&.first == builders &&
                          Redmine::Views::ApiTemplateHandler.method(:call).owner ==
                            Redmine::Views::ApiTemplateHandler.singleton_class &&
                          Redmine::Views::ApiTemplateHandler.method(:call).source_location&.first == handler

      encoding = File.join(active_support.full_gem_path, 'lib/active_support/json/encoding.rb')
      object_json = File.join(active_support.full_gem_path, 'lib/active_support/core_ext/object/json.rb')
      json_encoder = ActiveSupport::JSON::Encoding::JSONGemCoderEncoder
      encoding_module = ActiveSupport::JSON::Encoding
      return false unless encoding_module.json_encoder == json_encoder &&
                          encoding_module.escape_html_entities_in_json == true &&
                          encoding_module.escape_js_separators_in_json == true &&
                          ActiveSupport::JSON.method(:encode).owner == ActiveSupport::JSON.singleton_class &&
                          ActiveSupport::JSON.method(:encode).source_location&.first == encoding
      return false unless [Hash, Array].all? do |klass|
        method = klass.instance_method(:to_json)
        method.owner == ActiveSupport::ToJsonWithActiveSupportEncoder &&
          method.source_location&.first == object_json
      end
      return false unless [:initialize, :encode].all? do |name|
        method = json_encoder.instance_method(name)
        method.owner == json_encoder && method.source_location&.first == encoding
      end

      cached = encoding_module.instance_variable_get(:@encoder_without_options)
      return false unless cached.instance_of?(json_encoder) &&
                          cached.instance_variable_get(:@options).instance_of?(Hash) &&
                          cached.instance_variable_get(:@options).empty? &&
                          cached.instance_variable_get(:@options).frozen? &&
                          cached.instance_variable_get(:@escape) == true

      coder = json_encoder.const_get(:CODER, false)
      return false unless coder.instance_of?(::JSON::Coder) &&
                          coder.method(:dump).owner == ::JSON::Coder &&
                          coder.method(:dump).source_location&.first == json_common

      state = coder.instance_variable_get(:@state)
      return false unless state.instance_of?(::JSON::Ext::Generator::State) && state.frozen? &&
                          state.method(:generate).owner == ::JSON::Ext::Generator::State &&
                          state.method(:generate).source_location.nil? &&
                          state.method(:to_h).owner == ::JSON::Ext::Generator::State &&
                          state.method(:to_h).source_location&.first == json_state &&
                          ::JSON.generator == ::JSON::Ext::Generator &&
                          ::JSON.method(:generate).owner == ::JSON.singleton_class &&
                          ::JSON.method(:generate).source_location&.first == json_common

      defaults = {
        indent: '', space: '', space_before: '', object_nl: '', array_nl: '',
        allow_nan: false, ascii_only: false, max_nesting: 100, script_safe: false,
        strict: true, depth: 0, buffer_initial_length: 1024, sort_keys: false,
        rfc8785: false, allow_duplicate_key: false
      }
      options = state.to_h
      callback = options[:as_json]
      return false unless options.except(:as_json) == defaults &&
                          callback.instance_of?(Proc) && callback.source_location == [encoding, 152] &&
                          callback.arity == 2 && !callback.lambda?

      return false unless [:initialize, :call, :etag_status?, :skip_caching?, :digest_body].all? do |name|
        method = Rack::ETag.instance_method(name)
        method.owner == Rack::ETag && method.source_location&.first == rack_etag
      end
      return false unless Redmine::TrackerXmlOwnerGuard::RACK_RESPONSE_TRANSFORMS.all? do |klass, relative, digest|
        file = File.join(rack.full_gem_path, relative)
        Digest::SHA256.file(file).hexdigest == digest && [:initialize, :call].all? do |name|
          method = klass.instance_method(name)
          method.owner == klass && method.source_location&.first == file
        end
      end

      stack = Rails.application.middleware.to_a
      return false unless stack.map {|middleware| middleware.klass.name} ==
                          Redmine::TrackerXmlOwnerGuard::EXPECTED_MIDDLEWARE_NAMES

      transformers = stack.filter_map do |middleware|
        name = middleware.klass.name
        [name, middleware.args, middleware.block.nil?] if
          name&.match?(/(ETag|Deflater|Compression|ContentLength|ConditionalGet|Head)\z/)
      end
      return false unless transformers == Redmine::TrackerXmlOwnerGuard::EXPECTED_RESPONSE_MIDDLEWARE

      return false unless TimeEntryActivity.new.visible_custom_field_values.empty?

      selected = controller.instance_variable_get(:@enumerations)
      return false unless selected.is_a?(Array) && selected.all? do |activity|
        activity.instance_of?(TimeEntryActivity) && activity.visible_custom_field_values.empty?
      end

      empty = Redmine::Views::Builders::Json.new(controller.request, controller.response)
      empty.array(:time_entry_activities) {nil}
      return false unless empty.output == '{"time_entry_activities":[]}'

      sample = Redmine::Views::Builders::Json.new(controller.request, controller.response)
      sample.array(:time_entry_activities) do
        sample.time_entry_activity do
          sample.id(1)
          sample.name("日本語 & <Ready> \u2028")
          sample.is_default(true)
          sample.active(false)
          controller.view_context.render_api_custom_values([], sample)
        end
        sample.time_entry_activity do
          sample.id(2)
          sample.name("Control \u0001\n 😀")
          sample.is_default(false)
          sample.active(true)
        end
      end
      expected = '{"time_entry_activities":[{"id":1,"name":"日本語 \\u0026 \\u003cReady\\u003e \\u2028",' \
                 '"is_default":true,"active":false},{"id":2,"name":"Control \\u0001\\n 😀",' \
                 '"is_default":false,"active":true}]}'
      return false unless sample.output == expected

      status, headers, body = Rack::ETag.new(
        ->(_env) {[200, {'content-type' => 'application/json'}, ['{"time_entry_activities":[]}']]}
      ).call({})
      return false unless status == 200 && body == ['{"time_entry_activities":[]}'] &&
                          headers['etag'] == 'W/"1d277393abf25c93beeb6bb98bb35de6"' &&
                          headers['cache-control'] == 'max-age=0, private, must-revalidate'

      true
    rescue ArgumentError, EncodingError, IOError, NameError, SystemCallError, TypeError
      false
    end
  end
end
