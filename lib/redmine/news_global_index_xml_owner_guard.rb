# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'digest'
require 'redmine/news_detail_xml_owner_guard'
require 'redmine/views/builders/xml'

module Redmine
  module NewsGlobalIndexXmlOwnerGuard
    SOURCE_SHA256 = Redmine::NewsDetailXmlOwnerGuard::SOURCE_SHA256.merge(
      'app/views/news/index.api.rsb' => '8575f500c07fb9930339f697c04c7eb7164df9dafe564b0d8337faf2d2c63c1f', # gitleaks:allow -- public source SHA-256
      'lib/redmine/news_detail_xml_owner_guard.rb' => 'f15388bf7d5ab82e17bb48ac2487f72c15a64d0c0b34955a531d11b7a2d64cb5',
      'tools/python_project_news_index_xml_route.py' => 'f5b0bd8c9bc6e3df5c0de8c3abc83fbe48b19e7699649c6b4ca85f5654d8107c',
      'tools/python_news_global_index_xml_route.py' => '1cae527097e771860a7fe9f8c4fbe35c1319d1b11e84b961931786e0995cf811'
    ).freeze

    CONTROLLER_METHODS = [
      :index, :track_python_news_global_index_xml_sql,
      :python_news_global_index_xml_candidate_request?,
      :python_news_global_index_xml_preflight?,
      :python_news_global_index_xml_digest,
      :python_project_news_index_xml_text?
    ].freeze

    def self.current?(controller)
      return false unless controller.instance_of?(NewsController) &&
                          controller.action_name == 'index'
      return false unless SOURCE_SHA256.all? do |path, expected|
        expected.match?(/\A[0-9a-f]{64}\z/) &&
          Digest::SHA256.file(Rails.root.join(path)).hexdigest == expected
      end

      detail = Redmine::NewsDetailXmlOwnerGuard
      return false unless detail::GEM_SOURCE_SHA256.all? do |(name, version, path), expected|
        spec = Gem.loaded_specs[name]
        spec && spec.version.to_s == version &&
          Digest::SHA256.file(File.join(spec.full_gem_path, path)).hexdigest == expected
      end

      callbacks = NewsController._process_action_callbacks.map do |callback|
        conditions = [:@if, :@unless].map do |ivar|
          callback.instance_variable_get(ivar).map do |condition|
            return false unless condition.instance_of?(AbstractController::Callbacks::ActionFilter)

            [condition.class.to_s,
             condition.instance_variable_get(:@filters).map do |item|
               item.is_a?(Symbol) ? item.to_s : item.class.to_s
             end,
             condition.instance_variable_get(:@conditional_key).to_s,
             condition.instance_variable_get(:@actions).to_a.sort]
          end
        end
        [callback.kind.to_s,
         callback.filter.is_a?(Symbol) ? callback.filter.to_s : callback.filter.class.to_s,
         *conditions]
      end
      return false unless callbacks == detail::EXPECTED_CALLBACKS && !Redmine::SudoMode.was_used?
      return false unless Redmine::PluginLoader.directories.empty? &&
                          Redmine::Plugin.registered_plugins.empty?

      expected_hooks = [Redmine::Hook::ViewListener,
                        Redmine::PluginCompatibility::MegaCalendarIssueGuard::HeadHook]
      listeners = Redmine::Hook.listeners
      return false unless listeners.instance_of?(Array) &&
                          [[], expected_hooks].include?(listeners.map(&:class))

      middleware = Rails.application.middleware.map do |item|
        item.klass.is_a?(Class) ? item.klass.name : item.klass.class.name
      end
      return false unless middleware == detail::EXPECTED_MIDDLEWARE

      transformers = {
        'Rack::ContentLength' => [], 'Rack::Head' => [],
        'Rack::ConditionalGet' => [], 'Rack::ETag' => ['no-cache']
      }
      return false unless transformers.all? do |name, args|
        selected = Rails.application.middleware.select do |item|
          item.klass.is_a?(Class) && item.klass.name == name
        end
        selected.length == 1 && selected.first.args == args && selected.first.block.nil?
      end

      [News, Project, Comment, ::Reaction, User, AnonymousUser, Role, Principal,
       Setting].each(&:define_attribute_methods)
      return false unless detail::METHOD_PINS.all? do |type, name, kind, owner, source|
        klass = Object.const_get(type)
        actual = kind == 'singleton' ? klass.method(name) : klass.instance_method(name)
        location = if source.start_with?('repo:')
                     Rails.root.join(source.delete_prefix('repo:')).to_s
                   else
                     gem_name, relative = source.delete_prefix('gem:').split('/', 2)
                     File.join(Gem.loaded_specs.fetch(gem_name.split('-', 2).first).full_gem_path,
                               relative)
                   end
        actual.owner.to_s == owner && actual.source_location&.first == location
      end
      return false unless CONTROLLER_METHODS.all? do |name|
        method = NewsController.instance_method(name)
        method.owner == NewsController &&
          method.source_location&.first == Rails.root.join('app/controllers/news_controller.rb').to_s
      end

      inherited = [[:find_optional_project, ApplicationController],
                   [:authorize_global, ApplicationController],
                   [:api_offset_and_limit, ApplicationController]]
      return false unless inherited.all? do |name, owner|
        method = NewsController.instance_method(name)
        method.owner == owner &&
          method.source_location&.first == Rails.root.join('app/controllers/application_controller.rb').to_s
      end

      helper_source = Rails.root.join('app/helpers/application_helper.rb').to_s
      helper = ApplicationHelper.instance_method(:api_meta)
      view_meta = controller.view_context.method(:api_meta)
      return false unless helper.owner == ApplicationHelper &&
                          helper.source_location&.first == helper_source &&
                          view_meta.owner == ApplicationHelper &&
                          view_meta.source_location&.first == helper_source
      return false unless [0, 1, 2, 25].all? do |count|
        expected = {:total_count => count, :offset => 0, :limit => 25}
        view_meta.call(expected.dup) == expected
      end

      empty = Redmine::Views::Builders::Xml.new(controller.request, controller.response)
      empty.array(:news, :total_count => 0, :offset => 0, :limit => 25) { nil }
      return false unless empty.output ==
                          '<?xml version="1.0" encoding="UTF-8"?>' \
                          '<news total_count="0" offset="0" limit="25" type="array"></news>'

      sample = Redmine::Views::Builders::Xml.new(controller.request, controller.response)
      sample.array(:news, :total_count => 1, :offset => 0, :limit => 25) do
        sample.news do
          sample.id(2)
          sample.project(:id => 1, :name => 'A & <B>')
          sample.author(:id => 3, :name => 'John "Smith"')
          sample.title('Hello & <world>')
          sample.summary(nil)
          sample.description('')
          sample.created_on(Time.utc(2024, 1, 2, 3, 4, 5))
        end
      end
      sample.output ==
        '<?xml version="1.0" encoding="UTF-8"?>' \
        '<news total_count="1" offset="0" limit="25" type="array">' \
        '<news><id>2</id><project id="1" name="A &amp; &lt;B&gt;"/>' \
        '<author id="3" name="John &quot;Smith&quot;"/><title>Hello &amp; &lt;world&gt;</title>' \
        '<summary/><description></description><created_on>2024-01-02T03:04:05Z</created_on>' \
        '</news></news>'
    rescue NameError, IOError, SystemCallError, TypeError, ArgumentError, KeyError
      false
    end
  end
end
