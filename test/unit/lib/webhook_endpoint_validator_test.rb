# frozen_string_literal: true

# Redmine - project management software
# Copyright (C) 2006-  Jean-Philippe Lang
#
# This program is free software; you can redistribute it and/or
# modify it under the terms of the GNU General Public License
# as published by the Free Software Foundation; either version 2
# of the License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program; if not, write to the Free Software
# Foundation, Inc., 51 Franklin Street, Fifth Floor, Boston, MA  02110-1301, USA.

require_relative '../../test_helper'
require 'stringio'

class WebhookEndpointValidatorTest < ActiveSupport::TestCase
  class TestModel
    include ActiveModel::Validations
    attr_accessor :url

    def initialize(url)
      self.url = url
    end

    validates :url, webhook_endpoint: true
  end

  setup do
    WebhookEndpointValidator.class_eval do
      @blocked_hosts = nil
    end
  end

  test "should validate url" do
    Redmine::Configuration.with('webhook_blocklist' => ['*.example.org', '10.0.0.0/8', '192.168.0.0/16']) do
      %w[
        mailto:user@example.com
        foobar
        example.com
        file://example.com
        https://x.example.org/
        http://x.example.org/
        http://missinghost.invalid
      ].each do |url|
        assert_not WebhookEndpointValidator.safe_webhook_uri?(url), "#{url} should be invalid"
        record = TestModel.new url
        assert_not record.valid?
        assert record.errors[:url].any?
      end

      assert WebhookEndpointValidator.safe_webhook_uri? 'https://example.com/some/webhook?foo=bar'
      record = TestModel.new 'https://example.com/some/webhook?foo=bar'
      assert record.valid?, record.errors.inspect
    end
  end

  test "should validate IPs" do
    assert_not_empty WebhookEndpointValidator.ips_for_uri("https://example.com")

    %w[
      127.0.0.1
      ::ffff:127.0.0.1
      localhost
    ].each do |host|
      assert_empty WebhookEndpointValidator.ips_for_uri("https://#{host}")
      assert_nil WebhookEndpointValidator.valid_ips(host)
    end

    %w[
      missinghost.invalid
    ].each do |host|
      assert_empty WebhookEndpointValidator.ips_for_uri("https://#{host}")
      assert_raises(SocketError) { WebhookEndpointValidator.valid_ips(host) }
    end
  end

  test "should omit URL content from failed endpoint validation logs" do
    url = 'https://user:pass@example.com/hook?marker=private-value'
    malformed_url = 'https://user:pass@bad host/hook'
    original_logger = Rails.logger
    log = StringIO.new
    Rails.logger = ActiveSupport::Logger.new(log)
    WebhookEndpointValidator.stubs(:valid_ips).raises(SocketError)

    assert_empty WebhookEndpointValidator.ips_for_uri(url)
    assert_not WebhookEndpointValidator.safe_webhook_uri?(url)
    assert_empty WebhookEndpointValidator.ips_for_uri(malformed_url)
    assert_not WebhookEndpointValidator.safe_webhook_uri?(malformed_url)
    assert_includes log.string, 'Could not find IPs for webhook URI'
    assert_includes log.string, 'Webhook URI failed safety checks'
    assert_not_includes log.string, 'user:pass@'
    assert_not_includes log.string, 'private-value'
  ensure
    Rails.logger = original_logger
  end

  test "should validate ports" do
    %w[
      http://example.com:22
      http://example.com:1
    ].each do |url|
      assert_not WebhookEndpointValidator.safe_webhook_uri?(url), "#{url} should be invalid"
    end

    %w[
      http://example.com
      http://example.com:80
      http://example.com:443
      http://example.com:8080
    ].each do |url|
      assert WebhookEndpointValidator.safe_webhook_uri?(url), "#{url} should be valid"
    end
  end

  test "should validate ip addresses" do
    Redmine::Configuration.with('webhook_blocklist' => ['*.example.org', '10.0.0.0/8', '192.168.0.0/16']) do
      %w[
        127.0.0.0
        127.0.0.1
        2130706433
        0177.0.1
        0x7f000001
        127.0.0.01
        127.1

        10.0.0.0
        10.0.1.0
        169.254.1.9
        192.168.2.1
        224.0.0.1
        ::1/128
        [::1]
        fe80::123
        [fe80::123]

        0.0.0.0
        ::
        [::]

        [::ffff:127.0.0.1]
        [::ffff:7f00:1]
      ].each do |ip|
        assert_not WebhookEndpointValidator.safe_webhook_uri? ip
        h = TestModel.new "http://#{ip}"
        assert_not h.valid?, "IP #{ip} should be invalid"
        assert h.errors[:url].any?
      end
    end

    %w[
      [2606:4700:4700::1111]
      8.8.8.8
    ].each do |host|
      h = TestModel.new "http://#{host}"
      assert h.valid?, "URI host #{host} should be valid"
    end
  end

  test "should reject internal networks by default" do
    %w[
      10.0.0.1
      100.64.0.1
      172.16.0.1
      192.168.1.1
      198.18.0.1
      192.0.0.1
      192.0.2.1
      198.51.100.1
      203.0.113.1
      [fc00::1]
      [fec0::1]
      [2001:db8::1]
      [2002:a00:1::1]
      [64:ff9b::a00:1]
      [::ffff:10.0.0.1]
      224.1.0.1
      240.0.0.1
    ].each do |host|
      assert_not WebhookEndpointValidator.safe_webhook_uri?("http://#{host}/hook"), host
      assert_empty WebhookEndpointValidator.ips_for_uri("http://#{host}/hook"), host
    end
  end

  test "should allow only configured internal network" do
    Redmine::Configuration.with('webhook_allowed_internal_networks' => ['10.20.0.0/16']) do
      assert WebhookEndpointValidator.safe_webhook_uri?('http://10.20.1.2/hook')
      assert_not WebhookEndpointValidator.safe_webhook_uri?('http://10.21.1.2/hook')
      assert_not WebhookEndpointValidator.safe_webhook_uri?('http://127.0.0.1/hook')
    end
  end

  test "should let blocklist override an internal network allowance" do
    Redmine::Configuration.with(
      'webhook_allowed_internal_networks' => ['10.20.0.0/16'],
      'webhook_blocklist' => ['10.20.1.0/24']
    ) do
      assert_not WebhookEndpointValidator.safe_webhook_uri?('http://10.20.1.2/hook')
      assert WebhookEndpointValidator.safe_webhook_uri?('http://10.20.2.2/hook')
    end
  end
end
