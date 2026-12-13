# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'digest'
require 'redmine/document_categories_xml_owner_guard'
require 'redmine/time_entry_activities_json_owner_guard'

module Redmine
  module TimeEntryActivitiesXmlOwnerGuard
    CONTROLLER_SHA256 = 'e52cd0bcc1a49049b7115f5653669ecde75731518256bcfd2964a28283a86188'
    SOURCE_SHA256 = {
      'config/application.rb' => '6cdc7384c24f20230c56fd9333fb0b632dffda279939a788c8fb24cc0e403288',
      'config/initializers/inflections.rb' => 'a7355bed3b2b87186405c433cd1aa0c78b0d2746c570193bf65e2a0acf389366',
      'app/views/enumerations/index.api.rsb' => 'd4070c8a3a4ea9702e73a12dc991a4c8a7aac96278b33265134031d1fbdc24ba',
      'lib/redmine/views/builders/xml.rb' => 'a8d09c813a45635fe6730f96f2884107ba14a1c10d07beee4baae70368463273',
      'lib/redmine/document_categories_xml_owner_guard.rb' => '56d92ad68fd16be080982ef48d53f6b6964fab6e9e36f68150f219b75bb3fd05',
      'lib/redmine/time_entry_activities_json_owner_guard.rb' => 'e4cbe451b0ce01e075e9be9878de6d2f3582bf1f1dd746b692112b034ebc677a'
    }.freeze

    def self.current?(controller)
      controller_file = Rails.root.join('app/controllers/enumerations_controller.rb').to_s
      return false unless Digest::SHA256.file(controller_file).hexdigest == CONTROLLER_SHA256
      return false unless SOURCE_SHA256.all? do |path, digest|
        Digest::SHA256.file(Rails.root.join(path)).hexdigest == digest
      end
      return false unless Redmine::DocumentCategoriesXmlOwnerGuard.current?(controller) &&
                          Redmine::TimeEntryActivitiesJsonOwnerGuard.current?(controller)
      return false unless TimeEntryActivity.name == 'TimeEntryActivity' &&
                          TimeEntryActivity.name.underscore == 'time_entry_activity' &&
                          TimeEntryActivity.name.underscore.pluralize == 'time_entry_activities'

      methods = %i[
        index track_python_time_entry_activities_xml_sql python_time_entry_activities_xml_preflight?
        python_enumeration_xml_preflight? python_enumeration_xml_digest
      ]
      return false unless methods.all? do |name|
        method = EnumerationsController.instance_method(name)
        method.owner == EnumerationsController && method.source_location&.first == controller_file
      end

      empty = Redmine::Views::Builders::Xml.new(controller.request, controller.response)
      empty.array(TimeEntryActivity.name.underscore.pluralize) {nil}
      return false unless empty.output ==
                          '<?xml version="1.0" encoding="UTF-8"?><time_entry_activities type="array"></time_entry_activities>'

      sample = Redmine::Views::Builders::Xml.new(controller.request, controller.response)
      sample.array(TimeEntryActivity.name.underscore.pluralize) do
        sample.__send__(TimeEntryActivity.name.underscore) do
          sample.id(1)
          sample.name('日本語 & <Ready> "quoted" Ω 😀')
          sample.is_default(true)
          sample.active(false)
        end
      end
      sample.output == '<?xml version="1.0" encoding="UTF-8"?><time_entry_activities type="array">' \
                       '<time_entry_activity><id>1</id><name>日本語 &amp; &lt;Ready&gt; "quoted" Ω 😀</name>' \
                       '<is_default>true</is_default><active>false</active></time_entry_activity></time_entry_activities>'
    rescue ArgumentError, EncodingError, IOError, NameError, SystemCallError, TypeError
      false
    end
  end
end
