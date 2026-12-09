# frozen_string_literal: true

require 'commonmarker'

version = Gem.loaded_specs.fetch('commonmarker').version
requirement = Gem::Requirement.new('~> 2.10.1')
abort "Unexpected Commonmarker version: #{version}" unless requirement.satisfied_by?(version)

html = Commonmarker.to_html('# Native extension', options: { extension: { header_ids: nil } })
abort 'Commonmarker native render failed' unless html.include?('<h1>Native extension</h1>')

puts "Commonmarker #{version} native load and render passed"
