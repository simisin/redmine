# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'json'
require 'redmine/git_host/issue_link_service'

class GitHostChangeRequestIssueLinksController < ApplicationController
  accept_api_auth :index, :create

  class UniqueObject < Hash
    def []=(key, value)
      raise ArgumentError, 'duplicate JSON key' if key?(key)

      super
    end
  end

  before_action :no_store
  before_action :require_trusted_tls
  before_action :require_header_api_key
  before_action :require_canonical_path
  before_action :require_json
  before_action :find_visible_issue
  before_action :require_manage_permission, only: :create

  def index
    result = Redmine::GitHost::IssueLinkService.list(
      project_id: @project.id, issue_id: @issue.id, actor_id: User.current.id
    )
    render json: result
  rescue Redmine::GitHost::IssueLinkService::Refused => e
    render_refusal(e)
  end

  def create
    attributes = parse_command
    return head :bad_request unless attributes

    result = Redmine::GitHost::IssueLinkService.command(
      project_id: @project.id, issue_id: @issue.id,
      actor_id: User.current.id, attributes: attributes
    )
    render json: result
  rescue Redmine::GitHost::IssueLinkService::Refused => e
    render_refusal(e)
  end

  private

  def require_trusted_tls
    head :service_unavailable unless request.env[Redmine::GitHost::Ingress::TLS_VERIFIED_KEY] == true
  end

  def require_header_api_key
    key = request.headers['X-Redmine-API-Key']
    return head :unauthorized if key.blank? || params[:key].present? || !Setting.rest_api_enabled?

    api_user = User.find_by_api_key(key.to_s)
    head :unauthorized unless api_user && api_user.id == User.current.id
  end

  def require_canonical_path
    return head :bad_request unless request.query_string.empty?

    match = Redmine::GitHost::BodyGate.issue_link_path(request.env['PATH_INFO'].to_s.b)
    return head :not_found unless match && params[:project_id] == match[:project] &&
                                  params[:issue_id] == match[:issue]
  end

  def require_json
    return head :not_acceptable unless request.format.json?
    return if request.get? || request.media_type == 'application/json'

    head :unsupported_media_type
  end

  def find_visible_issue
    @project = Project.find_by(identifier: params[:project_id])
    @issue = Issue.find_by(id: params[:issue_id])
    return head :not_found unless @project&.active? && @project.module_enabled?('issue_tracking') &&
                                  @project.module_enabled?('repository') && @issue&.project_id == @project.id &&
                                  @issue.visible?(User.current)

    head :forbidden unless User.current.allowed_to?(:view_changesets, @project)
  end

  def require_manage_permission
    head :forbidden unless User.current.allowed_to?(:manage_issue_relations, @project)
  end

  def parse_command
    raw = request.env[Redmine::GitHost::BodyGate::BOUNDED_BODY_KEY]
    return unless raw.is_a?(String) && raw.bytesize.between?(1, Redmine::GitHost::BodyGate::MAX_ISSUE_LINK_BODY_BYTES)

    utf8 = raw.dup.force_encoding(Encoding::UTF_8)
    return unless utf8.valid_encoding?

    parsed = JSON.parse(utf8, object_class: UniqueObject, max_nesting: 2, allow_nan: false)
    parsed if parsed.is_a?(Hash) &&
              parsed.keys.sort == %w[active command_id connection_id expected_version number]
  rescue JSON::ParserError, ArgumentError, TypeError
    nil
  end

  def render_refusal(error)
    render json: {error: error.code, authoritative: false}, status: error.status
  end
end
