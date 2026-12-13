# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

module Redmine
  module MyAccountOwnerGuard
    CONTROLLER_SHA256 = '12f915c8f97d7209faa76e34ff196e5d47698f20808fae11348d09e31e6a879c'

    EXPECTED_CALLBACKS = [
      [:around, :track_python_my_account_sql],
      [:before, :guard_wiki_extensions_emoticon],
      [:around, :track_python_users_detail_sql],
      [:before, :guard_python_users_detail_builtins],
      [:around, :track_python_empty_search_sql],
      [:around, :track_python_queries_index_sql],
      [:before, :guard_python_queries_index_builtins],
      [:before, :verify_authenticity_token],
      [:after, :verify_same_origin_request],
      [:before, :api_session],
      [:before, :session_expiration],
      [:before, :user_setup],
      [:before, :check_if_login_required],
      [:before, :set_localization],
      [:before, :check_password_change],
      [:before, :check_twofa_activation],
      [:after, :record_project_usage],
      [:around, :sudo_mode],
      [:before, :require_login],
      [:before, :deny_account_modification_via_oauth],
      [:before, :sudo_request, [], [:put]],
      [:before, :sudo_request, [], []]
    ].freeze

    def self.controller_current?
      Digest::SHA256.file(Rails.root.join('app/controllers/my_controller.rb')).hexdigest ==
        CONTROLLER_SHA256
    end
  end
end
