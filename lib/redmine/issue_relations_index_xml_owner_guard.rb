# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'digest'
require 'redmine/issue_relation_detail_xml_owner_guard'
require 'redmine/views/builders/xml'

module Redmine
  module IssueRelationsIndexXmlOwnerGuard
    SOURCE_SHA256 = Redmine::IssueRelationDetailXmlOwnerGuard::SOURCE_SHA256.merge(
      'lib/redmine/issue_relation_detail_xml_owner_guard.rb' => 'b7110083534ff01a0d8752fe66588061953914223500fe1878d3c30553925b73',
      'app/views/issue_relations/index.api.rsb' => '8a2c0924bbf34e51f2fad323f625d2fffd16e0c740c56c4aa82aa6ba308de308', # gitleaks:allow -- public source SHA-256
      'tools/python_issue_relations_index_xml_route.py' => 'e241ad3788625ffc9219143d6a4882a09876ef32445376a955d8347b8c7fce2e'
    ).freeze

    METHODS = [
      [:relations, :index, :relations, 'app/controllers/issue_relations_controller.rb'],
      [:relations, :find_issue, :relations, 'app/controllers/issue_relations_controller.rb'],
      [:relations, :track_python_issue_relations_index_xml_sql,
       :relations, 'app/controllers/issue_relations_controller.rb'],
      [:relations, :python_issue_relations_index_xml_preflight?,
       :relations, 'app/controllers/issue_relations_controller.rb'],
      [:relations, :python_issue_relations_index_xml_database_ready?,
       :relations, 'app/controllers/issue_relations_controller.rb'],
      [:relations, :python_issue_relations_index_xml_digest,
       :relations, 'app/controllers/issue_relations_controller.rb'],
      [:relation, :other_issue, :relation, 'app/models/issue_relation.rb'],
      [:relation, :<=>, :relation, 'app/models/issue_relation.rb'],
      [:issue, :relations, :issue, 'app/models/issue.rb'],
      [:issue, :visible?, :issue, 'app/models/issue.rb'],
      [:application, :authorize, :application, 'app/controllers/application_controller.rb'],
      [:application, :find_current_user, :application, 'app/controllers/application_controller.rb'],
      [:application, :api_key_from_request, :application, 'app/controllers/application_controller.rb']
    ].freeze

    def self.current?(controller)
      return false unless controller.instance_of?(IssueRelationsController) &&
                          controller.action_name == 'index'

      return false unless SOURCE_SHA256.all? do |path, expected|
        expected.match?(/\A[0-9a-f]{64}\z/) &&
          Digest::SHA256.file(Rails.root.join(path)).hexdigest == expected
      end

      view_path = 'app/views/issue_relations/index.api.rsb'
      template = controller.lookup_context.find_template(
        'issue_relations/index', [], false, [], :formats => [:api]
      )
      return false unless template.identifier == Rails.root.join(view_path).to_s &&
                          template.source.b == File.binread(Rails.root.join(view_path))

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

      callbacks = IssueRelationsController._process_action_callbacks.map do |callback|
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
      return false unless callbacks == Redmine::IssueRelationDetailXmlOwnerGuard::EXPECTED_CALLBACKS &&
                          !Redmine::SudoMode.was_used?
      return false unless Redmine::PluginLoader.directories.empty? &&
                          Redmine::Plugin.registered_plugins.empty?

      listeners = Redmine::Hook.listeners
      expected_hooks = [Redmine::Hook::ViewListener,
                        Redmine::PluginCompatibility::MegaCalendarIssueGuard::HeadHook]
      return false unless listeners.instance_of?(Array) &&
                          [[], expected_hooks].include?(listeners.map(&:class))

      classes = {relations: IssueRelationsController, relation: IssueRelation,
                 issue: Issue, project: Project, user: User,
                 application: ApplicationController}
      return false unless METHODS.all? do |type, name, owner_type, source|
        method = classes.fetch(type).instance_method(name)
        method.owner == classes.fetch(owner_type) &&
          method.source_location&.first == Rails.root.join(source).to_s
      end
      return false unless Redmine::IssueRelationDetailXmlOwnerGuard::RUNTIME_METHODS.all? do |type, name, owner, gem_name, source|
        method = classes.fetch(type).instance_method(name)
        expected = if gem_name
                     spec = Gem.loaded_specs[gem_name]
                     spec && File.join(spec.full_gem_path, source)
                   else
                     Rails.root.join(source).to_s
                   end
        expected && method.owner.to_s == owner && method.source_location&.first == expected
      end
      return false unless Token.method(:find_token).owner == Token.singleton_class &&
                          Token.method(:find_token).source_location&.first ==
                            Rails.root.join('app/models/token.rb').to_s &&
                          Setting.method(:rest_api_enabled?).owner == Setting.singleton_class &&
                          Setting.method(:rest_api_enabled?).source_location&.first ==
                            Rails.root.join('app/models/setting.rb').to_s

      order = %w[relates duplicates duplicated blocks blocked precedes follows copied_to copied_from]
      return false unless IssueRelation::TYPES.keys == order &&
                          order.each_with_index.all? do |name, index|
                            IssueRelation::TYPES[name].instance_of?(Hash) &&
                              IssueRelation::TYPES[name][:order] == index + 1
                          end

      empty = Redmine::Views::Builders::Xml.new(controller.request, controller.response)
      empty.array(:relations) { nil }
      return false unless empty.output ==
                          '<?xml version="1.0" encoding="UTF-8"?>' \
                          '<relations type="array"></relations>'

      sample = Redmine::Views::Builders::Xml.new(controller.request, controller.response)
      sample.array(:relations) do
        sample.relation do
          sample.id(2)
          sample.issue_id(7)
          sample.issue_to_id(8)
          sample.relation_type('blocks')
          sample.delay(nil)
        end
        sample.relation do
          sample.id(3)
          sample.issue_id(8)
          sample.issue_to_id(7)
          sample.relation_type('follows')
          sample.delay(2)
        end
      end
      sample.output ==
        '<?xml version="1.0" encoding="UTF-8"?>' \
        '<relations type="array">' \
        '<relation><id>2</id><issue_id>7</issue_id><issue_to_id>8</issue_to_id>' \
        '<relation_type>blocks</relation_type><delay/></relation>' \
        '<relation><id>3</id><issue_id>8</issue_id><issue_to_id>7</issue_to_id>' \
        '<relation_type>follows</relation_type><delay>2</delay></relation>' \
        '</relations>'
    rescue NameError, IOError, SystemCallError, TypeError, ArgumentError, KeyError
      false
    end
  end
end
