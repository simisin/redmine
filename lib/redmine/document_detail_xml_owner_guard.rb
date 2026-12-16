# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'digest'
require 'redmine/news_detail_xml_owner_guard'
require 'redmine/project_documents_index_xml_owner_guard'
require 'redmine/views/builders/xml'

module Redmine
  module DocumentDetailXmlOwnerGuard
    SOURCE_SHA256 = {
      'app/models/token.rb' => '8bd0bff5777dc4021ebe01b001b9302b4388215197283f6bdeb18f2b2f077a15', # gitleaks:allow -- public source SHA-256
      'app/views/documents/show.api.rsb' => '030da180c9612b37981e0b1800a482d9af947b7599f6a18d4b9b3de3fc36b831', # gitleaks:allow -- public source SHA-256
      'lib/redmine/news_detail_xml_owner_guard.rb' => 'c3665e0b75f871df9eb24747c87155343889b46a4ff9de454b72c9f10726b4db', # gitleaks:allow -- public source SHA-256
      'lib/redmine/project_documents_index_xml_owner_guard.rb' => '552e8afa3e0990e440ffe36b35cf4fde3fe6eaba5282549efdbe37b064492470', # gitleaks:allow -- public source SHA-256
      'tools/python_document_detail_xml_route.py' => 'eddcabd7f5acbae50e172ffe6214e2a8fc661a0c895776a1c7f63bb19bc3b8c4' # gitleaks:allow -- public source SHA-256
    }.freeze

    METHODS = [
      [:documents, :show, :documents, 'app/controllers/documents_controller.rb'],
      [:documents, :track_python_document_detail_xml_sql,
       :documents, 'app/controllers/documents_controller.rb'],
      [:documents, :python_document_detail_xml_preflight?,
       :documents, 'app/controllers/documents_controller.rb'],
      [:documents, :python_document_detail_xml_digest,
       :documents, 'app/controllers/documents_controller.rb'],
      [:document, :updated_on, :document, 'app/models/document.rb'],
      [:application, :find_current_user,
       :application, 'app/controllers/application_controller.rb'],
      [:application, :api_key_from_request,
       :application, 'app/controllers/application_controller.rb'],
      [:token_class, :find_token, :token_class, 'app/models/token.rb']
    ].freeze

    def self.current?(controller)
      return false unless controller.instance_of?(DocumentsController) && controller.action_name == 'show'

      pins = Redmine::ProjectDocumentsIndexXmlOwnerGuard::SOURCE_SHA256.merge(SOURCE_SHA256)
      return false unless pins.all? do |path, expected|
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
      return false unless callbacks == Redmine::ProjectDocumentsIndexXmlOwnerGuard::EXPECTED_CALLBACKS &&
                          !Redmine::SudoMode.was_used?

      classes = {documents: DocumentsController, document: Document,
                 application: ApplicationController, token_class: Token.singleton_class}
      return false unless METHODS.all? do |type, name, owner_type, source|
        klass = classes.fetch(type)
        owner = classes.fetch(owner_type)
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
      sample.document do
        sample.id(2)
        sample.project(:id => 1, :name => 'A & B')
        sample.category(:id => 3, :name => 'C & D')
        sample.title('Hello & <world>')
        sample.description(nil)
        sample.created_on(Time.utc(2024, 1, 2, 3, 4, 5))
        sample.updated_on(Time.utc(2024, 1, 3, 4, 5, 6))
      end
      sample.output ==
        '<?xml version="1.0" encoding="UTF-8"?>' \
        '<document><id>2</id><project id="1" name="A &amp; B"/>' \
        '<category id="3" name="C &amp; D"/>' \
        '<title>Hello &amp; &lt;world&gt;</title><description/>' \
        '<created_on>2024-01-02T03:04:05Z</created_on>' \
        '<updated_on>2024-01-03T04:05:06Z</updated_on></document>'
    rescue NameError, IOError, SystemCallError, TypeError, ArgumentError, KeyError
      false
    end
  end
end
