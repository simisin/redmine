# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class PluginContractIssuesController < ApplicationController
  def update
    issue = Issue.visible.find(params[:id])
    raise Unauthorized unless User.current.allowed_to?(:edit_issues, issue.project)

    issue.update!(subject: params.require(:subject))
    render json: {id: issue.id, subject: issue.subject}
  end
end
