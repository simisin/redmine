# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'digest'
require 'redmine/tracker_xml_owner_guard'

module Redmine
  module ProjectsXmlOwnerGuard
    CONTROLLER_SHA256 = '3ced76a29bf3bf34c6c4727b2bdedfc4d4c638e4e73bd95386caf7503d2a2a5d'
    SOURCE_SHA256 = {
      'Gemfile' => 'f45431a67886d44f0c6aea6ede48109572755ed8461754dc8465dfa5438971c8', # gitleaks:allow -- public source SHA-256
      'app/controllers/application_controller.rb' => 'fac0335e0a8c9f9d282d11d23f89c7335ba4e9a87348c012ed33a3276996bbd7', # gitleaks:allow -- public source SHA-256
      'app/controllers/trackers_controller.rb' => '5b1ae4554903acb34f9945540622c64da3d5bfef91333ebad98ea91bc87e20b2', # gitleaks:allow -- public source SHA-256
      'app/helpers/application_helper.rb' => '46d0656476f8373d51f0fb5162a18790e7ae21fd8d9ce5b16fa14574e6a24947', # gitleaks:allow -- public source SHA-256
      'app/helpers/custom_fields_helper.rb' => '30d135fe40ed69d9a04373c2f40942b2db9537cdbd96fef65adc4d82ebe88a02', # gitleaks:allow -- public source SHA-256
      'app/helpers/projects_helper.rb' => '1941fa6b9c2673152e28557c4c0297bd72cb82c572b8b68420a168711706a184', # gitleaks:allow -- public source SHA-256
      'app/helpers/queries_helper.rb' => '7b9f975b8f4ce8fdc0cf3a143f34cae09ffb25d7d469a1c3026df452118151a7', # gitleaks:allow -- public source SHA-256
      'app/models/anonymous_user.rb' => '59ff50ff55861ffb4be7c55947050ae54aba30bdb8a23f7967f8d3e71af7c24d', # gitleaks:allow -- public source SHA-256
      'app/models/custom_field.rb' => '60aeb1375d67480aac3b94561aba2bb0148a89b9aacde4ac0305878909963052', # gitleaks:allow -- public source SHA-256
      'app/models/custom_value.rb' => 'd49cd3cce5a9311a12d075cacd3fef970f6efae0220996173126974470faeff0', # gitleaks:allow -- public source SHA-256
      'app/models/enabled_module.rb' => '44251488b8dff9c0ed134116a344c14dfdfd0f142c5c67d84646743549365092', # gitleaks:allow -- public source SHA-256
      'app/models/group.rb' => '385334d51239e2c52a505ebf0a9298ca3273e3fdd81f48d23f2f5dbe2bff70ba', # gitleaks:allow -- public source SHA-256
      'app/models/group_anonymous.rb' => '6c92380eacb24fb386df5b36997ee2f45b44fffba773b0ea3f7c1d976d117e7f', # gitleaks:allow -- public source SHA-256
      'app/models/group_builtin.rb' => 'fc0948d67fd71bc24b44801c31b470c606c5d841bb0808b903ed5eb37d44edc1', # gitleaks:allow -- public source SHA-256
      'app/models/group_non_member.rb' => '51ad3ba8b55a36c6095db9293f706009df023a59397116e85bd16e25422a062a', # gitleaks:allow -- public source SHA-256
      'app/models/issue_status.rb' => '14990adb7b02b091117f3121f5948092bf95ebb625101da2fbe7e1ede1f9ec08', # gitleaks:allow -- public source SHA-256
      'app/models/member.rb' => '5b4edfd648b05d9e9ac3b106119dbc91bd88998b648cc0ebf10a82f974722452', # gitleaks:allow -- public source SHA-256
      'app/models/member_role.rb' => '6b64da7b42b676a040602590e28bcaf238f6784d656b7be722a6c05a65c990a6', # gitleaks:allow -- public source SHA-256
      'app/models/principal.rb' => '10ac0cae5e0240e949eb075f762fec811944cf806c18a669feb18cb47645ba1f', # gitleaks:allow -- public source SHA-256
      'app/models/project.rb' => '0a75d07b23a91abe8b32ef12c0cd2e02be62b5b1defb150e383161913120441d', # gitleaks:allow -- public source SHA-256
      'app/models/project_admin_query.rb' => '70545ca6a4dd012a3dd1a66ca4a8412298e416c62864d963dd393f1b77b73725', # gitleaks:allow -- public source SHA-256
      'app/models/project_custom_field.rb' => '795ea01685070f6986d84d975b23a026a1ddec8f408717c5dc3766d4c792367b', # gitleaks:allow -- public source SHA-256
      'app/models/project_query.rb' => '084ffa6373e9af4a3639ac6e4263212cedb6d8be5c0dfdad73d90485f38f25c2', # gitleaks:allow -- public source SHA-256
      'app/models/query.rb' => 'bba4df3816545de860d925aaf7b171797f6db64656807a8ec07d98888ad0b41a', # gitleaks:allow -- public source SHA-256
      'app/models/role.rb' => '2318e1f369678c93da97794fd71cfc4caf6ff17931806603d87b0da51b4510cb', # gitleaks:allow -- public source SHA-256
      'app/models/setting.rb' => 'e63d0bd1c8a9f7631018d52219583e340435c5689494a901d9f16c4ad13e04f2', # gitleaks:allow -- public source SHA-256
      'app/models/tracker.rb' => '9fa3fcab4a71af532914f65af964a98d5129b85e703bc4730354db86ee6e104f', # gitleaks:allow -- public source SHA-256
      'app/models/user.rb' => '5d5d7c2a8d25421392107007c4daca50f88ff43c6b2d824aef60096f7c70cef1', # gitleaks:allow -- public source SHA-256
      'app/views/projects/index.api.rsb' => '4f1acc81383ad690a5ceb1ef79814537e93523afed77ad9c83454280a0966379', # gitleaks:allow -- public source SHA-256
      'app/views/trackers/index.api.rsb' => '02fdb4f0f890d19b8ad64113fdda06884d4f8158b5e5b0fba8e2d5f28d254fbc', # gitleaks:allow -- public source SHA-256
      'config/application.rb' => '6cdc7384c24f20230c56fd9333fb0b632dffda279939a788c8fb24cc0e403288', # gitleaks:allow -- public source SHA-256
      'config/initializers/30-redmine.rb' => '582e77116b221708857c7af34db93fe097c46ba6d1cafa7030d2b64ef190d40d', # gitleaks:allow -- public source SHA-256
      'config/routes.rb' => '345f9869e4307b5766cd63e8c71b2b2c7f2c317ba04e9c81e557432478a85709', # gitleaks:allow -- public source SHA-256
      'config/settings.yml' => '3dcd873378ca5eef3aa83129465c5e3683d05d57b0c26ecfcc442dd814e970f3', # gitleaks:allow -- public source SHA-256
      'lib/redmine/access_control.rb' => 'e78f72d6ae388a056d2820ee6e87519748099894d319f6248193a061f6a3a531', # gitleaks:allow -- public source SHA-256
      'lib/plugins/acts_as_customizable/init.rb' => '7d8489161d97917c189e10eda0b3cf9ab2984192165fde171fdd83f1f60a32f4', # gitleaks:allow -- public source SHA-256
      'lib/plugins/acts_as_customizable/lib/acts_as_customizable.rb' => 'ccf990a00649e91a45943af9dd6a4676b10c50fcfe7bdeace9b61bbea42fed41', # gitleaks:allow -- public source SHA-256
      'lib/redmine/git_host/body_gate.rb' => 'fe3a549c66ab64574175869a62404bf57c9c5671f8f84e11968072a1fac8b243', # gitleaks:allow -- public source SHA-256
      'lib/redmine/git_host/trusted_ingress.rb' => '03238aa7f64a6d29ca22f3f8a821f2e39198e23e64b2dd5be952ca7cfb3a9e64', # gitleaks:allow -- public source SHA-256
      'lib/redmine/plugin.rb' => '72445250fc4dd92761d783d815047755192a5c99f2602628caaed666d204fee4', # gitleaks:allow -- public source SHA-256
      'lib/redmine/plugin_loader.rb' => '2985dd12a247836c7f33fe486441cf6716f0cf07c0d8f2c7d993ef2d25699ac2', # gitleaks:allow -- public source SHA-256
      'lib/redmine/sudo_mode.rb' => '67b387c23c01b5f9b38eb34a797c66334c4a068bd3c595a34bb4ad0da83a2b21', # gitleaks:allow -- public source SHA-256
      'lib/redmine/tracker_xml_owner_guard.rb' => 'aa4e434f38b5ddd605e97d34611150c4f0ec53c25a31f7dc49ea18c419c73169', # gitleaks:allow -- public source SHA-256
      'lib/redmine/views/api_template_handler.rb' => '845549c27cf86acc68f0b8bdde7282e7a68a1e11fcb6baa77e21b506c213fbbc', # gitleaks:allow -- public source SHA-256
      'lib/redmine/views/builders.rb' => '7df3dd257f0c5ecdb2af6edcd14e9dff56945bb4e84bc8a1edb266786d53fe97', # gitleaks:allow -- public source SHA-256
      'lib/redmine/views/builders/structure.rb' => '33fd36e7993d53b0adff93b1c65790befeb625bfbe372a79adb75499bb88981b', # gitleaks:allow -- public source SHA-256
      'lib/redmine/views/builders/xml.rb' => 'a8d09c813a45635fe6730f96f2884107ba14a1c10d07beee4baae70368463273', # gitleaks:allow -- public source SHA-256
    }.freeze
    ACTIVERECORD_VERSION = '8.1.4.1'
    ACTIVERECORD_SOURCE_SHA256 = {
      'lib/active_record/relation.rb' => '27d13a660dc156078b3307294151dcd7b1065518ac2a06fb7e424cc31983e750', # gitleaks:allow -- public source SHA-256
      'lib/active_record/scoping/named.rb' => '51e212ad2df59ce030e1e7611d01d349e13fe2c367b0b2c9dea518009a9471b2', # gitleaks:allow -- public source SHA-256
    }.freeze
    ACTIVESUPPORT_VERSION = '8.1.4.1'
    ACTIVESUPPORT_SOURCE_SHA256 = {
      'lib/active_support/core_ext/string/inflections.rb' => 'a268ec6e21c007b775f1cc9c9a28d219e3ea3987e84963c791038b9bbe3dd283', # gitleaks:allow -- public source SHA-256
      'lib/active_support/inflector/methods.rb' => '5d18bda3d601d773b1e281f4fd8f3b9f158b2eb52783efc7024b2afb82b2f3c6', # gitleaks:allow -- public source SHA-256
    }.freeze
    EXPECTED_CALLBACKS = [
      [:before, :guard_python_project_detail_xml_builtins],
      [:around, :track_python_project_detail_xml_sql],
      [:around, :track_python_projects_xml_sql],
      [:before, :guard_python_projects_xml_builtins],
      [:around, :track_python_projects_index_sql],
      [:before, :guard_python_projects_index_builtins],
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
      [:before, :find_project],
      [:before, :authorize],
      [:before, :authorize_global],
      [:before, :require_admin]
    ].freeze

    def self.selected_project_custom_fields_current?(project)
      return false unless project.instance_of?(Project)

      [:visible_custom_field_values, :custom_field_values, :available_custom_fields].all? do |name|
        actual = project.method(name)
        expected = Project.instance_method(name)
        actual.owner == expected.owner && actual.source_location == expected.source_location
      end
    rescue NameError, TypeError
      false
    end

    def self.current?(controller)
      controller_file = Rails.root.join('app/controllers/projects_controller.rb').to_s
      return false unless Digest::SHA256.file(controller_file).hexdigest == CONTROLLER_SHA256
      return false unless SOURCE_SHA256.all? do |file, digest|
        Digest::SHA256.file(Rails.root.join(file)).hexdigest == digest
      end
      return false unless Redmine::TrackerXmlOwnerGuard.current?(TrackersController.new)

      active_record = Gem.loaded_specs['activerecord']
      active_support = Gem.loaded_specs['activesupport']
      return false unless active_record&.version.to_s == ACTIVERECORD_VERSION &&
                          active_support&.version.to_s == ACTIVESUPPORT_VERSION
      return false unless ACTIVERECORD_SOURCE_SHA256.all? do |file, digest|
        Digest::SHA256.file(File.join(active_record.full_gem_path, file)).hexdigest == digest
      end
      return false unless ACTIVESUPPORT_SOURCE_SHA256.all? do |file, digest|
        Digest::SHA256.file(File.join(active_support.full_gem_path, file)).hexdigest == digest
      end

      sources = {
        :controller => Rails.root.join('app/controllers/projects_controller.rb').to_s,
        :application => Rails.root.join('app/controllers/application_controller.rb').to_s,
        :application_helper => Rails.root.join('app/helpers/application_helper.rb').to_s,
        :queries_helper => Rails.root.join('app/helpers/queries_helper.rb').to_s,
        :projects_helper => Rails.root.join('app/helpers/projects_helper.rb').to_s,
        :custom_fields_helper => Rails.root.join('app/helpers/custom_fields_helper.rb').to_s,
        :project_query => Rails.root.join('app/models/project_query.rb').to_s,
        :query => Rails.root.join('app/models/query.rb').to_s,
        :project => Rails.root.join('app/models/project.rb').to_s,
        :anonymous => Rails.root.join('app/models/anonymous_user.rb').to_s,
        :user => Rails.root.join('app/models/user.rb').to_s,
        :role => Rails.root.join('app/models/role.rb').to_s,
        :group => Rails.root.join('app/models/group.rb').to_s,
        :group_builtin => Rails.root.join('app/models/group_builtin.rb').to_s,
        :access_control => Rails.root.join('lib/redmine/access_control.rb').to_s,
        :named_scope => File.join(active_record.full_gem_path, 'lib/active_record/scoping/named.rb'),
        :relation => File.join(active_record.full_gem_path, 'lib/active_record/relation.rb'),
        :inflections => File.join(active_support.full_gem_path, 'lib/active_support/core_ext/string/inflections.rb'),
        :inflector => File.join(active_support.full_gem_path, 'lib/active_support/inflector/methods.rb')
      }
      singleton_methods = [
        [Project.method(:visible), Project.singleton_class, sources[:named_scope]],
        [Project.method(:visible_condition), Project.singleton_class, sources[:project]],
        [Project.method(:allowed_to_condition), Project.singleton_class, sources[:project]],
        [Project.method(:load_last_activity_date), Project.singleton_class, sources[:project]],
        [Group.method(:anonymous), Group.singleton_class, sources[:group]],
        [GroupBuiltin.method(:load_instance), GroupBuiltin.singleton_class, sources[:group_builtin]],
        [GroupAnonymous.method(:load_instance), GroupBuiltin.singleton_class, sources[:group_builtin]],
        [Redmine::AccessControl.method(:permission), Redmine::AccessControl.singleton_class, sources[:access_control]],
        [ActiveSupport::Inflector.method(:underscore), ActiveSupport::Inflector, sources[:inflector]],
      ]
      return false unless singleton_methods.all? do |method, owner, file|
        method.owner == owner && method.source_location&.first == file
      end

      methods = [
        [ProjectsController, :index, sources[:controller]],
        [ProjectsController, :retrieve_default_query, sources[:controller]],
        [ProjectsController, :retrieve_project_query, sources[:controller]],
        [ProjectsController, :project_scope, sources[:controller]],
        [ProjectsController, :projects_xml_marked?, sources[:controller]],
        [ProjectsController, :track_python_projects_xml_sql, sources[:controller]],
        [ProjectsController, :guard_python_projects_xml_builtins, sources[:controller]],
        [ProjectsController, :python_projects_xml_preflight?, sources[:controller]],
        [ProjectsController, :python_projects_index_preflight?, sources[:controller]],
        [QueriesHelper, :retrieve_query, sources[:queries_helper]],
        [ProjectQuery, :initialize, sources[:project_query]],
        [ProjectQuery, :default_columns_names, sources[:project_query]],
        [ProjectQuery, :result_count, sources[:project_query]],
        [ProjectQuery, :results_scope, sources[:project_query]],
        [ProjectQuery, :base_scope, sources[:project_query]],
        [Query, :build_from_params, sources[:query]],
        [Query, :statement, sources[:query]],
        [Query, :columns, sources[:query]],
        [Query, :has_default_columns?, sources[:query]],
        [Query, :has_custom_field_column?, sources[:query]],
        [Query, :has_column?, sources[:query]],
        [Query, :sort_clause, sources[:query]],
        [Query, :group_by_sort_order, sources[:query]],
        [Query, :joins_for_order_statement, sources[:query]],
        [AnonymousUser, :builtin_role, sources[:anonymous]],
        [User, :project_ids_by_role, sources[:user]],
        [User, :admin?, sources[:user]],
        [Role, :allowed_to?, sources[:role]],
        [Role, :anonymous?, sources[:role]],
        [Project, :visible_custom_field_values, sources[:project]],
        [ApplicationController, :api_offset_and_limit, sources[:application]],
        [ApplicationController, :user_setup, sources[:application]],
        [ApplicationController, :api_session, sources[:application]],
        [ApplicationController, :check_if_login_required, sources[:application]],
        [ApplicationController, :record_project_usage, sources[:application]],
        [ApplicationHelper, :api_meta, sources[:application_helper]],
        [CustomFieldsHelper, :render_api_custom_values, sources[:custom_fields_helper]],
        [ProjectsHelper, :render_api_includes, sources[:projects_helper]],
        [String, :underscore, sources[:inflections]],
        [ActiveRecord::Relation, :_exec_scope, sources[:relation]],
        [ActiveRecord::Scoping::Named::ClassMethods, :scope, sources[:named_scope]],
      ]
      return false unless methods.all? do |klass, name, file|
        method = klass.instance_method(name)
        method.owner == klass && method.source_location&.first == file
      end

      customizable = Rails.root.join('lib/plugins/acts_as_customizable/lib/acts_as_customizable.rb').to_s
      return false unless [:custom_field_values, :available_custom_fields].all? do |name|
        method = Project.instance_method(name)
        method.owner == Redmine::Acts::Customizable::InstanceMethods &&
          method.source_location&.first == customizable
      end

      expected_meta = {:total_count => 1, :offset => 0, :limit => 25}
      return false unless controller.view_context.api_meta(expected_meta) == expected_meta

      empty = Redmine::Views::Builders::Xml.new(controller.request, controller.response)
      empty.array(:projects, :total_count => 0, :offset => 0, :limit => 25) {nil}
      return false unless empty.output ==
                          '<?xml version="1.0" encoding="UTF-8"?>' \
                          '<projects total_count="0" offset="0" limit="25" type="array"></projects>'

      sample = Redmine::Views::Builders::Xml.new(controller.request, controller.response)
      sample.array(:projects, :total_count => 1, :offset => 0, :limit => 25) do
        sample.project do
          sample.id(101)
          sample.name('日本語 & <Project> "quoted" Ω')
          sample.identifier('alpha')
          sample.description(nil)
          sample.homepage('')
          sample.status(1)
          sample.is_public(true)
          sample.inherit_members(false)
          sample.created_on(Time.utc(2024, 1, 2, 3, 4, 5))
          sample.updated_on(nil)
        end
      end
      return false unless sample.output ==
                          '<?xml version="1.0" encoding="UTF-8"?>' \
                          '<projects total_count="1" offset="0" limit="25" type="array">' \
                          '<project><id>101</id><name>日本語 &amp; &lt;Project&gt; "quoted" Ω</name>' \
                          '<identifier>alpha</identifier><description/><homepage></homepage>' \
                          '<status>1</status><is_public>true</is_public><inherit_members>false</inherit_members>' \
                          '<created_on>2024-01-02T03:04:05Z</created_on><updated_on/></project></projects>'

      callbacks = controller.class._process_action_callbacks.map {|callback| [callback.kind, callback.filter]}
      sudo = callbacks.last
      callbacks[0...-1] == EXPECTED_CALLBACKS &&
        sudo.first == :before &&
        sudo.last.instance_of?(Redmine::SudoMode::Controller::SudoRequestFilter) &&
        sudo.last.parameters == [] && sudo.last.request_methods == [] &&
        !Redmine::SudoMode.was_used?
    rescue NameError, IOError, SystemCallError, TypeError
      false
    end
  end
end
