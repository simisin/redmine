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

require_relative '../test_helper'
require 'open3'
require 'pathname'

class IssueRelationsControllerTest < Redmine::ControllerTest
  OWNER_HEADER = 'X-Redmine-Python-Issue-Relations-Preflight'
  OWNER_TOKEN = 'synthetic-issue-relations-token-for-tests'
  DETAIL_OWNER_HEADER = 'X-Redmine-Python-Issue-Relation-Detail-Preflight'
  DETAIL_OWNER_TOKEN = 'synthetic-issue-relation-detail-token-for-tests'

  def setup
    User.current = nil
    @request.session[:user_id] = 3
  end

  def test_create
    assert_difference 'IssueRelation.count' do
      post(
        :create,
        :params => {
          :issue_id => 1,
          :relation => {
            :issue_to_id => '2',
            :relation_type => 'relates',
            :delay => ''
          }
        }
      )
    end
    relation = IssueRelation.order(id: :desc).first
    assert_equal 1, relation.issue_from_id
    assert_equal 2, relation.issue_to_id
    assert_equal 'relates', relation.relation_type
  end

  def test_create_on_invalid_issue
    assert_no_difference 'IssueRelation.count' do
      post(
        :create,
        :params => {
          :issue_id => 999,
          :relation => {
            :issue_to_id => '2',
            :relation_type => 'relates',
            :delay => ''
          }
        }
      )
      assert_response :not_found
    end
  end

  def test_create_xhr
    assert_difference 'IssueRelation.count' do
      post(
        :create,
        :params => {
          :issue_id => 3,
          :relation => {
            :issue_to_id => '1',
            :relation_type => 'relates',
            :delay => ''
          }
        },
        :xhr => true
      )
      assert_response :success
      assert_equal 'text/javascript', response.media_type
    end
    relation = IssueRelation.order(id: :desc).first
    assert_equal 1, relation.issue_from_id
    assert_equal 3, relation.issue_to_id

    assert_include 'Bug #1', response.body
  end

  def test_create_should_accept_id_with_hash
    assert_difference 'IssueRelation.count' do
      post(
        :create,
        :params => {
          :issue_id => 1,
          :relation => {
            :issue_to_id => '#2',
            :relation_type => 'relates',
            :delay => ''
          }
        }
      )
    end
    relation = IssueRelation.order(id: :desc).first
    assert_equal 2, relation.issue_to_id
  end

  def test_create_should_strip_id
    assert_difference 'IssueRelation.count' do
      post(
        :create,
        :params => {
          :issue_id => 1,
          :relation => {
            :issue_to_id => ' 2  ',
            :relation_type => 'relates',
            :delay => ''
          }
        }
      )
    end
    relation = IssueRelation.order(id: :desc).first
    assert_equal 2, relation.issue_to_id
  end

  def test_create_should_not_break_with_non_numerical_id
    assert_no_difference 'IssueRelation.count' do
      assert_nothing_raised do
        post(
          :create,
          :params => {
            :issue_id => 1,
            :relation => {
              :issue_to_id => 'foo',
              :relation_type => 'relates',
              :delay => ''
            }
          }
        )
      end
    end
  end

  def test_create_follows_relation_should_update_relations_list
    issue1 = Issue.generate!(:subject => 'Followed issue',
                             :start_date => Date.yesterday,
                             :due_date => Date.today)
    issue2 = Issue.generate!

    assert_difference 'IssueRelation.count' do
      post(
        :create,
        :params => {
          :issue_id => issue2.id,
          :relation => {
            :issue_to_id => issue1.id,
            :relation_type => 'follows',
            :delay => ''
          }
        },
        :xhr => true
      )
    end
    assert_include 'Followed issue', response.body
  end

  def test_should_create_relations_with_visible_issues_only
    issue = Issue.create!(
      subject: 'Test',
      project: Project.find(1), tracker: Tracker.find(1), status: IssueStatus.find(1),
      author: User.find(1),
      is_private: true
    )
    assert_not issue.visible?(User.find(3))

    assert_no_difference 'IssueRelation.count' do
      post(
        :create,
        :params => {
          :issue_id => 1,
          :relation => {
            :issue_to_id => '4',
            :relation_type => 'relates',
            :delay => ''
          }
        }
      )
    end

    assert_no_difference 'IssueRelation.count' do
      post(
        :create,
        :params => {
          :issue_id => issue.id,
          :relation => {
            :issue_to_id => 1,
            :relation_type => 'relates',
            :delay => ''
          }
        }
      )
      assert_response :forbidden
    end
  end

  def test_create_xhr_with_failure
    assert_no_difference 'IssueRelation.count' do
      post(
        :create,
        :params => {
          :issue_id => 3,
          :relation => {
            :issue_to_id => '999',
            :relation_type => 'relates',
            :delay => ''
          }
        },
        :xhr => true
      )
      assert_response :success
      assert_equal 'text/javascript', response.media_type
    end
    assert_include 'Related issue cannot be blank', response.body
  end

  def test_create_duplicated_follows_relations_should_not_raise_exception
    IssueRelation.create(
      :issue_from => Issue.find(1), :issue_to => Issue.find(2),
      :relation_type => IssueRelation::TYPE_PRECEDES
    )

    assert_no_difference 'IssueRelation.count' do
      post(
        :create,
        :params => {
          :issue_id => 2,
          :relation => {
            :issue_to_id => 1,
            :relation_type => 'follows',
            :delay => ''
          }
        },
        :xhr => true
      )
    end

    assert_response :success
    assert_include 'has already been taken', response.body
  end

  def test_bulk_create_with_multiple_issue_to_id_issues
    assert_difference 'IssueRelation.count', +3 do
      post(
        :create,
        :params => {
          :issue_id => 1,
          :relation => {
            # js autocomplete adds a comma at the end
            # issue to id should accept both id and hash with id
            :issue_to_id => '2,3,#7, ',
            :relation_type => 'relates',
            :delay => ''
          }
        },
        :xhr => true
      )
    end

    assert_response :success
    relations = IssueRelation.where(:issue_from_id => 1, :issue_to_id => [2, 3, 7])
    assert_equal 3, relations.count
    # all relations types should be 'relates'
    relations.map {|r| assert_equal 'relates', r.relation_type}

    # no error messages should be returned in the response
    assert_not_include 'id=\"errorExplanation\"', response.body
  end

  def test_bulk_create_should_show_errors
    with_settings :cross_project_issue_relations => '0' do
      assert_difference 'IssueRelation.count', +3 do
        post(
          :create,
          :params => {
            :issue_id => 1,
            :relation => {
              :issue_to_id => '1,2,3,4,5,7',
              :relation_type => 'relates',
              :delay => ''
            }
          },
          :xhr => true
        )
      end
    end

    assert_response :success
    assert_equal 'text/javascript', response.media_type
    # issue #1 is invalid
    assert_include 'Related issue is invalid: #1', response.body
    # issues #4 and #5 can't be related by default
    assert_include 'Related issue cannot be blank', response.body
    assert_include 'Related issue doesn&#39;t belong to the same project', response.body
  end

  def test_destroy
    assert_difference 'IssueRelation.count', -1 do
      delete(:destroy, :params => {:id => '2'})
    end
  end

  def test_destroy_invalid_relation
    assert_no_difference 'IssueRelation.count' do
      delete(:destroy, :params => {:id => '999'})
      assert_response :not_found
    end
  end

  def test_destroy_xhr
    IssueRelation.create!(:relation_type => IssueRelation::TYPE_RELATES) do |r|
      r.issue_from_id = 3
      r.issue_to_id = 1
    end

    assert_difference 'IssueRelation.count', -1 do
      delete(:destroy, :params => {:id => '2', :issue_id => '2'}, :xhr => true)
      assert_response :success
      assert_equal 'text/javascript', response.media_type
      assert_include 'relation-2', response.body
    end
  end

  def test_show_invisible_relation_should_deny_access
    hidden_issue = Issue.generate!(:project_id => 1, :is_private => true)
    relation = IssueRelation.create!(:issue_from => Issue.find(1), :issue_to => hidden_issue, :relation_type => 'relates')

    get :show, :params => {:id => relation.id}
    assert_response :forbidden
  end

  def test_python_owner_preflight_requires_admin_and_exact_request
    skip 'The relation owner supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    previous = ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATIONS_OWNER_TOKEN']
    ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATIONS_OWNER_TOKEN'] = OWNER_TOKEN
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    Redmine::PluginLoader.stubs(:directories).returns([])
    Setting.rest_api_enabled = '1'
    @request.headers[OWNER_HEADER] = OWNER_TOKEN

    @request.session[:user_id] = 1
    User.current = nil
    get :index, :params => {:issue_id => '1', :format => 'json'}
    assert_not_equal 204, response.status
    assert_nil response.headers[OWNER_HEADER]

    @request.headers['X-Redmine-API-Key'] = 'invalid'
    get :index, :params => {:issue_id => '1', :format => 'json'}
    assert_not_equal 204, response.status
    assert_nil response.headers[OWNER_HEADER]

    token = Token.create!(:user => User.find(1), :action => 'api')
    @request.headers['X-Redmine-API-Key'] = token.value
    get :index, :params => {:issue_id => '1', :format => 'json'}
    assert_response :no_content
    assert_equal 'approved', response.headers[OWNER_HEADER]
    assert_equal '1', response.headers['X-Redmine-Python-Issue-Relations-Issue-ID']
    assert_equal Issue.find(1).project_id.to_s, response.headers['X-Redmine-Python-Issue-Relations-Project-ID']
    assert_equal '1', response.headers['X-Redmine-Python-Issue-Relations-Admin-ID']
    assert_empty response.body

    get :index, :params => {:issue_id => '1', :format => 'json', :limit => '1'}
    assert_not_equal 204, response.status
    Issue.find(1).update_column(:is_private, true)
    get :index, :params => {:issue_id => '1', :format => 'json'}
    assert_not_equal 204, response.status
    Issue.find(1).update_column(:is_private, false)
    Redmine::PluginLoader.stubs(:directories).returns(['synthetic'])
    get :index, :params => {:issue_id => '1', :format => 'json'}
    assert_not_equal 204, response.status
  ensure
    token&.destroy
    ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATIONS_OWNER_TOKEN'] = previous
  end

  def test_python_owner_preflight_rejects_non_sqlite_adapter
    previous = ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATIONS_OWNER_TOKEN']
    ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATIONS_OWNER_TOKEN'] = OWNER_TOKEN
    token = Token.create!(:user => User.find(1), :action => 'api')
    @request.headers['X-Redmine-API-Key'] = token.value
    @request.headers[OWNER_HEADER] = OWNER_TOKEN
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    Redmine::PluginLoader.stubs(:directories).returns([])
    ActiveRecord::Base.connection.stubs(:adapter_name).returns('PostgreSQL')
    get :index, :params => {:issue_id => '1', :format => 'json'}
    assert_not_equal 204, response.status
    assert_nil response.headers[OWNER_HEADER]
  ensure
    token&.destroy
    ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATIONS_OWNER_TOKEN'] = previous
  end

  def test_python_owner_preflight_follows_rails_authentication_and_oauth_scope
    skip 'The relation owner supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    previous = ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATIONS_OWNER_TOKEN']
    ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATIONS_OWNER_TOKEN'] = OWNER_TOKEN
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    Redmine::PluginLoader.stubs(:directories).returns([])
    Setting.rest_api_enabled = '1'
    @request.headers[OWNER_HEADER] = OWNER_TOKEN

    get :index, :params => {:issue_id => '1', :format => 'json'}
    assert_not_equal 204, response.status
    assert_nil response.headers[OWNER_HEADER]

    nonadmin_key = Token.create!(:user => User.find(3), :action => 'api')
    @request.headers['X-Redmine-API-Key'] = nonadmin_key.value
    get :index, :params => {:issue_id => '1', :format => 'json'}
    assert_not_equal 204, response.status
    assert_nil response.headers[OWNER_HEADER]
    @request.headers['X-Redmine-API-Key'] = nil

    Setting.login_required = '1'
    get :index, :params => {:issue_id => '1', :format => 'json'}
    assert_not_equal 204, response.status
    assert_nil response.headers[OWNER_HEADER]
    Setting.login_required = '0'

    application = Doorkeeper::Application.create!(
      :name => 'Python relation owner test',
      :redirect_uri => 'http://localhost/callback',
      :scopes => 'admin view_issues'
    )
    without_admin = Doorkeeper::AccessToken.create!(
      :application_id => application.id,
      :resource_owner_id => 1,
      :scopes => 'view_issues',
      :expires_in => 7200
    )
    @request.headers['Authorization'] = "Bearer #{without_admin.plaintext_token}"
    get :index, :params => {:issue_id => '1', :format => 'json'}
    assert_not_equal 204, response.status
    assert_nil response.headers[OWNER_HEADER]

    with_admin = Doorkeeper::AccessToken.create!(
      :application_id => application.id,
      :resource_owner_id => 1,
      :scopes => 'admin',
      :expires_in => 7200
    )
    @request.headers['Authorization'] = "Bearer #{with_admin.plaintext_token}"
    get :index, :params => {:issue_id => '1', :format => 'json'}
    assert_response :no_content
    assert_equal 'approved', response.headers[OWNER_HEADER]
  ensure
    nonadmin_key&.destroy
    without_admin&.destroy
    with_admin&.destroy
    application&.destroy
    Setting.login_required = '0'
    ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATIONS_OWNER_TOKEN'] = previous
  end

  def test_python_owner_preflight_rejects_setting_project_module_and_plugin_changes
    skip 'The relation owner supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    previous = ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATIONS_OWNER_TOKEN']
    ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATIONS_OWNER_TOKEN'] = OWNER_TOKEN
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    Redmine::PluginLoader.stubs(:directories).returns([])
    Setting.rest_api_enabled = '1'
    token = Token.create!(:user => User.find(1), :action => 'api')
    @request.headers['X-Redmine-API-Key'] = token.value
    @request.headers[OWNER_HEADER] = OWNER_TOKEN
    project = Project.find(1)

    Setting.rest_api_enabled = '0'
    get :index, :params => {:issue_id => '1', :format => 'json'}
    assert_not_equal 204, response.status
    assert_nil response.headers[OWNER_HEADER]
    Setting.rest_api_enabled = '1'

    project.update_column(:is_public, false)
    get :index, :params => {:issue_id => '1', :format => 'json'}
    assert_not_equal 204, response.status
    project.update_column(:is_public, true)

    project.update_column(:status, Project::STATUS_CLOSED)
    get :index, :params => {:issue_id => '1', :format => 'json'}
    assert_not_equal 204, response.status
    project.update_column(:status, Project::STATUS_ACTIVE)

    module_row = EnabledModule.find_by!(:project_id => project.id, :name => 'issue_tracking')
    module_row.destroy!
    get :index, :params => {:issue_id => '1', :format => 'json'}
    assert_not_equal 204, response.status
    EnabledModule.create!(:project_id => project.id, :name => 'issue_tracking')

    Redmine::Plugin.stubs(:registered_plugins).returns({:synthetic => Object.new})
    get :index, :params => {:issue_id => '1', :format => 'json'}
    assert_not_equal 204, response.status
    assert_nil response.headers[OWNER_HEADER]
  ensure
    token&.destroy
    ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATIONS_OWNER_TOKEN'] = previous
  end

  def test_python_relation_detail_preflight_requires_admin_and_exact_request
    skip 'The relation detail owner supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    previous = ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATION_DETAIL_OWNER_TOKEN']
    ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATION_DETAIL_OWNER_TOKEN'] = DETAIL_OWNER_TOKEN
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    Redmine::PluginLoader.stubs(:directories).returns([])
    Setting.rest_api_enabled = '1'
    @request.headers[DETAIL_OWNER_HEADER] = DETAIL_OWNER_TOKEN
    @request.session[:user_id] = 1
    User.current = nil

    get :show, :params => {:id => '2', :format => 'json'}
    assert_not_equal 204, response.status
    assert_nil response.headers[DETAIL_OWNER_HEADER]

    @request.headers['X-Redmine-API-Key'] = 'invalid'
    get :show, :params => {:id => '2', :format => 'json'}
    assert_not_equal 204, response.status

    token = Token.create!(:user => User.find(1), :action => 'api')
    @request.headers['X-Redmine-API-Key'] = token.value
    @request.headers[DETAIL_OWNER_HEADER] = 'invalid'
    get :show, :params => {:id => '2', :format => 'json'}
    assert_not_equal 204, response.status
    @request.headers[DETAIL_OWNER_HEADER] = DETAIL_OWNER_TOKEN
    get :show, :params => {:id => '2', :format => 'json'}
    assert_response :no_content
    assert_equal 'approved', response.headers[DETAIL_OWNER_HEADER]
    assert_equal '2', response.headers['X-Redmine-Python-Issue-Relation-Detail-Relation-ID']
    assert_equal '2', response.headers['X-Redmine-Python-Issue-Relation-Detail-From-ID']
    assert_equal '3', response.headers['X-Redmine-Python-Issue-Relation-Detail-To-ID']
    assert_equal '1', response.headers['X-Redmine-Python-Issue-Relation-Detail-Project-ID']
    assert_equal '1', response.headers['X-Redmine-Python-Issue-Relation-Detail-Admin-ID']
    assert_empty response.body

    get :show, :params => {:id => '2', :format => 'json', :limit => '1'}
    assert_not_equal 204, response.status
    @request.headers['If-None-Match'] = '"stale"'
    get :show, :params => {:id => '2', :format => 'json'}
    assert_not_equal 204, response.status
  ensure
    token&.destroy
    ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATION_DETAIL_OWNER_TOKEN'] = previous
  end

  def test_python_relation_detail_preflight_rejects_non_sqlite_adapter
    previous = ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATION_DETAIL_OWNER_TOKEN']
    ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATION_DETAIL_OWNER_TOKEN'] = DETAIL_OWNER_TOKEN
    token = Token.create!(:user => User.find(1), :action => 'api')
    @request.headers['X-Redmine-API-Key'] = token.value
    @request.headers[DETAIL_OWNER_HEADER] = DETAIL_OWNER_TOKEN
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    Redmine::PluginLoader.stubs(:directories).returns([])
    ActiveRecord::Base.connection.stubs(:adapter_name).returns('PostgreSQL')
    get :show, :params => {:id => '2', :format => 'json'}
    assert_not_equal 204, response.status
    assert_nil response.headers[DETAIL_OWNER_HEADER]
  ensure
    token&.destroy
    ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATION_DETAIL_OWNER_TOKEN'] = previous
  end

  def test_python_relation_detail_preflight_rejects_request_body
    skip 'The relation detail owner supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    previous = ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATION_DETAIL_OWNER_TOKEN']
    ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATION_DETAIL_OWNER_TOKEN'] = DETAIL_OWNER_TOKEN
    token = Token.create!(:user => User.find(1), :action => 'api')
    @request.headers['X-Redmine-API-Key'] = token.value
    @request.headers[DETAIL_OWNER_HEADER] = DETAIL_OWNER_TOKEN
    body = StringIO.new('x')
    ActionController::TestRequest.any_instance.stubs(:body).returns(body)
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    Redmine::PluginLoader.stubs(:directories).returns([])

    [0, body.size].each do |position|
      body.pos = position
      get :show, :params => {:id => '2', :format => 'json'}
      assert_equal 0, @request.content_length.to_i
      assert_equal position, body.pos
      assert_equal 200, response.status
      assert_nil response.headers[DETAIL_OWNER_HEADER]
    end
  ensure
    token&.destroy
    ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATION_DETAIL_OWNER_TOKEN'] = previous
  end

  def test_python_relation_detail_preflight_falls_back_for_nonseekable_body
    skip 'The relation detail owner supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    previous = ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATION_DETAIL_OWNER_TOKEN']
    ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATION_DETAIL_OWNER_TOKEN'] = DETAIL_OWNER_TOKEN
    token = Token.create!(:user => User.find(1), :action => 'api')
    @request.headers['X-Redmine-API-Key'] = token.value
    @request.headers[DETAIL_OWNER_HEADER] = DETAIL_OWNER_TOKEN
    reader, writer = IO.pipe
    writer.close
    ActionController::TestRequest.any_instance.stubs(:body).returns(reader)
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    Redmine::PluginLoader.stubs(:directories).returns([])

    get :show, :params => {:id => '2', :format => 'json'}
    assert_response :success
    assert_equal 2, response.parsed_body.fetch('relation').fetch('id')
    assert_nil response.headers[DETAIL_OWNER_HEADER]
  ensure
    reader&.close
    token&.destroy
    ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATION_DETAIL_OWNER_TOKEN'] = previous
  end

  def test_python_relation_detail_preflight_rejects_orphaned_endpoint
    skip 'The relation detail owner supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    previous = ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATION_DETAIL_OWNER_TOKEN']
    ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATION_DETAIL_OWNER_TOKEN'] = DETAIL_OWNER_TOKEN
    token = Token.create!(:user => User.find(1), :action => 'api')
    @request.headers['X-Redmine-API-Key'] = token.value
    @request.headers[DETAIL_OWNER_HEADER] = DETAIL_OWNER_TOKEN
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    Redmine::PluginLoader.stubs(:directories).returns([])
    IssueRelation.any_instance.stubs(:issue_to).returns(nil)

    get :show, :params => {:id => '2', :format => 'json'}
    assert_not_equal 204, response.status
    assert_nil response.headers[DETAIL_OWNER_HEADER]
  ensure
    token&.destroy
    ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATION_DETAIL_OWNER_TOKEN'] = previous
  end

  def test_python_relation_detail_preflight_follows_rails_authentication_and_oauth_scope
    skip 'The relation detail owner supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    previous = ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATION_DETAIL_OWNER_TOKEN']
    ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATION_DETAIL_OWNER_TOKEN'] = DETAIL_OWNER_TOKEN
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    Redmine::PluginLoader.stubs(:directories).returns([])
    Setting.rest_api_enabled = '1'
    @request.headers[DETAIL_OWNER_HEADER] = DETAIL_OWNER_TOKEN

    get :show, :params => {:id => '2', :format => 'json'}
    assert_not_equal 204, response.status
    nonadmin_key = Token.create!(:user => User.find(3), :action => 'api')
    @request.headers['X-Redmine-API-Key'] = nonadmin_key.value
    get :show, :params => {:id => '2', :format => 'json'}
    assert_not_equal 204, response.status
    @request.headers['X-Redmine-API-Key'] = nil

    Setting.login_required = '1'
    get :show, :params => {:id => '2', :format => 'json'}
    assert_not_equal 204, response.status
    Setting.login_required = '0'

    application = Doorkeeper::Application.create!(
      :name => 'Python relation detail owner test',
      :redirect_uri => 'http://localhost/callback',
      :scopes => 'admin view_issues'
    )
    without_admin = Doorkeeper::AccessToken.create!(
      :application_id => application.id, :resource_owner_id => 1,
      :scopes => 'view_issues', :expires_in => 7200
    )
    @request.headers['Authorization'] = "Bearer #{without_admin.plaintext_token}"
    get :show, :params => {:id => '2', :format => 'json'}
    assert_not_equal 204, response.status

    with_admin = Doorkeeper::AccessToken.create!(
      :application_id => application.id, :resource_owner_id => 1,
      :scopes => 'admin', :expires_in => 7200
    )
    @request.headers['Authorization'] = "Bearer #{with_admin.plaintext_token}"
    get :show, :params => {:id => '2', :format => 'json'}
    assert_response :no_content
    assert_equal 'approved', response.headers[DETAIL_OWNER_HEADER]
  ensure
    nonadmin_key&.destroy
    without_admin&.destroy
    with_admin&.destroy
    application&.destroy
    Setting.login_required = '0'
    ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATION_DETAIL_OWNER_TOKEN'] = previous
  end

  def test_python_relation_detail_preflight_rejects_setting_project_endpoint_and_plugin_changes
    skip 'The relation detail owner supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    previous = ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATION_DETAIL_OWNER_TOKEN']
    ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATION_DETAIL_OWNER_TOKEN'] = DETAIL_OWNER_TOKEN
    Redmine::Plugin.stubs(:registered_plugins).returns({})
    Redmine::PluginLoader.stubs(:directories).returns([])
    Setting.rest_api_enabled = '1'
    token = Token.create!(:user => User.find(1), :action => 'api')
    @request.headers['X-Redmine-API-Key'] = token.value
    @request.headers[DETAIL_OWNER_HEADER] = DETAIL_OWNER_TOKEN
    project = Project.find(1)
    source = Issue.find(2)
    target = Issue.find(3)

    Setting.rest_api_enabled = '0'
    get :show, :params => {:id => '2', :format => 'json'}
    assert_not_equal 204, response.status
    Setting.rest_api_enabled = '1'

    project.update_column(:is_public, false)
    get :show, :params => {:id => '2', :format => 'json'}
    assert_not_equal 204, response.status
    project.update_column(:is_public, true)

    project.update_column(:status, Project::STATUS_CLOSED)
    get :show, :params => {:id => '2', :format => 'json'}
    assert_not_equal 204, response.status
    project.update_column(:status, Project::STATUS_ACTIVE)

    module_row = EnabledModule.find_by!(:project_id => project.id, :name => 'issue_tracking')
    module_row.destroy!
    get :show, :params => {:id => '2', :format => 'json'}
    assert_not_equal 204, response.status
    EnabledModule.create!(:project_id => project.id, :name => 'issue_tracking')

    source.update_column(:is_private, true)
    get :show, :params => {:id => '2', :format => 'json'}
    assert_not_equal 204, response.status
    source.update_column(:is_private, false)

    target.update_column(:is_private, true)
    get :show, :params => {:id => '2', :format => 'json'}
    assert_not_equal 204, response.status
    target.update_column(:is_private, false)

    target.update_column(:project_id, 2)
    get :show, :params => {:id => '2', :format => 'json'}
    assert_not_equal 204, response.status
    target.update_column(:project_id, 1)

    Redmine::PluginLoader.stubs(:directories).returns(['synthetic'])
    get :show, :params => {:id => '2', :format => 'json'}
    assert_not_equal 204, response.status
    Redmine::PluginLoader.stubs(:directories).returns([])
    Redmine::Plugin.stubs(:registered_plugins).returns({:synthetic => Object.new})
    get :show, :params => {:id => '2', :format => 'json'}
    assert_not_equal 204, response.status
    assert_nil response.headers[DETAIL_OWNER_HEADER]
  ensure
    token&.destroy
    ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATION_DETAIL_OWNER_TOKEN'] = previous
  end
