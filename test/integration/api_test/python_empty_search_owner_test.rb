# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../test_helper'
require 'open3'

class Redmine::ApiTest::PythonEmptySearchOwnerTest < Redmine::ApiTest::Base
  OWNER_HEADER = 'X-Redmine-Python-Empty-Search-Preflight'
  OWNER_TOKEN = 'synthetic-empty-search-owner-token-for-tests'

  def with_owner(&)
    saved_user = User::CurrentUser.user
    saved = %w[REDMINE_PYTHON_FRONT_EMPTY_SEARCH_OWNER REDMINE_PYTHON_FRONT_EMPTY_SEARCH_OWNER_TOKEN TZ].index_with do |key|
      ENV[key]
    end
    User.current = nil
    Redmine::PluginLoader.stubs(:directories).returns([])
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    ENV['REDMINE_PYTHON_FRONT_EMPTY_SEARCH_OWNER'] = '1'
    ENV['REDMINE_PYTHON_FRONT_EMPTY_SEARCH_OWNER_TOKEN'] = OWNER_TOKEN
    ENV['TZ'] = 'UTC'
    with_settings(:login_required => '0', :rest_api_enabled => '1', &)
  ensure
    User.current = saved_user
    saved&.each {|key, value| value.nil? ? ENV.delete(key) : ENV[key] = value}
  end

  def owner_headers
    {OWNER_HEADER => OWNER_TOKEN}
  end

  test 'GET /search.json empty anonymous request has Python body parity' do
    with_owner do
      get '/search.json'
      assert_response :ok
      rails_body = response.body.b
      assert_equal({"results" => [], "total_count" => nil, "offset" => 0, "limit" => 25},
                   response.parsed_body)

      get '/search.json', :headers => owner_headers
      if ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
        assert_response :no_content
        assert_equal 'approved', response.headers[OWNER_HEADER]
        assert_equal 'no-cache', response.headers['Cache-Control']
        python_body, errors, status = Open3.capture3(
          '/usr/bin/python3', '-I', '-S', '-c',
          "import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); " \
          "from python_empty_search_route import empty_search_json; " \
          "sys.stdout.buffer.write(empty_search_json(Path(sys.argv[2])))",
          Rails.root.join('tools').to_s,
          File.expand_path(ActiveRecord::Base.connection_db_config.database, Rails.root)
        )
        assert status.success?, errors
        assert_equal rails_body, python_body.b
      else
        assert_response :ok
        assert_nil response.headers[OWNER_HEADER]
      end
    end
  end

  test 'GET /search.json with query or credentials remains Rails-owned' do
    with_owner do
      get '/search.json?q=issue', :headers => owner_headers
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]

      get '/search.json', :headers => owner_headers.merge('Cookie' => 'session=synthetic')
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]

      get '/search.json', :headers => owner_headers.merge('X-Redmine-API-Key' => 'invalid')
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]
    end
  end

  test 'GET /search.json with a plugin or modified renderer remains Rails-owned' do
    with_owner do
      Redmine::PluginLoader.stubs(:directories).returns([Rails.root.join('plugins')])
      get '/search.json', :headers => owner_headers
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]
    end

    with_owner do
      Redmine::Views::Builders::Json.any_instance.stubs(:output).returns('{}')
      get '/search.json', :headers => owner_headers
      assert_response :ok
      assert_nil response.headers[OWNER_HEADER]
    end
  end
end
