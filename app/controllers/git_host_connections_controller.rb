# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require 'redmine/git_host/change_request_observation'
require 'redmine/git_host/change_request_reconciliation_evidence'

class GitHostConnectionsController < ApplicationController
  accept_api_auth :index, :create, :change_requests, :change_request_observation,
                  :change_request_reconciliation_evidence, :destroy

  before_action :require_trusted_tls
  before_action :require_header_api_key
  before_action :require_login
  before_action :find_project
  before_action :authorize_manager
  before_action :require_json
  before_action :no_store

  def index
    connections = GitHostConnection.where(project_id: @project.id).order(:id)
    render json: connections.map { |connection| connection_payload(connection) }
  end

  def change_requests
    connection = GitHostConnection.where(project_id: @project.id, sync_enabled: true).find_by(id: params[:id])
    return render_404 unless connection

    events = connection.change_request_events.order(id: :desc).limit(100).to_a
    refresh_by_event = GitHostChangeRequestRefreshRequest.where(
      git_host_connection_id: connection.id, git_host_change_request_event_id: events.map(&:id)
    ).pluck(:git_host_change_request_event_id, :status, :attempt_count,
            :next_retry_at, :processed_at, :last_error_code).index_by(&:first)
    unless refresh_by_event.values.all? { |row| valid_refresh_row?(row) }
      return head :service_unavailable
    end

    render json: events.map { |event|
      refresh = refresh_by_event[event.id]
      {
        id: event.id, number: event.number, title: event.title, state: event.state,
        action: event.action, url: event.url, event_at: event.event_at.iso8601,
        refresh: refresh && {
          status: refresh[1], attempt_count: refresh[2],
          next_retry_at: refresh[3]&.iso8601, processed_at: refresh[4]&.iso8601,
          last_error_code: refresh[5]
        }
      }
    }
  end

  def change_request_observation
    raw_number = params[:number]
    return render_404 unless raw_number.is_a?(String) && raw_number.match?(/\A[1-9][0-9]{0,18}\z/)

    number = raw_number.to_i
    return render_404 if number > Redmine::GitHost::ChangeRequest::MAX_NUMBER

    connection = GitHostConnection.where(project_id: @project.id, sync_enabled: true).find_by(id: params[:id])
    return render_404 unless connection

    observation = Redmine::GitHost::ChangeRequestObservation.resolve(connection, number)
    return render_404 unless observation

    render json: observation
  end

  def change_request_reconciliation_evidence
    return render_404 unless ENV['REDMINE_GIT_HOST_RECONCILIATION_EVIDENCE'] == '1'

    path = request.env['PATH_INFO'].to_s.b
    match = Redmine::GitHost::BodyGate.reconciliation_evidence_path(path)
    return render_404 unless match && request.env['QUERY_STRING'].to_s.empty? &&
                             params[:project_id] == match[:project] &&
                             params[:id].to_s == match[:connection] &&
                             params[:number].to_s == match[:number] &&
                             request.body.read(1).to_s.empty?

    payload = Redmine::GitHost::ChangeRequestReconciliationEvidence.read(
      project_id: @project.id, connection_id: match[:connection].to_i,
      number: match[:number].to_i, actor_id: User.current.id
    )
    render json: payload
  rescue Redmine::GitHost::ChangeRequestReconciliationEvidence::Refused => e
    case e.status
    when :not_found then render_404
    when :forbidden then render_403
    when :conflict then head :conflict
    else head :service_unavailable
    end
  end

  def create
    attributes = connection_params
    wants_sync = attributes[:sync_enabled].to_s == 'true' || attributes[:sync_enabled].to_s == '1' ||
                 attributes[:repository_id].present? || attributes[:external_repository_id].present? || attributes[:provider_instance].present?
    return render_403 if wants_sync && !User.current.admin?

    connection = GitHostConnection.new(project: @project, provider: attributes[:provider])
    connection.secret = attributes[:secret]
    if wants_sync
      connection.repository = @project.repositories.find_by(id: attributes[:repository_id])
      connection.external_repository_id = attributes[:external_repository_id]
      connection.provider_instance = attributes[:provider_instance]
      connection.sync_enabled = attributes[:sync_enabled]
    end
    saved = if connection.sync_enabled? && connection.repository_id
              Redmine::GitHost::RepositoryLock.with_lock(connection.repository_id) { connection.save }
            else
              connection.save
            end
    if saved
      render json: connection_payload(connection), status: :created
    else
      render json: {errors: connection.errors.full_messages}, status: :unprocessable_content
    end
  rescue Redmine::GitHost::RepositoryLock::UnsafeLock
    head :service_unavailable
  end

  def destroy
    connection = GitHostConnection.where(project_id: @project.id).find_by(id: params[:id])
    return render_404 unless connection
    return render_403 if connection.sync_enabled? && !User.current.admin?

    connection.destroy!
    head :no_content
  end

  private

  def valid_refresh_row?(row)
    row.size == 6 && row[0].is_a?(Integer) &&
      GitHostChangeRequestRefreshRequest::STATUSES.include?(row[1]) &&
      row[2].is_a?(Integer) && row[2].between?(0, GitHostChangeRequestRefreshRequest::MAX_ATTEMPTS) &&
      [row[3], row[4]].all? { |value| value.nil? || value.respond_to?(:iso8601) } &&
      (row[5].nil? || GitHostChangeRequestRefreshRequest::ERROR_CODES.include?(row[5]))
  end

  def require_trusted_tls
    head :service_unavailable unless request.env[Redmine::GitHost::Ingress::TLS_VERIFIED_KEY] == true
  end

  def require_header_api_key
    key = request.headers['X-Redmine-API-Key']
    return head :unauthorized if key.blank? || params[:key].present? || !Setting.rest_api_enabled?

    api_user = User.find_by_api_key(key.to_s)
    head :unauthorized unless api_user && api_user.id == User.current.id
  end

  def find_project
    @project = Project.find_by(identifier: params[:project_id])
    render_404 unless @project
  end

  def authorize_manager
    return render_404 if action_name == 'change_request_reconciliation_evidence' && !@project.active?

    render_403 unless @project.active? && User.current.allowed_to?(:manage_repository, @project)
  end

  def require_json
    head :not_acceptable unless request.format.json?
  end

  def connection_params
    params.require(:connection).permit(:provider, :secret, :repository_id, :external_repository_id, :provider_instance, :sync_enabled)
  end

  def connection_payload(connection)
    {
      id: connection.id,
      provider: connection.provider,
      active: connection.active,
      sync_enabled: connection.sync_enabled,
      repository_id: connection.repository_id,
      external_repository_id: connection.external_repository_id,
      provider_instance: connection.provider_instance,
      public_id: connection.public_id,
      delivery_path: project_git_host_delivery_path(project_id: @project.identifier, public_id: connection.public_id)
    }
  end
end
