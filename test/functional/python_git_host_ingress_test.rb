# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../test_helper'
require 'open3'
require 'redmine/git_host/db_identity'
require 'redmine/git_host/sync_bridge'
require 'redmine/git_host/change_request_discovered_state_bridge'
require 'redmine/git_host/change_request_refresh_bridge'

class PythonGitHostIngressTest < ActiveSupport::TestCase
  self.use_transactional_tests = false

  setup do
    skip 'Requires the SQLite test database and Python gateway environment' unless
      ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i) && ENV['REDMINE_TEST_GIT_HOST_PYTHON'].present?

    @previous = Setting.rest_api_enabled
    Setting.rest_api_enabled = '1'
    @project = Project.find('ecookbook')
    @actor = User.find_by_login('jsmith')
    @repository = Repository::Git.create!(:project => @project, :identifier => 'gateway-project',
                                          :url => '/tmp/gateway-project.git')
    @connection = GitHostConnection.new(
      :project => @project, :repository => @repository, :provider => 'github', :provider_instance => 'github.com',
      :external_repository_id => '345', :sync_enabled => true
    )
    @connection.secret = SecureRandom.hex(20)
    Redmine::GitHost::RepositoryLock.with_lock(@repository.id) {@connection.save!}
  end

  teardown do
    @connection&.destroy! if @connection&.persisted?
    @repository&.destroy!
    Setting.rest_api_enabled = @previous if @previous
  end

  def test_standalone_ingress_and_connection_lifecycle_on_a_rails_database
    payload = {
      :number => 7, :action => 'opened',
      :repository => {:id => 345, :full_name => 'team/project', :html_url => 'https://github.com/team/project'},
      :pull_request => {:number => 7, :state => 'open', :merged => false,
                        :title => 'Review #1', :updated_at => '2026-12-01T10:00:00Z'}
    }
    body = JSON.generate(payload)
    signature = OpenSSL::HMAC.hexdigest('SHA256', @connection.secret, body)
    headers = {'x-github-event' => 'pull_request', 'x-github-delivery' => SecureRandom.uuid,
               'x-hub-signature-256' => "sha256=#{signature}"}
    replacement = SecureRandom.hex(28)
    result = native(body, headers, replacement)
    assert_equal [202, 200], result.fetch('deliveries')
    assert_equal 409, result.fetch('protected')
    assert_equal 204, result.fetch('deleted')
    assert_equal [0, 0, 0, 1], result.fetch('remaining')
    assert_equal 201, result.fetch('created')
    assert GitHostConnection.decrypt_secret(result.fetch('ciphertext')) == replacement
    assert_equal 202, result.fetch('replacement_delivery')

    response = Redmine::GitHost::Ingress.new.call(
      Redmine::GitHost::BodyGate::BOUNDED_BODY_KEY => body,
      Redmine::GitHost::Ingress::TLS_VERIFIED_KEY => true,
      Redmine::GitHost::Ingress::RAW_HEADERS_KEY => headers.to_a,
      'action_dispatch.request.path_parameters' => {:project_id => @project.identifier, :public_id => @connection.public_id}
    )
    assert_equal 202, response.first
    delivery = @connection.deliveries.sole
    event = @connection.change_request_events.sole
    refresh = GitHostChangeRequestRefreshRequest.find_by!(:git_host_change_request_event_id => event.id)
    assert_equal [delivery.delivery_id, delivery.body_sha256, delivery.replay_key, delivery.sync_status,
                  event.number, event.title, event.state, event.action, event.url, event.event_at.utc.iso8601,
                  refresh.db_identity_sha256, refresh.status, refresh.attempt_count], result.fetch('stored')
    # Python checks new provider samples against wall time, even in suites that run for more than five minutes.
    travel_back {compare_workers(refresh)}
  end

  def test_python_and_rails_import_the_same_signed_git_history
    Dir.mktmpdir do |folder|
      path, head = push_fixture(folder, 'prepare')
      @repository.update!(:url => path)
      delivery = @connection.deliveries.create!(
        :delivery_id => SecureRandom.uuid, :body_sha256 => 'a' * 64, :replay_key => 'body:' + 'a' * 64,
        :received_at => Time.current, :sync_status => 'pending', :ref => 'refs/heads/main', :after_sha => head
      )
      native = push_fixture(folder, 'import', delivery.id)
      registry = mock('mirror registry')
      registry.expects(:validate_repository!).with(@repository).returns(path)
      Redmine::GitHost::MirrorRegistry.stubs(:new).returns(registry)
      assert_equal 'completed', Redmine::GitHost::SyncBridge.import(delivery.id, nil)[:status]
      assert_equal @repository.reload.git_host_checkpoint_sha, native.fetch('checkpoint')
      assert_equal @repository.extra_info['heads'], YAML.safe_load(native.fetch('extra'))['heads']
      changesets = @repository.changesets.reorder(:scmid).map do |row|
        [
          row.revision, row.scmid, row.committer, row.committed_on.utc.iso8601, row.commit_date.iso8601,
          row.comments, row.user_id, row.parents.pluck(:scmid).sort, row.filechanges.pluck(:action, :path).sort,
          row.issues.pluck(:id).sort
        ]
      end
      assert_equal 4, changesets.size
      assert_equal changesets, native.fetch('history')
    end
  end

  private

  def push_fixture(folder, operation, delivery_id = nil)
    script = <<~PYTHON
      import json, sqlite3, sys
      from contextlib import closing
      from datetime import datetime
      from pathlib import Path
      sys.path.insert(0, str(Path.cwd()))
      from python_tests.test_native_git_push import fixture, extend, native_worker
      root = Path(sys.argv[1]).resolve()
      if sys.argv[2] == "prepare":
          work, mirror, first = fixture(root)
          print(json.dumps([str(mirror), extend(work)]))
          sys.exit(0)
      cid, rid, did = json.load(sys.stdin)
      database, locks, registry = root / "test.db", root / "locks", root / "registry"
      locks.mkdir(mode=0o700)
      registry.write_text(json.dumps({"version":1, "repositories":{str(rid):str(root/"mirrors"/"example.git")}}))
      registry.chmod(0o600)
      with closing(sqlite3.connect(Path(sys.argv[3]).as_uri()+"?mode=ro",uri=True)) as source:
          with closing(sqlite3.connect(database)) as db:
              source.backup(db)
              db.execute("PRAGMA journal_mode=DELETE")
      worker = native_worker(database, registry, locks, root / "mirrors")
      summary = worker.run_target(cid, rid, did)
      if summary["completed"] != 1:
          raise RuntimeError(summary)
      with closing(sqlite3.connect(database)) as db:
          checkpoint, extra = db.execute("SELECT git_host_checkpoint_sha,extra_info FROM repositories WHERE id=?",(rid,)).fetchone()
          history = []
          for row in db.execute("""SELECT id,revision,scmid,committer,committed_on,commit_date,comments,user_id
              FROM changesets WHERE repository_id=? ORDER BY scmid""", (rid,)):
              key = (row[0],)
              parents = db.execute("""SELECT c.scmid FROM changeset_parents p JOIN changesets c ON p.parent_id=c.id
                                      WHERE p.changeset_id=? ORDER BY c.scmid""", key)
              files = db.execute("SELECT action,path FROM changes WHERE changeset_id=? ORDER BY action,path", key)
              issues = db.execute("SELECT issue_id FROM changesets_issues WHERE changeset_id=? ORDER BY issue_id", key)
              history.append([*row[1:4], datetime.fromisoformat(row[4]).isoformat()+"Z", *row[5:],
                              [r[0] for r in parents], list(files), [r[0] for r in issues]])
          print(json.dumps(dict(checkpoint=checkpoint, extra=extra, history=history)))
    PYTHON
    output, error, status = Open3.capture3(
      ENV.fetch('REDMINE_TEST_GIT_HOST_PYTHON'), '-I', '-B', '-c', script, folder, operation,
      Rails.root.join(ActiveRecord::Base.connection_db_config.database).to_s,
      :stdin_data => JSON.generate([@connection.id, @repository.id, delivery_id])
    )
    assert status.success?, error
    JSON.parse(output)
  end

  def compare_workers(refresh)
    page = Redmine::GitHost::ChangeRequestProviderSnapshotBridge
    discovery = Redmine::GitHost::ChangeRequestDiscoverySnapshotBridge
    state = Redmine::GitHost::ChangeRequestDiscoveredStateBridge
    meta = {
      :connection_id => @connection.id, :project_id => @project.id,
      :provider => 'github', :provider_instance => 'github.com', :external_repository_id => '345',
      :repository_path => 'team/project', :external_project_id => nil
    }
    full = meta.merge(:token_file => '/unused/token')
    digest = discovery.binding_sha256(full)
    source = SecureRandom.uuid
    observation = SecureRandom.uuid
    now = Time.current.utc
    checked = now.iso8601
    rows = page.parse_rows("7:closed:#{now.strftime('%Y%m%dT%H%M%SZ')}")
    page.persist(meta, refresh.run_id, 6, false, rows, page.binding_sha256(meta),
                 page.page_sha256(meta, refresh.run_id, 6, false, rows))
    items = discovery.parse_rows('0:7:1')
    discovery.persist(full, source, 'open', 1, checked, items, digest,
                      discovery.result_sha256(full, source, 'open', 1, checked, items))
    state.persist(full, source, observation, 7, 'closed', checked, digest,
                  state.provider_input_sha256(full, source, observation, 7, 'closed', checked))
    input = [@connection.id, @project.id, source, observation, checked]
    output, error, status = Open3.capture3(
      ENV.fetch('REDMINE_TEST_GIT_HOST_PYTHON'), '-I', '-B', Rails.root.join('python_tests/git_host_worker_comparison.py').to_s,
      Rails.root.join(ActiveRecord::Base.connection_db_config.database).to_s, :stdin_data => JSON.generate(input)
    )
    assert status.success?, error
    result = JSON.parse(output)
    expected = {
      :queued => Redmine::GitHost::ChangeRequestRefreshBridge.next_request(@connection.id),
      :page => Redmine::GitHost::ChangeRequestReadbackBridge.known_page(@connection.id, 6),
      :snapshot => page.lookup(meta, refresh.run_id, page.binding_sha256(meta)),
      :discovery => discovery.lookup(full, source, 'open', digest),
      :observation => state.lookup(full, source, observation, 7, digest)
    }
    expected.each {|key, value| assert_equal JSON.parse(JSON.generate(value)), result.fetch(key.to_s)}
    assert_equal 'completed', result.dig('complete', 'status')
    assert_equal 'idle', result.dig('next', 'status')
    assert_equal result.dig('snapshot', 'receipt', 'requests'), result.dig('new_page', 'receipt', 'requests')
    assert_equal result.dig('discovery', 'receipt', 'requests'), result.dig('new_discovery', 'receipt', 'requests')
    assert_equal 'different', result.dig('new_state', 'receipt', 'comparison')
  end

  def native(body, headers, replacement)
    script = <<~PYTHON
      import base64, hashlib, hmac, json, sqlite3, sys, tempfile
      from contextlib import closing
      from datetime import datetime
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_core_git_host import GitHostCore
      key, api, actor, cid, rid, public, body, headers, replacement = json.load(sys.stdin)
      headers = {k.encode(): v.encode() for k, v in headers.items()}
      index = "/projects/ecookbook/git_host_connections"
      path = index + "/" + public + "/deliveries"
      with tempfile.TemporaryDirectory() as folder:
          database = Path(folder).resolve() / "copy.sqlite3"
          locks = database.parent / "locks"
          locks.mkdir(mode=0o700)
          with closing(sqlite3.connect(Path(sys.argv[2]).as_uri() + "?mode=ro", uri=True)) as source:
              with closing(sqlite3.connect(database)) as db:
                  source.backup(db)
                  db.execute("PRAGMA journal_mode=DELETE")
                  db.execute("UPDATE users SET admin=1 WHERE id=?", (actor,))
                  db.commit()
          core = GitHostCore(database, secret_key=base64.b64decode(key), link_locks=locks)
          result = {"deliveries": [core.delivery(path, headers, body.encode()) for _ in range(2)]}
          def request(method, target, data=b""):
              return core.handle(method, target, api.encode(), data, b"application/json", 2097152)
          with closing(sqlite3.connect(database)) as db:
              values = list(db.execute("""
                  SELECT d.delivery_id,d.body_sha256,d.replay_key,d.sync_status,e.number,e.title,e.state,e.action,e.url,
                         e.event_at,q.db_identity_sha256,q.status,q.attempt_count
                  FROM git_host_deliveries d JOIN git_host_change_request_events e ON e.git_host_delivery_id=d.id
                  JOIN git_host_change_request_refresh_requests q ON q.git_host_change_request_event_id=e.id
                  WHERE d.git_host_connection_id=?""", (cid,)).fetchone())
              values[9] = datetime.fromisoformat(values[9]).isoformat(timespec="seconds")+"Z"
              result["stored"] = values
              with db:
                  db.execute("""INSERT INTO git_host_push_head_apply_policies
                      (git_host_connection_id,deployment_id,generation,policy_sha256,enabled,created_at,updated_at)
                      VALUES(?, 'fixture', 1, ?, 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)""", (cid, "a"*64))
              result["protected"] = request("DELETE", index + "/" + str(cid))[0]
              with db:
                  db.execute("DELETE FROM git_host_push_head_apply_policies WHERE git_host_connection_id=?", (cid,))
              result["deleted"] = request("DELETE", index + "/" + str(cid))[0]
              tables = ("git_host_deliveries", "git_host_change_request_events", "git_host_change_request_refresh_requests")
              result["remaining"] = [db.execute("SELECT count(*) FROM "+t+" WHERE git_host_connection_id=?", (cid,)).fetchone()[0]
                                     for t in tables] + [db.execute("SELECT git_host_reference_only FROM repositories WHERE id=?", (rid,)).fetchone()[0]]
              attrs = dict(provider="github", secret=replacement, sync_enabled=True, provider_instance="github.com",
                           external_repository_id="345", repository_id=rid)
              status, data = request("POST", index, json.dumps({"connection": attrs}).encode())
              result["created"] = status
              if status == 201:
                  item = json.loads(data)
                  result["ciphertext"] = db.execute("SELECT secret_ciphertext FROM git_host_connections WHERE id=?",
                                                    (item["id"],)).fetchone()[0]
                  headers[b"x-hub-signature-256"] = b"sha256=" + hmac.new(replacement.encode(), body.encode(), hashlib.sha256).hexdigest().encode()
                  result["replacement_delivery"] = core.delivery(item["delivery_path"], headers, body.encode())
          print(json.dumps(result))
    PYTHON
    key = Rails.application.key_generator.generate_key('redmine-git-host-secret-v1', 32)
    database = Rails.root.join(ActiveRecord::Base.connection_db_config.database)
    input = [Base64.strict_encode64(key), @actor.api_key, @actor.id, @connection.id, @repository.id,
             @connection.public_id, body, headers, replacement]
    output, error, status = Open3.capture3(
      ENV.fetch('REDMINE_TEST_GIT_HOST_PYTHON'), '-I', '-B', '-c', script, Rails.root.join('tools').to_s,
      database.to_s, :stdin_data => JSON.generate(input)
    )
    assert status.success?, error
    JSON.parse(output)
  end
end
