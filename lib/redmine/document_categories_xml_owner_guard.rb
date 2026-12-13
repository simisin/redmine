# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'digest'
require 'redmine/issue_priorities_xml_owner_guard'
require 'redmine/document_categories_json_owner_guard'

module Redmine
  module DocumentCategoriesXmlOwnerGuard
    CONTROLLER_SHA256 = '4fed910bb9944e710084910062241437df45c1cf4b0b8607c142cc4fe0f3cf3c'
    SOURCE_SHA256 = {
      'config/application.rb' => '6cdc7384c24f20230c56fd9333fb0b632dffda279939a788c8fb24cc0e403288',
      'config/initializers/inflections.rb' => 'a7355bed3b2b87186405c433cd1aa0c78b0d2746c570193bf65e2a0acf389366',
      'app/views/enumerations/index.api.rsb' => 'd4070c8a3a4ea9702e73a12dc991a4c8a7aac96278b33265134031d1fbdc24ba',
      'lib/redmine/views/builders/xml.rb' => 'a8d09c813a45635fe6730f96f2884107ba14a1c10d07beee4baae70368463273',
      'lib/redmine/issue_priorities_xml_owner_guard.rb' => 'eaaa1207887af8a0c8e338983d529c6662687e67785d6875fbf34e6e757b1668',
      'lib/redmine/document_categories_json_owner_guard.rb' => 'cfba5ae3d44f3523bb7e9380aba73232af3d550e6898ebf1a1539b230e4c0d21'
    }.freeze

    def self.current?(controller)
      controller_file = Rails.root.join('app/controllers/enumerations_controller.rb').to_s
      return false unless Digest::SHA256.file(controller_file).hexdigest == CONTROLLER_SHA256
      return false unless SOURCE_SHA256.all? do |path, digest|
        Digest::SHA256.file(Rails.root.join(path)).hexdigest == digest
      end
      return false unless Redmine::IssuePrioritiesXmlOwnerGuard.current?(controller) &&
                          Redmine::DocumentCategoriesJsonOwnerGuard.current?(controller)
      return false unless DocumentCategory.name == 'DocumentCategory' &&
                          DocumentCategory.name.underscore == 'document_category' &&
                          DocumentCategory.name.underscore.pluralize == 'document_categories'

      methods = [
        :index, :track_python_document_categories_xml_sql, :python_document_categories_xml_preflight?, :python_enumeration_xml_preflight?, :python_enumeration_xml_digest
      ]
      return false unless methods.all? do |name|
        method = EnumerationsController.instance_method(name)
        method.owner == EnumerationsController && method.source_location&.first == controller_file
      end

      empty = Redmine::Views::Builders::Xml.new(controller.request, controller.response)
      empty.array(DocumentCategory.name.underscore.pluralize) {nil}
      return false unless empty.output ==
                          '<?xml version="1.0" encoding="UTF-8"?><document_categories type="array"></document_categories>'

      sample = Redmine::Views::Builders::Xml.new(controller.request, controller.response)
      sample.array(DocumentCategory.name.underscore.pluralize) do
        sample.__send__(DocumentCategory.name.underscore) do
          sample.id(1)
          sample.name('日本語 & <Ready> "quoted" Ω 😀')
          sample.is_default(true)
          sample.active(false)
        end
      end
      sample.output == '<?xml version="1.0" encoding="UTF-8"?><document_categories type="array">' \
                       '<document_category><id>1</id><name>日本語 &amp; &lt;Ready&gt; "quoted" Ω 😀</name>' \
                       '<is_default>true</is_default><active>false</active></document_category></document_categories>'
    rescue ArgumentError, EncodingError, IOError, NameError, SystemCallError, TypeError
      false
    end
  end
end
