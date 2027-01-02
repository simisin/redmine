# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'digest'
require 'rack/etag'
require 'redmine/issue_status_xml_owner_guard'
require 'redmine/tracker_xml_owner_guard'
require 'redmine/views/builders'

module Redmine
  module IssueStatusJsonOwnerGuard
    SOURCE_SHA256 = {
      'lib/redmine/plugin_loader.rb' => '2985dd12a247836c7f33fe486441cf6716f0cf07c0d8f2c7d993ef2d25699ac2',
      'lib/redmine/plugin.rb' => '72445250fc4dd92761d783d815047755192a5c99f2602628caaed666d204fee4',
      'lib/redmine/views/builders/structure.rb' => '33fd36e7993d53b0adff93b1c65790befeb625bfbe372a79adb75499bb88981b',
      'lib/redmine/views/builders/json.rb' => '119d4369ff99807077bc78684be8270d61d88e10ae302405a5697f8a7dee5fd9'
    }.freeze
    ACTIVE_SUPPORT_JSON_SHA256 = {
      'lib/active_support/json/encoding.rb' => '429aa42e84467324d7bdef291fc6e1e695dceb2882a3826e43170a6a4fef765f',
      'lib/active_support/core_ext/object/json.rb' => 'fb318589f6f1c6fe97bbafaf0b2e93528f53aa518f359fc83ffeda01521cae1c'
    }.freeze
    RACK_ETAG_SHA256 = '10c8723fc6ba62aa36de744528b327603ef8f329ed5acf87cd96b5a62bb00937'
    JSON_COMMON_SHA256 = 'f8567b712f3bfada3c3a49c5795c98f515a0b0e39f10d46f2982b469526df0de'
    JSON_STATE_SHA256 = '103dae0b2e13aa9dd5e9985f83480c3db34522f4a6601b4ccc3b4108de0b4ec3'

    def self.current?(controller)
      return false unless Redmine::IssueStatusXmlOwnerGuard.current?(controller)

      expected_hooks = [Redmine::Hook::ViewListener,
                        Redmine::PluginCompatibility::MegaCalendarIssueGuard::HeadHook]
      listeners = Redmine::Hook.listeners
      return false unless listeners.instance_of?(Array) &&
                          [[], expected_hooks].include?(listeners.map(&:class))

      stack = Rails.application.middleware.to_a
      return false unless Redmine::TrackerXmlOwnerGuard.middleware_profile_matches?(
        Rails.env.to_s, stack.map {|middleware| middleware.klass.name}
      )

      transformers = stack.filter_map do |middleware|
        name = middleware.klass.name
        [name, middleware.args, middleware.block.nil?] if
          name&.match?(/(ETag|Deflater|Compression|ContentLength|ConditionalGet|Head)\z/)
      end
      return false unless transformers == Redmine::TrackerXmlOwnerGuard::EXPECTED_RESPONSE_MIDDLEWARE

      return false unless SOURCE_SHA256.all? do |file, digest|
        Digest::SHA256.file(Rails.root.join(file)).hexdigest == digest
      end

      active_support = Gem.loaded_specs['activesupport']
      rack = Gem.loaded_specs['rack']
      json_spec = Gem.loaded_specs['json']
      return false unless active_support&.version.to_s == '8.1.4.1' &&
                          rack&.version.to_s == '3.2.9' &&
                          json_spec&.version.to_s == '3.3.0'
      return false unless ACTIVE_SUPPORT_JSON_SHA256.all? do |file, digest|
        Digest::SHA256.file(File.join(active_support.full_gem_path, file)).hexdigest == digest
      end

      rack_etag = File.join(rack.full_gem_path, 'lib/rack/etag.rb')
      return false unless Digest::SHA256.file(rack_etag).hexdigest == RACK_ETAG_SHA256

      json_common = File.join(json_spec.full_gem_path, 'lib/json/common.rb')
      json_state = File.join(json_spec.full_gem_path, 'lib/json/ext/generator/state.rb')
      return false unless Digest::SHA256.file(json_common).hexdigest == JSON_COMMON_SHA256 &&
                          Digest::SHA256.file(json_state).hexdigest == JSON_STATE_SHA256

      source = Rails.root.join('lib/redmine/views/builders/structure.rb').to_s
      json = Rails.root.join('lib/redmine/views/builders/json.rb').to_s
      methods = [
        [Redmine::Views::Builders::Structure, :array, source],
        [Redmine::Views::Builders::Structure, :method_missing, source],
        [Redmine::Views::Builders::Json, :initialize, json],
        [Redmine::Views::Builders::Json, :output, json]
      ]
      return false unless methods.all? do |klass, name, file|
        method = klass.instance_method(name)
        method.owner == klass && method.source_location&.first == file
      end

      encoding = File.join(active_support.full_gem_path, 'lib/active_support/json/encoding.rb')
      object_json = File.join(active_support.full_gem_path, 'lib/active_support/core_ext/object/json.rb')
      json_encoder = ActiveSupport::JSON::Encoding::JSONGemCoderEncoder
      encoding_module = ActiveSupport::JSON::Encoding
      return false unless encoding_module.json_encoder == json_encoder &&
                          encoding_module.escape_html_entities_in_json == true &&
                          encoding_module.escape_js_separators_in_json == true
      return false unless ActiveSupport::JSON.method(:encode).owner == ActiveSupport::JSON.singleton_class &&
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
      return false unless state.instance_of?(::JSON::Ext::Generator::State) && state.frozen?
      return false unless state.method(:generate).owner == ::JSON::Ext::Generator::State &&
                          state.method(:generate).source_location.nil? &&
                          state.method(:to_h).owner == ::JSON::Ext::Generator::State &&
                          state.method(:to_h).source_location&.first == json_state
      return false unless ::JSON.generator == ::JSON::Ext::Generator &&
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

      etag_middlewares = Rails.application.middleware.select {|middleware| middleware.klass == Rack::ETag}
      return false unless etag_middlewares.length == 1 &&
                          etag_middlewares.first.args == ['no-cache'] &&
                          etag_middlewares.first.block.nil?

      empty = Redmine::Views::Builders::Json.new(controller.request, controller.response)
      empty.array(:issue_statuses) {nil}
      return false unless empty.output == '{"issue_statuses":[]}'

      builder = Redmine::Views::Builders::Json.new(controller.request, controller.response)
      builder.array(:issue_statuses) do
        builder.issue_status do
          builder.id(1)
          builder.name("日本語 & <Ready> \u2028")
          builder.is_closed(false)
          builder.description(nil)
        end
        builder.issue_status do
          builder.id(2)
          builder.name('Empty description')
          builder.is_closed(true)
          builder.description('')
        end
      end
      expected = '{"issue_statuses":[{"id":1,"name":"日本語 \\u0026 \\u003cReady\\u003e \\u2028",' \
                 '"is_closed":false,"description":null},{"id":2,"name":"Empty description",' \
                 '"is_closed":true,"description":""}]}'
      return false unless builder.output == expected

      control = Redmine::Views::Builders::Json.new(controller.request, controller.response)
      control.array(:issue_statuses) do
        control.issue_status do
          control.id(3)
          control.name("Control \u0000\n\t 😀")
          control.is_closed(false)
          control.description("\u0001")
        end
      end
      return false unless control.output ==
                          '{"issue_statuses":[{"id":3,"name":"Control \\u0000\\n\\t 😀","is_closed":false,"description":"\\u0001"}]}'

      status, headers, body = Rack::ETag.new(
        ->(_env) {[200, {'content-type' => 'application/json'}, ['{"issue_statuses":[]}']]}
      ).call({})
      return false unless status == 200 && body == ['{"issue_statuses":[]}'] &&
                          headers['etag'] == 'W/"0bde84f068e48378980589f9bb3f8cba"' &&
                          headers['cache-control'] == 'max-age=0, private, must-revalidate'

      true
    rescue NameError, IOError, SystemCallError, TypeError
      false
    end
  end
end
