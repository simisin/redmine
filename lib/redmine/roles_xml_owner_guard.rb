# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'digest'
require 'redmine/tracker_xml_owner_guard'

module Redmine
  module RolesXmlOwnerGuard
    CONTROLLER_SHA256 = '2949f6948bb9ab64bc057e6a142f1933ba610dea288e8b209a07563dc6cfd059'
    ACTIVERECORD_NAMED_SHA256 = '51e212ad2df59ce030e1e7611d01d349e13fe2c367b0b2c9dea518009a9471b2'
    SOURCE_SHA256 = {
      'lib/redmine/issue_status_json_owner_guard.rb' => '05dfb387a0c6ab38c33c2add32b8b06093860899db329240994508de1feddda5',
      'app/controllers/application_controller.rb' => 'fac0335e0a8c9f9d282d11d23f89c7335ba4e9a87348c012ed33a3276996bbd7',
      'app/models/role.rb' => '2318e1f369678c93da97794fd71cfc4caf6ff17931806603d87b0da51b4510cb',
      'app/models/anonymous_user.rb' => '59ff50ff55861ffb4be7c55947050ae54aba30bdb8a23f7967f8d3e71af7c24d',
      'app/models/user.rb' => '5d5d7c2a8d25421392107007c4daca50f88ff43c6b2d824aef60096f7c70cef1',
      'app/models/setting.rb' => 'e63d0bd1c8a9f7631018d52219583e340435c5689494a901d9f16c4ad13e04f2',
      'app/views/roles/index.api.rsb' => '98d9e625a55795aec7d51e5e234658f6a0964c115c1dfb947f77f08a90a122d7', # gitleaks:allow -- public source SHA-256
      'config/routes.rb' => '345f9869e4307b5766cd63e8c71b2b2c7f2c317ba04e9c81e557432478a85709',
      'lib/redmine/plugin_loader.rb' => '2985dd12a247836c7f33fe486441cf6716f0cf07c0d8f2c7d993ef2d25699ac2',
      'lib/redmine/plugin.rb' => '72445250fc4dd92761d783d815047755192a5c99f2602628caaed666d204fee4',
      'lib/redmine/tracker_xml_owner_guard.rb' => '1855e77d20e6fdc75d3797a5d607bdad6a8f6f8e32a0a682ad18635f1acf7200'
    }.freeze
    EXPECTED_CALLBACKS = [
      [:around, :track_python_role_detail_xml_sql],
      [:around, :track_python_roles_xml_sql],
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
      [:before, :require_admin],
      [:before, :require_admin_or_api_request],
      [:before, :find_role]
    ].freeze

    def self.current?(controller)
      controller_file = Rails.root.join('app/controllers/roles_controller.rb').to_s
      return false unless Digest::SHA256.file(controller_file).hexdigest == CONTROLLER_SHA256
      return false unless SOURCE_SHA256.all? do |file, digest|
        Digest::SHA256.file(Rails.root.join(file)).hexdigest == digest
      end
      return false unless Redmine::TrackerXmlOwnerGuard.current?(TrackersController.new)

      active_record = Gem.loaded_specs['activerecord']
      return false unless active_record&.version.to_s == '8.1.4.1'

      named_scope_file = File.join(active_record.full_gem_path, 'lib/active_record/scoping/named.rb')
      return false unless Digest::SHA256.file(named_scope_file).hexdigest == ACTIVERECORD_NAMED_SHA256

      givable = Role.method(:givable)
      return false unless givable.owner == Role.singleton_class &&
                          givable.source_location&.first == named_scope_file &&
                          Role.default_scopes.empty? &&
                          Role.givable.to_sql ==
                            'SELECT "roles".* FROM "roles" WHERE "roles"."builtin" = 0 ' \
                            'ORDER BY "roles"."position" ASC'

      methods = [
        [RolesController, :index, RolesController, controller_file],
        [RolesController, :python_roles_xml_preflight?, RolesController, controller_file],
        [RolesController, :track_python_roles_xml_sql, RolesController, controller_file],
        [RolesController, :python_roles_preflight?, RolesController, controller_file],
        [RolesController, :python_role_detail_preflight?, RolesController, controller_file],
        [Role, :name, Role, Rails.root.join('app/models/role.rb').to_s],
        [ApplicationController, :find_current_user, ApplicationController, Rails.root.join('app/controllers/application_controller.rb').to_s],
        [ApplicationController, :user_setup, ApplicationController, Rails.root.join('app/controllers/application_controller.rb').to_s],
        [ApplicationController, :api_session, ApplicationController, Rails.root.join('app/controllers/application_controller.rb').to_s],
        [ApplicationController, :check_if_login_required, ApplicationController, Rails.root.join('app/controllers/application_controller.rb').to_s],
        [ApplicationController, :require_admin_or_api_request, ApplicationController, Rails.root.join('app/controllers/application_controller.rb').to_s],
        [ApplicationController, :record_project_usage, ApplicationController, Rails.root.join('app/controllers/application_controller.rb').to_s]
      ]
      return false unless methods.all? do |klass, name, owner, file|
        method = klass.instance_method(name)
        method.owner == owner && method.source_location&.first == file
      end

      empty = Redmine::Views::Builders::Xml.new(controller.request, controller.response)
      empty.array(:roles) {nil}
      return false unless empty.output ==
                          '<?xml version="1.0" encoding="UTF-8"?><roles type="array"></roles>'

      sample = Redmine::Views::Builders::Xml.new(controller.request, controller.response)
      sample.array(:roles) do
        sample.role do
          sample.id(2)
          sample.name('日本語 & <Role> "quoted" Ω 😀')
        end
      end
      return false unless sample.output ==
                          '<?xml version="1.0" encoding="UTF-8"?><roles type="array">' \
                          '<role><id>2</id><name>日本語 &amp; &lt;Role&gt; "quoted" Ω 😀</name>' \
                          '</role></roles>'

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
