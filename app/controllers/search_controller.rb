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

require 'digest'
require 'redmine/views/builders/json'

class SearchController < ApplicationController
  PYTHON_EMPTY_SEARCH_VIEW_SHA256 = '1fda0c03c675db9447cc107cd2839478d25491e756b2cea6416861125d0251d0'
  PYTHON_EMPTY_SEARCH_STRUCTURE_SHA256 = '33fd36e7993d53b0adff93b1c65790befeb625bfbe372a79adb75499bb88981b'
  PYTHON_EMPTY_SEARCH_BUILDER_SHA256 = '119d4369ff99807077bc78684be8270d61d88e10ae302405a5697f8a7dee5fd9'
  PYTHON_EMPTY_SEARCH_AS_JSON_SHA256 = 'fb318589f6f1c6fe97bbafaf0b2e93528f53aa518f359fc83ffeda01521cae1c'
  PYTHON_EMPTY_SEARCH_ENCODING_SHA256 = '429aa42e84467324d7bdef291fc6e1e695dceb2882a3826e43170a6a4fef765f'
  PYTHON_EMPTY_SEARCH_JSON_CODER_SHA256 = '4517bbea2ec577573dae3b065171e9c2fb73c2b47952a0359c7ae13e8c9dafb1'
  PYTHON_EMPTY_SEARCH_JSON_STATE_SHA256 = '4eb20f9738d4be3df512b1e7adfef44e6dc72c47167c340b2eb27d1a79ff679f'
  PYTHON_EMPTY_SEARCH_JSON_V3_CODER_SHA256 = 'f8567b712f3bfada3c3a49c5795c98f515a0b0e39f10d46f2982b469526df0de'
  PYTHON_EMPTY_SEARCH_JSON_V3_STATE_SHA256 = '103dae0b2e13aa9dd5e9985f83480c3db34522f4a6601b4ccc3b4108de0b4ec3'

  before_action :find_optional_project_by_id, :authorize_global
  accept_api_auth :index

  def index
    @question = params[:q]&.strip || ""
    @all_words = params[:all_words] ? params[:all_words].present? : true
    @titles_only = params[:titles_only] ? params[:titles_only].present? : false
    @search_attachments = params[:attachments].presence || '0'
    @open_issues = params[:open_issues] ? params[:open_issues].present? : false

    case params[:format]
    when 'xml', 'json'
      @offset, @limit = api_offset_and_limit
    else
      @offset = nil
      @limit = Setting.search_results_per_page.to_i
      @limit = 10 if @limit == 0
    end

    # quick jump to an issue
    if !api_request? && (m = @question.match(/^#?(\d+)$/)) && (issue = Issue.visible.find_by_id(m[1].to_i))
      redirect_to issue_path(issue)
      return
    end

    projects_to_search =
      case params[:scope]
      when 'all'
        nil
      when 'my_projects'
        User.current.projects
      when 'bookmarks'
        Project.where(id: User.current.bookmarked_project_ids)
      when 'subprojects'
        @project ? (@project.self_and_descendants.to_a) : nil
      else
        @project
      end

    @object_types = Redmine::Search.available_search_types.dup
    if projects_to_search.is_a? Project
      # don't search projects
      @object_types.delete('projects')
      # only show what the user is allowed to view
      @object_types = @object_types.select {|o| User.current.allowed_to?(:"view_#{o}", projects_to_search)}
    end

    @scope = @object_types.select {|t| params[t].present?}
    @scope = @object_types if @scope.empty?

    fetcher = Redmine::Search::Fetcher.new(
      @question, User.current, @scope, projects_to_search,
      :all_words => @all_words, :titles_only => @titles_only, :attachments => @search_attachments, :open_issues => @open_issues,
      :cache => params[:page].present?, :params => params.to_unsafe_hash
    )

    if fetcher.tokens.present?
      @result_count = fetcher.result_count
      @result_count_by_type = fetcher.result_count_by_type
      @tokens = fetcher.tokens

      @result_pages = Paginator.new @result_count, @limit, params['page']
      @offset ||= @result_pages.offset
      @results = fetcher.results(@offset, @result_pages.per_page)
    else
      @question = ""
    end
    respond_to do |format|
      format.html {render :layout => false if request.xhr?}
      format.api do
        @results ||= []
        return if python_empty_search_preflight?

        render :layout => false
      end
    end
  end

  private

  def python_empty_search_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_EMPTY_SEARCH_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Empty-Search-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_EMPTY_SEARCH_OWNER'] == '1'
    return false unless token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String)
    return false unless request.get? && request.format.json? && request.path == '/search.json' &&
                        request.query_string.empty? && request.content_length.to_i.zero?
    return false if request.authorization.present? || request.headers['Proxy-Authorization'].present? ||
                    request.headers['X-Redmine-API-Key'].present? || request.headers['Cookie'].present? ||
                    request.headers['X-Redmine-Switch-User'].present? ||
                    request.headers['X-Auth-Request-User'].present? ||
                    request.headers['X-Remote-User'].present? || request.headers['Forwarded'].present?

    permitted_forwarded = %w[
      HTTP_X_FORWARDED_FOR HTTP_X_FORWARDED_HOST
      HTTP_X_FORWARDED_PORT HTTP_X_FORWARDED_PROTO
    ]
    return false if request.headers.env.keys.grep(/\AHTTP_X_FORWARDED_/).
                    any? {|name| !permitted_forwarded.include?(name)}
    return false if %w[If-Match If-None-Match If-Modified-Since If-Unmodified-Since If-Range Range
                       X-Redmine-Nometa].any? {|name| !request.headers[name].nil?}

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
    return false unless @python_empty_search_sql_wrote == false &&
                        ActiveSupport::SecurityUtils.secure_compare(token, marker)
    return false unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    return false unless ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero?
    return false unless Setting.rest_api_enabled? && !Setting.login_required?
    return false unless Redmine::PluginLoader.directories.empty? && Redmine::Plugin.registered_plugins.empty?
    return false unless User.current.instance_of?(AnonymousUser) &&
                        User.current.status == Principal::STATUS_ANONYMOUS
    return false unless @project.nil? && @question == '' && @result_count.nil? &&
                        @results.instance_of?(Array) && @results.empty? && @offset == 0 && @limit == 25
    return false unless SearchController.instance_method(:index).source_location&.first ==
                        Rails.root.join('app/controllers/search_controller.rb').to_s &&
                        Redmine::Views::Builders::Structure.instance_method(:array).source_location&.first ==
                        Rails.root.join('lib/redmine/views/builders/structure.rb').to_s &&
                        Redmine::Views::Builders::Json.instance_method(:output).source_location&.first ==
                        Rails.root.join('lib/redmine/views/builders/json.rb').to_s &&
                        ApplicationHelper.instance_method(:api_meta).source_location&.first ==
                        Rails.root.join('app/helpers/application_helper.rb').to_s
    return false unless Digest::SHA256.file(Rails.root.join('app/views/search/index.api.rsb')).hexdigest ==
                        PYTHON_EMPTY_SEARCH_VIEW_SHA256 && python_empty_search_json_encoder?

    expected = '{"results":[],"total_count":null,"offset":0,"limit":25}'
    return false unless {results: [], total_count: nil, offset: 0, limit: 25}.to_json == expected
    return false if @python_empty_search_sql_wrote

    head :no_content, 'X-Redmine-Python-Empty-Search-Preflight' => 'approved'
    true
  rescue ArgumentError, EncodingError, TypeError, NameError, SystemCallError, IOError,
         ActiveRecord::ActiveRecordError
    false
  end

  def python_empty_search_json_encoder?
    return false unless ActiveSupport.escape_html_entities_in_json == true &&
                        ActiveSupport.escape_js_separators_in_json == true

    encoding = ActiveSupport::JSON::Encoding
    expected = if encoding.const_defined?(:JSONGemCoderEncoder, false)
                 encoding.const_get(:JSONGemCoderEncoder, false)
               else
                 encoding.const_get(:JSONGemEncoder, false)
               end
    return false unless ActiveSupport.json_encoder == expected

    spec = Gem.loaded_specs['activesupport']
    json_spec = Gem.loaded_specs['json']
    return false unless spec && spec.version.to_s == '8.1.4.1' && json_spec

    case json_spec.version.to_s
    when '2.21.2'
      coder_sha = PYTHON_EMPTY_SEARCH_JSON_CODER_SHA256
      state_sha = PYTHON_EMPTY_SEARCH_JSON_STATE_SHA256
      extra_state_options = {}
    when '3.3.0'
      coder_sha = PYTHON_EMPTY_SEARCH_JSON_V3_CODER_SHA256
      state_sha = PYTHON_EMPTY_SEARCH_JSON_V3_STATE_SHA256
      extra_state_options = {rfc8785: false, allow_duplicate_key: false}
    else
      return false
    end

    structure_file = Rails.root.join('lib/redmine/views/builders/structure.rb').to_s
    builder_file = Rails.root.join('lib/redmine/views/builders/json.rb').to_s
    json_file = File.join(spec.full_gem_path, 'lib/active_support/core_ext/object/json.rb')
    encoding_file = File.join(spec.full_gem_path, 'lib/active_support/json/encoding.rb')
    coder_file = File.join(json_spec.full_gem_path, 'lib/json/common.rb')
    state_file = File.join(json_spec.full_gem_path, 'lib/json/ext/generator/state.rb')
    hash_method = Hash.instance_method(:to_json)
    encoder_method = expected.instance_method(:encode)
    cached = encoding.instance_variable_get(:@encoder_without_options)
    cached_method = cached.method(:encode)
    coder = expected.const_get(:CODER, false)
    coder_method = coder.method(:dump)
    state = coder.instance_variable_get(:@state)
    state_options = state.to_h
    expected_state_options = {
      indent: '', space: '', space_before: '', object_nl: '', array_nl: '',
      allow_nan: false, ascii_only: false, max_nesting: 100,
      script_safe: false, strict: true, depth: 0,
      buffer_initial_length: 1024, sort_keys: false
    }.merge(extra_state_options)
    return false unless hash_method.owner == ActiveSupport::ToJsonWithActiveSupportEncoder &&
                        hash_method.source_location&.first == json_file &&
                        ActiveSupport::JSON.method(:encode).source_location&.first == encoding_file &&
                        encoding.method(:encode_without_options).source_location&.first == encoding_file &&
                        encoder_method.owner == expected && encoder_method.source_location&.first == encoding_file &&
                        cached_method.owner == expected && cached_method.source_location&.first == encoding_file &&
                        coder_method.owner == JSON::Coder && coder_method.source_location&.first == coder_file &&
                        state.instance_of?(JSON::Ext::Generator::State) && state.frozen? &&
                        state.method(:generate).owner == JSON::Ext::Generator::State &&
                        state.method(:generate).source_location.nil? &&
                        state.method(:to_h).owner == JSON::Ext::Generator::State &&
                        state.method(:to_h).source_location&.first == state_file &&
                        state_options[:as_json].instance_of?(Proc) &&
                        state_options[:as_json].source_location == [encoding_file, 152] &&
                        state_options.except(:as_json) == expected_state_options &&
                        cached.instance_of?(expected) && cached.instance_variable_get(:@options) == {} &&
                        cached.instance_variable_get(:@escape) == true &&
                        Digest::SHA256.file(structure_file).hexdigest == PYTHON_EMPTY_SEARCH_STRUCTURE_SHA256 &&
                        Digest::SHA256.file(builder_file).hexdigest == PYTHON_EMPTY_SEARCH_BUILDER_SHA256 &&
                        Digest::SHA256.file(json_file).hexdigest == PYTHON_EMPTY_SEARCH_AS_JSON_SHA256 &&
                        Digest::SHA256.file(encoding_file).hexdigest == PYTHON_EMPTY_SEARCH_ENCODING_SHA256 &&
                        Digest::SHA256.file(coder_file).hexdigest == coder_sha &&
                        Digest::SHA256.file(state_file).hexdigest == state_sha

    true
  rescue NameError, TypeError, SystemCallError, IOError
    false
  end
end
