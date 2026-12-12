# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../../../test_helper'
require 'json'
require 'openssl'
require 'timeout'
require 'redmine/git_host/ingress'

class Redmine::GitHost::RecoveryIngressRaceTest < ActiveSupport::TestCase
  self.use_transactional_tests = false

  setup do
    project = Project.find(1)
    @repository = Repository::Git.create!(
      project: project, identifier: "recovery-race-#{SecureRandom.hex(4)}", url: '/tmp/recovery-race.git'
    )
    @connection = GitHostConnection.new(
      project: project, repository: @repository, provider: 'github', provider_instance: 'github.com',
      external_repository_id: '12345', sync_enabled: true
    )
    @connection.secret = 'synthetic-secret-value'
    Redmine::GitHost::RepositoryLock.with_lock(@repository.id) { @connection.save! }
  end

  teardown do
    @connection&.deliveries&.delete_all
    @connection&.delete if @connection&.persisted?
    @repository&.destroy! if @repository&.persisted?
  end

  def test_signed_delivery_is_serialized_by_connection_row_lock
    entered = Queue.new
    release = Queue.new
    holder = Thread.new do
      ActiveRecord::Base.connection_pool.with_connection do
        GitHostConnection.transaction do
          locked = GitHostConnection.lock.find(@connection.id)
          locked.update_column(:active, true)
          entered << true
          release.pop
        end
      end
    end
    Timeout.timeout(10) { entered.pop }

    attempted = Queue.new
    receiver = Thread.new do
      ActiveRecord::Base.connection_pool.with_connection do
        attempted << true
        Redmine::GitHost::Ingress.new.call(signed_env('synthetic-race-delivery'))
      end
    rescue ActiveRecord::StatementInvalid => e
      e
    end
    Timeout.timeout(10) { attempted.pop }
    sleep 0.05
    assert receiver.alive? unless ActiveRecord::Base.connection.adapter_name == 'SQLite'
    release << true
    Timeout.timeout(10) { holder.value }
    result = Timeout.timeout(10) { receiver.value }
    if result.is_a?(Array)
      if ActiveRecord::Base.connection.adapter_name == 'SQLite'
        assert_includes [202, 503], result.first
      else
        assert_equal 202, result.first
      end
      assert_equal(result.first == 202 ? 1 : 0,
                   @connection.deliveries.where(delivery_id: 'synthetic-race-delivery', sync_status: 'pending').count)
    else
      assert_kind_of ActiveRecord::StatementInvalid, result
      assert_equal 0, @connection.deliveries.where(delivery_id: 'synthetic-race-delivery').count
    end
  ensure
    release << true if release && holder&.alive?
    holder&.join(1)
    receiver&.join(1)
  end

  def test_rotated_secret_after_first_verification_returns_401_without_delivery
    result = after_initial_verification do
      @connection.update_column(:secret_ciphertext, GitHostConnection.encrypt_secret('new-synthetic-secret'))
    end
    assert_equal 401, result.first
    assert_no_receipt
  end

  def test_changed_binding_and_disabled_sync_after_first_verification_return_503
    {
      provider: 'gitlab', external_repository_id: '99999', sync_enabled: false, active: false
    }.each do |column, value|
      original = @connection.reload.public_send(column)
      result = after_initial_verification do
        @connection.update_column(column, value)
      end
      assert_equal 503, result.first
      assert_no_receipt
      @connection.update_column(column, original)
    end
  end

  def test_change_request_binding_drift_returns_503_without_event
    result = after_initial_verification(event: 'pull_request') do
      @connection.update_column(:external_repository_id, '99999')
    end
    assert_equal 503, result.first
    assert_no_receipt
  end

  def test_project_deactivation_after_first_verification_returns_503
    project = @connection.project
    original = project.status
    result = after_initial_verification do
      project.update_column(:status, Project::STATUS_CLOSED)
    end
    assert_equal 503, result.first
    assert_no_receipt
  ensure
    project.update_column(:status, original) if project && original
  end

  def test_event_normalization_drift_after_first_verification_returns_503
    result = after_initial_verification do |env|
      event_header = env[Redmine::GitHost::Ingress::RAW_HEADERS_KEY].find do |name, _value|
        name == 'X-GitHub-Event'
      end
      event_header[1] = 'ping'
    end
    assert_equal 503, result.first
    assert_no_receipt
  end

  def test_connection_lock_error_returns_503_without_delivery
    ingress = Redmine::GitHost::Ingress.new
    connection = @connection
    ingress.stubs(:find_connection).returns(connection)
    connection.stubs(:lock!).raises(ActiveRecord::StatementInvalid, 'synthetic lock timeout')
    assert_equal 503, ingress.call(signed_env('synthetic-lock-error')).first
    assert_no_receipt
  end

  private

  def after_initial_verification(event: 'push')
    entered = Queue.new
    release = Queue.new
    ingress = Redmine::GitHost::Ingress.new
    original = ingress.method(:record_delivery)
    ingress.define_singleton_method(:record_delivery) do |*arguments|
      entered << true
      release.pop
      original.call(*arguments)
    end
    env = signed_env("synthetic-#{SecureRandom.hex(4)}", event: event)
    receiver = Thread.new do
      ActiveRecord::Base.connection_pool.with_connection do
        ingress.call(env)
      end
    end
    Timeout.timeout(10) { entered.pop }
    yield env
    release << true
    Timeout.timeout(10) { receiver.value }
  ensure
    release << true if release && receiver&.alive?
    receiver&.join(1)
  end

  def signed_env(delivery_id, event: 'push')
    body = if event == 'pull_request'
             JSON.generate(action: 'opened', number: 7,
                           repository: {id: 12345, full_name: 'owner/repo', html_url: 'https://github.com/owner/repo'},
                           pull_request: {number: 7, title: 'Synthetic request', state: 'open', merged: false,
                                          updated_at: '2026-12-10T01:02:03Z'})
           else
             JSON.generate(ref: 'refs/heads/main', after: 'b' * 40, deleted: false, forced: false,
                           repository: {id: 12345, full_name: 'owner/repo', html_url: 'https://github.com/owner/repo'})
           end
    signature = "sha256=#{OpenSSL::HMAC.hexdigest('SHA256', 'synthetic-secret-value', body)}"
    {
      'action_dispatch.request.path_parameters' => {project_id: @connection.project.identifier,
                                                    public_id: @connection.public_id},
      Redmine::GitHost::BodyGate::BOUNDED_BODY_KEY => body,
      Redmine::GitHost::Ingress::RAW_HEADERS_KEY => [
        ['X-Hub-Signature-256', signature], ['X-GitHub-Delivery', delivery_id], ['X-GitHub-Event', event]
      ],
      Redmine::GitHost::Ingress::TLS_VERIFIED_KEY => true
    }
  end

  def assert_no_receipt
    assert_equal 0, @connection.deliveries.count
    assert_equal 0, @connection.change_request_events.count
    assert_equal 0, GitHostChangeRequestRefreshRequest.where(git_host_connection_id: @connection.id).count
  end
end
