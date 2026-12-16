# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'digest'
require 'redmine/tracker_xml_owner_guard'

module Redmine
  module QueriesIndexXmlOwnerGuard
    CONTROLLER_SHA256 = '7cc9bc923b196280d908b5d1e6f231d0caf6d8ce18b984b3ed3a89e9af545c3f'
    SOURCE_SHA256 = {
      'app/controllers/application_controller.rb' => 'fac0335e0a8c9f9d282d11d23f89c7335ba4e9a87348c012ed33a3276996bbd7',
      'app/helpers/application_helper.rb' => '46d0656476f8373d51f0fb5162a18790e7ae21fd8d9ce5b16fa14574e6a24947',
      'app/models/anonymous_user.rb' => '59ff50ff55861ffb4be7c55947050ae54aba30bdb8a23f7967f8d3e71af7c24d',
      'app/models/enabled_module.rb' => '44251488b8dff9c0ed134116a344c14dfdfd0f142c5c67d84646743549365092',
      'app/models/group.rb' => '385334d51239e2c52a505ebf0a9298ca3273e3fdd81f48d23f2f5dbe2bff70ba',
      'app/models/group_anonymous.rb' => '6c92380eacb24fb386df5b36997ee2f45b44fffba773b0ea3f7c1d976d117e7f',
      'app/models/group_builtin.rb' => 'fc0948d67fd71bc24b44801c31b470c606c5d841bb0808b903ed5eb37d44edc1',
      'app/models/issue_query.rb' => 'dfe95265424d7a30fdae6ed36444358029107f5d75dba9868b0ae0ccaeca9112',
      'app/models/member.rb' => '5b4edfd648b05d9e9ac3b106119dbc91bd88998b648cc0ebf10a82f974722452',
      'app/models/member_role.rb' => '6b64da7b42b676a040602590e28bcaf238f6784d656b7be722a6c05a65c990a6',
      'app/models/principal.rb' => '10ac0cae5e0240e949eb075f762fec811944cf806c18a669feb18cb47645ba1f',
      'app/models/project.rb' => '0a75d07b23a91abe8b32ef12c0cd2e02be62b5b1defb150e383161913120441d',
      'app/models/query.rb' => 'bba4df3816545de860d925aaf7b171797f6db64656807a8ec07d98888ad0b41a',
      'app/models/role.rb' => '2318e1f369678c93da97794fd71cfc4caf6ff17931806603d87b0da51b4510cb',
      'app/models/setting.rb' => 'e63d0bd1c8a9f7631018d52219583e340435c5689494a901d9f16c4ad13e04f2',
      'app/models/user.rb' => '5d5d7c2a8d25421392107007c4daca50f88ff43c6b2d824aef60096f7c70cef1',
      'app/views/queries/index.api.rsb' => 'e45eda6f40466da22862e53d9db7ed9beeae50b7f7691f89f280695973e78ef0',
      'config/application.rb' => '6cdc7384c24f20230c56fd9333fb0b632dffda279939a788c8fb24cc0e403288',
      'config/routes.rb' => '345f9869e4307b5766cd63e8c71b2b2c7f2c317ba04e9c81e557432478a85709',
      'lib/redmine/access_control.rb' => 'e78f72d6ae388a056d2820ee6e87519748099894d319f6248193a061f6a3a531',
      'lib/redmine/git_host/body_gate.rb' => 'fe3a549c66ab64574175869a62404bf57c9c5671f8f84e11968072a1fac8b243',
      'lib/redmine/git_host/trusted_ingress.rb' => '03238aa7f64a6d29ca22f3f8a821f2e39198e23e64b2dd5be952ca7cfb3a9e64',
      'lib/redmine/issue_status_xml_owner_guard.rb' => '7e0a6340b5256c084de1061db93b20bd94cdfe2313922d087bf864cd5b34583c',
      'lib/redmine/plugin.rb' => '72445250fc4dd92761d783d815047755192a5c99f2602628caaed666d204fee4',
      'lib/redmine/plugin_loader.rb' => '2985dd12a247836c7f33fe486441cf6716f0cf07c0d8f2c7d993ef2d25699ac2',
      'lib/redmine/roles_xml_owner_guard.rb' => 'f75012443c2bb49f909e224d770babe1a3c5a8a57fa65bfb47cf160298ae5aa0',
      'lib/redmine/subclass_factory.rb' => 'c1d4679e772d1932cb6d8f7ad1ca4012d3ba351be08c298ddd9341a49ee562f6',
      'lib/redmine/tracker_xml_owner_guard.rb' => 'ccb22f5f9695369cd8b1ff178d0b94e06dadb56f5081e77954440a43618bf664',
      'lib/redmine/views/builders.rb' => '7df3dd257f0c5ecdb2af6edcd14e9dff56945bb4e84bc8a1edb266786d53fe97',
      'lib/redmine/views/builders/structure.rb' => '33fd36e7993d53b0adff93b1c65790befeb625bfbe372a79adb75499bb88981b',
      'lib/redmine/views/builders/xml.rb' => 'a8d09c813a45635fe6730f96f2884107ba14a1c10d07beee4baae70368463273',
    }.freeze
    ACTIVESUPPORT_VERSION = '8.1.4.1'
    ACTIVESUPPORT_SOURCE_SHA256 = {
      'core_ext/string/inflections.rb' => 'a268ec6e21c007b775f1cc9c9a28d219e3ea3987e84963c791038b9bbe3dd283',
      'inflector/methods.rb' => '5d18bda3d601d773b1e281f4fd8f3b9f158b2eb52783efc7024b2afb82b2f3c6',
      'descendants_tracker.rb' => '01140b49b2009155007059edcf7f9e5a96fdd15a5d205d6ecb988d58855b6ca5'
    }.freeze
    EXPECTED_CALLBACKS = [
      [:around, :track_python_queries_xml_sql],
      [:before, :guard_python_queries_xml_builtins],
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
      [:before, :find_query],
      [:before, :find_optional_project]
    ].freeze

    def self.current?(controller)
      controller_file = Rails.root.join('app/controllers/queries_controller.rb').to_s
      return false unless Digest::SHA256.file(controller_file).hexdigest == CONTROLLER_SHA256
      return false unless SOURCE_SHA256.all? do |file, digest|
        Digest::SHA256.file(Rails.root.join(file)).hexdigest == digest
      end
      return false unless Redmine::TrackerXmlOwnerGuard.current?(TrackersController.new)

      active_support = Gem.loaded_specs['activesupport']
      return false unless active_support&.version.to_s == ACTIVESUPPORT_VERSION

      active_support_root = File.join(active_support.full_gem_path, 'lib/active_support')
      return false unless ACTIVESUPPORT_SOURCE_SHA256.all? do |file, digest|
        Digest::SHA256.file(File.join(active_support_root, file)).hexdigest == digest
      end

      sources = {
        :query => Rails.root.join('app/models/query.rb').to_s,
        :project => Rails.root.join('app/models/project.rb').to_s,
        :user => Rails.root.join('app/models/user.rb').to_s,
        :anonymous_user => Rails.root.join('app/models/anonymous_user.rb').to_s,
        :role => Rails.root.join('app/models/role.rb').to_s,
        :group => Rails.root.join('app/models/group.rb').to_s,
        :group_builtin => Rails.root.join('app/models/group_builtin.rb').to_s,
        :subclass_factory => Rails.root.join('lib/redmine/subclass_factory.rb').to_s,
        :access_control => Rails.root.join('lib/redmine/access_control.rb').to_s,
        :application => Rails.root.join('app/controllers/application_controller.rb').to_s,
        :application_helper => Rails.root.join('app/helpers/application_helper.rb').to_s,
        :string_inflections => File.join(active_support_root, 'core_ext/string/inflections.rb'),
        :inflector_methods => File.join(active_support_root, 'inflector/methods.rb'),
        :descendants_tracker => File.join(active_support_root, 'descendants_tracker.rb')
      }
      singleton_methods = [
        [Query.method(:visible), Query.singleton_class, sources[:query]],
        [IssueQuery.method(:visible), Query.singleton_class, sources[:query]],
        [Query.method(:get_subclass), Redmine::SubclassFactory::ClassMethods, sources[:subclass_factory]],
        [Query.method(:descendants), ActiveSupport::DescendantsTracker, sources[:descendants_tracker]],
        [Project.method(:allowed_to_condition), Project.singleton_class, sources[:project]],
        [Group.method(:anonymous), Group.singleton_class, sources[:group]],
        [GroupBuiltin.method(:load_instance), GroupBuiltin.singleton_class, sources[:group_builtin]],
        [GroupAnonymous.method(:load_instance), GroupBuiltin.singleton_class, sources[:group_builtin]],
        [ActiveSupport::Inflector.method(:classify), ActiveSupport::Inflector, sources[:inflector_methods]],
        [ActiveSupport::Inflector.method(:constantize), ActiveSupport::Inflector, sources[:inflector_methods]],
        [Redmine::AccessControl.method(:permission), Redmine::AccessControl.singleton_class,
         sources[:access_control]]
      ]
      return false unless singleton_methods.all? do |method, owner, file|
        method.owner == owner && method.source_location&.first == file
      end

      methods = [
        [QueriesController, :index, controller_file],
        [QueriesController, :query_class, controller_file],
        [AnonymousUser, :builtin_role, sources[:anonymous_user]],
        [User, :project_ids_by_role, sources[:user]],
        [User, :admin?, sources[:user]],
        [Role, :allowed_to?, sources[:role]],
        [Role, :anonymous?, sources[:role]],
        [ApplicationController, :api_offset_and_limit, sources[:application]],
        [ApplicationHelper, :api_meta, sources[:application_helper]],
        [String, :classify, sources[:string_inflections]],
        [String, :constantize, sources[:string_inflections]],
        [QueriesController, :queries_xml_marked?, controller_file],
        [QueriesController, :track_python_queries_xml_sql, controller_file],
        [QueriesController, :guard_python_queries_xml_builtins, controller_file],
        [QueriesController, :python_queries_xml_preflight?, controller_file],
        [QueriesController, :python_queries_index_preflight?, controller_file],
        [Query, :is_public?, sources[:query]],
        [ApplicationController, :user_setup, sources[:application]],
        [ApplicationController, :api_session, sources[:application]],
        [ApplicationController, :check_if_login_required, sources[:application]],
        [ApplicationController, :record_project_usage, sources[:application]]
      ]
      return false unless methods.all? do |klass, name, file|
        method = klass.instance_method(name)
        method.owner == klass && method.source_location&.first == file
      end

      return false unless Query.get_subclass('IssueQuery') == IssueQuery &&
                          Query.descendants.include?(IssueQuery) &&
                          controller.send(:query_class) == IssueQuery

      expected_meta = {:total_count => 1, :offset => 0, :limit => 25}
      return false unless controller.view_context.api_meta(expected_meta) == expected_meta

      empty = Redmine::Views::Builders::Xml.new(controller.request, controller.response)
      empty.array(:queries, :total_count => 0, :offset => 0, :limit => 25) {nil}
      return false unless empty.output ==
                          '<?xml version="1.0" encoding="UTF-8"?>' \
                          '<queries total_count="0" offset="0" limit="25" type="array"></queries>'

      sample = Redmine::Views::Builders::Xml.new(controller.request, controller.response)
      sample.array(:queries, :total_count => 1, :offset => 0, :limit => 25) do
        sample.query do
          sample.id(101)
          sample.name('A & <Z> " Ω')
          sample.is_public(true)
          sample.project_id(nil)
        end
      end
      return false unless sample.output ==
                          '<?xml version="1.0" encoding="UTF-8"?>' \
                          '<queries total_count="1" offset="0" limit="25" type="array">' \
                          '<query><id>101</id><name>A &amp; &lt;Z&gt; " Ω</name>' \
                          '<is_public>true</is_public><project_id/></query></queries>'

      callbacks = controller.class._process_action_callbacks.map {|callback| [callback.kind, callback.filter]}
      callbacks == EXPECTED_CALLBACKS && !Redmine::SudoMode.was_used?
    rescue NameError, IOError, SystemCallError, TypeError
      false
    end
  end
end
