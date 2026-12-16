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
require 'ipaddr'
require 'redmine/issue_relation_detail_xml_owner_guard'
require 'redmine/issue_relations_index_xml_owner_guard'

class IssueRelationsController < ApplicationController
  helper :issues

  prepend_around_action :track_python_issue_relation_detail_xml_sql, :only => :show
  prepend_around_action :track_python_issue_relations_index_xml_sql, :only => :index

  before_action :find_issue, :authorize, :only => [:index, :create]
  before_action :find_relation, :only => [:show, :destroy]

  accept_api_auth :index, :show, :create, :destroy

  def index
    return if api_request? && python_issue_relations_preflight?

    @relations = @issue.relations.select {|r| r.other_issue(@issue)&.visible?}
    return if request.format.xml? && python_issue_relations_index_xml_preflight?

    respond_to do |format|
      format.html {head :ok}
      format.api
    end
  end

  def show
    raise Unauthorized unless @relation.visible?
    return if request.format.xml? && python_issue_relation_detail_xml_preflight?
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

  def python_issue_relations_index_xml_candidate_request?
    action_name == 'index' && request.get? && request.format.xml? &&
      request.path.match?(/\A\/issues\/[1-9][0-9]{0,18}\/relations\.xml\z/) &&
      !request.headers['X-Redmine-Python-Issue-Relations-Index-Xml-Preflight'].nil?
  end

  def track_python_issue_relations_index_xml_sql
    return yield unless python_issue_relations_index_xml_candidate_request?

    @python_issue_relations_index_xml_sql_wrote = false
    @python_issue_relations_index_xml_session_before = request.session.to_hash.deep_dup
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      sql = payload[:sql].to_s.lstrip
      readonly_select = /\ASELECT\b/i.match?(sql) && !/;|--|\/\*|\*\//.match?(sql)
      @python_issue_relations_index_xml_sql_wrote = true unless readonly_select
    end
    begin
      yield
      if @python_issue_relations_index_xml_approved &&
         (@python_issue_relations_index_xml_sql_wrote ||
          request.session.to_hash != @python_issue_relations_index_xml_session_before)
        response.headers.keys.grep(/\AX-Redmine-Python-Issue-Relations-Index-Xml-/i).each do |name|
          response.headers.delete(name)
        end
      end
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def python_issue_relations_index_xml_digest(values)
    encoded = "redmine.issue.relations.index.xml.approval.v1\0".b
    encoded << [values.length].pack('n')
    values.each do |value|
      kind, raw = case value
                  when nil then ['N', ''.b]
                  when Integer
                    return nil unless value.between?(-(2**63 - 1), 2**63 - 1)

                    ['I', value.to_s.b]
                  when String then ['S', value.encode(Encoding::UTF_8).b]
                  else return nil
                  end
      encoded << kind << [raw.bytesize].pack('N') << raw
    end
    Digest::SHA256.hexdigest(encoded)
  end

  def python_issue_relations_index_xml_database_ready?(database = nil)
    database ||= File.expand_path(ActiveRecord::Base.connection_db_config.database, Rails.root)
    components = database.split(File::SEPARATOR).drop(1)
    current = File::SEPARATOR
    components.each_with_index do |component, index|
      current = File.join(current, component)
      metadata = File.lstat(current)
      return false if metadata.symlink? || (index < components.length - 1 && !metadata.directory?)
    end
    parent = File.lstat(File.dirname(database))
    return false unless parent.directory? && [0, Process.euid].include?(parent.uid) &&
                        parent.mode & 0o022 == 0

    files = [[database, 128 * 1024 * 1024],
             ["#{database}-wal", 32 * 1024 * 1024],
             ["#{database}-shm", 32 * 1024 * 1024]]
    return false unless files.all? do |path, maximum|
      metadata = File.lstat(path)
      next false unless metadata.file? && metadata.uid == Process.euid &&
                        metadata.nlink == 1 && metadata.mode & 0o022 == 0 &&
                        metadata.size <= maximum

      File.open(path, File::RDONLY | File::NOFOLLOW) do |file|
        opened = file.stat
        [opened.dev, opened.ino, opened.uid, opened.gid,
         opened.mode, opened.nlink, opened.size] ==
          [metadata.dev, metadata.ino, metadata.uid, metadata.gid,
           metadata.mode, metadata.nlink, metadata.size]
      end
    end

    File.open(database, File::RDONLY | File::NOFOLLOW) do |file|
      named = File.lstat(database)
      opened = file.stat
      return false unless [named.dev, named.ino, named.uid, named.gid,
                           named.mode, named.nlink, named.size] ==
                          [opened.dev, opened.ino, opened.uid, opened.gid,
                           opened.mode, opened.nlink, opened.size]

      header = file.read(20)
      header&.byteslice(0, 16) == "SQLite format 3\0" &&
        header.byteslice(18, 2) == "\x02\x02".b
    end
  rescue IOError, SystemCallError, TypeError, ArgumentError, NameError
    false
  end

  def python_issue_relations_index_xml_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATIONS_INDEX_XML_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Issue-Relations-Index-Xml-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATIONS_INDEX_XML_OWNER'] == '1' &&
                        token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String) &&
                        ActiveSupport::SecurityUtils.secure_compare(token, marker)
    return false unless request.get? && request.format.xml? && request.query_string.empty? &&
                        [nil, '0'].include?(request.env['CONTENT_LENGTH']) &&
                        request.headers['Accept-Encoding'] == 'identity' &&
                        request.env.keys.grep(/\AHTTP_X_REDMINE_PYTHON_/).sort == %w[
                          HTTP_X_REDMINE_PYTHON_ISSUE_RELATIONS_INDEX_XML_PREFLIGHT
                        ]
    return false if request.env.keys.any? {|name| name.start_with?('HTTP_IF_')} ||
                    %w[HTTP_TRANSFER_ENCODING HTTP_EXPECT HTTP_CONTENT_ENCODING].any? do |name|
                      request.env.key?(name)
                    end

    issue_id = params[:issue_id]
    return false unless issue_id.is_a?(String) && issue_id.match?(/\A[1-9][0-9]{0,18}\z/) &&
                        @issue.instance_of?(Issue) && @issue.id.to_s == issue_id &&
                        @project.instance_of?(Project) &&
                        request.path == "/issues/#{issue_id}/relations.xml"

    forbidden = %w[Authorization Proxy-Authorization Cookie X-Redmine-Switch-User
                   X-Auth-Request-User X-Remote-User Remote-User API-Key X-API-Key
                   X-Auth-Token X-Access-Token Forwarded X-Real-IP X-Original-URL
                   X-Rewrite-URL X-Redmine-Nometa Range]
    return false if forbidden.any? {|name| request.env.key?("HTTP_#{name.upcase.tr('-', '_')}")}
    return false unless request.env.keys.grep(/\AHTTP_X_FORWARDED_/).sort == %w[
      HTTP_X_FORWARDED_FOR HTTP_X_FORWARDED_HOST HTTP_X_FORWARDED_PORT HTTP_X_FORWARDED_PROTO
    ]

    api_key = request.headers['X-Redmine-API-Key']
    return false unless api_key.is_a?(String) && api_key.match?(/\A[0-9a-f]{40}\z/) &&
                        request.env['HTTP_X_REDMINE_API_KEY'] == api_key

    user = User.current
    api_token = Token.find_token('api', api_key)
    return false unless user.instance_of?(User) && user.persisted? && user.active? &&
                        user.admin? && user.oauth_scope.nil? && api_token&.user == user &&
                        api_token.updated_on && api_token.updated_on > 55.seconds.ago

    project = @project
    return false unless @issue.project_id == project.id && !@issue.is_private? &&
                        project.active? && project.is_public? && project.parent_id.nil? &&
                        project.module_enabled?(:issue_tracking) &&
                        user.allowed_to?(:view_issues, project) && Setting.rest_api_enabled?
    return false unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i) &&
                        ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero? &&
                        Rails.application.config.session_store == ActionDispatch::Session::CookieStore &&
                        python_issue_relations_index_xml_database_ready? &&
                        Redmine::IssueRelationsIndexXmlOwnerGuard.current?(self)
    return false unless @python_issue_relations_index_xml_sql_wrote == false &&
                        request.session.to_hash == @python_issue_relations_index_xml_session_before

    host = ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATIONS_INDEX_XML_PUBLIC_HOST'].to_s
    return false unless host.match?(/\A[a-z0-9.-]+(?::[0-9]{1,5})?\z/i) &&
                        request.get_header('HTTP_HOST') == host &&
                        request.get_header('HTTP_X_FORWARDED_HOST') == host &&
                        request.get_header('HTTP_X_FORWARDED_PROTO') == 'https' &&
                        request.get_header('HTTP_X_FORWARDED_PORT') ==
                          (host.split(':', 2)[1] || '443') && request.base_url == "https://#{host}"

    peer = request.get_header('HTTP_X_FORWARDED_FOR').to_s
    return false unless peer.bytesize.between?(3, 45) && !peer.match?(/[\s,]/) &&
                        IPAddr.new(peer).to_s == peer

    if (body = request.body)
      return false unless body.respond_to?(:pos) && body.respond_to?(:seek)

      position = body.pos
      begin
        body.rewind
        return false unless body.read(1).to_s.empty?
      ensure
        body.seek(position)
      end
    end

    raw_relations = @issue.relations.to_a
    return false unless @relations.instance_of?(Array) &&
                        raw_relations.length == @relations.length &&
                        raw_relations.length <= 256 &&
                        raw_relations.map(&:id) == @relations.map(&:id)

    ids = [@issue.id, project.id, user.id, api_token.id]
    return false unless ids.all? {|id| id.instance_of?(Integer) && id.between?(1, 2**63 - 1)}

    module_rows = EnabledModule.unscoped.where(:project_id => project.id,
                                               :name => 'issue_tracking').limit(2).pluck(:id, :name)
    return false unless module_rows.length == 1 &&
                        module_rows.first[0].instance_of?(Integer) &&
                        module_rows.first[0].between?(1, 2**63 - 1) &&
                        module_rows.first[1] == 'issue_tracking'

    rest = Setting.unscoped.where(:name => 'rest_api_enabled').limit(2).pluck(:value)
    return false unless rest == ['1']

    values = ['redmine.issue.relations.index.xml.approval.v1', @issue.id,
              project.id, user.id, api_token.id, api_token.updated_on.utc.iso8601(6),
              rest.first, user.type, user.status, user.admin? ? 1 : 0,
              project.status, project.is_public? ? 1 : 0, project.parent_id,
              module_rows.first[0], module_rows.first[1],
              @issue.project_id, @issue.is_private? ? 1 : 0, raw_relations.length]
    raw_relations.each do |relation|
      return false unless relation.instance_of?(IssueRelation) &&
                          relation.id.instance_of?(Integer) && relation.id.between?(1, 2**63 - 1) &&
                          IssueRelation::TYPES.key?(relation.relation_type) &&
                          (relation.delay.nil? ||
                           (relation.delay.instance_of?(Integer) &&
                            relation.delay.between?(-(2**63 - 1), 2**63 - 1)))

      source, target = relation.issue_from, relation.issue_to
      return false unless source.instance_of?(Issue) && target.instance_of?(Issue) &&
                          source.id != target.id &&
                          [source.id, target.id].include?(@issue.id) &&
                          source.project_id == project.id && target.project_id == project.id &&
                          !source.is_private? && !target.is_private? &&
                          relation.other_issue(@issue)&.visible?(user)

      values.push(relation.id, source.id, target.id,
                  relation.relation_type, relation.delay,
                  source.project_id, source.is_private? ? 1 : 0,
                  target.project_id, target.is_private? ? 1 : 0)
    end
    return false unless @python_issue_relations_index_xml_sql_wrote == false &&
                        request.session.to_hash == @python_issue_relations_index_xml_session_before

    digest = python_issue_relations_index_xml_digest(values)
    return false unless digest

    head :no_content,
         'Cache-Control' => 'private, no-store',
         'X-Redmine-Python-Issue-Relations-Index-Xml-Preflight' => 'approved',
         'X-Redmine-Python-Issue-Relations-Index-Xml-Issue-ID' => @issue.id.to_s,
         'X-Redmine-Python-Issue-Relations-Index-Xml-Project-ID' => project.id.to_s,
         'X-Redmine-Python-Issue-Relations-Index-Xml-Admin-ID' => user.id.to_s,
         'X-Redmine-Python-Issue-Relations-Index-Xml-Token-ID' => api_token.id.to_s,
         'X-Redmine-Python-Issue-Relations-Index-Xml-Digest' => digest
    @python_issue_relations_index_xml_approved = true
    true
  rescue ArgumentError, EncodingError, TypeError, IOError, SystemCallError,
         ActiveRecord::ActiveRecordError
    false
  end

  def python_issue_relation_detail_xml_candidate_request?
    action_name == 'show' && request.get? && request.format.xml? &&
      request.path.match?(/\A\/relations\/[1-9][0-9]{0,18}\.xml\z/) &&
      !request.headers['X-Redmine-Python-Issue-Relation-Detail-Xml-Preflight'].nil?
  end

  def track_python_issue_relation_detail_xml_sql
    return yield unless python_issue_relation_detail_xml_candidate_request?

    @python_issue_relation_detail_xml_sql_wrote = false
    @python_issue_relation_detail_xml_session_before = request.session.to_hash.deep_dup
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      sql = payload[:sql].to_s.lstrip
      readonly_select = /\ASELECT\b/i.match?(sql) && !/;|--|\/\*|\*\//.match?(sql)
      @python_issue_relation_detail_xml_sql_wrote = true unless readonly_select
    end
    begin
      yield
      if @python_issue_relation_detail_xml_approved &&
         (@python_issue_relation_detail_xml_sql_wrote ||
          request.session.to_hash != @python_issue_relation_detail_xml_session_before)
        response.headers.keys.grep(/\AX-Redmine-Python-Issue-Relation-Detail-Xml-/i).each do |name|
          response.headers.delete(name)
        end
      end
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def python_issue_relation_detail_xml_digest(values)
    encoded = "redmine.issue.relation.detail.xml.approval.v1\0".b
    encoded << [values.length].pack('n')
    values.each do |value|
      kind, raw = case value
                  when nil then ['N', ''.b]
                  when Integer
                    return nil unless value.between?(-(2**63 - 1), 2**63 - 1)

                    ['I', value.to_s.b]
                  when String then ['S', value.encode(Encoding::UTF_8).b]
                  else return nil
                  end
      encoded << kind << [raw.bytesize].pack('N') << raw
    end
    Digest::SHA256.hexdigest(encoded)
  end

  def python_issue_relation_detail_xml_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATION_DETAIL_XML_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Issue-Relation-Detail-Xml-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATION_DETAIL_XML_OWNER'] == '1' &&
                        token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String) &&
                        ActiveSupport::SecurityUtils.secure_compare(token, marker)
    return false unless request.get? && request.format.xml? && request.query_string.empty? &&
                        request.content_length.to_i.zero? &&
                        request.headers['Accept-Encoding'] == 'identity' &&
                        request.env.keys.grep(/\AHTTP_X_REDMINE_PYTHON_/).sort == %w[
                          HTTP_X_REDMINE_PYTHON_ISSUE_RELATION_DETAIL_XML_PREFLIGHT
                        ]

    relation_id = params[:id]
    return false unless relation_id.is_a?(String) && relation_id.match?(/\A[1-9][0-9]{0,18}\z/) &&
                        @relation.instance_of?(IssueRelation) && @relation.id.to_s == relation_id &&
                        request.path == "/relations/#{relation_id}.xml"

    forbidden = %w[Authorization Proxy-Authorization Cookie X-Redmine-Switch-User
                   X-Auth-Request-User X-Remote-User Remote-User API-Key X-API-Key
                   X-Auth-Token X-Access-Token Forwarded X-Real-IP X-Original-URL
                   X-Rewrite-URL X-Redmine-Nometa If-Match If-None-Match
                   If-Modified-Since If-Unmodified-Since If-Range Range]
    return false if forbidden.any? {|name| request.env.key?("HTTP_#{name.upcase.tr('-', '_')}")}
    return false unless request.env.keys.grep(/\AHTTP_X_FORWARDED_/).sort == %w[
      HTTP_X_FORWARDED_FOR HTTP_X_FORWARDED_HOST HTTP_X_FORWARDED_PORT HTTP_X_FORWARDED_PROTO
    ]

    api_key = request.headers['X-Redmine-API-Key']
    return false unless api_key.is_a?(String) && api_key.match?(/\A[0-9a-f]{40}\z/) &&
                        request.env['HTTP_X_REDMINE_API_KEY'] == api_key

    user = User.current
    return false unless user.instance_of?(User) && user.persisted? && user.active? &&
                        user.admin? && user.oauth_scope.nil? &&
                        Token.find_token('api', api_key)&.user == user

    source = @relation.issue_from
    target = @relation.issue_to
    project = source&.project
    return false unless source.instance_of?(Issue) && target.instance_of?(Issue) &&
                        project.instance_of?(Project) && source.id != target.id &&
                        source.project_id == project.id && target.project_id == project.id &&
                        !source.is_private? && !target.is_private? &&
                        project.active? && project.is_public? && project.parent_id.nil? &&
                        project.module_enabled?(:issue_tracking) &&
                        user.allowed_to?(:view_issues, project) && Setting.rest_api_enabled?
    return false unless IssueRelation::TYPES.key?(@relation.relation_type) &&
                        (@relation.delay.nil? ||
                         (@relation.delay.instance_of?(Integer) &&
                          @relation.delay.between?(-(2**63 - 1), 2**63 - 1)))
    return false unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i) &&
                        ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero? &&
                        Rails.application.config.session_store == ActionDispatch::Session::CookieStore &&
                        Redmine::IssueRelationDetailXmlOwnerGuard.current?(self)
    return false unless @python_issue_relation_detail_xml_sql_wrote == false &&
                        request.session.to_hash == @python_issue_relation_detail_xml_session_before

    host = ENV['REDMINE_PYTHON_FRONT_ISSUE_RELATION_DETAIL_XML_PUBLIC_HOST'].to_s
    return false unless host.match?(/\A[a-z0-9.-]+(?::[0-9]{1,5})?\z/i) &&
                        request.get_header('HTTP_HOST') == host &&
                        request.get_header('HTTP_X_FORWARDED_HOST') == host &&
                        request.get_header('HTTP_X_FORWARDED_PROTO') == 'https' &&
                        request.get_header('HTTP_X_FORWARDED_PORT') ==
                          (host.split(':', 2)[1] || '443') && request.base_url == "https://#{host}"

    peer = request.get_header('HTTP_X_FORWARDED_FOR').to_s
    return false unless peer.bytesize.between?(3, 45) && !peer.match?(/[\s,]/) &&
                        IPAddr.new(peer).to_s == peer

    if (body = request.body)
      return false unless body.respond_to?(:pos) && body.respond_to?(:seek)

      position = body.pos
      begin
        body.rewind
        return false unless body.read(1).to_s.empty?
      ensure
        body.seek(position)
      end
    end

    ids = [@relation.id, source.id, target.id, project.id, user.id]
    return false unless ids.all? {|id| id.instance_of?(Integer) && id.between?(1, 2**63 - 1)}

    module_rows = EnabledModule.unscoped.where(:project_id => project.id,
                                               :name => 'issue_tracking').limit(2).pluck(:id, :name)
    return false unless module_rows.length == 1 &&
                        module_rows.first[0].instance_of?(Integer) &&
                        module_rows.first[0].between?(1, 2**63 - 1) &&
                        module_rows.first[1] == 'issue_tracking'

    rest = Setting.unscoped.where(:name => 'rest_api_enabled').limit(2).pluck(:value)
    return false unless rest == ['1'] &&
                        @python_issue_relation_detail_xml_sql_wrote == false &&
                        request.session.to_hash == @python_issue_relation_detail_xml_session_before

    values = ['redmine.issue.relation.detail.xml.approval.v1', @relation.id,
              source.id, target.id, project.id, user.id, rest.first,
              user.type, user.status, user.admin? ? 1 : 0,
              project.status, project.is_public? ? 1 : 0, project.parent_id,
              module_rows.first[0], module_rows.first[1],
              source.project_id, source.is_private? ? 1 : 0,
              target.project_id, target.is_private? ? 1 : 0,
              @relation.relation_type, @relation.delay]
    digest = python_issue_relation_detail_xml_digest(values)
    return false unless digest

    head :no_content,
         'Cache-Control' => 'private, no-store',
         'X-Redmine-Python-Issue-Relation-Detail-Xml-Preflight' => 'approved',
         'X-Redmine-Python-Issue-Relation-Detail-Xml-Relation-ID' => @relation.id.to_s,
         'X-Redmine-Python-Issue-Relation-Detail-Xml-Project-ID' => project.id.to_s,
         'X-Redmine-Python-Issue-Relation-Detail-Xml-Admin-ID' => user.id.to_s,
         'X-Redmine-Python-Issue-Relation-Detail-Xml-Digest' => digest
    @python_issue_relation_detail_xml_approved = true
    true
  rescue ArgumentError, EncodingError, TypeError, IOError, SystemCallError,
         ActiveRecord::ActiveRecordError
    false
  end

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
