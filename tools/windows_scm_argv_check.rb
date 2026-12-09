# frozen_string_literal: true

require 'rbconfig'
require 'rubygems'

abort 'This check requires Windows Ruby' unless Gem.win_platform?
abort 'Ruby 3.3.14 is required' unless RUBY_VERSION == '3.3.14'

ENV['R'] = '" & echo REDMINE_ARGV_MARK & echo "'

arguments = [
  'HEAD:ordinary file & name',
  'HEAD:path" & echo REDMINE_ARGV_MARK & echo "%R%'
]

arguments.each do |argument|
  output = IO.popen(
    [RbConfig.ruby, '-e', 'STDOUT.binmode; STDOUT.write(ARGV.fetch(0))', argument],
    'r+'
  ) do |io|
    io.set_encoding('ASCII-8BIT')
    io.close_write
    io.read
  end

  abort 'Child Ruby failed' unless $?.success?
  abort 'Child Ruby received a modified argument' unless output.b == argument.b
end

puts 'Native Windows Ruby preserved both SCM arguments'
