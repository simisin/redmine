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

class Redmine::ApiTest::QueriesTest < Redmine::ApiTest::Base
  QUERY_OWNER_TOKEN = 'synthetic-queries-index-owner-token-for-tests'

  def with_queries_index_owner(&)
    saved_user = User::CurrentUser.user
    saved = %w[REDMINE_PYTHON_FRONT_QUERIES_INDEX_OWNER REDMINE_PYTHON_FRONT_QUERIES_INDEX_OWNER_TOKEN TZ].index_with do |key|
      ENV[key]
    end
    User.current = nil
    Redmine::PluginLoader.stubs(:directories).returns([])
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    ENV['REDMINE_PYTHON_FRONT_QUERIES_INDEX_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_QUERIES_INDEX_OWNER_TOKEN'] = QUERY_OWNER_TOKEN
    ENV['TZ'] = 'UTC'
    with_settings(:login_required => '0', :rest_api_enabled => '1', &)
  ensure
    User.current = saved_user
    saved&.each do |key, value|
      value.nil? ? ENV.delete(key) : ENV[key] = value
    end
  end

  def owner_headers
    {'X-Redmine-Python-Queries-Index-Preflight' => QUERY_OWNER_TOKEN}
  end

  def assert_queries_index_owner_or_adapter_fallback(count)
    if ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
      assert_response :no_content
      assert_equal 'approved', response.headers['X-Redmine-Python-Queries-Index-Preflight']
      assert_equal count.to_s, response.headers['X-Redmine-Python-Queries-Index-Count']
      assert_match(/\A[0-9a-f]{64}\z/, response.headers['X-Redmine-Python-Queries-Index-Digest'])
    else
      assert_response :ok
      assert_nil response.headers['X-Redmine-Python-Queries-Index-Preflight']
      assert_equal count, response.parsed_body.fetch('queries').length
    end
  end

  def assert_interleaved_queries_index_fallback
    Query.unscoped.where(:type => 'IssueQuery').where.not(:id => 4).delete_all
    with_queries_index_owner do
      triggered = false
      subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
        sql = payload[:sql].to_s
        next if triggered || !sql.include?('COUNT(*)') || !sql.match?(/(?:["`])queries(?:["`])/)

        triggered = true
        yield
      end
      begin
        get '/queries.json', :headers => owner_headers
        assert triggered, 'The mutation must run after collection counting and before preflight'
        assert_response :success
        assert_nil response.headers['X-Redmine-Python-Queries-Index-Preflight']
        assert_equal 1, response.parsed_body.fetch('queries').length
      ensure
        ActiveSupport::Notifications.unsubscribe(subscriber)
      end
    end
  end

  test "GET /queries.json falls back after the anonymous row is deleted between guards" do
    assert_interleaved_queries_index_fallback do
      User.unscoped.where(:type => 'AnonymousUser').delete_all
    end
  end

  test "GET /queries.json falls back after the anonymous role is replaced between guards" do
    assert_interleaved_queries_index_fallback do
      Role.unscoped.where(:builtin => Role::BUILTIN_ANONYMOUS).update_all(:builtin => 0)
    end
  end

  test "GET /queries.json falls back after the anonymous group is replaced between guards" do
    assert_interleaved_queries_index_fallback do
      Group.unscoped.where(:type => 'GroupAnonymous').update_all(:type => 'Group')
    end
  end

  test "GET /queries.json falls back after a callback SQL write between guards" do
    assert_interleaved_queries_index_fallback do
      User.unscoped.where(:id => 1).update_all('updated_on = updated_on')
    end
  end

  test "GET /queries.json approves only the bounded anonymous public global set" do
    Query.unscoped.where(:type => 'IssueQuery').where.not(:id => 4).delete_all
    with_queries_index_owner do
      writes = []
      subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
        sql = payload[:sql].to_s.lstrip
        # Trilogy initializes a connection with a single session SET statement.
        next if /\ASET[ \t]+@@SESSION\.sql_mode[ \t]*=/i.match?(sql) && !sql.include?(';')

        writes << sql unless /\ASELECT\b/i.match?(sql)
      end
      begin
        get '/queries.json', :headers => owner_headers
        assert_queries_index_owner_or_adapter_fallback(1)
        assert_empty writes
      ensure
        ActiveSupport::Notifications.unsubscribe(subscriber)
      end
    end
  end

  test "GET /queries.json remains Rails-owned for unsupported query and plugin" do
    Query.unscoped.where(:type => 'IssueQuery').where.not(:id => 4).delete_all
    with_queries_index_owner do
      get '/queries.json', :headers => owner_headers
      assert_queries_index_owner_or_adapter_fallback(1)
      get '/queries.json?limit=1', :headers => owner_headers
      assert_response :success
      assert_nil response.headers['X-Redmine-Python-Queries-Index-Preflight']
      Redmine::PluginLoader.stubs(:directories).returns([Object.new])
      get '/queries.json', :headers => owner_headers
      assert_response :success
      assert_nil response.headers['X-Redmine-Python-Queries-Index-Preflight']
    end
  end

  test "GET /queries.json approves zero and twenty-five but not twenty-six queries" do
    Query.unscoped.where(:type => 'IssueQuery').delete_all
    with_queries_index_owner do
      get '/queries.json', :headers => owner_headers
      assert_queries_index_owner_or_adapter_fallback(0)
      25.times do |index|
        attrs = {:type => 'IssueQuery', :name => format('Q%02d', index),
                 :visibility => Query::VISIBILITY_PUBLIC, :user_id => 1}
        Query.unscoped.insert_all!([attrs])
      end
      get '/queries.json', :headers => owner_headers
      assert_queries_index_owner_or_adapter_fallback(25)
      attrs = {:type => 'IssueQuery', :name => 'Q25',
               :visibility => Query::VISIBILITY_PUBLIC, :user_id => 1}
      Query.unscoped.insert_all!([attrs])
      get '/queries.json', :headers => owner_headers
      assert_response :success
      assert_nil response.headers['X-Redmine-Python-Queries-Index-Preflight']
    end
  end

  test "GET /queries.json does not approve after a builtin is lazily created" do
    Query.unscoped.where(:type => 'IssueQuery').where.not(:id => 4).delete_all
    AnonymousUser.unscoped.delete_all
    User.current = nil
    with_queries_index_owner do
      writes = []
      subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
        sql = payload[:sql].to_s.lstrip
        writes << sql if /\A(?:INSERT|UPDATE|DELETE)\b/i.match?(sql)
      end
      begin
        get '/queries.json', :headers => owner_headers
        assert_response :success
        assert_nil response.headers['X-Redmine-Python-Queries-Index-Preflight']
        assert_equal 1, AnonymousUser.unscoped.count
        assert writes.any? {|sql| sql.match?(/\AINSERT\b/i)}
      ensure
        ActiveSupport::Notifications.unsubscribe(subscriber)
      end
    end
  end

  test "GET /queries.json rejects unsafe bodies and missing builtin rows" do
    Query.unscoped.where(:type => 'IssueQuery').where.not(:id => 4).delete_all
    with_queries_index_owner do
      [0, 7].each do |position|
        body = StringIO.new('payload')
        body.seek(position)
        get '/queries.json', :headers => owner_headers,
            :env => {'rack.input' => body, 'CONTENT_LENGTH' => '0'}
        assert_response :success
        assert_nil response.headers['X-Redmine-Python-Queries-Index-Preflight']
        assert_equal position, body.pos
      end
      reader, writer = IO.pipe
      writer.close
      begin
        get '/queries.json', :headers => owner_headers,
            :env => {'rack.input' => reader, 'CONTENT_LENGTH' => '0'}
        assert_response :success
        assert_nil response.headers['X-Redmine-Python-Queries-Index-Preflight']
      ensure
        reader.close
      end
      Role.unscoped.where(:builtin => Role::BUILTIN_ANONYMOUS).delete_all
      get '/queries.json', :headers => owner_headers
      assert_nil response.headers['X-Redmine-Python-Queries-Index-Preflight']
      Group.unscoped.where(:type => 'GroupAnonymous').delete_all
      get '/queries.json', :headers => owner_headers
      assert_nil response.headers['X-Redmine-Python-Queries-Index-Preflight']
    end
  end

  test "GET /queries.json does not approve changed policy identity or hidden queries" do
    Query.unscoped.where(:type => 'IssueQuery').where.not(:id => 4).delete_all
    with_queries_index_owner do
      get '/queries.json', :headers => owner_headers
      assert_queries_index_owner_or_adapter_fallback(1)
      get '/queries.json', :headers => owner_headers.merge(credentials('admin'))
      assert_nil response.headers['X-Redmine-Python-Queries-Index-Preflight']
      get '/queries.json?type=TimeEntryQuery', :headers => owner_headers
      assert_nil response.headers['X-Redmine-Python-Queries-Index-Preflight']
      get '/queries.json', :headers => owner_headers.merge('X-Redmine-Nometa' => '1')
      assert_nil response.headers['X-Redmine-Python-Queries-Index-Preflight']
      with_settings(:login_required => '1') do
        get '/queries.json', :headers => owner_headers
        assert_nil response.headers['X-Redmine-Python-Queries-Index-Preflight']
      end
      with_settings(:rest_api_enabled => '0') do
        get '/queries.json', :headers => owner_headers
        assert_nil response.headers['X-Redmine-Python-Queries-Index-Preflight']
      end
      attrs = {:type => 'IssueQuery', :name => 'Hidden', :visibility => Query::VISIBILITY_PRIVATE,
               :user_id => 1}
      Query.unscoped.insert_all!([attrs])
      get '/queries.json', :headers => owner_headers
      assert_response :success
      assert_nil response.headers['X-Redmine-Python-Queries-Index-Preflight']
      Query.unscoped.where(:name => 'Hidden').delete_all
      User.unscoped.where(:type => 'AnonymousUser').update_all(:lastname => 'Changed')
      get '/queries.json', :headers => owner_headers
      assert_nil response.headers['X-Redmine-Python-Queries-Index-Preflight']
      User.unscoped.where(:type => 'AnonymousUser').update_all(:lastname => 'Anonymous')
      attrs = {:type => 'AnonymousUser', :lastname => 'Anonymous', :status => 1, :login => 'duplicate'}
      User.unscoped.insert_all!([attrs])
      get '/queries.json', :headers => owner_headers
      assert_nil response.headers['X-Redmine-Python-Queries-Index-Preflight']
    end
  end

  test "GET /queries.xml should return queries" do
    get '/queries.xml'

    assert_response :success
    assert_equal 'application/xml', @response.media_type
    assert_select 'queries[type=array] query id', :text => '4' do
      assert_select '~ name', :text => 'Public query for all projects'
    end
  end
end
