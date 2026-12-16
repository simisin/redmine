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
      MAX_OUTPUT = 160 * 1024
      TIMEOUT_SECONDS = 2
      PIXELS = %w[start bar_start end bar_end bar_progress_end bar_late_end].freeze

      class << self
        def for_chart(gantt, zoom, months: nil)
          python = ENV['REDMINE_GANTT_PYTHON']
          return unless python&.start_with?('/') && zoom.is_a?(Integer) && zoom.between?(1, 16)
          return unless Redmine::PluginLoader.directories == [] && Redmine::Plugin.registered_plugins.empty?
          return if gantt.issues.size > MAX_ROWS

          if months
            first = gantt.date_from
            months = nil unless months.between?(1, 24) && first.year.between?(1585, 9997) &&
                                first.day == 1 && gantt.date_to == (first >> months) - 1
          end

          rows = gantt.issues.filter_map {|issue| visible_row(gantt, issue)}.uniq
          return if rows.empty? && !months

          chart = {
            :date_from => gantt.date_from.iso8601, :date_to => gantt.date_to.iso8601,
            :today => User.current.today.iso8601, :zoom => zoom,
            :rows => rows.map {|first, last, ratio| [first.iso8601, last.iso8601, ratio]}
          }
          chart[:months] = months if months
          data = run(python, JSON.generate(chart))
          return unless data

          width = (gantt.date_to - gantt.date_from + 1).to_i * zoom
          results = JSON.parse(data)
          if months
            return unless results.is_a?(Hash) && results.keys.sort == %w[bars calendar]
            return unless valid_calendar?(results['calendar'], width, months, zoom)

            bars = decode(results['bars'], rows, width)
            yield results['calendar'] if bars && block_given?
            bars
          else
            decode(results, rows, width)
          end
        rescue JSON::ParserError
          nil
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

        def decode(results, rows, width)
          return unless results.is_a?(Array) && results.size == rows.size

          return unless results.all? {|bar| bar.nil? || valid_bar?(bar, width)}

          coords = {}
          results.each_with_index do |bar, index|
            coords[rows[index]] = bar.transform_keys(&:to_sym) if bar
          end
          coords
        end

        def valid_calendar?(grid, width, months, zoom)
          return false unless grid.is_a?(Hash) && grid.keys.sort == %w[days months next previous today weeks]
          return false unless grid['today'].nil? || integers?([grid['today']], [0...width])
          return false unless %w[previous next].all? {|key| integers?(grid[key], [1..9999, 1..12])}
          return false unless grid['months'].is_a?(Array) && grid['months'].size == months
          return false unless cells?(grid['months'], width, zoom, [1585..9999, 1..12])

          weeks = grid['weeks']
          return false unless zoom >= 4 ? cells?(weeks, width, zoom, [0..53]) : weeks == []

          days = grid['days']
          return false unless days.is_a?(Array) && days.size == (zoom >= 8 ? width / zoom : 0)

          days.each_with_index.all? do |day, index|
            integers?(day, [0...width, 1..31, 1..7]) && day.first == index * zoom
          end
        end

        def cells?(cells, width, zoom, labels)
          return false unless cells.is_a?(Array)

          left = 0
          cells.all? do |cell|
            next false unless integers?(cell, [0...width, 0...width, *labels])
            next false unless cell.first == left && ((cell[1] + 1) % zoom).zero?

            left += cell[1] + 1
          end && left == width
        end

        def integers?(values, bounds)
          values.is_a?(Array) && values.size == bounds.size &&
            values.each_with_index.all? {|value, i| value.is_a?(Integer) && bounds[i].cover?(value)}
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
