# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../test_helper'

class ApplicationControllerWikiExtensionsEmoticonGuardTest < ActiveSupport::TestCase
  def setup
    @controller = ApplicationController.new
  end

  test 'accepts only a bounded PNG basename assembled by the plugin action' do
    accepted = [['smile', 'png'], ['smile.png', nil]]
    rejected = [
      ['../other.png', nil], ['..\\other.png', nil], ['other.txt', nil],
      [['smile'], 'png'], ['smile', ['png']], ['smile' * 100, 'png'],
      ['smile.png', 'txt']
    ]

    accepted.each do |name, format|
      assert @controller.send(:safe_wiki_extensions_emoticon_name?, name, format)
    end
    rejected.each do |name, format|
      assert_not @controller.send(:safe_wiki_extensions_emoticon_name?, name, format)
    end
  end

  test 'installs the inherited callback before regular application callbacks' do
    callbacks = ApplicationController._process_action_callbacks.map(&:filter)
    assert_equal :guard_wiki_extensions_emoticon, callbacks.first
  end
end
