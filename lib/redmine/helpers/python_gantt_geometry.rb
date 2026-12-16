# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'json'
require 'open3'
require 'timeout'

module Redmine
  module Helpers
    # Compute one batch per HTML render. Rails still selects and renders every issue.
    module PythonGanttGeometry
      MAX_ROWS = 1_000
      MAX_OUTPUT = 128 * 1024
      TIMEOUT_SECONDS = 2
      PIXELS = %w[start bar_start end bar_end bar_progress_end bar_late_end].freeze

      class << self
        def for_chart(gantt, zoom)
          python = ENV['REDMINE_GANTT_PYTHON']
          return unless python&.start_with?('/') && zoom.is_a?(Integer) && zoom.between?(1, 16)
          return unless Redmine::PluginLoader.directories == [] && Redmine::Plugin.registered_plugins.empty?
          return unless gantt.issues.size.between?(1, MAX_ROWS)

          rows = gantt.issues.filter_map {|issue| visible_row(gantt, issue)}.uniq
          return if rows.empty?

          payload = JSON.generate(
            :date_from => gantt.date_from.iso8601, :date_to => gantt.date_to.iso8601,
            :today => User.current.today.iso8601, :zoom => zoom,
            :rows => rows.map {|first, last, ratio| [first.iso8601, last.iso8601, ratio]}
          )
          data = run(python, payload)
          return unless data

          decode(data, rows, (gantt.date_to - gantt.date_from + 1).to_i * zoom)
        end

        private

        def visible_row(gantt, issue)
          first = issue.start_date
          return unless first && first <= gantt.date_to
          # Do not load extra associations for rows Rails might truncate.
          return unless issue.due_date || issue.association(:fixed_version).loaded?
          return if Issue.use_status_for_done_ratio? && !issue.association(:status).loaded?

          last = issue.due_before
          [first, last, issue.done_ratio] if last && last >= gantt.date_from
        end

        def run(python, payload)
          script = Rails.root.join('tools/python_gantt_geometry_shadow.py').to_s
          Open3.popen2(python, '-I', '-S', '-B', script, :unsetenv_others => true,
                       :close_others => true, :err => File::NULL) do |input, output, worker|
            Timeout.timeout(TIMEOUT_SECONDS) do
              input.write(payload)
              input.close
              data = output.read(MAX_OUTPUT + 1)
              data if data && data.bytesize <= MAX_OUTPUT && worker.value.success?
            end
          ensure
            if worker.alive?
              begin
                Process.kill('KILL', worker.pid)
              rescue Errno::ESRCH
                # The worker exited while the pipes were closing.
              end
            end
          end
        rescue IOError, SystemCallError, Timeout::Error
          nil
        end

        def decode(data, rows, width)
          results = JSON.parse(data)
          return unless results.is_a?(Array) && results.size == rows.size

          return unless results.all? {|bar| bar.nil? || valid_bar?(bar, width)}

          coords = {}
          results.each_with_index do |bar, index|
            coords[rows[index]] = bar.transform_keys(&:to_sym) if bar
          end
          coords
        rescue JSON::ParserError
          nil
        end

        def valid_bar?(bar, width)
          return false unless bar.is_a?(Hash) && (bar.keys - PIXELS).empty?
          return false unless bar.values.all? {|pixel| pixel.is_a?(Integer) && pixel.between?(0, width)}
          return false unless bar['bar_start'] && bar['bar_end'] && bar['bar_start'] < bar['bar_end']

          bar.fetch('start', bar['bar_start']) == bar['bar_start'] &&
            bar.fetch('end', bar['bar_end']) == bar['bar_end']
        end
      end
    end
  end
end
