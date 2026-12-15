# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'digest'
require 'redmine/issue_category_detail_xml_owner_guard'
require 'redmine/views/builders/xml'

module Redmine
  module IssueCategoriesIndexXmlOwnerGuard
    SOURCE_SHA256 = Redmine::IssueCategoryDetailXmlOwnerGuard::SOURCE_SHA256.merge(
      'app/views/issue_categories/index.api.rsb' => 'c713cc27a05b3aa9e7e7839d592f343581a0b7950c7c162cb824a1a74cc7c3c8', # gitleaks:allow -- public source SHA-256
      'lib/redmine/issue_category_detail_xml_owner_guard.rb' => '89d2e565b9c09522c81cfce00439c0678931c4ff26b9930e27f6c18004fbd421',
      'tools/python_issue_categories_index_xml_route.py' => 'edf988e95871f2ed7159761ada3f745a720ea7968127447928d5fc4ab4cc19e6'
    ).freeze

    EXPECTED_CALLBACKS = [
      ["around", "track_python_issue_category_detail_xml_sql", [["AbstractController::Callbacks::ActionFilter", ["track_python_issue_category_detail_xml_sql"], "only", ["show"]]], []],
      ["around", "track_python_issue_categories_index_xml_sql", [["AbstractController::Callbacks::ActionFilter", ["track_python_issue_categories_index_xml_sql"], "only", ["index"]]], []],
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
      ["before", "find_model_object", [], [["AbstractController::Callbacks::ActionFilter", ["find_model_object"], "except", ["create", "index", "new"]]]],
      ["before", "find_project_from_association", [], [["AbstractController::Callbacks::ActionFilter", ["find_project_from_association"], "except", ["create", "index", "new"]]]],
      ["before", "find_project_by_project_id", [["AbstractController::Callbacks::ActionFilter", ["find_project_by_project_id"], "only", ["create", "index", "new"]]], []],
      ["before", "authorize", [], []]
    ].freeze

    METHODS = [
      [:categories, :index, :categories, 'app/controllers/issue_categories_controller.rb'],
      [:categories, :track_python_issue_categories_index_xml_sql,
       :categories, 'app/controllers/issue_categories_controller.rb'],
      [:categories, :python_issue_categories_index_xml_preflight?,
       :categories, 'app/controllers/issue_categories_controller.rb'],
      [:categories, :python_issue_categories_index_xml_digest,
       :categories, 'app/controllers/issue_categories_controller.rb'],
      [:categories, :python_issue_categories_index_xml_candidate_request?,
       :categories, 'app/controllers/issue_categories_controller.rb'],
      [:categories, :python_issue_category_detail_xml_text?,
       :categories, 'app/controllers/issue_categories_controller.rb'],
      [:application, :find_project_by_project_id, :application,
       'app/controllers/application_controller.rb'],
      [:application, :authorize, :application,
       'app/controllers/application_controller.rb'],
      [:application, :record_project_usage, :application,
       'app/controllers/application_controller.rb'],
      [:application, :find_current_user, :application,
       'app/controllers/application_controller.rb'],
      [:anonymous, :builtin_role, :anonymous, 'app/models/anonymous_user.rb'],
      [:anonymous, :logged?, :anonymous, 'app/models/anonymous_user.rb'],
      [:project, :active?, :project, 'app/models/project.rb'],
      [:project, :module_enabled?, :project, 'app/models/project.rb'],
      [:role, :has_permission?, :role, 'app/models/role.rb'],
      [:user, :allowed_to?, :user, 'app/models/user.rb'],
      [:helper, :api_meta, :helper, 'app/helpers/application_helper.rb']
    ].freeze

    RUNTIME_METHODS = [
      [:project, :issue_categories, 'Project::GeneratedAssociationMethods',
       'activerecord', 'lib/active_record/associations/builder/association.rb'],
      [:category, :project, 'IssueCategory::GeneratedAssociationMethods',
       'activerecord', 'lib/active_record/associations/builder/association.rb'],
      [:category, :assigned_to, 'IssueCategory::GeneratedAssociationMethods',
       'activerecord', 'lib/active_record/associations/builder/association.rb'],
      [:category, :name, 'IssueCategory::GeneratedAttributeMethods',
       'activemodel', 'lib/active_model/attribute_methods.rb'],
      [:category, :project_id, 'IssueCategory::GeneratedAttributeMethods',
       'activemodel', 'lib/active_model/attribute_methods.rb'],
      [:category, :assigned_to_id, 'IssueCategory::GeneratedAttributeMethods',
       'activemodel', 'lib/active_model/attribute_methods.rb'],
      [:project, :name, 'Project::GeneratedAttributeMethods',
       'activemodel', 'lib/active_model/attribute_methods.rb'],
      [:project, :is_public?, 'Project::GeneratedAttributeMethods',
       'activemodel', 'lib/active_model/attribute_methods.rb'],
      [:project, :parent_id, 'Project::GeneratedAttributeMethods',
       'activemodel', 'lib/active_model/attribute_methods.rb'],
      [:role, :permissions, 'Role::GeneratedAttributeMethods',
       'activemodel', 'lib/active_model/attribute_methods.rb'],
      [:anonymous, :status, 'AnonymousUser::GeneratedAttributeMethods',
       'activemodel', 'lib/active_model/attribute_methods.rb']
    ].freeze

    def self.current?(controller)
      return false unless controller.instance_of?(IssueCategoriesController) &&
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

      callbacks = IssueCategoriesController._process_action_callbacks.map do |callback|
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

      classes = {categories: IssueCategoriesController, category: IssueCategory,
                 project: Project, anonymous: AnonymousUser, role: Role,
                 user: User, application: ApplicationController,
                 helper: ApplicationHelper}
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
      return false unless Setting.method(:rest_api_enabled?).owner == Setting.singleton_class &&
                          Setting.method(:rest_api_enabled?).source_location&.first ==
                            Rails.root.join('app/models/setting.rb').to_s &&
                          Setting.method(:login_required?).owner == Setting.singleton_class &&
                          Setting.method(:login_required?).source_location&.first ==
                            Rails.root.join('app/models/setting.rb').to_s

      view_meta = controller.view_context.method(:api_meta)
      return false unless view_meta.owner == ApplicationHelper &&
                          view_meta.source_location&.first ==
                            Rails.root.join('app/helpers/application_helper.rb').to_s

      expected_meta = {:total_count => 1}
      return false unless view_meta.call(expected_meta.dup) == expected_meta

      empty = Redmine::Views::Builders::Xml.new(controller.request, controller.response)
      empty.array(:issue_categories, :total_count => 0) { nil }
      return false unless empty.output ==
                          '<?xml version="1.0" encoding="UTF-8"?>' \
                          '<issue_categories total_count="0" type="array"></issue_categories>'

      sample = Redmine::Views::Builders::Xml.new(controller.request, controller.response)
      sample.array(:issue_categories, :total_count => 1) do
        sample.issue_category do
          sample.id(2)
          sample.project(:id => 1, :name => 'A & "B')
          sample.name('C <D>')
        end
      end
      sample.output ==
        '<?xml version="1.0" encoding="UTF-8"?>' \
        '<issue_categories total_count="1" type="array">' \
        '<issue_category><id>2</id><project id="1" name="A &amp; &quot;B"/>' \
        '<name>C &lt;D&gt;</name></issue_category></issue_categories>'
    rescue NameError, IOError, SystemCallError, TypeError, ArgumentError, KeyError
      false
    end
  end
end
