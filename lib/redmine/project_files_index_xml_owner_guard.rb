# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'digest'
require 'redmine/news_detail_xml_owner_guard'
require 'redmine/views/api_template_handler'
require 'redmine/views/builders/xml'

module Redmine
  module ProjectFilesIndexXmlOwnerGuard
    SOURCE_SHA256 = {
      'app/controllers/application_controller.rb' => 'fac0335e0a8c9f9d282d11d23f89c7335ba4e9a87348c012ed33a3276996bbd7',
      'app/controllers/files_controller.rb' => 'fbec4f06d055f7efbf5e859ab5cd626f1cabd3e4b2465d3d4f9589ef675fabc4',
      'app/helpers/application_helper.rb' => '46d0656476f8373d51f0fb5162a18790e7ae21fd8d9ce5b16fa14574e6a24947',
      'app/helpers/attachments_helper.rb' => 'efe0195094bf223c05c8c50f4e8723b6f60d1dccf6944f253b93ec44b58ebdbb',
      'app/helpers/sort_helper.rb' => '2b385b2edee694b4d9aa6a4c12a78aebfae3d21f575ae91c3aa789a9a62e0cb7',
      'app/models/anonymous_user.rb' => '59ff50ff55861ffb4be7c55947050ae54aba30bdb8a23f7967f8d3e71af7c24d',
      'app/models/attachment.rb' => '165c4b3e946fecc49948394c4265a0615494b7cc27dace34f10da2b05a9c39fe',
      'app/models/principal.rb' => '10ac0cae5e0240e949eb075f762fec811944cf806c18a669feb18cb47645ba1f',
      'app/models/project.rb' => '0a75d07b23a91abe8b32ef12c0cd2e02be62b5b1defb150e383161913120441d',
      'app/models/role.rb' => '2318e1f369678c93da97794fd71cfc4caf6ff17931806603d87b0da51b4510cb',
      'app/models/setting.rb' => 'e63d0bd1c8a9f7631018d52219583e340435c5689494a901d9f16c4ad13e04f2',
      'app/models/user.rb' => '5d5d7c2a8d25421392107007c4daca50f88ff43c6b2d824aef60096f7c70cef1',
      'app/models/version.rb' => '6b636b84a82447434b3b5ec149eefa08a774c6a1973d1f2ffbeb6656131177bf',
      'app/views/files/index.api.rsb' => '53dd78c74a42a9ff962e8a5413ae6e778874dccf26e9b763a6bd94c70105768b', # gitleaks:allow -- public source SHA-256
      'config/routes.rb' => '345f9869e4307b5766cd63e8c71b2b2c7f2c317ba04e9c81e557432478a85709',
      'lib/redmine/mime_type.rb' => 'c51805acdfcade97623ea60434f9624a227adafdbce3a8894257a99af9c759ff',
      'lib/redmine/hook.rb' => '51935ab597aaa7570cbbf2c145d38f493288ec6f99b59e714271992710ecc1cd',
      'lib/redmine/plugin.rb' => '72445250fc4dd92761d783d815047755192a5c99f2602628caaed666d204fee4',
      'lib/redmine/plugin_loader.rb' => '2985dd12a247836c7f33fe486441cf6716f0cf07c0d8f2c7d993ef2d25699ac2',
      'lib/redmine/plugin_compatibility/mega_calendar_issue_guard.rb' =>
        'a0a6d4e8cd26fe4df2844045dc7c70227967153f0e7a0cdae74b30803815f0e5',
      'lib/redmine/preparation.rb' => '3f47ea2cd281012d8351c88537bebb76650e9f7db400b8cd56526edae10a389c',
      'lib/redmine/sudo_mode.rb' => '67b387c23c01b5f9b38eb34a797c66334c4a068bd3c595a34bb4ad0da83a2b21',
      'lib/redmine/thumbnail.rb' => 'e9ce1c31d9692cd32d7e854c69211dc007dc2c9ee4657133ac1efd96c26e2d9a',
      'lib/redmine/views/builders/structure.rb' => '33fd36e7993d53b0adff93b1c65790befeb625bfbe372a79adb75499bb88981b',
      'lib/redmine/views/api_template_handler.rb' =>
        '845549c27cf86acc68f0b8bdde7282e7a68a1e11fcb6baa77e21b506c213fbbc',
      'lib/redmine/views/builders/xml.rb' => 'a8d09c813a45635fe6730f96f2884107ba14a1c10d07beee4baae70368463273',
      'lib/redmine/news_detail_xml_owner_guard.rb' => '7fae85d1eaec461a58adcf68098b7650f5063d2f30d7ea307ecf891317e2962f',
      'tools/python_files_index_shadow.py' => '7ba5d2ce8dc943922e94d205d7708d9b2eaf5c615f88a56158d654c46b8a2e47',
      'tools/python_front_controller.py' => 'fd66bf3a7df90ecd90fe0690cf6a3e1668297d3c1d9e095a7b8e40759176319e',
      'tools/python_puma_transport.py' => 'e3bfd37f7a7ad1b7226836030201ba6c67ec36cee905225af8676386c8d549a4',
      'tools/python_project_files_index_xml_route.py' => '779002b2f49a840c6bac96309a1e6cb69179232712d9c2056d4bc5ac82cd6441',
    }.freeze
    GEM_SOURCE_SHA256 = {
      ['actionpack', '8.1.4.1', 'lib/action_controller/metal/request_forgery_protection.rb'] => '01af4e9a30bc81f78ead041c27f8571c9f01a68f94d6c9450abd2e594209d051',
      ['actionpack', '8.1.4.1', 'lib/action_dispatch/routing/route_set.rb'] => '4cd8c9907271fb32da121b4f61c21b9c0d4efe74f436d21ff641b34024b590b0',
      ['activemodel', '8.1.4.1', 'lib/active_model/attribute_methods.rb'] => '727915ea8a05e84ebbefd5be1864eb3accc26f8a64698ca197d4c7833120ace0',
      ['activerecord', '8.1.4.1', 'lib/active_record/associations/builder/association.rb'] => 'dc6ac6d3439dca86efcb3aaf11ed5bf6c05a2df6cbe5c29ec9cd81b83e6a7b84',
      ['builder', '3.3.0', 'lib/builder/xchar.rb'] => '7b0b25c8e5ea4177984afb14e9b821687760b74078b0165f7ed30c65bd02d9fc',
      ['builder', '3.3.0', 'lib/builder/xmlbase.rb'] => '2cea1cc311a12a4e4e0d06e384d47703ee3dd5f5c18685ff9e6ffafd4f680567',
      ['builder', '3.3.0', 'lib/builder/xmlmarkup.rb'] => 'a35514046456661d618a9595ae36f13ee451ac68b07ba862b5ef1b96410a3aee',
    }.freeze
    EXPECTED_CALLBACKS = [
      [:around, :track_python_project_files_index_xml_sql],
      [:before, :guard_python_project_files_index_xml_builtins],
      [:around, :track_python_files_index_sql],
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
      [:before, :find_project_by_project_id],
      [:before, :authorize],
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
      return false unless controller.instance_of?(FilesController) &&
                          controller.action_name == 'index'
      return false unless SOURCE_SHA256.all? do |path, digest|
        Digest::SHA256.file(Rails.root.join(path)).hexdigest == digest
      end
      return false unless GEM_SOURCE_SHA256.all? do |(name, version, path), digest|
        spec = Gem.loaded_specs[name]
        spec && spec.version.to_s == version &&
          Digest::SHA256.file(File.join(spec.full_gem_path, path)).hexdigest == digest
      end

      detail = Redmine::NewsDetailXmlOwnerGuard
      return false unless detail::GEM_SOURCE_SHA256.all? do |(name, version, path), digest|
        spec = Gem.loaded_specs[name]
        spec && spec.version.to_s == version &&
          Digest::SHA256.file(File.join(spec.full_gem_path, path)).hexdigest == digest
      end
      return false unless Role::BUILTIN_ANONYMOUS == 2 &&
                          Role.const_source_location(:BUILTIN_ANONYMOUS) ==
                            [Rails.root.join('app/models/role.rb').to_s, 38] &&
                          Principal::STATUS_ANONYMOUS == 0 &&
                          Principal.const_source_location(:STATUS_ANONYMOUS) ==
                            [Rails.root.join('app/models/principal.rb').to_s, 24] &&
                          Project::STATUS_ACTIVE == 1 &&
                          Project.const_source_location(:STATUS_ACTIVE) ==
                            [Rails.root.join('app/models/project.rb').to_s, 25]

      callbacks = controller.class._process_action_callbacks.map do |callback|
        [callback.kind, callback.filter]
      end
      return false unless callbacks == EXPECTED_CALLBACKS &&
                          !Redmine::SudoMode.was_used? &&
                          Redmine::PluginLoader.directories.empty? &&
                          Redmine::Plugin.registered_plugins.empty?
      return false unless controller.class._process_action_callbacks.each_with_index.all? do |callback, index|
        conditions = [:@if, :@unless].map do |ivar|
          callback.instance_variable_get(ivar).map do |condition|
            return false unless condition.instance_of?(AbstractController::Callbacks::ActionFilter)

            [condition.instance_variable_get(:@filters),
             condition.instance_variable_get(:@conditional_key),
             condition.instance_variable_get(:@actions).to_a.sort]
          end
        end
        expected_if = if index < 3
                        [[[EXPECTED_CALLBACKS[index][1]], :only, ['index']]]
                      else
                        []
                      end
        conditions == [expected_if, []]
      end

      actionpack = Gem.loaded_specs['actionpack']
      return false unless actionpack && [:before, :after, :match?].all? do |name|
        method = AbstractController::Callbacks::ActionFilter.instance_method(name)
        method.owner == AbstractController::Callbacks::ActionFilter &&
          method.source_location&.first == File.join(
            actionpack.full_gem_path, 'lib/abstract_controller/callbacks.rb'
          )
      end

      listeners = Redmine::Hook.listeners
      expected = [Redmine::Hook::ViewListener,
                  Redmine::PluginCompatibility::MegaCalendarIssueGuard::HeadHook]
      return false unless listeners.instance_of?(Array) &&
                          [[], expected].include?(listeners.map(&:class))

      actual_middleware = Rails.application.middleware.map do |item|
        item.klass.is_a?(Class) ? item.klass.name : item.klass.class.name
      end
      return false unless actual_middleware == detail::EXPECTED_MIDDLEWARE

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

      process_action = FilesController.instance_method(:process_action)
      return false unless EXPECTED_PROCESS_CHAIN.all? do |owner, gem_name, path|
        valid = process_action && process_action.owner == owner &&
                process_action.source_location&.first ==
                  File.join(Gem.loaded_specs.fetch(gem_name).full_gem_path, path)
        process_action = process_action&.super_method
        valid
      end && process_action.nil?

      methods = [
        [FilesController, :index, FilesController, 'app/controllers/files_controller.rb'],
        [FilesController, :python_project_files_index_xml_candidate_request?, FilesController, 'app/controllers/files_controller.rb'],
        [FilesController, :guard_python_project_files_index_xml_builtins, FilesController, 'app/controllers/files_controller.rb'],
        [FilesController, :track_python_project_files_index_xml_sql, FilesController, 'app/controllers/files_controller.rb'],
        [FilesController, :python_project_files_index_xml_preflight?, FilesController, 'app/controllers/files_controller.rb'],
        [FilesController, :python_project_files_index_xml_digest, FilesController, 'app/controllers/files_controller.rb'],
        [FilesController, :python_project_files_index_xml_text?, FilesController, 'app/controllers/files_controller.rb'],
        [FilesController, :python_project_files_index_xml_session_restorable?, FilesController, 'app/controllers/files_controller.rb'],
        [FilesController, :python_project_files_index_xml_restore_session, FilesController, 'app/controllers/files_controller.rb'],
        [FilesController, :python_files_index_id?, FilesController, 'app/controllers/files_controller.rb'],
        [FilesController, :python_files_index_text?, FilesController, 'app/controllers/files_controller.rb'],
        [FilesController, :python_files_index_raw_metadata?, FilesController, 'app/controllers/files_controller.rb'],
        [FilesController, :python_files_index_settings, FilesController, 'app/controllers/files_controller.rb'],
        [FilesController, :python_files_index_builtins?, FilesController, 'app/controllers/files_controller.rb'],
        [FilesController, :python_files_index_builtin_hooks?, FilesController, 'app/controllers/files_controller.rb'],
        [FilesController, :python_files_index_after_actions?, FilesController, 'app/controllers/files_controller.rb'],
        [FilesController, :python_files_index_around_actions?, FilesController, 'app/controllers/files_controller.rb'],
        [FilesController, :python_files_index_restore_session, FilesController, 'app/controllers/files_controller.rb'],
        [FilesController, :sort_init, SortHelper, 'app/helpers/sort_helper.rb'],
        [FilesController, :sort_update, SortHelper, 'app/helpers/sort_helper.rb'],
        [FilesController, :authorize, ApplicationController, 'app/controllers/application_controller.rb'],
        [FilesController, :find_project_by_project_id, ApplicationController, 'app/controllers/application_controller.rb'],
        [AttachmentsHelper, :render_api_attachment_attributes, AttachmentsHelper, 'app/helpers/attachments_helper.rb'],
        [Attachment, :thumbnailable?, Attachment, 'app/models/attachment.rb'],
        [Attachment, :image?, Attachment, 'app/models/attachment.rb'],
        [User, :name, User, 'app/models/user.rb'],
        [Role, :allowed_to?, Role, 'app/models/role.rb'],
        [Project, :module_enabled?, Project, 'app/models/project.rb'],
        [User, :allowed_to?, User, 'app/models/user.rb'],
        [User, :oauth_scope, User, 'app/models/user.rb'],
        [User, :admin?, User, 'app/models/user.rb'],
        [Project, :active?, Project, 'app/models/project.rb'],
        [Project, :visible?, Project, 'app/models/project.rb'],
        [AnonymousUser, :builtin_role, AnonymousUser, 'app/models/anonymous_user.rb'],
        [AnonymousUser, :logged?, AnonymousUser, 'app/models/anonymous_user.rb'],
      ]
      return false unless methods.all? do |klass, name, owner, path|
        method = klass.instance_method(name)
        method.owner == owner &&
          method.source_location&.first == Rails.root.join(path).to_s
      end

      singleton_methods = [
        [User, :current, 'app/models/user.rb'],
        [User, :anonymous, 'app/models/user.rb'],
        [User, :name_formatter, 'app/models/user.rb'],
        [Role, :anonymous, 'app/models/role.rb'],
        [Role, :find_or_create_system_role, 'app/models/role.rb'],
        [Redmine::Thumbnail, :convert_available?, 'lib/redmine/thumbnail.rb'],
        [Redmine::Thumbnail, :gs_available?, 'lib/redmine/thumbnail.rb'],
        [Redmine::MimeType, :of, 'lib/redmine/mime_type.rb'],
        [Setting, :rest_api_enabled?, 'app/models/setting.rb'],
        [Setting, :login_required?, 'app/models/setting.rb'],
        [Setting, :user_format, 'app/models/setting.rb'],
      ]
      return false unless singleton_methods.all? do |klass, name, path|
        method = klass.method(name)
        method.owner == klass.singleton_class &&
          method.source_location&.first == Rails.root.join(path).to_s
      end

      generated = [
        [Attachment, :author, 'Attachment::GeneratedAssociationMethods',
         'activerecord', 'lib/active_record/associations/builder/association.rb', 104],
        [Attachment, :created_on, 'Attachment::GeneratedAttributeMethods',
         'activemodel', 'lib/active_model/attribute_methods.rb', 273],
        [Project, :enabled_modules, 'Project::GeneratedAssociationMethods',
         'activerecord', 'lib/active_record/associations/builder/association.rb', 104],
      ]
      [Attachment, User, Project].each(&:define_attribute_methods)
      return false unless generated.all? do |klass, name, owner, gem_name, path, line|
        method = klass.instance_method(name)
        spec = Gem.loaded_specs[gem_name]
        spec && method.owner.to_s == owner &&
          method.source_location == [File.join(spec.full_gem_path, path), line]
      end

      reflection = Attachment.reflect_on_association(:author)
      return false unless reflection&.macro == :belongs_to &&
                          reflection.class_name == 'User' &&
                          reflection.foreign_key == 'author_id' &&
                          Attachment.type_for_attribute('created_on').type == :datetime

      builder_methods = [
        [Redmine::Views::Builders::Xml, :initialize, Redmine::Views::Builders::Xml,
         'repo:lib/redmine/views/builders/xml.rb'],
        [Redmine::Views::Builders::Xml, :output, Redmine::Views::Builders::Xml,
         'repo:lib/redmine/views/builders/xml.rb'],
        [Redmine::Views::Builders::Xml, :tag!, Redmine::Views::Builders::Xml,
         'repo:lib/redmine/views/builders/xml.rb'],
        [Redmine::Views::Builders::Xml, :array, Redmine::Views::Builders::Xml,
         'repo:lib/redmine/views/builders/xml.rb'],
        [Redmine::Views::Builders::Structure, :encode_value,
         Redmine::Views::Builders::Structure,
         'repo:lib/redmine/views/builders/structure.rb'],
        [Builder::XmlBase, :tag!, Builder::XmlBase, 'gem:builder/lib/builder/xmlbase.rb'],
        [Builder::XmlBase, :_escape, Builder::XmlBase, 'gem:builder/lib/builder/xmlbase.rb'],
        [Builder::XmlBase, :_escape_attribute, Builder::XmlBase,
         'gem:builder/lib/builder/xmlbase.rb'],
      ]
      return false unless builder_methods.all? do |klass, name, owner, source|
        method = klass.instance_method(name)
        path = if source.start_with?('repo:')
                 Rails.root.join(source.delete_prefix('repo:')).to_s
               else
                 File.join(Gem.loaded_specs.fetch('builder').full_gem_path,
                           source.delete_prefix('gem:builder/'))
               end
        method.owner == owner && method.source_location&.first == path
      end

      encode = Builder::XChar.method(:encode)
      return false unless encode.owner == Builder::XChar.singleton_class &&
                          encode.source_location&.first == File.join(
                            Gem.loaded_specs.fetch('builder').full_gem_path,
                            'lib/builder/xchar.rb'
                          )

      template = Redmine::Views::ApiTemplateHandler.method(:call)
      return false unless template.owner == Redmine::Views::ApiTemplateHandler.singleton_class &&
                          template.source_location&.first ==
                            Rails.root.join('lib/redmine/views/api_template_handler.rb').to_s

      route = Rails.application.routes.named_routes.get(:download_named_attachment)
      download = controller.method(:download_named_attachment_url)
      actionpack = Gem.loaded_specs['actionpack']
      return false unless route&.path&.spec.to_s ==
                          '/attachments/download/:id/:filename(.:format)' &&
                          actionpack && download.source_location == [
                            File.join(actionpack.full_gem_path,
                                      'lib/action_dispatch/routing/route_set.rb'), 334
                          ]

      sample = Redmine::Views::Builders::Xml.new(controller.request, controller.response)
      sample.array(:files) do
        sample.file do
          sample.id(2)
          sample.filename('a & <b> 日本語.zip')
          sample.description(nil)
          sample.content_type('')
          sample.author(:id => 1, :name => "A & <B> \" Q\nR\rS")
          sample.created_on(Time.utc(2024, 1, 2, 3, 4, 5))
        end
      end
      sample.output ==
        '<?xml version="1.0" encoding="UTF-8"?><files type="array">' \
        '<file><id>2</id><filename>a &amp; &lt;b&gt; 日本語.zip</filename>' \
        '<description/><content_type></content_type>' \
        '<author id="1" name="A &amp; &lt;B&gt; &quot; Q&#10;R&#13;S"/>' \
        '<created_on>2024-01-02T03:04:05Z</created_on></file></files>'
    rescue NameError, IOError, SystemCallError, TypeError, ArgumentError
      false
    end
  end
end
