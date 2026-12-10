# frozen_string_literal: true

require_relative '../test_helper'
require 'active_support/configuration_file'
require 'stringio'
require 'tmpdir'

class ActiveStoragePluginRecord < ApplicationRecord
  self.table_name = 'documents'

  has_one_attached :private_file
end

class ActiveStoragePluginCompatibilityTest < ActionDispatch::IntegrationTest
  def test_plugin_style_attachment_uses_separate_tables_and_test_service
    record = ActiveStoragePluginRecord.find(1)
    content = 'private plugin content'

    record.private_file.attach(
      io: StringIO.new(content),
      filename: 'private.txt',
      content_type: 'text/plain'
    )

    assert record.reload.private_file.attached?
    assert_equal content, record.private_file.download
    assert_equal 'test', record.private_file.blob.service_name
    assert_equal 'ActiveStoragePluginRecord', record.private_file.attachment.record_type
  ensure
    record&.private_file&.purge
  end

  def test_signed_blob_url_is_unreachable_without_authentication
    blob = ActiveStorage::Blob.create_and_upload!(
      io: StringIO.new('private plugin content'),
      filename: 'private.txt',
      content_type: 'text/plain'
    )

    get "/rails/active_storage/blobs/redirect/#{blob.signed_id}/private.txt"

    assert_response :not_found
    assert_not Rails.application.routes.routes.any? { |route| route.defaults[:controller].to_s.start_with?('active_storage/') }
  ensure
    blob&.purge
  end
end

class ActiveStorageDiskRootTest < ActiveSupport::TestCase
  def test_storage_configuration_preserves_hash_in_paths
    assert_storage_configuration_paths(
      local_root: '/srv/redmine # archive/files/active_storage',
      checkout_root: '/srv/redmine # checkout'
    )
  end

  def test_storage_configuration_preserves_newlines_in_paths
    assert_storage_configuration_paths(
      local_root: "/srv/redmine\narchive/files/active_storage",
      checkout_root: "/srv/redmine\ncheckout"
    )
  end

  def test_storage_configuration_preserves_backslashes_in_paths
    assert_storage_configuration_paths(
      local_root: 'C:\\Redmine # archive\\files\\active_storage',
      checkout_root: 'C:\\Redmine # checkout'
    )
  end

  def test_storage_configuration_keeps_inactive_local_service_null
    Redmine::ActiveStorageDiskRoot.stubs(:local_service_root).returns(nil)

    configuration = ActiveSupport::ConfigurationFile.parse(Rails.root.join('config/storage.yml'))

    assert_nil configuration.dig('local', 'root')
  end

  def test_creates_owner_only_root_outside_public_directory
    with_storage_directories do |root, files, public_dir|
      disk_root = Redmine::ActiveStorageDiskRoot.prepare!(files_root: files, public_root: public_dir)

      assert_equal files.join('active_storage').realpath, disk_root
      assert_equal 0, disk_root.stat.mode & 0o077 unless Gem.win_platform?
      assert_not disk_root.to_s.start_with?(root.join('public').to_s)
    end
  end

  def test_rejects_parent_symlink_into_public_directory
    skip 'Creating directory symlinks requires special privileges on Windows' if Gem.win_platform?

    with_storage_directories(create_files: false) do |_root, files, public_dir|
      File.symlink(public_dir, files)

      assert_raises(Redmine::ActiveStorageDiskRoot::UnsafeRoot) do
        Redmine::ActiveStorageDiskRoot.prepare!(files_root: files, public_root: public_dir)
      end
    end
  end

  def test_accepts_private_parent_symlink
    skip 'Creating directory symlinks requires special privileges on Windows' if Gem.win_platform?

    with_storage_directories(create_files: false) do |root, files, public_dir|
      private_dir = root.join('private')
      private_dir.mkdir
      File.symlink(private_dir, files)

      disk_root = Redmine::ActiveStorageDiskRoot.prepare!(files_root: files, public_root: public_dir)

      assert_equal private_dir.join('active_storage').realpath, disk_root
    end
  end

  def test_rejects_writable_symlink_target_ancestor
    skip 'POSIX permission bits are required' if Gem.win_platform?

    with_storage_directories(create_files: false) do |root, files, public_dir|
      writable = root.join('writable')
      writable.mkdir
      private_dir = writable.join('private')
      private_dir.mkdir
      File.chmod(0o777, writable)
      File.symlink(private_dir, files)

      assert_raises(Redmine::ActiveStorageDiskRoot::UnsafeRoot) do
        Redmine::ActiveStorageDiskRoot.prepare!(files_root: files, public_root: public_dir)
      end
    end
  end

  def test_rejects_leaf_symlink_into_public_directory
    skip 'Creating directory symlinks requires special privileges on Windows' if Gem.win_platform?

    with_storage_directories do |_root, files, public_dir|
      File.symlink(public_dir, files.join('active_storage'))

      assert_raises(Redmine::ActiveStorageDiskRoot::UnsafeRoot) do
        Redmine::ActiveStorageDiskRoot.prepare!(files_root: files, public_root: public_dir)
      end
    end
  end

  def test_rejects_group_or_world_writable_parent
    skip 'POSIX permission bits are required' if Gem.win_platform?

    with_storage_directories do |_root, files, public_dir|
      File.chmod(0o777, files)

      assert_raises(Redmine::ActiveStorageDiskRoot::UnsafeRoot) do
        Redmine::ActiveStorageDiskRoot.prepare!(files_root: files, public_root: public_dir)
      end
    end
  end

  def test_rejects_existing_file_at_disk_root
    with_storage_directories do |_root, files, public_dir|
      files.join('active_storage').write('core file')

      assert_raises(Redmine::ActiveStorageDiskRoot::UnsafeRoot) do
        Redmine::ActiveStorageDiskRoot.prepare!(files_root: files, public_root: public_dir)
      end
    end
  end

  private

  def assert_storage_configuration_paths(local_root:, checkout_root:)
    configuration_file = Rails.root.join('config/storage.yml')
    Redmine::ActiveStorageDiskRoot.stubs(:local_service_root).returns(Pathname.new(local_root))
    Rails.stubs(:root).returns(Pathname.new(checkout_root))

    configuration = ActiveSupport::ConfigurationFile.parse(configuration_file)

    assert_equal local_root, configuration.dig('local', 'root')
    assert_equal Pathname.new(checkout_root).join('tmp', 'storage').to_s,
                 configuration.dig('test', 'root')
  end

  def with_storage_directories(create_files: true)
    Dir.mktmpdir('redmine-active-storage-', Rails.root.join('tmp')) do |directory|
      root = Pathname.new(directory)
      files = root.join('files')
      public_dir = root.join('public')
      files.mkdir if create_files
      public_dir.mkdir
      yield root, files, public_dir
    end
  end
end
