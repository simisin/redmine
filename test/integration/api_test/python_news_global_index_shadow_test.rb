# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'digest'
require 'open3'
require 'pathname'

class Redmine::ApiTest::PythonNewsGlobalIndexShadowTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  def setup
    super
    skip 'The global News shadow supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    Redmine::PluginLoader.stubs(:directories).returns([])
    Redmine::Plugin.stubs(:registered_plugins).returns({})
  end

  test 'global News oracle matches empty and one-row Python snapshots' do
    with_simple_news_fixture do
      with_settings(:rest_api_enabled => '1', :login_required => '0', :user_format => 'firstname_lastname') do
        with_utc do
          get '/news.json'
          assert_response :ok
          assert_equal 0, response.parsed_body.fetch('total_count')
          assert_python_shadow_matches

          first_row = {
            :id => 1, :project_id => 1, :author_id => 2,
            :comments_count => 0, :title => 'Global News', :summary => nil,
            :description => 'A simple news item',
            :created_on => Time.utc(2026, 12, 12, 1, 2, 3)
          }
          News.insert_all!([first_row])
          get '/news.json'
          assert_response :ok
          assert_equal [1], response.parsed_body.fetch('news').map {|item| item.fetch('id')}
          assert_python_shadow_matches

          News.where(:id => 1).update_all(
            :title => "日本語 & <Title> \u2028",
            :summary => '', :description => 'A & <body> news item'
          )
          get '/news.json'
          assert_response :ok
          assert_python_shadow_matches

          ordinary = response.body
          News.where(:id => 1).update_all(:title => 'Changed after Rails selection')
          assert_python_shadow_rejects(ordinary)
          News.where(:id => 1).update_all(
            :title => 'Global News', :summary => nil,
            :description => 'A simple news item'
          )

          rows = (2..25).map do |number|
            {
              :id => number, :project_id => 1, :author_id => 2,
              :comments_count => 0, :title => "Global News #{number}",
              :summary => '', :description => 'A simple news item',
              :created_on => Time.utc(2026, 12, 13, 1, 0, number)
            }
          end
          News.insert_all!(rows)
          get '/news.json'
          assert_response :ok
          assert_equal 25, response.parsed_body.fetch('total_count')
          assert_python_shadow_matches

          extra_row = {
            :id => 26, :project_id => 1, :author_id => 2,
            :comments_count => 0, :title => 'Global News 26',
            :summary => '', :description => 'A simple news item',
            :created_on => Time.utc(2026, 12, 13, 1, 0, 26)
          }
          News.insert_all!([extra_row])
          get '/news.json'
          assert_response :ok
          assert_equal 26, response.parsed_body.fetch('total_count')
          assert_python_shadow_rejects(response.body)
        end
      end
    end
  end

  test 'mixed-project and commented fixture News stays on Rails' do
    with_eligible_anonymous_role do
      with_settings(:rest_api_enabled => '1', :login_required => '0', :user_format => 'firstname_lastname') do
        with_utc do
          get '/news.json'
          assert_response :ok
          assert_equal [2, 1], response.parsed_body.fetch('news').map {|item| item.fetch('id')}
          assert_python_shadow_rejects(response.body)
        end
      end
    end
  end

  private

  def with_utc
    previous = ENV['TZ']
    ENV['TZ'] = 'UTC'
    yield
  ensure
    ENV['TZ'] = previous
  end

  def with_simple_news_fixture(&)
    saved_news = News.order(:id).map(&:attributes)
    saved_comments = Comment.where(:commented_type => 'News').order(:id).map(&:attributes)
    saved_attachments = Attachment.where(:container_type => 'News').order(:id).map(&:attributes)
    saved_sequence = ActiveRecord::Base.connection.select_value("SELECT seq FROM sqlite_sequence WHERE name = 'news'")
    Comment.where(:commented_type => 'News').delete_all
    Attachment.where(:container_type => 'News').delete_all
    News.delete_all
    with_eligible_anonymous_role(&)
  ensure
    News.delete_all
    Comment.where(:commented_type => 'News').delete_all
    Attachment.where(:container_type => 'News').delete_all
    News.insert_all!(saved_news) if saved_news.present?
    Comment.insert_all!(saved_comments) if saved_comments.present?
    Attachment.insert_all!(saved_attachments) if saved_attachments.present?
    ActiveRecord::Base.connection.execute("DELETE FROM sqlite_sequence WHERE name = 'news'")
    if saved_sequence
      ActiveRecord::Base.connection.execute("INSERT INTO sqlite_sequence (name, seq) VALUES ('news', #{Integer(saved_sequence)})")
    end
    assert_equal saved_news, News.order(:id).map(&:attributes)
    assert_equal saved_comments, Comment.where(:commented_type => 'News').order(:id).map(&:attributes)
    assert_equal saved_attachments, Attachment.where(:container_type => 'News').order(:id).map(&:attributes)
  end

  def with_eligible_anonymous_role
    original_role = Role.unscoped.find_by(:builtin => Role::BUILTIN_ANONYMOUS)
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

  def shadow_result(oracle)
    database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
    database = Rails.root.join(database) unless database.absolute?
    role = Role.anonymous
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_news_global_index_shadow import news_global_index_shadow_json
      sys.stdout.buffer.write(news_global_index_shadow_json(
          Path(sys.argv[2]), sys.stdin.buffer.read(),
          expected_anonymous_id=int(sys.argv[3]),
          expected_group_id=int(sys.argv[4]),
          expected_role_id=int(sys.argv[5]),
          expected_role_digest=sys.argv[6],
          adapter_name=sys.argv[7], canonical_request=True,
          plugins_empty=sys.argv[8] == '1',
          rails_view_news=sys.argv[9] == '1',
      ))
    PYTHON
    environment = {
      'PATH' => ENV.fetch('PATH', '/usr/bin:/bin'),
      'PYTHONUTF8' => '1', 'PYTHONDONTWRITEBYTECODE' => '1',
      'TZ' => 'UTC'
    }
    plugins_empty = Redmine::Plugin.registered_plugins.empty? && Redmine::PluginLoader.directories.empty?
    Open3.capture3(
      environment, 'python3', '-c', script, Rails.root.join('tools').to_s,
      database.to_s, User.anonymous.id.to_s, GroupAnonymous.first.id.to_s,
      role.id.to_s,
      Digest::SHA256.hexdigest(role.read_attribute_before_type_cast(:permissions)),
      ActiveRecord::Base.connection.adapter_name, plugins_empty ? '1' : '0',
      role.allowed_to?(:view_news) ? '1' : '0',
      :stdin_data => oracle, :chdir => Rails.root.to_s, :unsetenv_others => true
    )
  end

  def assert_python_shadow_matches
    body = response.body
    candidate, error, status = shadow_result(body)
    reason = error.lines.last.to_s.strip.byteslice(0, 512)
    assert status.success?, "Python News shadow failed (exit #{status.exitstatus}): #{reason}"
    assert_equal body, candidate
  end

  def assert_python_shadow_rejects(body)
    candidate, _error, status = shadow_result(body)
    assert_not status.success?, 'Python News shadow accepted an unsupported page'
    assert_empty candidate
  end
end
