# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'digest'
require 'redmine/news_detail_xml_owner_guard'
require 'redmine/views/builders/xml'

module Redmine
  module ProjectDocumentsIndexXmlOwnerGuard
    SOURCE_SHA256 = {
      'app/controllers/application_controller.rb' => 'fac0335e0a8c9f9d282d11d23f89c7335ba4e9a87348c012ed33a3276996bbd7',
      'app/controllers/documents_controller.rb' => '23bc22c9afe26772b0d4ae79651f14ecf08300d3e6c3b69c657e6aaf7289834e',
      'app/helpers/application_helper.rb' => '46d0656476f8373d51f0fb5162a18790e7ae21fd8d9ce5b16fa14574e6a24947',
      'app/models/anonymous_user.rb' => '59ff50ff55861ffb4be7c55947050ae54aba30bdb8a23f7967f8d3e71af7c24d',
      'app/models/attachment.rb' => '165c4b3e946fecc49948394c4265a0615494b7cc27dace34f10da2b05a9c39fe',
      'app/models/document.rb' => '742538918579e6e82c21ebde8ab824d4a521e474fe76a66e25547927680e4fc0',
      'app/models/project.rb' => '0a75d07b23a91abe8b32ef12c0cd2e02be62b5b1defb150e383161913120441d',
      'app/models/role.rb' => '2318e1f369678c93da97794fd71cfc4caf6ff17931806603d87b0da51b4510cb',
      'app/models/user.rb' => '5d5d7c2a8d25421392107007c4daca50f88ff43c6b2d824aef60096f7c70cef1',
      'app/views/documents/index.api.rsb' => 'ba4fa3a56864dbc81d013250549c99360c4fb42b197509d78050a5bfd58108bd', # gitleaks:allow -- public source SHA-256
      'config/routes.rb' => '345f9869e4307b5766cd63e8c71b2b2c7f2c317ba04e9c81e557432478a85709',
      'lib/plugins/acts_as_attachable/lib/acts_as_attachable.rb' => 'f6374b5add51975cd72f15c62397baad3264f797cd225c7ec96890923ea5654f',
      'lib/redmine/views/api_template_handler.rb' => '845549c27cf86acc68f0b8bdde7282e7a68a1e11fcb6baa77e21b506c213fbbc', # gitleaks:allow -- public source SHA-256
      'lib/redmine/views/builders/xml.rb' => 'a8d09c813a45635fe6730f96f2884107ba14a1c10d07beee4baae70368463273',
      'tools/python_news_detail_xml_route.py' => '668a8c8043b50b3d4f577cb52912227fe9d7a027a70476d8d3f5563f34d355f5',
      'tools/python_project_news_index_xml_route.py' => 'f5b0bd8c9bc6e3df5c0de8c3abc83fbe48b19e7699649c6b4ca85f5654d8107c',
      'tools/python_project_route.py' => 'fc8515f9944e54546bd9f802c6150a3042f189b55df591d095f2ad9ce7a4c5c3',
      'app/models/document_category.rb' => '7a1b0bdf011f9b34c0051217356e6e9c83a34c79716312c0ede01bfb558aa778',
      'lib/redmine/views/builders/structure.rb' => '33fd36e7993d53b0adff93b1c65790befeb625bfbe372a79adb75499bb88981b',
      'tools/python_front_controller.py' => '82b647c87ea717449fed6732acf32c678cd7e28de7d28e1506710157e38bb138',
      'tools/python_puma_transport.py' => 'e3bfd37f7a7ad1b7226836030201ba6c67ec36cee905225af8676386c8d549a4',
      'tools/python_project_documents_index_xml_route.py' => 'ce4d3d4d7af40408fbd1bad3675d40646142ce681e8cd95bb5eeec1b77340ee1',
    }.freeze

    EXPECTED_CALLBACKS = [
      [:around, :track_python_document_detail_xml_sql],
      [:around, :track_python_project_documents_index_xml_sql],
      [:before, :guard_python_project_documents_index_xml_builtins],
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
      [:before, :find_model_object],
      [:before, :find_project_from_association],
      [:before, :authorize],
      [:before, :validate_api_document_payload],
    ].freeze

    METHODS = [
      [:documents, :index, :documents, 'app/controllers/documents_controller.rb'],
      [:documents, :python_project_documents_index_xml_candidate_request?,
       :documents, 'app/controllers/documents_controller.rb'],
      [:documents, :guard_python_project_documents_index_xml_builtins,
       :documents, 'app/controllers/documents_controller.rb'],
      [:documents, :track_python_project_documents_index_xml_sql,
       :documents, 'app/controllers/documents_controller.rb'],
      [:documents, :python_project_documents_index_xml_preflight?,
       :documents, 'app/controllers/documents_controller.rb'],
      [:documents, :python_project_documents_index_xml_digest,
       :documents, 'app/controllers/documents_controller.rb'],
      [:documents, :python_project_documents_index_xml_text?,
       :documents, 'app/controllers/documents_controller.rb'],
      [:document, :updated_on, :document, 'app/models/document.rb'],
      [:documents, :find_project_by_project_id, :application,
       'app/controllers/application_controller.rb'],
      [:documents, :authorize, :application,
       'app/controllers/application_controller.rb'],
      [:documents, :api_offset_and_limit, :application,
       'app/controllers/application_controller.rb'],
      [:documents, :record_project_usage, :application,
       'app/controllers/application_controller.rb'],
    ].freeze

    def self.current?(controller)
      return false unless controller.instance_of?(DocumentsController) && controller.action_name == 'index'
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
      expected_hooks = [Redmine::Hook::ViewListener,
                        Redmine::PluginCompatibility::MegaCalendarIssueGuard::HeadHook]
      return false unless Redmine::PluginLoader.directories.empty? &&
                          Redmine::Plugin.registered_plugins.empty? &&
                          listeners.instance_of?(Array) &&
                          [[], expected_hooks].include?(listeners.map(&:class))

      callbacks = DocumentsController._process_action_callbacks.map do |callback|
        [callback.kind, callback.filter]
      end
      return false unless callbacks == EXPECTED_CALLBACKS && !Redmine::SudoMode.was_used?
      return false unless METHODS.all? do |type, name, owner_type, source|
        klass = {documents: DocumentsController, document: Document}.fetch(type)
        owner = {documents: DocumentsController, document: Document,
                 application: ApplicationController}.fetch(owner_type)
        method = klass.instance_method(name)
        method.owner == owner && method.source_location&.first == Rails.root.join(source).to_s
      end

      reflection = Document.reflect_on_association(:attachments)
      attachment_method = Document.instance_method(:attachments)
      attachment_source = Rails.root.join('lib/plugins/acts_as_attachable/lib/acts_as_attachable.rb').to_s
      return false unless reflection&.macro == :has_many && reflection.klass == Attachment &&
                          reflection.options[:as] == :container &&
                          reflection.scope&.source_location&.first ==
                            File.join(Gem.loaded_specs.fetch('activerecord').full_gem_path,
                                      'lib/active_record/associations/builder/association.rb') &&
                          reflection.scope.binding.local_variable_get(:scope).source_location&.first ==
                            attachment_source &&
                          attachment_method.owner.name == 'Document::GeneratedAssociationMethods'

      sample = Redmine::Views::Builders::Xml.new(controller.request, controller.response)
      sample.array(:documents, :total_count => 1, :offset => 0, :limit => 25) do
        sample.document do
          sample.id(2)
          sample.project(:id => 1, :name => "A & <B> \" Q\nR\rS")
          sample.category(:id => 3, :name => 'C & <D>')
          sample.title('Hello & <world>')
          sample.description(nil)
          sample.created_on(Time.utc(2024, 1, 2, 3, 4, 5))
          sample.updated_on(Time.utc(2024, 1, 3, 4, 5, 6))
        end
      end
      sample.output ==
        '<?xml version="1.0" encoding="UTF-8"?>' \
        '<documents total_count="1" offset="0" limit="25" type="array">' \
        '<document><id>2</id><project id="1" name="A &amp; &lt;B&gt; &quot; Q&#10;R&#13;S"/>' \
        '<category id="3" name="C &amp; &lt;D&gt;"/>' \
        '<title>Hello &amp; &lt;world&gt;</title><description/>' \
        '<created_on>2024-01-02T03:04:05Z</created_on>' \
        '<updated_on>2024-01-03T04:05:06Z</updated_on></document></documents>'
    rescue NameError, IOError, SystemCallError, TypeError, ArgumentError
      false
    end
  end
end
