# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'digest'
require 'open3'
require 'pathname'

class Redmine::ApiTest::PythonNewsGlobalIndexCertificationTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false
  CERTIFY_TOKEN = 'synthetic-global-news-certification-token'
  CERTIFY_HEADER = 'X-Redmine-Python-News-Global-Index-Preflight'

  def setup
    super
    @saved_tz = ENV['TZ']
    @saved_mode = ENV['REDMINE_PYTHON_FRONT_NEWS_GLOBAL_INDEX_CERTIFY']
    @saved_token = ENV['REDMINE_PYTHON_FRONT_NEWS_GLOBAL_INDEX_CERTIFY_TOKEN']
    ENV['TZ'] = 'UTC'
    ENV['REDMINE_PYTHON_FRONT_NEWS_GLOBAL_INDEX_CERTIFY'] = '1'
    ENV['REDMINE_PYTHON_FRONT_NEWS_GLOBAL_INDEX_CERTIFY_TOKEN'] = CERTIFY_TOKEN
    User.current = nil
    Redmine::PluginLoader.stubs(:directories).returns([])
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    listeners = [Redmine::Hook::ViewListener.instance,
                 Redmine::PluginCompatibility::MegaCalendarIssueGuard::HeadHook.instance]
    Redmine::Hook.stubs(:listeners).returns(listeners)
  end

  def teardown
    @saved_tz.nil? ? ENV.delete('TZ') : ENV['TZ'] = @saved_tz
    @saved_mode.nil? ? ENV.delete('REDMINE_PYTHON_FRONT_NEWS_GLOBAL_INDEX_CERTIFY') : ENV['REDMINE_PYTHON_FRONT_NEWS_GLOBAL_INDEX_CERTIFY'] = @saved_mode
    @saved_token.nil? ? ENV.delete('REDMINE_PYTHON_FRONT_NEWS_GLOBAL_INDEX_CERTIFY_TOKEN') : ENV['REDMINE_PYTHON_FRONT_NEWS_GLOBAL_INDEX_CERTIFY_TOKEN'] = @saved_token
    User.current = nil
    super
  end

  test 'empty and one-row pages bind Rails selection and Python bytes' do
    require_sqlite_certification
    with_simple_news_fixture do
      with_certification_settings do
        get '/news.json'
        assert_response :ok
        empty_body = response.body.b
        assert_equal 0, response.parsed_body.fetch('total_count')
        get '/news.json', headers: {CERTIFY_HEADER => CERTIFY_TOKEN}
        assert_approved_count(0)
        assert_equal '0', response.headers['X-Redmine-Python-News-Global-Index-Project-ID']
        assert_equal empty_body, certified_body

        insert_news(1, Time.utc(2026, 12, 12, 1, 2, 3), '日本語 & <Title>')
        get '/news.json'
        assert_response :ok
        one_body = response.body.b
        get '/news.json', headers: {CERTIFY_HEADER => CERTIFY_TOKEN}
        assert_approved_count(1)
        approval = approval_headers
        assert_equal '1', approval['X-Redmine-Python-News-Global-Index-IDs']
        assert_equal one_body, certified_body(approval)

        News.where(id: 1).update_all(title: 'Changed after approval')
        output, _error, status = certification_process(approval)
        assert_not status.success?
        assert_empty output
      end
    end
  end

  test '25 rows certify and a 26th row stays on Rails' do
    require_sqlite_certification
    with_simple_news_fixture do
      with_certification_settings do
        (1..25).each do |number|
          insert_news(number, Time.utc(2026, 12, 13, 1, 0, number), "News #{number}")
        end
        get '/news.json'
        assert_response :ok
        rails_body = response.body.b
        get '/news.json', headers: {CERTIFY_HEADER => CERTIFY_TOKEN}
        assert_approved_count(25)
        approval = approval_headers
        assert_equal (1..25).to_a.reverse.join(','), approval['X-Redmine-Python-News-Global-Index-IDs']
        assert_equal rails_body, certified_body(approval)

        insert_news(26, Time.utc(2026, 12, 13, 1, 0, 26), 'News 26')
        output, _error, status = certification_process(approval)
        assert_not status.success?
        assert_empty output
        assert_fallback_parity(CERTIFY_HEADER => CERTIFY_TOKEN)
      end
    end
  end

  test 'a page larger than the Python response bound stays on Rails' do
    require_sqlite_certification
    with_simple_news_fixture do
      with_certification_settings do
        (1..25).each do |number|
          insert_news(number, Time.utc(2026, 12, 13, 1, 0, number), "News #{number}")
        end
        News.where(id: 1..25).update_all(description: 'x' * 11_000)
        assert_fallback_parity(CERTIFY_HEADER => CERTIFY_TOKEN)
        assert_operator response.body.bytesize, :>, 256 * 1024
      end
    end
  end

  test 'unsupported requests plugin and listener changes preserve Rails response' do
    require_sqlite_certification
    with_simple_news_fixture do
      with_certification_settings do
        assert_fallback_parity(CERTIFY_HEADER => 'invalid-token')
        assert_fallback_parity(CERTIFY_HEADER => CERTIFY_TOKEN, 'Range' => 'bytes=0-8')
        assert_fallback_parity(CERTIFY_HEADER => CERTIFY_TOKEN, 'Cookie' => 'synthetic=session')
        assert_fallback_parity(CERTIFY_HEADER => CERTIFY_TOKEN, 'X-Forwarded-For' => '203.0.113.8')
        assert_fallback_parity(CERTIFY_HEADER => CERTIFY_TOKEN, 'Authorization' => 'Bearer synthetic')

        Redmine::Plugin.stubs(:registered_plugins).returns({synthetic: Object.new})
        assert_fallback_parity(CERTIFY_HEADER => CERTIFY_TOKEN)
        Redmine::Plugin.stubs(:registered_plugins).returns({})

        listeners = Redmine::Hook.listeners
        Redmine::Hook.stubs(:listeners).returns(listeners + [Object.new])
        assert_fallback_parity(CERTIFY_HEADER => CERTIFY_TOKEN)
      end
    end
  end

  test 'only the reviewed front forwarding fields can approve' do
    require_sqlite_certification
    with_simple_news_fixture do
      with_certification_settings do
        forwarded = {
          'Host' => 'redmine.example.test:8443',
          'X-Forwarded-For' => '203.0.113.9',
          'X-Forwarded-Host' => 'redmine.example.test:8443',
          'X-Forwarded-Port' => '8443',
          'X-Forwarded-Proto' => 'https'
        }
        get '/news.json', headers: forwarded.merge(CERTIFY_HEADER => CERTIFY_TOKEN)
        assert_approved_count(0)
        assert_fallback_parity(forwarded.except('X-Forwarded-Port').merge(CERTIFY_HEADER => CERTIFY_TOKEN))
        assert_fallback_parity(forwarded.merge('X-Forwarded-Prefix' => '/other', CERTIFY_HEADER => CERTIFY_TOKEN))
        assert_fallback_parity(forwarded.merge('X-Forwarded-For' => '203.0.113.9, 198.51.100.1',
                                              CERTIFY_HEADER => CERTIFY_TOKEN))
        assert_fallback_parity(forwarded.merge('X-Forwarded-Host' => 'other.example.test',
                                              CERTIFY_HEADER => CERTIFY_TOKEN))
      end
    end
  end

  test 'a post-yield after or around callback prevents approval' do
    require_sqlite_certification
    with_simple_news_fixture do
      with_certification_settings do
        [:after, :around].each do |kind|
          calls = 0
          late_writer = if kind == :after
                          lambda do |_controller|
                            calls += 1
                            ActiveRecord::Base.connection.execute(
                              "UPDATE settings SET value = value WHERE name = 'rest_api_enabled'"
                            )
                          end
                        else
                          lambda do |controller, action|
                            action.call
                            calls += 1
                            controller.request.session[:news_late_callback] = calls
                          end
                        end
          callbacks = NewsController.send(:get_callbacks, :process_action)
          begin
            NewsController.send(:set_callback, :process_action, kind, late_writer, only: :index)
            get '/news.json', headers: {CERTIFY_HEADER => CERTIFY_TOKEN}
            assert_response :ok
            assert_nil response.headers[CERTIFY_HEADER]
            assert_equal 1, calls
          ensure
            NewsController.send(:set_callbacks, :process_action, callbacks)
          end
        end
      end
    end
  end

  test 'overridden inherited callbacks prevent approval' do
    require_sqlite_certification
    with_simple_news_fixture do
      with_certification_settings do
        [:verify_same_origin_request, :track_python_users_detail_sql].each do |name|
          assert_not NewsController.method_defined?(name, false)
          begin
            if name == :verify_same_origin_request
              NewsController.send(:define_method, name) { nil }
            else
              NewsController.send(:define_method, name) {|&action| action.call}
            end
            get '/news.json', headers: {CERTIFY_HEADER => CERTIFY_TOKEN}
            assert_response :ok
            assert_nil response.headers[CERTIFY_HEADER]
          ensure
            NewsController.send(:remove_method, name) if NewsController.method_defined?(name, false)
          end
        end
      end
    end
  end

  test 'overridden certification helpers prevent approval' do
    require_sqlite_certification
    with_simple_news_fixture do
      with_certification_settings do
        replacements = {
          track_python_global_news_index_sql: proc {|&action| action.call},
          python_global_news_index_candidate_request?: proc { true },
          python_global_news_index_preflight?: proc { head :no_content; true },
          python_global_news_index_builtins?: proc { true }
        }
        replacements.each do |name, replacement|
          original = NewsController.instance_method(name)
          begin
            NewsController.send(:define_method, name, replacement)
            NewsController.send(:private, name)
            get '/news.json', headers: {CERTIFY_HEADER => CERTIFY_TOKEN}
            assert_response :ok
            assert_nil response.headers[CERTIFY_HEADER]
          ensure
            NewsController.send(:define_method, name, original)
            NewsController.send(:private, name)
            assert_equal original.source_location, NewsController.instance_method(name).source_location
          end
        end
      end
    end
  end

  test 'late sudo use falls back before the sudo around callback can write' do
    require_sqlite_certification
    with_simple_news_fixture do
      with_certification_settings do
        Redmine::SudoMode.stubs(:was_used?).returns(true)
        get '/news.json', headers: {CERTIFY_HEADER => CERTIFY_TOKEN}
        assert_response :ok
        assert_nil response.headers[CERTIFY_HEADER]
      end
    end
  end

  test 'real non SQLite adapters retain ordinary response and headers' do
    skip 'SQLite approval is tested separately' if ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    get '/news.json'
    assert_response :ok
    expected = response_fingerprint
    get '/news.json', headers: {CERTIFY_HEADER => CERTIFY_TOKEN}
    assert_equal expected, response_fingerprint
    assert_nil response.headers[CERTIFY_HEADER]

    forwarded = {
      'Host' => 'redmine.example.test:8443',
      'X-Forwarded-For' => '203.0.113.9',
      'X-Forwarded-Host' => 'redmine.example.test:8443',
      'X-Forwarded-Port' => '8443',
      'X-Forwarded-Proto' => 'https'
    }
    assert_fallback_parity(forwarded.merge(CERTIFY_HEADER => CERTIFY_TOKEN))
  end

  test 'snapshot failure preserves existing News fixtures' do
    require_sqlite_certification
    snapshot = lambda do
      [News.unscoped.order(:id).map(&:attributes),
       Comment.where(commented_type: 'News').order(:id).map(&:attributes),
       Attachment.where(container_type: 'News').order(:id).map(&:attributes),
       ActiveRecord::Base.connection.select_value("SELECT seq FROM sqlite_sequence WHERE name = 'news'")]
    end
    before = snapshot.call
    News.expects(:order).with(:id).raises('snapshot failed')
    assert_raises(RuntimeError) { with_simple_news_fixture { flunk 'The fixture should not run' } }
    assert_equal before, snapshot.call
  end

  private

  def require_sqlite_certification
    skip 'The News certification supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
  end

  def with_certification_settings(&)
    with_settings(:rest_api_enabled => '1', :login_required => '0',
                  :user_format => 'firstname_lastname', &)
  end

  def with_simple_news_fixture(&)
    saved_news = News.order(:id).map(&:attributes)
    saved_comments = Comment.where(commented_type: 'News').order(:id).map(&:attributes)
    saved_attachments = Attachment.where(container_type: 'News').order(:id).map(&:attributes)
    saved_sequence = ActiveRecord::Base.connection.select_value("SELECT seq FROM sqlite_sequence WHERE name = 'news'")
    fixture_mutation_started = true
    Comment.where(commented_type: 'News').delete_all
    Attachment.where(container_type: 'News').delete_all
    News.delete_all
    with_eligible_anonymous_role(&)
  ensure
    if fixture_mutation_started
      News.delete_all
      Comment.where(commented_type: 'News').delete_all
      Attachment.where(container_type: 'News').delete_all
      News.insert_all!(saved_news) if saved_news.present?
      Comment.insert_all!(saved_comments) if saved_comments.present?
      Attachment.insert_all!(saved_attachments) if saved_attachments.present?
      ActiveRecord::Base.connection.execute("DELETE FROM sqlite_sequence WHERE name = 'news'")
      if saved_sequence
        ActiveRecord::Base.connection.execute("INSERT INTO sqlite_sequence (name, seq) VALUES ('news', #{Integer(saved_sequence)})")
      end
      assert_equal saved_news, News.order(:id).map(&:attributes)
      assert_equal saved_comments, Comment.where(commented_type: 'News').order(:id).map(&:attributes)
      assert_equal saved_attachments, Attachment.where(container_type: 'News').order(:id).map(&:attributes)
    end
  end

  def with_eligible_anonymous_role
    original_role = Role.unscoped.find_by(builtin: Role::BUILTIN_ANONYMOUS)
    role = original_role || Role.anonymous
    permissions = role.read_attribute_before_type_cast(:permissions)
    settings = role.read_attribute_before_type_cast(:settings)
    begin
      role.add_permission!(:view_news) unless role.has_permission?(:view_news)
      yield
    ensure
      if original_role
        connection = Role.connection
        connection.exec_update(
          "UPDATE roles SET permissions = #{connection.quote(permissions)}, " \
          "settings = #{connection.quote(settings)} WHERE id = #{role.id}"
        )
        restored = connection.select_one("SELECT permissions, settings FROM roles WHERE id = #{role.id}")
        assert_equal [permissions&.b, settings&.b],
                     [restored.fetch('permissions')&.b, restored.fetch('settings')&.b]
      elsif role&.persisted?
        role.delete
      end
    end
  end

  def insert_news(identifier, created_on, title)
    row = {
      id: identifier, project_id: 1, author_id: 2, comments_count: 0,
      title: title, summary: nil, description: 'A simple news item',
      created_on: created_on
    }
    News.insert_all!([row])
  end

  def assert_approved_count(count)
    assert_response :no_content
    assert_equal 'approved', response.headers[CERTIFY_HEADER]
    assert_equal count.to_s, response.headers['X-Redmine-Python-News-Global-Index-Count']
    assert_equal 'private, no-store', response.headers['Cache-Control']
    assert_nil response.headers['ETag']
    assert_nil response.headers['Set-Cookie']
    assert_empty response.body
  end

  def approval_headers
    prefix = 'X-Redmine-Python-News-Global-Index-'
    %w[IDs Count Project-ID Anonymous-ID Group-ID Role-ID Role-Digest Digest].to_h do |suffix|
      name = prefix + suffix
      [name, response.headers[name]]
    end
  end

  def certification_process(headers)
    database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
    database = Rails.root.join(database) unless database.absolute?
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_news_global_index_shadow import news_global_index_certified_json
      ids = tuple(int(value) for value in sys.argv[3].split(',') if value)
      sys.stdout.buffer.write(news_global_index_certified_json(
          Path(sys.argv[2]), expected_ids=ids,
          expected_count=int(sys.argv[4]), expected_project_id=int(sys.argv[5]),
          expected_anonymous_id=int(sys.argv[6]), expected_group_id=int(sys.argv[7]),
          expected_role_id=int(sys.argv[8]), expected_role_digest=sys.argv[9],
          expected_digest=sys.argv[10],
      ))
    PYTHON
    environment = {
      'PATH' => ENV.fetch('PATH', '/usr/bin:/bin'),
      'PYTHONUTF8' => '1', 'PYTHONDONTWRITEBYTECODE' => '1', 'TZ' => 'UTC'
    }
    Open3.capture3(
      environment, 'python3', '-c', script, Rails.root.join('tools').to_s,
      database.to_s, headers.fetch('X-Redmine-Python-News-Global-Index-IDs'),
      headers.fetch('X-Redmine-Python-News-Global-Index-Count'),
      headers.fetch('X-Redmine-Python-News-Global-Index-Project-ID'),
      headers.fetch('X-Redmine-Python-News-Global-Index-Anonymous-ID'),
      headers.fetch('X-Redmine-Python-News-Global-Index-Group-ID'),
      headers.fetch('X-Redmine-Python-News-Global-Index-Role-ID'),
      headers.fetch('X-Redmine-Python-News-Global-Index-Role-Digest'),
      headers.fetch('X-Redmine-Python-News-Global-Index-Digest'),
      :chdir => Rails.root.to_s, :unsetenv_others => true
    )
  end

  def certified_body(headers = approval_headers)
    output, error, status = certification_process(headers)
    assert status.success?, "Python News verifier failed (exit #{status.exitstatus}): #{error.lines.first}"
    output.b
  end

  def response_fingerprint
    [response.status, response.body.b,
     *%w[Content-Type Cache-Control ETag Set-Cookie].map {|name| response.headers[name]}]
  end

  def assert_fallback_parity(headers)
    get '/news.json', headers: headers.reject {|name, _value| name == CERTIFY_HEADER}
    expected = response_fingerprint
    get '/news.json', headers: headers
    assert_equal expected, response_fingerprint
    assert_nil response.headers[CERTIFY_HEADER]
  end
end