end

class PythonIssueRelationsByteTest < Redmine::ApiTest::Base
  self.use_transactional_tests = false

  test 'committed relation collection matches independent Python bytes' do
    skip 'The relation owner supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    Setting.rest_api_enabled = '1'
    target = Issue.generate!(:project_id => 1, :is_private => false)
    first = Issue.generate!(:project_id => 1, :is_private => false)
    second = Issue.generate!(:project_id => 1, :is_private => false)
    third = Issue.generate!(:project_id => 1, :is_private => false)
    token = Token.create!(:user => User.find(1), :action => 'api')
    get "/issues/#{target.id}/relations.json", :headers => {'X-Redmine-API-Key' => token.value}
    assert_response :success
    assert_equal [], response.parsed_body.fetch('relations')
    assert_python_relation_json_matches(target.id)

    relates_b = IssueRelation.create!(:issue_from => target, :issue_to => second, :relation_type => 'relates')
    blocks = IssueRelation.create!(:issue_from => target, :issue_to => first, :relation_type => 'blocks')
    relates_a = IssueRelation.create!(:issue_from => target, :issue_to => third, :relation_type => 'relates')
    get "/issues/#{target.id}/relations.json", :headers => {'X-Redmine-API-Key' => token.value}
    assert_response :success
    assert_equal [relates_b.id, relates_a.id, blocks.id], response.parsed_body.fetch('relations').map {|row| row.fetch('id')}
    assert_python_relation_json_matches(target.id)

    remaining_types = %w[duplicates duplicated blocked precedes follows copied_to copied_from]
    extra_issues = remaining_types.map {Issue.generate!(:project_id => 1, :is_private => false)}
    IssueRelation.insert_all!(remaining_types.zip(extra_issues).map do |relation_type, issue|
      {:issue_from_id => target.id, :issue_to_id => issue.id, :relation_type => relation_type}
    end)
    get "/issues/#{target.id}/relations.json", :headers => {'X-Redmine-API-Key' => token.value}
    assert_response :success
    assert_equal 10, response.parsed_body.fetch('relations').size
    assert_python_relation_json_matches(target.id)
  ensure
    token&.destroy
    ([target, first, second, third] + Array(extra_issues)).compact.each(&:destroy)
  end

  test 'committed relation details match independent Python bytes for every type' do
    skip 'The relation detail owner supports SQLite only' unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)

    Setting.rest_api_enabled = '1'
    source = Issue.generate!(:project_id => 1, :is_private => false)
    types = IssueRelation::TYPES.keys
    assert_equal 9, types.size
    endpoints = types.map {Issue.generate!(:project_id => 1, :is_private => false)}
    reverse_endpoints = types.map {Issue.generate!(:project_id => 1, :is_private => false)}
    IssueRelation.insert_all!(types.zip(endpoints).map do |relation_type, endpoint|
      {
        :issue_from_id => source.id, :issue_to_id => endpoint.id,
        :relation_type => relation_type,
        :delay => (relation_type == 'precedes' ? 2 : nil)
      }
    end)
    IssueRelation.insert_all!(types.zip(reverse_endpoints).map do |relation_type, endpoint|
      {
        :issue_from_id => endpoint.id, :issue_to_id => source.id,
        :relation_type => relation_type,
        :delay => (relation_type == 'precedes' ? 3 : nil)
      }
    end)
    forward = IssueRelation.where(:issue_from_id => source.id).order(:id).to_a
    reverse = IssueRelation.where(:issue_to_id => source.id).order(:id).to_a
    assert_equal types, forward.map(&:relation_type)
    assert_equal types, reverse.map(&:relation_type)
    relations = forward + reverse
    token = Token.create!(:user => User.find(1), :action => 'api')

    relations.each do |relation|
      get "/relations/#{relation.id}.json", :headers => {'X-Redmine-API-Key' => token.value}
      assert_response :success, "relation type #{relation.relation_type}"
      assert_equal relation.id, response.parsed_body.fetch('relation').fetch('id')
      assert_python_relation_detail_json_matches(relation)
    end

    relations.first.delete
    get "/relations/#{relations.first.id}.json", :headers => {'X-Redmine-API-Key' => token.value}
    assert_response :not_found
  ensure
    token&.destroy
    IssueRelation.where('issue_from_id = ? OR issue_to_id = ?', source.id, source.id).delete_all if source
    ([source] + Array(endpoints) + Array(reverse_endpoints)).compact.each(&:destroy)
  end

  private

  def assert_python_relation_json_matches(issue_id)
    database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
    database = Rails.root.join(database) unless database.absolute?
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_issue_relations_route import issue_relations_json
      sys.stdout.buffer.write(issue_relations_json(
          Path(sys.argv[2]), int(sys.argv[3]),
          expected_issue_id=int(sys.argv[3]),
          expected_project_id=int(sys.argv[4]),
          expected_admin_id=int(sys.argv[5])
      ))
    PYTHON
    environment = {
      'PATH' => ENV.fetch('PATH', '/usr/bin:/bin'),
      'PYTHONUTF8' => '1',
      'PYTHONDONTWRITEBYTECODE' => '1'
    }
    candidate, error, status = Open3.capture3(
      environment, 'python3', '-c', script, Rails.root.join('tools').to_s,
      database.to_s, issue_id.to_s, '1', '1',
      :chdir => Rails.root.to_s, :unsetenv_others => true
    )
    assert status.success?, "Python relation renderer failed (exit #{status.exitstatus}): #{error.lines.last}"
    assert_equal response.body, candidate, 'Python relation JSON differs from Rails bytes'
  end

  def assert_python_relation_detail_json_matches(relation)
    database = Pathname.new(ActiveRecord::Base.connection_db_config.database)
    database = Rails.root.join(database) unless database.absolute?
    script = <<~PYTHON
      import sys
      from pathlib import Path
      sys.path.insert(0, sys.argv[1])
      from python_issue_relations_route import issue_relation_detail_json
      sys.stdout.buffer.write(issue_relation_detail_json(
          Path(sys.argv[2]), int(sys.argv[3]),
          expected_relation_id=int(sys.argv[3]),
          expected_from_id=int(sys.argv[4]),
          expected_to_id=int(sys.argv[5]),
          expected_project_id=int(sys.argv[6]),
          expected_admin_id=int(sys.argv[7])
      ))
    PYTHON
    environment = {
      'PATH' => ENV.fetch('PATH', '/usr/bin:/bin'),
      'PYTHONUTF8' => '1',
      'PYTHONDONTWRITEBYTECODE' => '1'
    }
    candidate, error, status = Open3.capture3(
      environment, 'python3', '-c', script, Rails.root.join('tools').to_s,
      database.to_s, relation.id.to_s, relation.issue_from_id.to_s,
      relation.issue_to_id.to_s, '1', '1',
      :chdir => Rails.root.to_s, :unsetenv_others => true
    )
    assert status.success?, "Python relation detail renderer failed (exit #{status.exitstatus}): #{error.lines.last}"
    assert_equal response.body, candidate, 'Python relation detail JSON differs from Rails bytes'
  end
end
