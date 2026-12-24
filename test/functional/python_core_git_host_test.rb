# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../test_helper'
require 'open3'
require 'redmine/git_host/change_request_reconciliation_evidence'
require 'redmine/git_host/issue_link_service'

class PythonCoreGitHostTest < Redmine::ControllerTest
  tests GitHostConnectionsController
  self.use_transactional_tests = false

  setup do
    skip 'Native Git host storage uses SQLite' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    @previous_rest = Setting.rest_api_enabled
    Setting.rest_api_enabled = '1'
    @project = Project.find('ecookbook')
    @actor = User.find_by_login('jsmith')
    @request.env[Redmine::GitHost::Ingress::TLS_VERIFIED_KEY] = true
    @request.headers['X-Redmine-API-Key'] = @actor.api_key
    @repository = Repository::Git.create!(:project => @project, :identifier => 'native-journal',
                                          :url => '/tmp/native-journal.git')
    @connection = GitHostConnection.new(
      :project => @project, :provider => 'github', :repository => @repository,
      :provider_instance => 'github.com', :external_repository_id => '345', :sync_enabled => true
    )
    @connection.secret = 'synthetic-secret-value'
    Redmine::GitHost::RepositoryLock.with_lock(@repository.id) {@connection.save!}
    @index = "/projects/#{@project.identifier}/git_host_connections"
    @events = "#{@index}/#{@connection.id}/change_requests"
    @links = "/projects/#{@project.identifier}/issues/1/git_host_change_requests"
    prepare_snapshot
  end

  teardown do
    @connection&.destroy! if @connection&.persisted?
    @repository&.destroy!
    Setting.rest_api_enabled = @previous_rest if @previous_rest
  end

  def test_management_reads_match_native_json
    paths = [@index, @events, "#{@events}/7/observation", "#{@events}/7/reconciliation_evidence"]
    results, = native(paths.map {|path| [path, nil]})
    params = {:project_id => @project.identifier, :id => @connection.id}
    get :index, :params => {:project_id => @project.identifier}, :format => :json
    assert_response :success
    assert_equal [200, JSON.parse(response.body)], results[0]
    get :change_requests, :params => params, :format => :json
    assert_response :success
    assert_equal [200, JSON.parse(response.body)], results[1]
    get :change_request_observation, :params => params.merge(:number => '7'), :format => :json
    assert_response :success
    assert_equal [200, JSON.parse(response.body)], results[2]
    evidence = Redmine::GitHost::ChangeRequestReconciliationEvidence.read(
      project_id: @project.id, connection_id: @connection.id, number: 7, actor_id: @actor.id
    )
    assert_equal 'observed_match', evidence[:evidence_status]
    assert_equal [200, evidence.as_json], results[3]
  end

  def test_native_link_commands_match_rails_receipts_and_digests
    activate = {'active' => true, 'command_id' => SecureRandom.uuid, 'connection_id' => @connection.id,
                'expected_version' => 0, 'number' => 7}
    remove = activate.merge('active' => false, 'command_id' => SecureRandom.uuid, 'expected_version' => 1)
    sequence = [activate, activate, nil, remove, nil]
    results, receipts = native(sequence.map {|command| [@links, command]})
    service = Redmine::GitHost::IssueLinkService
    arguments = {project_id: @project.id, issue_id: 1, actor_id: @actor.id}
    sequence.zip(results).each do |command, result|
      expected = command ? service.command(**arguments, attributes: command) : service.list(**arguments)
      assert_equal [200, expected.as_json], result
    end
    assert_equal @connection.issue_link_commands.order(:id).pluck(:command_id, :payload_sha256, :result_version), receipts
    assert_equal [false, 2], @connection.issue_links.pluck(:active, :version).sole
  end

  private

  def prepare_snapshot
    now = Time.current.change(:usec => 123456)
    uid = SecureRandom.uuid
    digest = Digest::SHA256.hexdigest(uid)
    delivery = @connection.deliveries.create!(
      :delivery_id => uid, :body_sha256 => digest, :replay_key => "id:#{digest}", :received_at => now - 1.second
    )
    event = @connection.change_request_events.create!(
      :git_host_delivery => delivery, :number => 7, :title => 'Review <A>', :state => 'open',
      :action => 'opened', :url => 'https://github.com/example/project/pull/7', :event_at => now - 2.seconds
    )
    identity = Redmine::GitHost::DbIdentity.sha256(@connection)
    GitHostChangeRequestRefreshRequest.create!(
      :git_host_connection => @connection, :git_host_change_request_event => event, :number => 7,
      :run_id => SecureRandom.uuid, :db_identity_sha256 => identity, :enqueued_at => now, :status => 'pending'
    )
    run = @connection.provider_snapshot_runs.create!(
      :repository => @repository, :run_id => SecureRandom.uuid, :binding_sha256 => 'a' * 64, :page_sha256 => 'b' * 64,
      :db_identity_sha256 => identity, :after_number => 0, :has_more => false, :item_count => 1, :recorded_at => now
    )
    run.snapshots.create!(
      :git_host_connection_id => @connection.id, :number => 7, :provider_state => 'open', :fetched_at => now,
      :journal_status => 'observed', :journal_state => 'open', :journal_event_at => event.event_at, :comparison => 'same'
    )
  end

  def native(requests)
    database = Rails.root.join(ActiveRecord::Base.connection_db_config.database)
    script = <<~PYTHON
      import json, sqlite3, sys, tempfile
      from contextlib import closing
      from datetime import datetime
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      import python_core_git_host as host
      import python_core_git_links as links
      key, requests, clock, cid = json.load(sys.stdin)
      class Clock(datetime):
          @classmethod
          def now(cls, tz=None):
              return datetime.fromtimestamp(clock, tz)
      host.datetime = links.datetime = Clock
      with tempfile.TemporaryDirectory() as directory:
          database = Path(directory).resolve() / "copy.sqlite3"
          locks = database.parent / "locks"
          locks.mkdir(mode=0o700)
          with closing(sqlite3.connect(Path(sys.argv[2]).as_uri() + "?mode=ro", uri=True)) as source:
              with closing(sqlite3.connect(database)) as target:
                  source.backup(target)
                  target.execute("PRAGMA journal_mode=DELETE")
          core = host.GitHostCore(database, reconciliation=True, link_locks=locks)
          output = []
          for path, command in requests:
              method = "POST" if command else "GET"
              body = json.dumps(command).encode() if command else b""
              status, data = core.handle(method, path, key.encode(), body, b"application/json", 2097152)
              output.append([status, json.loads(data) if data else None])
          with closing(sqlite3.connect(database)) as db:
              rows = db.execute("SELECT command_id,payload_sha256,result_version "
                                "FROM git_host_change_request_issue_link_commands "
                                "WHERE git_host_connection_id=? ORDER BY id", (cid,)).fetchall()
          print(json.dumps([output, rows]))
    PYTHON
    output, error, status = Open3.capture3(
      'python3', '-I', '-S', '-B', '-c', script, Rails.root.join('tools').to_s, database.to_s,
      :stdin_data => JSON.generate([@actor.api_key, requests, Time.current.to_f, @connection.id])
    )
    assert status.success?, error
    JSON.parse(output)
  end
end
