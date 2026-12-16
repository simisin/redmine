# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'digest'
require 'redmine/version_detail_xml_owner_guard'
require 'redmine/views/builders/xml'

module Redmine
  module IssueRelationDetailXmlOwnerGuard
    SOURCE_SHA256 = Redmine::VersionDetailXmlOwnerGuard::SOURCE_SHA256.merge(
      'lib/redmine/version_detail_xml_owner_guard.rb' => '381a11eaf49731437c688acfe9b6492cb1f5dca6c0d51843d6bf040602e3d27b',
      'app/controllers/issue_relations_controller.rb' => '8e95d316fe4cf0532d50cf3b4528d6f88246dea635cfce5c9acf182301e585ae',
      'app/models/issue.rb' => '50f3ba9711f1fe084bacefe8731837d07ce51adcd4cc31fd3ba474a98136eee8',
      'app/models/issue_relation.rb' => 'e7235f316241b3ff6b2e1793d33cc854386a92164dbc0ea6b2d5e83cac078e90',
      'app/views/issue_relations/show.api.rsb' => 'd02737b24dbe25ee2eb4ed9bac2d4dcfbe77edcb1e17f4acea40470a1158f37c', # gitleaks:allow -- public source SHA-256
      'tools/python_issue_relation_detail_xml_route.py' => 'd7d73f755dd5327b2c4db192ec65b6ce05aac9d03cd92a6fa14aa7aa6bcfd506'
    ).freeze

    EXPECTED_CALLBACKS = [
      ["around", "track_python_issue_relations_index_xml_sql", [["AbstractController::Callbacks::ActionFilter", ["track_python_issue_relations_index_xml_sql"], "only", ["index"]]], []],
      ["around", "track_python_issue_relation_detail_xml_sql", [["AbstractController::Callbacks::ActionFilter", ["track_python_issue_relation_detail_xml_sql"], "only", ["show"]]], []],
      ["before", "guard_wiki_extensions_emoticon", [], []],
      ["around", "track_python_users_detail_sql", [], []],
      ["before", "guard_python_users_detail_builtins", [], []],
      ["around", "track_python_empty_search_sql", [], []],
      ["around", "track_python_queries_index_sql", [], []],
      ["before", "guard_python_queries_index_builtins", [], []],
      ["before", "verify_authenticity_token", [], []],
      ["after", "verify_same_origin_request", [], []],
      ["before", "api_session", [], []],
      ["before", "session_expiration", [], []],
      ["before", "user_setup", [], []],
      ["before", "check_if_login_required", [], []],
      ["before", "set_localization", [], []],
      ["before", "check_password_change", [], []],
      ["before", "check_twofa_activation", [], []],
      ["after", "record_project_usage", [], []],
      ["around", "sudo_mode", [], []],
      ["before", "find_issue", [["AbstractController::Callbacks::ActionFilter", ["find_issue", "authorize"], "only", ["create", "index"]]], []],
      ["before", "authorize", [["AbstractController::Callbacks::ActionFilter", ["find_issue", "authorize"], "only", ["create", "index"]]], []],
      ["before", "find_relation", [["AbstractController::Callbacks::ActionFilter", ["find_relation"], "only", ["destroy", "show"]]], []],
    ].freeze

    METHODS = [
      [:relations, :show, :relations,
       'app/controllers/issue_relations_controller.rb'],
      [:relations, :find_relation, :relations,
       'app/controllers/issue_relations_controller.rb'],
      [:relations, :track_python_issue_relation_detail_xml_sql,
       :relations, 'app/controllers/issue_relations_controller.rb'],
      [:relations, :python_issue_relation_detail_xml_preflight?,
       :relations, 'app/controllers/issue_relations_controller.rb'],
      [:relations, :python_issue_relation_detail_xml_digest,
       :relations, 'app/controllers/issue_relations_controller.rb'],
      [:relation, :visible?, :relation, 'app/models/issue_relation.rb'],
      [:issue, :visible?, :issue, 'app/models/issue.rb'],
      [:application, :find_current_user, :application,
       'app/controllers/application_controller.rb'],
      [:application, :api_key_from_request, :application,
       'app/controllers/application_controller.rb']
    ].freeze

    RUNTIME_METHODS = [
      [:relation, :issue_from, 'IssueRelation::GeneratedAssociationMethods',
       'activerecord', 'lib/active_record/associations/builder/association.rb'],
      [:relation, :issue_to, 'IssueRelation::GeneratedAssociationMethods',
       'activerecord', 'lib/active_record/associations/builder/association.rb'],
      [:relation, :relation_type, 'IssueRelation::GeneratedAttributeMethods',
       'activemodel', 'lib/active_model/attribute_methods.rb'],
      [:relation, :delay, 'IssueRelation::GeneratedAttributeMethods',
       'activemodel', 'lib/active_model/attribute_methods.rb'],
      [:issue, :project, 'Issue::GeneratedAssociationMethods',
       'activerecord', 'lib/active_record/associations/builder/association.rb'],
      [:issue, :is_private?, 'Issue::GeneratedAttributeMethods',
       'activemodel', 'lib/active_model/attribute_methods.rb'],
      [:project, :is_public?, 'Project::GeneratedAttributeMethods',
       'activemodel', 'lib/active_model/attribute_methods.rb'],
      [:project, :parent_id, 'Project::GeneratedAttributeMethods',
       'activemodel', 'lib/active_model/attribute_methods.rb'],
      [:project, :active?, 'Project', nil, 'app/models/project.rb'],
      [:project, :module_enabled?, 'Project', nil, 'app/models/project.rb'],
      [:user, :admin?, 'User', nil, 'app/models/user.rb'],
      [:user, :active?, 'Principal', nil, 'app/models/principal.rb'],
      [:user, :oauth_scope, 'User', nil, 'app/models/user.rb']
    ].freeze

    def self.current?(controller)
      return false unless controller.instance_of?(IssueRelationsController) &&
                          controller.action_name == 'show'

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
      return false unless callbacks == EXPECTED_CALLBACKS && !Redmine::SudoMode.was_used?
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
      return false unless RUNTIME_METHODS.all? do |type, name, owner, gem_name, source|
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

      sample = Redmine::Views::Builders::Xml.new(controller.request, controller.response)
      sample.relation do
        sample.id(2)
        sample.issue_id(7)
        sample.issue_to_id(8)
        sample.relation_type('blocks')
        sample.delay(nil)
      end
      sample.output ==
        '<?xml version="1.0" encoding="UTF-8"?>' \
        '<relation><id>2</id><issue_id>7</issue_id><issue_to_id>8</issue_to_id>' \
        '<relation_type>blocks</relation_type><delay/></relation>'
    rescue NameError, IOError, SystemCallError, TypeError, ArgumentError, KeyError
      false
    end
  end
end
