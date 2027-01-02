# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'digest'
require 'redmine/news_detail_xml_owner_guard'

module Redmine
  module ProjectWikiIndexXmlOwnerGuard
    SOURCE_SHA256 = {
      'app/controllers/application_controller.rb' => 'fac0335e0a8c9f9d282d11d23f89c7335ba4e9a87348c012ed33a3276996bbd7',
      'app/controllers/wiki_controller.rb' => '00cf00bdcda2c49e885cb8c5567627780e4179c6859385bc1fa339e0dd5ef333',
      'app/models/anonymous_user.rb' => '59ff50ff55861ffb4be7c55947050ae54aba30bdb8a23f7967f8d3e71af7c24d',
      'app/models/project.rb' => '0a75d07b23a91abe8b32ef12c0cd2e02be62b5b1defb150e383161913120441d',
      'app/models/role.rb' => '2318e1f369678c93da97794fd71cfc4caf6ff17931806603d87b0da51b4510cb',
      'app/models/user.rb' => '5d5d7c2a8d25421392107007c4daca50f88ff43c6b2d824aef60096f7c70cef1',
      'app/models/wiki.rb' => '17441839eb8df8ff0bc81f56ca4a3c0dbe357189f3f7cee843f5c5fc1e9697a8',
      'app/models/wiki_content.rb' => '203ff8e9f91c14c54c0db2c8caaf3231af6d948da9b54e7c96a7e7bdf37153dd',
      'app/models/wiki_page.rb' => 'af3203bb455b54ca24e2804335bbd7ca48df72c9fb5af44ce1616954e4aa196c',
      'app/models/enabled_module.rb' => '44251488b8dff9c0ed134116a344c14dfdfd0f142c5c67d84646743549365092',
      'app/models/member.rb' => '5b4edfd648b05d9e9ac3b106119dbc91bd88998b648cc0ebf10a82f974722452',
      'app/models/principal.rb' => '10ac0cae5e0240e949eb075f762fec811944cf806c18a669feb18cb47645ba1f',
      'app/models/setting.rb' => 'e63d0bd1c8a9f7631018d52219583e340435c5689494a901d9f16c4ad13e04f2',
      'config/routes.rb' => '345f9869e4307b5766cd63e8c71b2b2c7f2c317ba04e9c81e557432478a85709',
      'lib/redmine/hook.rb' => '51935ab597aaa7570cbbf2c145d38f493288ec6f99b59e714271992710ecc1cd',
      'lib/redmine/news_detail_xml_owner_guard.rb' => '10c1ec44563045444d1961964e8b2646388fc73c40c5ac15c61045e5a1d06c5c',
      'lib/redmine/plugin.rb' => '72445250fc4dd92761d783d815047755192a5c99f2602628caaed666d204fee4',
      'lib/redmine/plugin_loader.rb' => '2985dd12a247836c7f33fe486441cf6716f0cf07c0d8f2c7d993ef2d25699ac2',
      'lib/redmine/preparation.rb' => '3f47ea2cd281012d8351c88537bebb76650e9f7db400b8cd56526edae10a389c',
      'lib/redmine/sudo_mode.rb' => '67b387c23c01b5f9b38eb34a797c66334c4a068bd3c595a34bb4ad0da83a2b21',
      'lib/redmine/views/api_template_handler.rb' => '845549c27cf86acc68f0b8bdde7282e7a68a1e11fcb6baa77e21b506c213fbbc', # gitleaks:allow -- public source SHA-256
      'app/views/wiki/index.api.rsb' => 'c3dc3b1215074caf3bcf1654951012c18de7b69caae6f77746e45aa7da6f1940', # gitleaks:allow -- public source SHA-256
      'lib/redmine/views/builders/structure.rb' => '33fd36e7993d53b0adff93b1c65790befeb625bfbe372a79adb75499bb88981b',
      'lib/redmine/views/builders/xml.rb' => 'a8d09c813a45635fe6730f96f2884107ba14a1c10d07beee4baae70368463273',
      'tools/python_front_controller.py' => '99234da4895470a453a5f0ffc6b4c6fbeeb9944eb77bcf7ce315b3c50c245808',
      'tools/python_puma_transport.py' => 'e3bfd37f7a7ad1b7226836030201ba6c67ec36cee905225af8676386c8d549a4',
      'tools/python_wiki_index_route.py' => '84e3b186092740d9393952eeb69d0aff26cb779d80220048476c098ebf3c2a00',
      'tools/python_wiki_index_xml_route.py' => 'b47ddcd7c3aeea7db5073532c823d54a5296c8bce6d6e37972cf366259032727',
    }.freeze

    METHODS = [
      [:wiki, :index, :wiki, 'app/controllers/wiki_controller.rb'],
      [:wiki, :load_pages_for_index, :wiki, 'app/controllers/wiki_controller.rb'],
      [:wiki, :find_wiki, :wiki, 'app/controllers/wiki_controller.rb'],
      [:wiki, :python_wiki_index_xml_marked?, :wiki, 'app/controllers/wiki_controller.rb'],
      [:wiki, :guard_python_wiki_index_xml_builtins, :wiki, 'app/controllers/wiki_controller.rb'],
      [:wiki, :track_python_wiki_index_xml_sql, :wiki, 'app/controllers/wiki_controller.rb'],
      [:wiki, :python_wiki_index_xml_preflight?, :wiki, 'app/controllers/wiki_controller.rb'],
      [:wiki, :python_wiki_index_xml_text?, :wiki, 'app/controllers/wiki_controller.rb'],
      [:wiki, :python_wiki_index_preflight?, :wiki, 'app/controllers/wiki_controller.rb'],
      [:application, :authorize, :application, 'app/controllers/application_controller.rb'],
    ].freeze

    EXPECTED_CALLBACKS = [
      [:around, :track_python_wiki_revision_sql],
      [:before, :guard_python_wiki_revision_builtins],
      [:around, :track_python_wiki_detail_sql],
      [:before, :guard_python_wiki_detail_builtins],
      [:around, :track_python_wiki_private_index_sql],
      [:around, :track_python_wiki_index_xml_sql],
      [:before, :guard_python_wiki_index_xml_builtins],
      [:around, :track_python_wiki_index_sql],
      [:before, :guard_python_wiki_index_builtins],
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
      [:before, :find_wiki],
      [:before, :authorize],
      [:before, :find_existing_or_new_page],
      [:before, :find_existing_page],
      [:before, :find_attachments],
    ].freeze

    def self.current?(controller)
      return false unless controller.instance_of?(WikiController) && controller.action_name == 'index'
      return false unless SOURCE_SHA256.all? do |path, digest|
        digest.match?(/\A[0-9a-f]{64}\z/) &&
          Digest::SHA256.file(Rails.root.join(path)).hexdigest == digest
      end

      detail = Redmine::NewsDetailXmlOwnerGuard
      return false unless detail::GEM_SOURCE_SHA256.all? do |(name, version, path), digest|
        spec = Gem.loaded_specs[name]
        spec && spec.version.to_s == version &&
          Digest::SHA256.file(File.join(spec.full_gem_path, path)).hexdigest == digest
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

      listeners = Redmine::Hook.listeners
      expected = [Redmine::Hook::ViewListener,
                  Redmine::PluginCompatibility::MegaCalendarIssueGuard::HeadHook]
      return false unless Redmine::PluginLoader.directories.empty? &&
                          Redmine::Plugin.registered_plugins.empty? &&
                          listeners.instance_of?(Array) &&
                          [[], expected].include?(listeners.map(&:class))

      callbacks = WikiController._process_action_callbacks.map do |callback|
        [callback.kind, callback.filter]
      end
      return false unless callbacks == EXPECTED_CALLBACKS
      return false unless METHODS.all? do |klass_name, name, owner_name, path|
        klass = klass_name == :wiki ? WikiController : ApplicationController
        owner = owner_name == :wiki ? WikiController : ApplicationController
        method = klass.instance_method(name)
        method.owner == owner && method.source_location&.first == Rails.root.join(path).to_s
      end

      true
    rescue NameError, IOError, SystemCallError, TypeError, ArgumentError
      false
    end
  end
end
