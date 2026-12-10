# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

class GitHostChangeRequestProviderSnapshotRun < ApplicationRecord
  belongs_to :git_host_connection
  belongs_to :repository
  has_many :snapshots, class_name: 'GitHostChangeRequestProviderSnapshot',
                       foreign_key: :provider_snapshot_run_id, inverse_of: :provider_snapshot_run,
                       dependent: :delete_all

  validates :run_id, presence: true, format: {
    with: /\A[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\z/
  }
  validates :binding_sha256, :page_sha256,
            format: {with: /\A[0-9a-f]{64}\z/}
  validates :db_identity_sha256, presence: true, on: :create
  validates :db_identity_sha256, format: {with: /\A[0-9a-f]{64}\z/}, allow_nil: true
  validates :after_number, numericality: {only_integer: true, greater_than_or_equal_to: 0}
  validates :item_count, numericality: {only_integer: true, greater_than_or_equal_to: 0, less_than_or_equal_to: 10}
  validates :recorded_at, presence: true
end
