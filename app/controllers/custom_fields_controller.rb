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

class CustomFieldsController < ApplicationController
  PYTHON_CUSTOM_FIELDS_INDEX_VIEW_SHA256 = '0c1d8515e76c3f8246aa1114a80d6761fd49f2ca19e514dbbfc8aa31298d7756'
  PYTHON_CUSTOM_FIELDS_INDEX_STRUCTURE_SHA256 = '33fd36e7993d53b0adff93b1c65790befeb625bfbe372a79adb75499bb88981b'
  PYTHON_CUSTOM_FIELDS_INDEX_JSON_SHA256 = '119d4369ff99807077bc78684be8270d61d88e10ae302405a5697f8a7dee5fd9'
  PYTHON_CUSTOM_FIELDS_INDEX_AS_JSON_SHA256 = 'fb318589f6f1c6fe97bbafaf0b2e93528f53aa518f359fc83ffeda01521cae1c'
  PYTHON_CUSTOM_FIELDS_INDEX_ENCODING_SHA256 = '429aa42e84467324d7bdef291fc6e1e695dceb2882a3826e43170a6a4fef765f'
  PYTHON_CUSTOM_FIELDS_INDEX_JSON_CODER_SHA256 = '4517bbea2ec577573dae3b065171e9c2fb73c2b47952a0359c7ae13e8c9dafb1'
  PYTHON_CUSTOM_FIELDS_INDEX_JSON_STATE_SHA256 = '4eb20f9738d4be3df512b1e7adfef44e6dc72c47167c340b2eb27d1a79ff679f'
  PYTHON_CUSTOM_FIELDS_INDEX_JSON_V3_CODER_SHA256 = 'f8567b712f3bfada3c3a49c5795c98f515a0b0e39f10d46f2982b469526df0de'
  PYTHON_CUSTOM_FIELDS_INDEX_JSON_V3_STATE_SHA256 = '103dae0b2e13aa9dd5e9985f83480c3db34522f4a6601b4ccc3b4108de0b4ec3'
  PYTHON_CUSTOM_FIELDS_INDEX_MAX_ROWS = 25
  PYTHON_CUSTOM_FIELDS_INDEX_MAX_TEXT_BYTES = 4096

  layout 'admin'
  self.main_menu = false

  prepend_around_action :track_python_custom_fields_index_sql, :only => :index
  before_action :require_admin
  before_action :build_new_custom_field, :only => [:new, :create]
  before_action :find_custom_field, :only => [:edit, :update, :destroy]
  accept_api_auth :index

  def index
    respond_to do |format|
      format.html do
        @custom_fields_by_type = CustomField.all.group_by {|f| f.class.name}
        @custom_fields_projects_count =
          IssueCustomField.where(is_for_all: false).joins(:projects).group(:custom_field_id).count
      end
      format.api do
        @custom_fields = CustomField.includes(:roles).all.to_a
        issue_custom_fields = @custom_fields.grep(IssueCustomField)
        ActiveRecord::Associations::Preloader.new(
          records: issue_custom_fields,
          associations: [:projects, :trackers]
        ).call
        return if python_custom_fields_index_preflight?
      end
    end
  end

  def new
    @custom_field.field_format = 'string' if @custom_field.field_format.blank?
    @custom_field.default_value = nil
  end

  def create
    if @custom_field.save
      flash[:notice] = l(:notice_successful_create)
      call_hook(:controller_custom_fields_new_after_save, :params => params, :custom_field => @custom_field)
      if params[:continue]
        redirect_to new_custom_field_path({:type => @custom_field.type})
      else
        redirect_to custom_fields_path({:tab => @custom_field.type})
      end
    else
      render :action => 'new'
    end
  end

  def edit
  end

  def update
    @custom_field.safe_attributes = params[:custom_field]
    if @custom_field.save
      call_hook(:controller_custom_fields_edit_after_save, :params => params, :custom_field => @custom_field)
      respond_to do |format|
        format.html do
          flash[:notice] = l(:notice_successful_update)
          redirect_back_or_default edit_custom_field_path(@custom_field)
        end
        format.js {head :ok}
      end
    else
      respond_to do |format|
        format.html {render :action => 'edit'}
        format.js {head :unprocessable_content}
      end
    end
  end

  def destroy
    begin
      if @custom_field.destroy
        flash[:notice] = l(:notice_successful_delete)
      end
    rescue
      flash[:error] = l(:error_can_not_delete_custom_field)
    end
    redirect_to custom_fields_path(:tab => @custom_field.class.name)
  end

  private

  def python_custom_fields_index_marked?
    action_name == 'index' && request.get? && request.path == '/custom_fields.json' &&
      request.headers['X-Redmine-Python-Custom-Fields-Index-Preflight'].present?
  end

  def track_python_custom_fields_index_sql
    return yield unless python_custom_fields_index_marked?

    @python_custom_fields_index_sql_wrote = false
    request_thread = Thread.current
    subscriber = ActiveSupport::Notifications.subscribe('sql.active_record') do |*, payload|
      next unless Thread.current == request_thread

      sql = payload[:sql].to_s.lstrip
      @python_custom_fields_index_sql_wrote = true unless /\ASELECT\b/i.match?(sql)
    end
    begin
      yield
    ensure
      ActiveSupport::Notifications.unsubscribe(subscriber)
    end
  end

  def python_custom_fields_index_builtins?
    controller_file = Rails.root.join('app/controllers/custom_fields_controller.rb').to_s
    application_file = Rails.root.join('app/controllers/application_controller.rb').to_s
    model_file = Rails.root.join('app/models/custom_field.rb').to_s
    format_file = Rails.root.join('lib/redmine/field_format.rb').to_s
    view_file = Rails.root.join('app/views/custom_fields/index.api.rsb')
    return false unless CustomFieldsController.instance_method(:index).owner == CustomFieldsController &&
                        CustomFieldsController.instance_method(:index).source_location&.first == controller_file
    return false unless ApplicationController.instance_method(:record_project_usage).owner == ApplicationController &&
                        ApplicationController.instance_method(:record_project_usage).source_location&.first == application_file &&
                        CustomFieldsController.instance_method(:record_project_usage).owner == ApplicationController
    return false unless CustomField.instance_method(:possible_values_options).owner == CustomField &&
                        CustomField.instance_method(:possible_values_options).source_location&.first == model_file &&
                        UserCustomField.instance_method(:possible_values_options).owner == CustomField &&
                        UserCustomField.instance_method(:format).owner == CustomField

    format = Redmine::FieldFormat.find('string')
    return false unless Redmine::FieldFormat.method(:find).source_location&.first == format_file &&
                        format.instance_of?(Redmine::FieldFormat::StringFormat) &&
                        format.method(:possible_values_options).owner == Redmine::FieldFormat::Base &&
                        format.method(:possible_values_options).source_location&.first == format_file

    return false unless python_custom_fields_index_json_builder?

    Digest::SHA256.file(view_file).hexdigest == PYTHON_CUSTOM_FIELDS_INDEX_VIEW_SHA256
  end

  def python_custom_fields_index_json_builder?
    structure = Redmine::Views::Builders::Structure
    builder = Redmine::Views::Builders::Json
    structure_file = Rails.root.join('lib/redmine/views/builders/structure.rb').to_s
    builder_file = Rails.root.join('lib/redmine/views/builders/json.rb').to_s
    {structure => [:initialize, :array, :method_missing, :encode_value],
     builder => [:initialize, :jsonp, :output]}.all? do |klass, names|
      file = klass == structure ? structure_file : builder_file
      names.all? do |name|
        method = klass.instance_method(name)
        method.owner == klass && method.source_location&.first == file
      end
    end &&
      Digest::SHA256.file(structure_file).hexdigest == PYTHON_CUSTOM_FIELDS_INDEX_STRUCTURE_SHA256 &&
      Digest::SHA256.file(builder_file).hexdigest == PYTHON_CUSTOM_FIELDS_INDEX_JSON_SHA256 &&
      python_custom_fields_index_json_encoder?
  end

  def python_custom_fields_index_json_encoder?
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
      coder_sha = PYTHON_CUSTOM_FIELDS_INDEX_JSON_CODER_SHA256
      state_sha = PYTHON_CUSTOM_FIELDS_INDEX_JSON_STATE_SHA256
      extra_state_options = {}
    when '3.3.0'
      coder_sha = PYTHON_CUSTOM_FIELDS_INDEX_JSON_V3_CODER_SHA256
      state_sha = PYTHON_CUSTOM_FIELDS_INDEX_JSON_V3_STATE_SHA256
      extra_state_options = {rfc8785: false, allow_duplicate_key: false}
    else
      return false
    end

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
                        Digest::SHA256.file(json_file).hexdigest == PYTHON_CUSTOM_FIELDS_INDEX_AS_JSON_SHA256 &&
                        Digest::SHA256.file(encoding_file).hexdigest == PYTHON_CUSTOM_FIELDS_INDEX_ENCODING_SHA256 &&
                        Digest::SHA256.file(coder_file).hexdigest == coder_sha &&
                        Digest::SHA256.file(state_file).hexdigest == state_sha

    {'probe' => "&<>\u2028\u2029"}.to_json == '{"probe":"\u0026\u003c\u003e\u2028\u2029"}'
  rescue NameError, TypeError, SystemCallError, IOError
    false
  end

  def python_custom_fields_index_text?(value)
    value.is_a?(String) && value.valid_encoding? &&
      value.bytesize <= PYTHON_CUSTOM_FIELDS_INDEX_MAX_TEXT_BYTES
  end

  def python_custom_fields_index_field_values(field)
    return nil unless field.instance_of?(UserCustomField) && field.field_format == 'string' &&
                      field.class.customized_class == User && field.format.instance_of?(Redmine::FieldFormat::StringFormat) &&
                      field.possible_values_options == []
    return nil unless field.id.instance_of?(Integer) && field.id.between?(1, 2**63 - 1)
    return nil unless python_custom_fields_index_text?(field.name) &&
                      [field.description, field.regexp, field[:default_value]].all? do |value|
                        value.nil? || python_custom_fields_index_text?(value)
                      end
    return nil unless [field.min_length, field.max_length].all? do |value|
      value.nil? || value.instance_of?(Integer) && value.between?(-(2**63), 2**63 - 1)
    end

    booleans = [field.is_required?, field.is_for_all?, field.is_filter?, field.searchable,
                field.multiple?, field.visible?, field.editable?]
    return nil unless booleans.all? {|value| value.nil? || value == true || value == false}

    [field.id, field.name, field.description, 'user', field.field_format,
     field.regexp, field.min_length, field.max_length, field.is_required?,
     field.is_for_all?, field.is_filter?, field.searchable, field.multiple?,
     field[:default_value], field.visible?, field.editable?]
  end

  def python_custom_fields_index_digest(values)
    encoded = values.map do |value|
      case value
      when Integer then "I#{value}:".b
      when String
        text = value.encode(Encoding::UTF_8).b
        "S#{text.bytesize}:".b + text
      when NilClass then 'N:'.b
      when TrueClass then 'T:'.b
      when FalseClass then 'F:'.b
      end
    end
    return nil if encoded.any?(&:nil?)

    Digest::SHA256.hexdigest(encoded.join)
  end

  def python_custom_fields_index_preflight?
    token = ENV['REDMINE_PYTHON_FRONT_CUSTOM_FIELDS_INDEX_OWNER_TOKEN']
    marker = request.headers['X-Redmine-Python-Custom-Fields-Index-Preflight']
    return false unless ENV['REDMINE_PYTHON_FRONT_CUSTOM_FIELDS_INDEX_OWNER'] == '1'
    return false unless token&.match?(/\A[A-Za-z0-9_-]{32,128}\z/) && marker.is_a?(String)
    return false unless request.get? && request.format.json? && request.path == '/custom_fields.json' &&
                        request.query_string.empty? && request.content_length.to_i.zero?
    return false if request.headers['X-Redmine-API-Key'].blank?
    return false if request.authorization.present? || request.headers['Proxy-Authorization'].present? ||
                    request.headers['Cookie'].present? || request.headers['X-Redmine-Switch-User'].present? ||
                    request.headers['X-Auth-Request-User'].present? || request.headers['X-Remote-User'].present? ||
                    request.headers['Forwarded'].present?

    forwarded_headers = request.headers.env.keys.grep(/\AHTTP_X_FORWARDED_/)
    return false if (forwarded_headers - %w[HTTP_X_FORWARDED_FOR HTTP_X_FORWARDED_HOST
                                            HTTP_X_FORWARDED_PORT HTTP_X_FORWARDED_PROTO]).any?

    unsupported = %w[If-Match If-None-Match If-Modified-Since If-Unmodified-Since If-Range Range X-Redmine-Nometa]
    return false if unsupported.any? {|name| !request.headers[name].nil?}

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
    return false unless @python_custom_fields_index_sql_wrote == false && @project.nil?
    return false unless ActiveSupport::SecurityUtils.secure_compare(token, marker)
    return false unless ActiveRecord::Base.connection.adapter_name.match?(/sqlite/i)
    return false unless ENV['TZ'] == 'UTC' && Time.now.utc_offset.zero?
    return false unless Setting.rest_api_enabled? &&
                        Redmine::PluginLoader.directories.empty? && Redmine::Plugin.registered_plugins.empty?
    return false unless python_custom_fields_index_builtins?

    admin = User.current
    return false unless admin.instance_of?(User) && admin.persisted? && admin.active? && admin.admin? &&
                        admin.id.instance_of?(Integer) && admin.id.between?(1, 2**63 - 1) &&
                        User.where(id: admin.id, type: 'User', status: Principal::STATUS_ACTIVE, admin: true).
                          limit(2).pluck(:id) == [admin.id]
    return false unless @custom_fields.instance_of?(Array) &&
                        @custom_fields.length <= PYTHON_CUSTOM_FIELDS_INDEX_MAX_ROWS

    ids = @custom_fields.map(&:id)
    return false unless ids.all? {|id| id.instance_of?(Integer) && id.between?(1, 2**63 - 1)} &&
                        ids.uniq.length == ids.length &&
                        CustomField.unscoped.limit(PYTHON_CUSTOM_FIELDS_INDEX_MAX_ROWS + 1).pluck(:id).sort == ids.sort

    if ids.any?
      role_row = ActiveRecord::Base.connection.select_value(
        "SELECT 1 FROM custom_fields_roles WHERE custom_field_id IN (#{ids.join(',')}) LIMIT 1"
      )
      return false if role_row
    end

    values = [admin.id, ids.length]
    @custom_fields.each do |field|
      field_values = python_custom_fields_index_field_values(field)
      return false unless field_values

      values.concat(field_values)
    end
    return false if @python_custom_fields_index_sql_wrote

    digest = python_custom_fields_index_digest(values)
    return false unless digest

    head :no_content,
         'Cache-Control' => 'no-cache',
         'X-Redmine-Python-Custom-Fields-Index-Preflight' => 'approved',
         'X-Redmine-Python-Custom-Fields-Index-Admin-ID' => admin.id.to_s,
         'X-Redmine-Python-Custom-Fields-Index-IDs' => ids.join(','),
         'X-Redmine-Python-Custom-Fields-Index-Count' => ids.length.to_s,
         'X-Redmine-Python-Custom-Fields-Index-Digest' => digest
    true
  rescue ArgumentError, EncodingError, TypeError, ActiveRecord::ActiveRecordError
    false
  end

  def build_new_custom_field
    @custom_field = CustomField.new_subclass_instance(params[:type])
    if @custom_field.nil?
      render :action => 'select_type'
    else
      if params[:copy].present? && (@copy_from = CustomField.find_by(id: params[:copy]))
        @custom_field.copy_from(@copy_from)
      end
      @custom_field.safe_attributes = params[:custom_field]
    end
  end

  def find_custom_field
    @custom_field = CustomField.find(params[:id])
  rescue ActiveRecord::RecordNotFound
    render_404
  end
end
