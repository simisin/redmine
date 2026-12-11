# frozen_string_literal: true

require_relative '../../../../test_helper'
require 'tmpdir'
require 'socket'
require 'redmine/plugin_compatibility/redmine_logs_file_guard'

class RedmineLogsGuardActionProbe
  prepend Redmine::PluginCompatibility::RedmineLogsFileGuard::ControllerMethods

  attr_accessor :http_method, :format_html, :forgery_protection, :request_verified, :verification_error
  attr_reader :params, :calls, :head_status, :head_options

  def initialize
    @params = {}
    @calls = Hash.new(0)
    @http_method = 'POST'
    @format_html = true
    @forgery_protection = true
    @request_verified = true
  end

  [:index, :show, :download, :delete].each do |action|
    define_method(action) { @calls[action] += 1 }
  end

  def request
    self
  end

  def post?
    http_method == 'POST'
  end

  def format
    self
  end

  def html?
    format_html
  end

  def protect_against_forgery?
    forgery_protection
  end

  def verified_request?
    raise ActionController::InvalidAuthenticityToken if verification_error

    request_verified
  end

  def head(status, options = {})
    @head_status = status
    @head_options = options
  end
end

class RedmineLogsFileGuardTest < ActiveSupport::TestCase
  Guard = Redmine::PluginCompatibility::RedmineLogsFileGuard

  def setup
    @temporary = Dir.mktmpdir('redmine-logs-guard-')
    @root = File.join(@temporary, 'log')
    @sibling = File.join(@temporary, 'log-sibling')
    FileUtils.mkdir_p(@root)
    FileUtils.mkdir_p(@sibling)
    @canonical = File.realpath(@root)
  end

  def teardown
    User.current = nil
    FileUtils.rm_rf(@temporary)
  end

  def test_allowed_root_requires_the_plugin_and_rails_directories_to_match
    assert_equal [@root, @canonical], Guard.allowed_root!(plugin_root: @root, expected: @root)
    assert_raises(Guard::Rejected) do
      Guard.allowed_root!(plugin_root: @sibling, expected: @root)
    end
  end

  def test_absent_plugin_is_a_no_op_and_unsupported_version_fails_closed
    Redmine::Plugin.stubs(:installed?).with(:redmine_logs).returns(false)
    assert_nil Guard.install!

    Redmine::Plugin.stubs(:installed?).with(:redmine_logs).returns(true)
    Redmine::Plugin.stubs(:find).with(:redmine_logs).returns(Struct.new(:version).new('other'))
    assert_raises(Guard::SourceMismatch) { Guard.install! }
  end

  def test_file_target_stays_inside_the_root_and_rejects_symlinks
    valid = File.join(@root, 'valid.log')
    outside = File.join(@sibling, 'outside.log')
    link = File.join(@root, 'link.log')
    File.write(valid, 'ordinary')
    File.write(outside, 'outside')
    File.symlink(outside, link)

    directory_link = File.join(@root, 'linked_directory')
    File.symlink(@sibling, directory_link)

    assert_equal File.realpath(valid), safe_file(valid)
    [outside, link, File.join(directory_link, 'outside.log'),
     File.join(@root, '..', 'log-sibling', 'outside.log')].each do |path|
      assert_raises(Guard::Rejected) { safe_file(path) }
    end
    assert_raises(Guard::Rejected) { safe_file(@root) }
    assert_raises(Guard::Rejected) { safe_file("#{valid}\0") }
  end

  def test_each_file_action_rechecks_the_target_immediately_before_the_plugin_method
    valid = File.join(@root, 'valid.log')
    outside = File.join(@sibling, 'outside.log')
    File.write(valid, 'ordinary')
    File.write(outside, 'outside')
    Guard.stubs(:verified_root!).returns([@root, @canonical])
    User.current = User.find(1)

    [:show, :download, :delete].each do |action|
      probe = RedmineLogsGuardActionProbe.new
      probe.params[:path] = valid
      probe.public_send(action)
      assert_equal 1, probe.calls[action]

      File.delete(valid)
      File.symlink(outside, valid)
      probe.public_send(action)
      assert_equal :forbidden, probe.head_status
      assert_equal 1, probe.calls[action]
      assert File.exist?(outside)
      File.delete(valid)
      File.write(valid, 'ordinary')
    end

    User.current = User.find(2)
    [:index, :show, :download, :delete].each do |action|
      probe = RedmineLogsGuardActionProbe.new
      probe.params[:path] = valid
      probe.public_send(action)
      assert_equal :forbidden, probe.head_status
      assert_equal 0, probe.calls[action]
    end
  end

  def test_delete_requires_post_html_and_verified_csrf_before_the_plugin_method
    valid = File.join(@root, 'valid.log')
    File.write(valid, 'ordinary')
    Guard.stubs(:verified_root!).returns([@root, @canonical])
    User.current = User.find(1)

    probe = RedmineLogsGuardActionProbe.new
    probe.params[:path] = valid
    probe.http_method = 'GET'
    probe.delete
    assert_equal :method_not_allowed, probe.head_status
    assert_equal({'Allow' => 'POST'}, probe.head_options)
    assert_equal 0, probe.calls[:delete]

    probe = RedmineLogsGuardActionProbe.new
    probe.params[:path] = valid
    probe.format_html = false
    probe.delete
    assert_equal :not_acceptable, probe.head_status
    assert_equal 0, probe.calls[:delete]

    [:forgery_protection, :request_verified, :verification_error].each do |failure|
      probe = RedmineLogsGuardActionProbe.new
      probe.params[:path] = valid
      probe.public_send("#{failure}=", failure == :verification_error)
      probe.delete
      assert_equal :unprocessable_content, probe.head_status
      assert_equal 0, probe.calls[:delete]
    end

    probe = RedmineLogsGuardActionProbe.new
    probe.params[:path] = valid
    probe.delete
    assert_equal 1, probe.calls[:delete]
    assert_equal File.realpath(valid), probe.params[:path]
  end

  def test_symlinked_log_root_accepts_only_lexical_and_canonical_in_root_paths
    alias_root = File.join(@temporary, 'log_alias')
    File.symlink(@root, alias_root)
    lexical, canonical = Guard.allowed_root!(plugin_root: alias_root, expected: alias_root)
    valid = File.join(@root, 'valid.log')
    File.write(valid, 'ordinary')

    assert_equal [valid], Guard.safe_log_paths(lexical, lexical_root: lexical, canonical_root: canonical)
    assert_equal valid, Guard.safe_file_path(File.join(alias_root, 'valid.log'),
                                             lexical_root: lexical, canonical_root: canonical)
    assert_equal valid, Guard.safe_file_path(valid, lexical_root: lexical, canonical_root: canonical)
    assert_raises(Guard::Rejected) do
      Guard.safe_file_path(File.join(@sibling, 'other.log'),
                           lexical_root: lexical, canonical_root: canonical)
    end
  end

  def test_listing_keeps_ordinary_files_and_fails_closed_on_a_directory_symlink
    nested = File.join(@root, 'nested')
    FileUtils.mkdir_p(nested)
    first = File.join(@root, 'first.log')
    second = File.join(nested, 'second.log')
    File.write(first, 'first')
    File.write(second, 'second')
    File.write(File.join(@root, '.hidden'), 'hidden')

    assert_equal [first, second].sort, safe_list.sort

    File.symlink(@sibling, File.join(@root, 'outside_directory'))
    assert_raises(Guard::Rejected) { safe_list }
  end

  def test_listing_rejects_cycles_and_other_file_types
    nested = File.join(@root, 'nested')
    FileUtils.mkdir_p(nested)
    File.symlink(@root, File.join(nested, 'cycle'))
    assert_raises(Guard::Rejected) { safe_list }
    File.delete(File.join(nested, 'cycle'))

    socket = File.join(@root, 'not_a_log')
    server = UNIXServer.new(socket)
    assert_raises(Guard::Rejected) { safe_list }
  ensure
    server&.close
  end

  def test_listing_rejects_depth_entry_and_time_limits
    nested = @root
    (Guard::MAX_DEPTH + 1).times do |index|
      nested = File.join(nested, "level#{index}")
      Dir.mkdir(nested)
    end
    assert_raises(Guard::Rejected) { safe_list }
    FileUtils.remove_entry(File.join(@root, 'level0'))

    (Guard::MAX_ENTRIES + 1).times do |index|
      File.write(File.join(@root, "entry#{index}"), '')
    end
    assert_raises(Guard::Rejected) { safe_list }
    Dir.children(@root).each { |name| File.delete(File.join(@root, name)) }

    tick = 0.0
    clock = -> { tick += 0.3 }
    assert_raises(Guard::Rejected) { safe_list(clock: clock) }
  end

  private

  def safe_file(path)
    Guard.safe_file_path(path, lexical_root: @root, canonical_root: @canonical)
  end

  def safe_list(**)
    Guard.safe_log_paths(@root, lexical_root: @root, canonical_root: @canonical, **)
  end
end
