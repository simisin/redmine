# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'digest'
require 'redmine/project_versions_index_xml_owner_guard'
require 'redmine/views/builders/xml'

module Redmine
  module VersionDetailXmlOwnerGuard
    SOURCE_SHA256 = Redmine::ProjectVersionsIndexXmlOwnerGuard::SOURCE_SHA256.merge(
      'app/models/token.rb' => '8bd0bff5777dc4021ebe01b001b9302b4388215197283f6bdeb18f2b2f077a15', # gitleaks:allow -- public source SHA-256
      'app/views/versions/show.api.rsb' => '7ccc57267756f9dbff7e4a1d5004b447ac69214214b0af8c2f0a534e77e0d522', # gitleaks:allow -- public source SHA-256
      'lib/redmine/project_versions_index_xml_owner_guard.rb' => '31e2c43a77fb88e038fca33d34bcf01bb3371bcd71207e3fcd53e9616a4174d3', # gitleaks:allow -- public source SHA-256
      'tools/python_version_detail_xml_route.py' => '5f3b507d6c2c778a0b9eafde98fa17273bc4a2e64990f4ff1e4dbe9ff418f338' # gitleaks:allow -- public source SHA-256
    ).freeze

    METHODS = [
      [:versions, :show, :versions, 'app/controllers/versions_controller.rb'],
      [:versions, :track_python_version_detail_xml_sql,
       :versions, 'app/controllers/versions_controller.rb'],
      [:versions, :python_version_detail_xml_preflight?,
       :versions, 'app/controllers/versions_controller.rb'],
      [:versions, :python_version_detail_xml_digest,
       :versions, 'app/controllers/versions_controller.rb'],
      [:version, :visible_fixed_issues, :version, 'app/models/version.rb'],
      [:version, :spent_hours, :version, 'app/models/version.rb'],
      [:application, :find_current_user,
       :application, 'app/controllers/application_controller.rb'],
      [:application, :api_key_from_request,
       :application, 'app/controllers/application_controller.rb'],
      [:token_class, :find_token, :token_class, 'app/models/token.rb']
    ].freeze

    def self.current?(controller)
      return false unless controller.instance_of?(VersionsController) && controller.action_name == 'show'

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
      return false unless Redmine::ProjectVersionsIndexXmlOwnerGuard::EXTRA_GEM_SOURCE_SHA256.all? do |(name, version, path), expected|
        spec = Gem.loaded_specs[name]
        spec && spec.version.to_s == version &&
          Digest::SHA256.file(File.join(spec.full_gem_path, path)).hexdigest == expected
      end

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

      callbacks = VersionsController._process_action_callbacks.map do |callback|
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
      return false unless callbacks == Redmine::ProjectVersionsIndexXmlOwnerGuard::EXPECTED_CALLBACKS &&
                          !Redmine::SudoMode.was_used?
      return false unless Redmine::PluginLoader.directories.empty? &&
                          Redmine::Plugin.registered_plugins.empty?

      listeners = Redmine::Hook.listeners
      expected_hooks = [Redmine::Hook::ViewListener,
                        Redmine::PluginCompatibility::MegaCalendarIssueGuard::HeadHook]
      return false unless listeners.instance_of?(Array) &&
                          [[], expected_hooks].include?(listeners.map(&:class))

      classes = {versions: VersionsController, version: Version,
                 application: ApplicationController, token_class: Token.singleton_class}
      return false unless METHODS.all? do |type, name, owner_type, source|
        method = classes.fetch(type).instance_method(name)
        method.owner == classes.fetch(owner_type) &&
          method.source_location&.first == Rails.root.join(source).to_s
      end

      sample = Redmine::Views::Builders::Xml.new(controller.request, controller.response)
      sample.version do
        sample.id(2)
        sample.project(:id => 1, :name => 'A & <B> " Q')
        sample.name('Hello & <world>')
        sample.description(nil)
        sample.status('open')
        sample.due_date(nil)
        sample.sharing('none')
        sample.wiki_page_title('Roadmap')
        sample.estimated_hours(0.0)
        sample.spent_hours(0.0)
        sample.created_on(Time.utc(2024, 1, 2, 3, 4, 5))
        sample.updated_on(Time.utc(2024, 1, 2, 3, 4, 6))
      end
      sample.output ==
        '<?xml version="1.0" encoding="UTF-8"?>' \
        '<version><id>2</id><project id="1" name="A &amp; &lt;B&gt; &quot; Q"/>' \
        '<name>Hello &amp; &lt;world&gt;</name><description/><status>open</status>' \
        '<due_date/><sharing>none</sharing><wiki_page_title>Roadmap</wiki_page_title>' \
        '<estimated_hours>0.0</estimated_hours><spent_hours>0.0</spent_hours>' \
        '<created_on>2024-01-02T03:04:05Z</created_on>' \
        '<updated_on>2024-01-02T03:04:06Z</updated_on></version>'
    rescue NameError, IOError, SystemCallError, TypeError, ArgumentError, KeyError
      false
    end
  end
end
