# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'digest'
require 'redmine/news_detail_xml_owner_guard'
require 'redmine/views/builders/xml'

module Redmine
  module ProjectNewsIndexXmlOwnerGuard
    SOURCE_SHA256 = {
      'app/views/news/index.api.rsb' => '8575f500c07fb9930339f697c04c7eb7164df9dafe564b0d8337faf2d2c63c1f', # gitleaks:allow -- public source SHA-256
      'lib/redmine/news_detail_xml_owner_guard.rb' => 'c217268c11a8fd089107668234759e4a13676b1f22d813741ab3cf56f24887b7',
      'tools/python_project_news_index_xml_route.py' => 'f5b0bd8c9bc6e3df5c0de8c3abc83fbe48b19e7699649c6b4ca85f5654d8107c',
    }.freeze

    def self.current?(controller)
      return false unless controller.instance_of?(NewsController) && controller.action_name == 'index'
      return false unless SOURCE_SHA256.all? do |path, expected|
        Digest::SHA256.file(Rails.root.join(path)).hexdigest == expected
      end

      detail = Redmine::NewsDetailXmlOwnerGuard
      return false unless detail::SOURCE_SHA256.all? do |path, expected|
        Digest::SHA256.file(Rails.root.join(path)).hexdigest == expected
      end
      return false unless detail::GEM_SOURCE_SHA256.all? do |(name, version, path), expected|
        spec = Gem.loaded_specs[name]
        spec && spec.version.to_s == version &&
          Digest::SHA256.file(File.join(spec.full_gem_path, path)).hexdigest == expected
      end

      callbacks = controller.class._process_action_callbacks.map do |callback|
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
      return false unless Redmine::PluginLoader.directories == [] &&
                          Redmine::Plugin.registered_plugins.empty?

      expected_hooks = [Redmine::Hook::ViewListener,
                        Redmine::PluginCompatibility::MegaCalendarIssueGuard::HeadHook]
      listeners = Redmine::Hook.listeners
      return false unless listeners.instance_of?(Array) &&
                          [[], expected_hooks].include?(listeners.map(&:class))

      actual_middleware = Rails.application.middleware.map do |item|
        item.klass.is_a?(Class) ? item.klass.name : item.klass.class.name
      end
      return false unless actual_middleware == detail::EXPECTED_MIDDLEWARE

      expected_transformers = {
        'Rack::ContentLength' => [], 'Rack::Head' => [],
        'Rack::ConditionalGet' => [], 'Rack::ETag' => ['no-cache']
      }
      return false unless expected_transformers.all? do |name, args|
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
                     File.join(Gem.loaded_specs.fetch(gem_name.split('-', 2).first).full_gem_path, relative)
                   end
        actual.owner.to_s == owner && actual.source_location&.first == location
      end

      [:index, :python_project_news_index_xml_candidate_request?,
       :track_python_project_news_index_xml_sql,
       :python_project_news_index_xml_preflight?,
       :python_project_news_index_xml_digest,
       :python_project_news_index_xml_text?].each do |name|
        actual = NewsController.instance_method(name)
        return false unless actual.owner == NewsController &&
                            actual.source_location&.first ==
                              Rails.root.join('app/controllers/news_controller.rb').to_s
      end

      sample = Redmine::Views::Builders::Xml.new(controller.request, controller.response)
      sample.array(:news, :total_count => 1, :offset => 0, :limit => 25) do
        sample.news do
          sample.id(2)
          sample.project(:id => 1, :name => "A & <B> \" Q\nR\rS")
          sample.author(:id => 2, :name => 'John "Smith"')
          sample.title('Hello & <world>')
          sample.summary(nil)
          sample.description('')
          sample.created_on(Time.utc(2024, 1, 2, 3, 4, 5))
        end
      end
      sample.output ==
        '<?xml version="1.0" encoding="UTF-8"?>' \
        '<news total_count="1" offset="0" limit="25" type="array">' \
        '<news><id>2</id><project id="1" name="A &amp; &lt;B&gt; &quot; Q&#10;R&#13;S"/>' \
        '<author id="2" name="John &quot;Smith&quot;"/>' \
        '<title>Hello &amp; &lt;world&gt;</title><summary/>' \
        '<description></description><created_on>2024-01-02T03:04:05Z</created_on>' \
        '</news></news>'
    rescue NameError, IOError, SystemCallError, TypeError, ArgumentError
      false
    end
  end
end
