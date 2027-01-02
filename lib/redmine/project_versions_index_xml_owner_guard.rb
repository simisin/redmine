# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'digest'
require 'redmine/news_detail_xml_owner_guard'
require 'redmine/views/api_template_handler'
require 'redmine/views/builders/xml'

module Redmine
  module ProjectVersionsIndexXmlOwnerGuard
    SOURCE_SHA256 = {
      'app/controllers/versions_controller.rb' => '3a7ef98360a0f4e537457322687accf1ad604e210a37e7974085096ab2daf29d',
      'app/views/versions/index.api.rsb' => 'a8e3ef237877d5bbef245703cd36be95b44976e9631da01a698ec9178faf0cdc', # gitleaks:allow -- public source SHA-256
      'app/models/version.rb' => '6b636b84a82447434b3b5ec149eefa08a774c6a1973d1f2ffbeb6656131177bf',
      'app/models/project.rb' => '0a75d07b23a91abe8b32ef12c0cd2e02be62b5b1defb150e383161913120441d',
      'app/models/user.rb' => '5d5d7c2a8d25421392107007c4daca50f88ff43c6b2d824aef60096f7c70cef1',
      'app/models/anonymous_user.rb' => '59ff50ff55861ffb4be7c55947050ae54aba30bdb8a23f7967f8d3e71af7c24d',
      'app/models/principal.rb' => '10ac0cae5e0240e949eb075f762fec811944cf806c18a669feb18cb47645ba1f',
      'app/models/role.rb' => '2318e1f369678c93da97794fd71cfc4caf6ff17931806603d87b0da51b4510cb',
      'app/models/setting.rb' => 'e63d0bd1c8a9f7631018d52219583e340435c5689494a901d9f16c4ad13e04f2',
      'app/models/enabled_module.rb' => '44251488b8dff9c0ed134116a344c14dfdfd0f142c5c67d84646743549365092',
      'app/models/member.rb' => '5b4edfd648b05d9e9ac3b106119dbc91bd88998b648cc0ebf10a82f974722452',
      'app/models/custom_field.rb' => '60aeb1375d67480aac3b94561aba2bb0148a89b9aacde4ac0305878909963052',
      'app/models/custom_value.rb' => 'd49cd3cce5a9311a12d075cacd3fef970f6efae0220996173126974470faeff0',
      'app/controllers/application_controller.rb' => 'fac0335e0a8c9f9d282d11d23f89c7335ba4e9a87348c012ed33a3276996bbd7',
      'app/helpers/application_helper.rb' => '46d0656476f8373d51f0fb5162a18790e7ae21fd8d9ce5b16fa14574e6a24947',
      'app/helpers/custom_fields_helper.rb' => '30d135fe40ed69d9a04373c2f40942b2db9537cdbd96fef65adc4d82ebe88a02',
      'config/routes.rb' => '345f9869e4307b5766cd63e8c71b2b2c7f2c317ba04e9c81e557432478a85709',
      'config/settings.yml' => '3dcd873378ca5eef3aa83129465c5e3683d05d57b0c26ecfcc442dd814e970f3',
      'lib/redmine/preparation.rb' => '3f47ea2cd281012d8351c88537bebb76650e9f7db400b8cd56526edae10a389c',
      'lib/redmine/hook.rb' => '51935ab597aaa7570cbbf2c145d38f493288ec6f99b59e714271992710ecc1cd',
      'lib/redmine/plugin.rb' => '72445250fc4dd92761d783d815047755192a5c99f2602628caaed666d204fee4',
      'lib/redmine/plugin_loader.rb' => '2985dd12a247836c7f33fe486441cf6716f0cf07c0d8f2c7d993ef2d25699ac2',
      'lib/redmine/plugin_compatibility/mega_calendar_issue_guard.rb' =>
        'a0a6d4e8cd26fe4df2844045dc7c70227967153f0e7a0cdae74b30803815f0e5',
      'lib/redmine/views/api_template_handler.rb' =>
        '845549c27cf86acc68f0b8bdde7282e7a68a1e11fcb6baa77e21b506c213fbbc',
      'lib/redmine/views/builders/structure.rb' =>
        '33fd36e7993d53b0adff93b1c65790befeb625bfbe372a79adb75499bb88981b',
      'lib/redmine/views/builders/xml.rb' => 'a8d09c813a45635fe6730f96f2884107ba14a1c10d07beee4baae70368463273',
      'lib/redmine/news_detail_xml_owner_guard.rb' => 'd4aadee2b2a2b26cd554a5531d087df151a213ab2b4fcbb44b9c67ff0320908c',
      'tools/python_front_controller.py' => 'bff0c2b6ec7aff6c5be38ea58c7255fb26913db93f1637300a2f2af4c05eae95',
      'tools/python_puma_transport.py' => 'e3bfd37f7a7ad1b7226836030201ba6c67ec36cee905225af8676386c8d549a4',
      'tools/python_project_versions_index_xml_route.py' => '1edf825361e6f026aaa97d2e5aac20504976ac23fa4f9ce329260313c0e5fad8',
      'tools/python_project_news_index_xml_route.py' => 'f5b0bd8c9bc6e3df5c0de8c3abc83fbe48b19e7699649c6b4ca85f5654d8107c',
      'tools/python_news_detail_xml_route.py' => '668a8c8043b50b3d4f577cb52912227fe9d7a027a70476d8d3f5563f34d355f5',
      'tools/python_versions_route.py' => '029585a751deffcb7d0b7a512b909dc64f9fcf365414090f3e59da3ca83a080f',
    }.freeze
    EXTRA_GEM_SOURCE_SHA256 = {
      ['activerecord', '8.1.4.1', 'lib/active_record/relation/calculations.rb'] =>
        '22a86735dab34de643d12c589c8091861ff5a208d5d52c2257f66a3dbc59efab',
      ['activerecord', '8.1.4.1', 'lib/active_record/relation/query_methods.rb'] =>
        'e1fde97c90a36d1d262a84b033da6c9abb87e06aba74840e8e3e5fe922447c6b',
      ['activerecord', '8.1.4.1', 'lib/active_record/scoping/default.rb'] =>
        'f3ef75dde6646c9285199ca8c4c506d2f50cc65aba1c799ac5282c36a01eb135',
    }.freeze

    EXPECTED_CALLBACKS = [
      ['around', 'track_python_version_detail_xml_sql',
       [['AbstractController::Callbacks::ActionFilter',
         ['track_python_version_detail_xml_sql'], 'only', ['show']]], []],
      ['around', 'track_python_project_versions_index_xml_sql',
       [['AbstractController::Callbacks::ActionFilter',
         ['track_python_project_versions_index_xml_sql'], 'only', ['index']]], []],
      ['before', 'guard_python_project_versions_index_xml_builtins',
       [['AbstractController::Callbacks::ActionFilter',
         ['guard_python_project_versions_index_xml_builtins'], 'only', ['index']]], []],
      ['before', 'guard_wiki_extensions_emoticon', [], []],
      ['around', 'track_python_users_detail_sql', [], []],
      ['before', 'guard_python_users_detail_builtins', [], []],
      ['around', 'track_python_empty_search_sql', [], []],
      ['around', 'track_python_queries_index_sql', [], []],
      ['before', 'guard_python_queries_index_builtins', [], []],
      ['before', 'verify_authenticity_token', [], []],
      ['after', 'verify_same_origin_request', [], []],
      ['before', 'api_session', [], []],
      ['before', 'session_expiration', [], []],
      ['before', 'user_setup', [], []],
      ['before', 'check_if_login_required', [], []],
      ['before', 'set_localization', [], []],
      ['before', 'check_password_change', [], []],
      ['before', 'check_twofa_activation', [], []],
      ['after', 'record_project_usage', [], []],
      ['around', 'sudo_mode', [], []],
      ['before', 'find_model_object', [],
       [['AbstractController::Callbacks::ActionFilter', ['find_model_object'],
         'except', %w[close_completed create index new]]]],
      ['before', 'find_project_from_association', [],
       [['AbstractController::Callbacks::ActionFilter', ['find_project_from_association'],
         'except', %w[close_completed create index new]]]],
      ['before', 'find_project_by_project_id',
       [['AbstractController::Callbacks::ActionFilter', ['find_project_by_project_id'],
         'only', %w[close_completed create index new]]], []],
      ['before', 'authorize', [], []],
    ].freeze

    METHOD_PINS = [
      [User, :current, :singleton, 'app/models/user.rb', 911],
      [User, :anonymous, :singleton, 'app/models/user.rb', 917],
      [AnonymousUser, :logged?, :instance, 'app/models/anonymous_user.rb', 35],
      [AnonymousUser, :builtin_role, :instance, 'app/models/anonymous_user.rb', 48],
      [User, :admin?, :instance, 'app/models/user.rb', 762],
      [User, :oauth_scope, :instance, 'app/models/user.rb', 122],
      [User, :allowed_to?, :instance, 'app/models/user.rb', 785],
      [Role, :anonymous, :singleton, 'app/models/role.rb', 298],
      [Role, :find_or_create_system_role, :singleton, 'app/models/role.rb', 327],
      [Role, :allowed_to?, :instance, 'app/models/role.rb', 204],
      [ApplicationController, :authorize, :instance,
       'app/controllers/application_controller.rb', 484],
      [ApplicationHelper, :api_meta, :instance, 'app/helpers/application_helper.rb', 1903],
      [CustomFieldsHelper, :render_api_custom_values, :instance,
       'app/helpers/custom_fields_helper.rb', 191],
      [Version, :visible_custom_field_values, :instance, 'app/models/version.rb', 207],
      [Project, :shared_versions, :instance, 'app/models/project.rb', 556],
      [Setting, :rest_api_enabled?, :singleton, 'app/models/setting.rb', 353],
      [Setting, :login_required?, :singleton, 'app/models/setting.rb', 353],
    ].freeze

    RUNTIME_METHOD_PINS = [
      [Version, :id, :instance, 'ActiveRecord::AttributeMethods::PrimaryKey',
       'gem:activerecord/lib/active_record/attribute_methods/primary_key.rb', 18],
      [Version, :project, :instance, 'Version::GeneratedAssociationMethods',
       'gem:activerecord/lib/active_record/associations/builder/association.rb', 104],
      *[:project_id, :name, :description, :status, :effective_date, :sharing, :wiki_page_title, :created_on, :updated_on].map do |name|
        [Version, name, :instance, 'Version::GeneratedAttributeMethods',
         'gem:activemodel/lib/active_model/attribute_methods.rb', 273]
      end,
      [Project, :id, :instance, 'ActiveRecord::AttributeMethods::PrimaryKey',
       'gem:activerecord/lib/active_record/attribute_methods/primary_key.rb', 18],
      [Project, :enabled_modules, :instance, 'Project::GeneratedAssociationMethods',
       'gem:activerecord/lib/active_record/associations/builder/association.rb', 104],
      *[:identifier, :name, :status, :is_public?, :parent_id].map do |name|
        [Project, name, :instance, 'Project::GeneratedAttributeMethods',
         'gem:activemodel/lib/active_model/attribute_methods.rb', 273]
      end,
      [Project, :active?, :instance, 'Project', 'repo:app/models/project.rb', 407],
      [Project, :enabled_module, :instance, 'Project', 'repo:app/models/project.rb', 802],
      [ActiveRecord::Relation, :to_a, :instance, 'ActiveRecord::Relation',
       'gem:activerecord/lib/active_record/relation.rb', 347],
      [ActiveRecord::Relation, :pluck, :instance, 'ActiveRecord::Calculations',
       'gem:activerecord/lib/active_record/relation/calculations.rb', 295],
      [ActiveRecord::Relation, :exists?, :instance, 'ActiveRecord::FinderMethods',
       'gem:activerecord/lib/active_record/relation/finder_methods.rb', 357],
      [ActiveRecord::Relation, :where, :instance, 'ActiveRecord::QueryMethods',
       'gem:activerecord/lib/active_record/relation/query_methods.rb', 1061],
      [ActiveRecord::Relation, :order, :instance, 'ActiveRecord::QueryMethods',
       'gem:activerecord/lib/active_record/relation/query_methods.rb', 656],
      [ActiveRecord::Relation, :limit, :instance, 'ActiveRecord::QueryMethods',
       'gem:activerecord/lib/active_record/relation/query_methods.rb', 1239],
      [Version, :where, :singleton, 'ActiveRecord::Querying',
       'gem:activerecord/lib/active_record/querying.rb', 24],
      [Version, :limit, :singleton, 'ActiveRecord::Querying',
       'gem:activerecord/lib/active_record/querying.rb', 24],
      [Version, :unscoped, :singleton, 'ActiveRecord::Scoping::Default::ClassMethods',
       'gem:activerecord/lib/active_record/scoping/default.rb', 50],
      [ApplicationController, :find_project_by_project_id, :instance,
       'ApplicationController', 'repo:app/controllers/application_controller.rb', 514],
      [ApplicationController, :api_session, :instance,
       'ApplicationController', 'repo:app/controllers/application_controller.rb', 197],
      [ApplicationController, :user_setup, :instance,
       'ApplicationController', 'repo:app/controllers/application_controller.rb', 249],
      [ApplicationController, :check_if_login_required, :instance,
       'ApplicationController', 'repo:app/controllers/application_controller.rb', 371],
      [ApplicationController, :record_project_usage, :instance,
       'ApplicationController', 'repo:app/controllers/application_controller.rb', 635],
      ['VersionsController', :run_callbacks, :instance, 'ActiveSupport::Callbacks',
       'gem:activesupport/lib/active_support/callbacks.rb', 97],
      [Redmine::Views::Builders::Xml, :output, :instance,
       'Redmine::Views::Builders::Xml', 'repo:lib/redmine/views/builders/xml.rb', 31],
      [Redmine::Views::Builders::Xml, :initialize, :instance,
       'Redmine::Views::Builders::Xml', 'repo:lib/redmine/views/builders/xml.rb', 26],
      [Redmine::Views::Builders::Xml, :tag!, :instance,
       'Redmine::Views::Builders::Xml', 'repo:lib/redmine/views/builders/xml.rb', 36],
      [Redmine::Views::Builders::Xml, :array, :instance,
       'Redmine::Views::Builders::Xml', 'repo:lib/redmine/views/builders/xml.rb', 44],
      [Redmine::Views::Builders::Structure, :encode_value, :instance,
       'Redmine::Views::Builders::Structure', 'repo:lib/redmine/views/builders/structure.rb', 38],
      [Redmine::Views::ApiTemplateHandler, :call, :singleton,
       Redmine::Views::ApiTemplateHandler.singleton_class.to_s,
       'repo:lib/redmine/views/api_template_handler.rb', 23],
      [Builder::XmlBase, :_escape, :instance, 'Builder::XmlBase',
       'gem:builder/lib/builder/xmlbase.rb', 134],
      [Builder::XmlBase, :_escape_attribute, :instance, 'Builder::XmlBase',
       'gem:builder/lib/builder/xmlbase.rb', 157],
      [Builder::XmlBase, :tag!, :instance, 'Builder::XmlBase',
       'gem:builder/lib/builder/xmlbase.rb', 40],
      [Builder::XChar, :encode, :singleton, Builder::XChar.singleton_class.to_s,
       'gem:builder/lib/builder/xchar.rb', 152],
    ].freeze

    EXPECTED_PROCESS_CHAIN = [
      [ActiveRecord::Railties::ControllerRuntime, 'activerecord',
       'lib/active_record/railties/controller_runtime.rb'],
      [ActionController::ParamsWrapper, 'actionpack',
       'lib/action_controller/metal/params_wrapper.rb'],
      [ActionController::Instrumentation, 'actionpack',
       'lib/action_controller/metal/instrumentation.rb'],
      [ActionController::Rescue, 'actionpack',
       'lib/action_controller/metal/rescue.rb'],
      [AbstractController::Callbacks, 'actionpack',
       'lib/abstract_controller/callbacks.rb'],
      [ActionController::Rendering, 'actionpack',
       'lib/action_controller/metal/rendering.rb'],
      [AbstractController::Base, 'actionpack',
       'lib/abstract_controller/base.rb'],
    ].freeze

    def self.current?(controller)
      return false unless controller.instance_of?(VersionsController) &&
                          controller.action_name == 'index'
      return false unless SOURCE_SHA256.all? do |path, digest|
        Digest::SHA256.file(Rails.root.join(path)).hexdigest == digest
      end

      detail = Redmine::NewsDetailXmlOwnerGuard
      return false unless detail::GEM_SOURCE_SHA256.all? do |(name, version, path), digest|
        spec = Gem.loaded_specs[name]
        spec && spec.version.to_s == version &&
          Digest::SHA256.file(File.join(spec.full_gem_path, path)).hexdigest == digest
      end
      return false unless EXTRA_GEM_SOURCE_SHA256.all? do |(name, version, path), digest|
        spec = Gem.loaded_specs[name]
        spec && spec.version.to_s == version &&
          Digest::SHA256.file(File.join(spec.full_gem_path, path)).hexdigest == digest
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
      return false unless callbacks == EXPECTED_CALLBACKS && !Redmine::SudoMode.was_used?
      return false unless Redmine::PluginLoader.directories == [] &&
                          Redmine::Plugin.registered_plugins.empty?

      listeners = Redmine::Hook.listeners
      expected_hooks = [Redmine::Hook::ViewListener,
                        Redmine::PluginCompatibility::MegaCalendarIssueGuard::HeadHook]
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

      [User, AnonymousUser, Role, Principal, Version, Project, Setting,
       EnabledModule, Member, CustomField, CustomValue].each(&:define_attribute_methods)
      return false unless METHOD_PINS.all? do |klass, name, kind, source, line|
        method = kind == :singleton ? klass.method(name) : klass.instance_method(name)
        expected_owner = kind == :singleton ? klass.singleton_class : klass
        method.owner == expected_owner &&
          method.source_location == [Rails.root.join(source).to_s, line]
      end
      return false unless RUNTIME_METHOD_PINS.all? do |klass, name, kind, owner, source, line|
        actual_class = klass.is_a?(String) ? Object.const_get(klass) : klass
        method = kind == :singleton ? actual_class.method(name) : actual_class.instance_method(name)
        location = if source.start_with?('repo:')
                     Rails.root.join(source.delete_prefix('repo:')).to_s
                   else
                     gem_name, path = source.delete_prefix('gem:').split('/', 2)
                     File.join(Gem.loaded_specs.fetch(gem_name).full_gem_path, path)
                   end
        method.owner.to_s == owner && method.source_location == [location, line]
      end

      [:before, :after, :match?].each do |name|
        method = AbstractController::Callbacks::ActionFilter.instance_method(name)
        return false unless method.owner == AbstractController::Callbacks::ActionFilter &&
                            method.source_location&.first ==
                              File.join(Gem.loaded_specs.fetch('actionpack').full_gem_path,
                                        'lib/abstract_controller/callbacks.rb')
      end
      process_action = VersionsController.instance_method(:process_action)
      return false unless EXPECTED_PROCESS_CHAIN.all? do |owner, gem_name, path|
        valid = process_action && process_action.owner == owner &&
                process_action.source_location&.first ==
                  File.join(Gem.loaded_specs.fetch(gem_name).full_gem_path, path)
        process_action = process_action&.super_method
        valid
      end && process_action.nil?
      return false unless Role::BUILTIN_ANONYMOUS == 2 &&
                          Role.const_source_location(:BUILTIN_ANONYMOUS) ==
                            [Rails.root.join('app/models/role.rb').to_s, 38] &&
                          Principal::STATUS_ANONYMOUS == 0 &&
                          Principal.const_source_location(:STATUS_ANONYMOUS) ==
                            [Rails.root.join('app/models/principal.rb').to_s, 24]

      [:index, :python_project_versions_index_xml_candidate_request?,
       :guard_python_project_versions_index_xml_builtins,
       :track_python_project_versions_index_xml_sql,
       :python_project_versions_index_xml_preflight?,
       :python_project_versions_index_xml_digest,
       :python_project_versions_index_xml_text?].each do |name|
        method = VersionsController.instance_method(name)
        return false unless method.owner == VersionsController &&
                            method.source_location&.first ==
                              Rails.root.join('app/controllers/versions_controller.rb').to_s
      end

      sample = Redmine::Views::Builders::Xml.new(controller.request, controller.response)
      sample.array(:versions, :total_count => 1) do
        sample.version do
          sample.id(2)
          sample.project(:id => 1, :name => "A & <B> \" Q\nR\rS")
          sample.name('Hello & <world>')
          sample.description(nil)
          sample.status('open')
          sample.due_date('2024-02-01')
          sample.sharing('none')
          sample.wiki_page_title('')
          sample.created_on(Time.utc(2024, 1, 2, 3, 4, 5))
          sample.updated_on(Time.utc(2024, 1, 2, 3, 4, 6))
        end
      end
      sample.output ==
        '<?xml version="1.0" encoding="UTF-8"?>' \
        '<versions total_count="1" type="array"><version><id>2</id>' \
        '<project id="1" name="A &amp; &lt;B&gt; &quot; Q&#10;R&#13;S"/>' \
        '<name>Hello &amp; &lt;world&gt;</name><description/><status>open</status>' \
        '<due_date>2024-02-01</due_date><sharing>none</sharing>' \
        '<wiki_page_title></wiki_page_title>' \
        '<created_on>2024-01-02T03:04:05Z</created_on>' \
        '<updated_on>2024-01-02T03:04:06Z</updated_on></version></versions>'
    rescue NameError, IOError, SystemCallError, TypeError, ArgumentError
      false
    end
  end
end
