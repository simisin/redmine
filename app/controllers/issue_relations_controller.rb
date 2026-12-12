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

class IssueRelationsController < ApplicationController
  helper :issues

  before_action :find_issue, :authorize, :only => [:index, :create]
  before_action :find_relation, :only => [:show, :destroy]

  accept_api_auth :index, :show, :create, :destroy

  def index
    return if api_request? && python_issue_relations_preflight?

    @relations = @issue.relations.select {|r| r.other_issue(@issue)&.visible?}

    respond_to do |format|
      format.html {head :ok}
      format.api
    end
  end

  def show
    raise Unauthorized unless @relation.visible?
    return if api_request? && python_issue_relation_detail_preflight?

    respond_to do |format|
      format.html {head :ok}
      format.api
    end
  end

  def create
    saved = false
    params_relation = params[:relation]
    unsaved_relations = []

    relation_issues_to_id.each do |issue_to_id|
      params_relation[:issue_to_id] = issue_to_id

      @relation = IssueRelation.new
      @relation.issue_from = @issue
      @relation.safe_attributes = params_relation
      @relation.init_journals(User.current)

      begin
        saved = @relation.save
      rescue ActiveRecord::RecordNotUnique
        @relation.errors.add :base, :taken
      end

      unsaved_relations << @relation unless saved
    end

    respond_to do |format|
      format.html {redirect_to issue_path(@issue)}
      format.js do
        @relations = select_relations(@issue)
        @unsaved_relations = unsaved_relations
      end
      format.api do
        if saved
          render :action => 'show', :status => :created, :location => relation_url(@relation)
        else
          render_validation_errors(@relation)
        end
      end
    end
  end

  def destroy
    raise Unauthorized unless @relation.deletable?

    @relation.init_journals(User.current)
    @relation.destroy

    respond_to do |format|
      format.html {redirect_to issue_path(@relation.issue_from)}
      format.js do
        find_issue
        @relations = select_relations(@issue)
      end
      format.api  {render_api_ok}
    end
  end

  private

  def python_issue_relation_detail_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATION_DETAIL_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Issue-Relation-Detail-Preflight']
    return false unless token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker

    user = User.current
    source = @relation.issue_from
    target = @relation.issue_to
    project = source&.project
    return false unless [@relation.id, source&.id, target&.id, project&.id, user&.id].all? do |id|
      id.is_a?(Integer) && id.positive?
    end
    return false unless source.project_id == project.id && target.project_id == project.id
    return false unless request.get? && request.format.json? && request.query_string.empty?
    return false unless request.path == "/relations/#{@relation.id}.json" && params[:id].to_s == @relation.id.to_s
    return false unless request.content_length.to_i.zero?

    if (body = request.body)
      return false unless body.respond_to?(:pos) && body.respond_to?(:seek) && body.respond_to?(:rewind)

      begin
        position = body.pos
        begin
          body.rewind
          has_body = !body.read(1).to_s.empty?
        ensure
          body.seek(position)
        end
      rescue SystemCallError, IOError
        return false
      end
      return false if has_body
    end
    return false unless user.instance_of?(User) && user.active? && user.admin?

    unsupported_headers = %w[If-Match If-None-Match If-Modified-Since If-Unmodified-Since If-Range Range X-Redmine-Nometa]
    return false if unsupported_headers.any? {|name| !request.headers[name].nil?}
    return false unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    return false unless Setting.rest_api_enabled?
    return false unless project.active? && project.is_public? && project.enabled_module('issue_tracking')
    return false if source.is_private? || target.is_private?

    plugin_directories = Redmine::PluginLoader.directories
    return false unless plugin_directories.is_a?(Array) && plugin_directories.empty?
    return false unless Redmine::Plugin.registered_plugins.empty?
    return false unless ActiveSupport::SecurityUtils.secure_compare(token, marker)

    head :no_content,
         'X-Redmine-Python-Issue-Relation-Detail-Preflight' => 'approved',
         'X-Redmine-Python-Issue-Relation-Detail-Relation-ID' => @relation.id.to_s,
         'X-Redmine-Python-Issue-Relation-Detail-From-ID' => source.id.to_s,
         'X-Redmine-Python-Issue-Relation-Detail-To-ID' => target.id.to_s,
         'X-Redmine-Python-Issue-Relation-Detail-Project-ID' => project.id.to_s,
         'X-Redmine-Python-Issue-Relation-Detail-Admin-ID' => user.id.to_s
    true
  end

  def python_issue_relations_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATIONS_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Issue-Relations-Preflight']
    user = User.current
    return false unless @issue && @project && @issue.id.is_a?(Integer) && @issue.id.positive?
    return false unless @issue.project_id == @project.id && @project.id.is_a?(Integer) && @project.id.positive?
    return false unless request.get? && request.format.json? && request.query_string.empty?
    return false unless request.path == "/issues/#{@issue.id}/relations.json" && params[:issue_id].to_s == @issue.id.to_s
    return false unless user.instance_of?(User) && user.id.is_a?(Integer) && user.id.positive?
    return false unless user.active? && user.admin?

    unsupported_headers = %w[If-Match If-None-Match If-Modified-Since If-Unmodified-Since If-Range Range X-Redmine-Nometa]
    return false if unsupported_headers.any? {|name| !request.headers[name].nil?}
    return false unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    return false unless Setting.rest_api_enabled?
    return false unless @project.active? && @project.is_public? && @project.enabled_module('issue_tracking')
    return false if @issue.is_private?
    return false unless token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker

    plugin_directories = Redmine::PluginLoader.directories
    return false unless plugin_directories.is_a?(Array) && plugin_directories.empty?
    return false unless Redmine::Plugin.registered_plugins.empty?
    return false unless ActiveSupport::SecurityUtils.secure_compare(token, marker)

    head :no_content,
         'X-Redmine-Python-Issue-Relations-Preflight' => 'approved',
         'X-Redmine-Python-Issue-Relations-Issue-ID' => @issue.id.to_s,
         'X-Redmine-Python-Issue-Relations-Project-ID' => @project.id.to_s,
         'X-Redmine-Python-Issue-Relations-Admin-ID' => user.id.to_s
    true
  end

  def find_issue
    @issue = Issue.find(params[:issue_id])
    raise Unauthorized unless @issue.visible?

    @project = @issue.project
  rescue ActiveRecord::RecordNotFound
    render_404
  end

  def find_relation
    @relation = IssueRelation.find(params[:id])
  rescue ActiveRecord::RecordNotFound
    render_404
  end

  def relation_issues_to_id
    issue_to_id = params[:relation].require(:issue_to_id)
    case issue_to_id
    when String
      issue_to_id = issue_to_id.split(',').reject(&:blank?)
    when Integer
      issue_to_id = [issue_to_id]
    end
    issue_to_id
  rescue ActionController::ParameterMissing => e
    # We return a empty array just to loop once and return a validation error
    # ToDo: Find a better method to return an error if the param is missing.
    ['']
  end

  def select_relations(issue)
    issue.reload.relations.select {|r| r.other_issue(issue) && r.other_issue(issue).visible?}
  end
end
