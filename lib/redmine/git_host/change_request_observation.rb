# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'redmine/git_host/change_request'

module Redmine
  module GitHost
    module ChangeRequestObservation
      MAX_EQUAL_TIMESTAMP_EVENTS = 100

      module_function

      def resolve(connection, number)
        return unless number.is_a?(Integer) && number.positive? && number <= ChangeRequest::MAX_NUMBER

        events = connection.change_request_events.where(number: number)
        latest = events.order(event_at: :desc, id: :desc).first
        return unless latest

        result = {
          number: number,
          authoritative: false,
          source: 'signed_event_journal',
          event_at: latest.event_at.iso8601(6)
        }
        snapshots = events.where(event_at: latest.event_at)
                          .limit(MAX_EQUAL_TIMESTAMP_EVENTS + 1)
                          .pluck(:state, :title, :url)
        return result.merge(status: 'indeterminate') if snapshots.size > MAX_EQUAL_TIMESTAMP_EVENTS

        selected = [latest.state, latest.title, latest.url]
        return result.merge(status: 'conflict') if snapshots.any? { |snapshot| snapshot != selected }

        result.merge(status: 'observed', state: latest.state, title: latest.title, url: latest.url)
      end
    end
  end
end
