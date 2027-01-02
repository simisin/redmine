# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'digest'
require 'redmine/tracker_xml_owner_guard'
require 'redmine/views/builders'

module Redmine
  module IssueStatusXmlOwnerGuard
    CONTROLLER_SHA256 = '35109787638b3606084ee74232b329c119dee040ebcabccba7a9a8d4f8c7a388'
    SOURCE_SHA256 = {
      'lib/redmine/reference_list_profile.rb' => 'd05e2fce0d8e7558f77109cbb2ec88873791e7fe142f9f0e2ff0b7187a98b690',
      'app/controllers/application_controller.rb' => 'fac0335e0a8c9f9d282d11d23f89c7335ba4e9a87348c012ed33a3276996bbd7',
      'app/models/issue_status.rb' => '14990adb7b02b091117f3121f5948092bf95ebb625101da2fbe7e1ede1f9ec08',
      'app/models/anonymous_user.rb' => '59ff50ff55861ffb4be7c55947050ae54aba30bdb8a23f7967f8d3e71af7c24d',
      'app/models/user.rb' => '5d5d7c2a8d25421392107007c4daca50f88ff43c6b2d824aef60096f7c70cef1',
      'app/models/setting.rb' => 'e63d0bd1c8a9f7631018d52219583e340435c5689494a901d9f16c4ad13e04f2',
      'app/views/issue_statuses/index.api.rsb' => '54781809e605af772500ceb804060cf90dd9a7fa3558a1b5f9c58bfe331df30b',
      'lib/redmine/views/api_template_handler.rb' => '845549c27cf86acc68f0b8bdde7282e7a68a1e11fcb6baa77e21b506c213fbbc',
      'lib/redmine/views/builders.rb' => '7df3dd257f0c5ecdb2af6edcd14e9dff56945bb4e84bc8a1edb266786d53fe97',
      'lib/redmine/views/builders/xml.rb' => 'a8d09c813a45635fe6730f96f2884107ba14a1c10d07beee4baae70368463273',
      'lib/redmine/sudo_mode.rb' => '67b387c23c01b5f9b38eb34a797c66334c4a068bd3c595a34bb4ad0da83a2b21'
    }.freeze
    BUILDER_VERSION = '3.3.0'
    BUILDER_XMLBASE_SHA256 = '2cea1cc311a12a4e4e0d06e384d47703ee3dd5f5c18685ff9e6ffafd4f680567'
    BUILDER_XMLMARKUP_SHA256 = 'a35514046456661d618a9595ae36f13ee451ac68b07ba862b5ef1b96410a3aee'
    BUILDER_XCHAR_SHA256 = '7b0b25c8e5ea4177984afb14e9b821687760b74078b0165f7ed30c65bd02d9fc'
    EXPECTED_CALLBACKS = [
      [:around, :track_python_issue_status_json_sql],
      [:around, :track_python_issue_status_xml_sql],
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
      [:before, :require_admin_or_api_request]
    ].freeze

    def self.current?(controller)
      return false unless Redmine::ReferenceListProfile.current?

      controller_file = Rails.root.join('app/controllers/issue_statuses_controller.rb').to_s
      return false unless Digest::SHA256.file(controller_file).hexdigest == CONTROLLER_SHA256
      return false unless SOURCE_SHA256.all? do |file, digest|
        Digest::SHA256.file(Rails.root.join(file)).hexdigest == digest
      end

      spec = Gem.loaded_specs['builder']
      return false unless spec&.version.to_s == BUILDER_VERSION

      xmlbase = File.join(spec.full_gem_path, 'lib/builder/xmlbase.rb')
      xmlmarkup = File.join(spec.full_gem_path, 'lib/builder/xmlmarkup.rb')
      xchar = File.join(spec.full_gem_path, 'lib/builder/xchar.rb')
      return false unless Digest::SHA256.file(xmlbase).hexdigest == BUILDER_XMLBASE_SHA256 &&
                          Digest::SHA256.file(xmlmarkup).hexdigest == BUILDER_XMLMARKUP_SHA256 &&
                          Digest::SHA256.file(xchar).hexdigest == BUILDER_XCHAR_SHA256

      gem_methods = [
        [Builder::XmlBase, :tag!, Builder::XmlBase, xmlbase],
        [Builder::XmlBase, :initialize, Builder::XmlBase, xmlbase],
        [Builder::XmlBase, :explicit_nil_handling?, Builder::XmlBase, xmlbase],
        [Builder::XmlBase, :text!, Builder::XmlBase, xmlbase],
        [Builder::XmlBase, :_escape, Builder::XmlBase, xmlbase],
        [Builder::XmlBase, :_escape_attribute, Builder::XmlBase, xmlbase],
        [Builder::XmlBase, :_newline, Builder::XmlBase, xmlbase],
        [Builder::XmlBase, :_indent, Builder::XmlBase, xmlbase],
        [Builder::XmlBase, :_nested_structures, Builder::XmlBase, xmlbase],
        [Builder::XmlBase, :method_missing, Builder::XmlBase, xmlbase],
        [Builder::XmlBase, :cache_method_call, Builder::XmlBase, xmlbase],
        [Builder::XmlMarkup, :initialize, Builder::XmlMarkup, xmlmarkup],
        [Builder::XmlMarkup, :instruct!, Builder::XmlMarkup, xmlmarkup],
        [Builder::XmlMarkup, :_text, Builder::XmlMarkup, xmlmarkup],
        [Builder::XmlMarkup, :_special, Builder::XmlMarkup, xmlmarkup],
        [Builder::XmlMarkup, :_start_tag, Builder::XmlMarkup, xmlmarkup],
        [Builder::XmlMarkup, :_end_tag, Builder::XmlMarkup, xmlmarkup],
        [Builder::XmlMarkup, :_insert_attributes, Builder::XmlMarkup, xmlmarkup],
        [Builder::XmlMarkup, :_attr_value, Builder::XmlMarkup, xmlmarkup],
        [Builder::XmlMarkup, :_ensure_no_block, Builder::XmlMarkup, xmlmarkup]
      ]
      return false unless gem_methods.all? do |klass, name, owner, file|
        method = klass.instance_method(name)
        method.owner == owner && method.source_location&.first == file
      end
      return false unless Builder::XChar.method(:encode).owner == Builder::XChar.singleton_class &&
                          Builder::XChar.method(:encode).source_location&.first == xchar
      return false unless Builder::XChar.method(:unicode).owner == Builder::XChar.singleton_class &&
                          Builder::XChar.method(:unicode).source_location&.first == xchar &&
                          Builder::XmlBase.cache_method_calls == true

      sample = Builder::XmlMarkup.new
      sample.instruct!
      sample.tag!(:issue_statuses, type: 'array') do
        sample.tag!(:name, '日本語 & <B>')
        sample.tag!(:state, 'A > B')
        sample.tag!(:description, nil)
      end
      return false unless sample.target! == '<?xml version="1.0" encoding="UTF-8"?>' \
                                           '<issue_statuses type="array"><name>日本語 &amp; &lt;B&gt;</name>' \
                                           '<state>A &gt; B</state>' \
                                           '<description/></issue_statuses>'

      methods = [
        [IssueStatusesController, :index, IssueStatusesController, controller_file],
        [IssueStatusesController, :python_issue_status_json_preflight?, IssueStatusesController, controller_file],
        [IssueStatusesController, :track_python_issue_status_json_sql, IssueStatusesController, controller_file],
        [IssueStatusesController, :python_issue_status_xml_preflight?, IssueStatusesController, controller_file],
        [IssueStatusesController, :track_python_issue_status_xml_sql, IssueStatusesController, controller_file],
        [ApplicationController, :find_current_user, ApplicationController, Rails.root.join('app/controllers/application_controller.rb').to_s],
        [ApplicationController, :user_setup, ApplicationController, Rails.root.join('app/controllers/application_controller.rb').to_s],
        [ApplicationController, :api_session, ApplicationController, Rails.root.join('app/controllers/application_controller.rb').to_s],
        [ApplicationController, :check_if_login_required, ApplicationController, Rails.root.join('app/controllers/application_controller.rb').to_s],
        [ApplicationController, :require_admin, ApplicationController, Rails.root.join('app/controllers/application_controller.rb').to_s],
        [ApplicationController, :require_admin_or_api_request, ApplicationController, Rails.root.join('app/controllers/application_controller.rb').to_s],
        [ApplicationController, :record_project_usage, ApplicationController, Rails.root.join('app/controllers/application_controller.rb').to_s],
        [Redmine::Views::Builders::Xml, :tag!, Redmine::Views::Builders::Xml, Rails.root.join('lib/redmine/views/builders/xml.rb').to_s],
        [Redmine::Views::Builders::Xml, :array, Redmine::Views::Builders::Xml, Rails.root.join('lib/redmine/views/builders/xml.rb').to_s],
        [Redmine::Views::Builders::Xml, :output, Redmine::Views::Builders::Xml, Rails.root.join('lib/redmine/views/builders/xml.rb').to_s]
      ]
      return false unless methods.all? do |klass, name, owner, file|
        method = klass.instance_method(name)
        method.owner == owner && method.source_location&.first == file
      end
      return false unless Redmine::Views::Builders.method(:for).owner ==
                          Redmine::Views::Builders.singleton_class &&
                          Redmine::Views::Builders.method(:for).source_location&.first ==
                            Rails.root.join('lib/redmine/views/builders.rb').to_s &&
                          Redmine::Views::ApiTemplateHandler.method(:call).owner ==
                            Redmine::Views::ApiTemplateHandler.singleton_class &&
                          Redmine::Views::ApiTemplateHandler.method(:call).source_location&.first ==
                            Rails.root.join('lib/redmine/views/api_template_handler.rb').to_s

      callbacks = controller.class._process_action_callbacks.map {|callback| [callback.kind, callback.filter]}
      callbacks == EXPECTED_CALLBACKS && !Redmine::SudoMode.was_used?
    rescue NameError, IOError, SystemCallError, TypeError
      false
    end
  end
end
