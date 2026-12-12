# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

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

class DocumentsController < ApplicationController
  self.model_object = Document

  default_search_scope :documents
  before_action :find_project_by_project_id, :only => [:index, :new, :create]
  before_action :find_model_object, :except => [:index, :new, :create]
  before_action :find_project_from_association, :except => [:index, :new, :create]
  before_action :authorize
  before_action :validate_api_document_payload, :only => [:create, :update]
  accept_api_auth :index, :show, :create, :update, :destroy

  helper :attachments
  helper :custom_fields

  def index
    respond_to do |format|
      format.html do
        @sort_by = %w(category date title author).include?(params[:sort_by]) ? params[:sort_by] : 'category'
        documents = @project.documents.includes(:attachments, :category).to_a
        case @sort_by
        when 'date'
          documents.sort!{|a, b| b.updated_on <=> a.updated_on}
          @grouped = documents.group_by {|d| d.updated_on.to_date}
        when 'title'
          @grouped = documents.group_by {|d| d.title.first.upcase}
        when 'author'
          @grouped = documents.select{|d| d.attachments.any?}.group_by {|d| d.attachments.last.author}
        else
          @grouped = documents.group_by(&:category)
        end
        @document = @project.documents.build
        render :layout => false if request.xhr?
      end
      format.api do
        return if python_documents_preflight?

        @offset, @limit = api_offset_and_limit
        scope = @project.documents
        @document_count = scope.count
        @documents = scope.includes(:project, :category, :attachments).
                        preload(:custom_values => :custom_field).
                        order("#{Document.table_name}.created_on DESC, #{Document.table_name}.id DESC").
                        limit(@limit).
                        offset(@offset).
                        to_a
      end
    end
  end

  def show
    @attachments = @document.attachments.to_a
    respond_to do |format|
      format.html
      format.api {return if python_document_detail_preflight?}
    end
  end

  def new
    @document = @project.documents.build
    @document.safe_attributes = params[:document]
  end

  def create
    @document = @project.documents.build
    @document.safe_attributes = params[:document]
    attachments = params[:attachments]
    attachments ||= params[:document] && params[:document][:uploads] if api_request?
    @document.save_attachments(attachments)
    if @document.save
      respond_to do |format|
        format.html do
          render_attachment_warning_if_needed(@document)
          flash[:notice] = l(:notice_successful_create)
          redirect_to project_documents_path(@project)
        end
        format.api do
          @attachments = @document.attachments.to_a
          render :action => 'show', :status => :created, :location => document_url(@document)
        end
      end
    else
      respond_to do |format|
        format.html {render :action => 'new'}
        format.api  {render_validation_errors(@document)}
      end
    end
  end

  def edit
  end

  def update
    @document.safe_attributes = params[:document]
    if api_request?
      @document.save_attachments(params[:attachments] || (params[:document] && params[:document][:uploads]))
    end
    if @document.save
      respond_to do |format|
        format.html do
          flash[:notice] = l(:notice_successful_update)
          redirect_to document_path(@document)
        end
        format.api  {render_api_ok}
      end
    else
      respond_to do |format|
        format.html {render :action => 'edit'}
        format.api  {render_validation_errors(@document)}
      end
    end
  end

  def destroy
    @document.destroy if request.delete?
    respond_to do |format|
      format.html do
        flash[:notice] = l(:notice_successful_delete)
        redirect_to project_documents_path(@project)
      end
      format.api  {render_api_ok}
    end
  end

  def add_attachment
    attachments = Attachment.attach_files(@document, params[:attachments])
    render_attachment_warning_if_needed(@document)

    if attachments.present? && attachments[:files].present? && Setting.notified_events.include?('document_added')
      Mailer.deliver_attachments_added(attachments[:files])
    end
    redirect_to document_path(@document)
  end

  private

  def python_document_detail_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_DOCUMENT_DETAIL_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Document-Detail-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_DOCUMENT_DETAIL_OWNER'] == '1'
    return false unless token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String)
    return false unless @document && @project && @document.project_id == @project.id
    return false unless @document.category.is_a?(DocumentCategory)

    user = User.current
    ids = [@document.id, @project.id, @document.category_id, user&.id]
    return false unless ids.all? {|id| id.is_a?(Integer) && id.positive?}
    return false unless request.get? && request.format.json? && request.query_string.empty?
    return false unless request.path == "/documents/#{@document.id}.json" && params[:id].to_s == @document.id.to_s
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
    return false unless request.headers['X-Redmine-API-Key'].present? ||
                        /\A(?:Basic|Bearer) /i.match?(request.authorization.to_s)

    unsupported_headers = %w[If-Match If-None-Match If-Modified-Since If-Unmodified-Since If-Range Range X-Redmine-Nometa]
    return false if unsupported_headers.any? {|name| !request.headers[name].nil?}
    return false unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    return false unless ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero?
    return false unless Setting.rest_api_enabled?
    return false unless @project.active? && @project.is_public? && @project.enabled_module('documents')
    return false if DocumentCustomField.exists?

    plugin_directories = Redmine::PluginLoader.directories
    return false unless plugin_directories.is_a?(Array) && plugin_directories.empty?
    return false unless Redmine::Plugin.registered_plugins.empty?
    return false unless ActiveSupport::SecurityUtils.secure_compare(token, marker)

    fields = [@project.name, @document.category.name, @document.title, @document.description,
              @document.created_on&.utc&.iso8601, @document.updated_on&.utc&.iso8601]
    return false unless fields.all? {|field| field.nil? || (field.is_a?(String) && field.valid_encoding?)}
    return false unless fields[0..2].all?(&:present?)

    digest_input = fields.map do |field|
      next '-1:'.b if field.nil?

      encoded = field.encode(Encoding::UTF_8).b
      "#{encoded.bytesize}:".b + encoded
    end.join
    digest = Digest::SHA256.hexdigest(digest_input)

    head :no_content,
         'X-Redmine-Python-Document-Detail-Preflight' => 'approved',
         'X-Redmine-Python-Document-Detail-Document-ID' => @document.id.to_s,
         'X-Redmine-Python-Document-Detail-Project-ID' => @project.id.to_s,
         'X-Redmine-Python-Document-Detail-Category-ID' => @document.category_id.to_s,
         'X-Redmine-Python-Document-Detail-Admin-ID' => user.id.to_s,
         'X-Redmine-Python-Document-Detail-Digest' => digest
    true
  rescue ArgumentError, EncodingError, TypeError
    false
  end

  def python_documents_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_DOCUMENTS_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Documents-Preflight']
    return false unless @project && @project.id.to_s == params[:project_id]
    return false unless request.get? && request.path == "/projects/#{@project.id}/documents.json"
    return false unless request.query_string.empty? && request.headers['X-Redmine-Nometa'].nil?
    return false unless token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker

    plugin_directories = Redmine::PluginLoader.directories
    return false unless plugin_directories.is_a?(Array) && plugin_directories.empty?
    return false unless Redmine::Plugin.registered_plugins.empty?
    return false if DocumentCustomField.exists?
    return false unless ActiveSupport::SecurityUtils.secure_compare(token, marker)

    head :no_content, 'X-Redmine-Python-Documents-Preflight' => 'approved'
    true
  end

  def validate_api_document_payload
    return unless api_request?

    document_params = params[:document]
    return head :bad_request unless document_params.is_a?(ActionController::Parameters)

    uploads = params[:attachments] || document_params[:uploads]
    return if uploads.nil?

    entries = case uploads
              when Array then uploads
              when ActionController::Parameters then uploads.values
              end
    head :bad_request unless entries && entries.all? {|entry| valid_api_upload_entry?(entry)}
  end

  def valid_api_upload_entry?(entry)
    entry = entry.to_unsafe_h if entry.is_a?(ActionController::Parameters)
    return false unless entry.is_a?(Hash)

    token = entry['token'] || entry[:token]
    file = entry['file'] || entry[:file]
    return false if token.nil? && file.nil?
    return false if token && (!token.is_a?(String) || token.empty? || token.bytesize > 128)
    return false if file && !file.is_a?(ActionDispatch::Http::UploadedFile)

    %w[filename content_type description].all? do |name|
      value = entry[name] || entry[name.to_sym]
      value.nil? || value.is_a?(String)
    end
  end
end
