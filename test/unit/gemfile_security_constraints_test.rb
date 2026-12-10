# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'bundler'
require 'minitest/autorun'

class GemfileSecurityConstraintsTest < Minitest::Test
  def test_mail_excludes_the_vulnerable_release_and_keeps_the_2_9_series
    requirement = dependency_requirement('mail')

    assert_equal false, requirement.satisfied_by?(Gem::Version.new('2.9.0'))
    assert requirement.satisfied_by?(Gem::Version.new('2.9.1'))
    assert_equal false, requirement.satisfied_by?(Gem::Version.new('2.10.0'))
  end

  def test_rack_excludes_both_vulnerable_version_ranges
    requirement = dependency_requirement('rack')

    assert_equal false, requirement.satisfied_by?(Gem::Version.new('3.1.3'))
    assert_equal false, requirement.satisfied_by?(Gem::Version.new('3.2.8'))
    assert requirement.satisfied_by?(Gem::Version.new('3.2.9'))
  end

  private

  def dependency_requirement(name)
    dependency = Bundler.definition.dependencies.find { |candidate| candidate.name == name }
    assert dependency, "Expected Gemfile to declare #{name}"
    dependency.requirement
  end
end
