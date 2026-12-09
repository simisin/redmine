# frozen_string_literal: true

# SPDX-License-Identifier: GPL-2.0-or-later

require_relative '../../../../test_helper'
require 'tmpdir'

class Redmine::GitHost::MirrorRegistryTest < ActiveSupport::TestCase
  def test_rejects_an_application_owned_mirror_root
    Dir.mktmpdir('redmine-mirror-') do |directory|
      registry = File.join(directory, 'registry.json')
      File.open(registry, 'w', 0o600) { |file| file.write('{"version":1,"repositories":{}}') }

      assert_raises(Redmine::GitHost::MirrorRegistry::InvalidRegistry) do
        Redmine::GitHost::MirrorRegistry.new(path: registry, root: directory)
      end
    end
  end

  def test_registry_requires_owner_only_file_and_numeric_mapping
    Dir.mktmpdir('redmine-registry-') do |directory|
      registry = File.join(directory, 'registry.json')
      loader = Redmine::GitHost::MirrorRegistry.allocate
      File.open(registry, 'w', 0o600) do |file|
        file.write('{"version":1,"repositories":{"123":"/mirror/repo.git"}}')
      end
      assert_equal({'123' => '/mirror/repo.git'}, loader.send(:load_registry, registry))

      File.chmod(0o644, registry)
      assert_raises(Redmine::GitHost::MirrorRegistry::InvalidRegistry) do
        loader.send(:load_registry, registry)
      end
      File.chmod(0o600, registry)
      File.write(registry, '{"version":1,"repositories":{"../../etc":"/mirror/repo.git"}}')
      assert_raises(Redmine::GitHost::MirrorRegistry::InvalidRegistry) do
        loader.send(:load_registry, registry)
      end
    end
  end

  def test_rejects_graph_overrides_in_a_bare_mirror
    Dir.mktmpdir('redmine-graph-') do |directory|
      mirror = File.join(directory, 'project.git')
      assert system('git', 'init', '--bare', mirror, out: File::NULL, err: File::NULL)
      loader = Redmine::GitHost::MirrorRegistry.allocate
      loader.instance_variable_set(:@root, directory)
      assert_equal mirror, loader.send(:validate_mirror_path, mirror)

      %w[info/grafts shallow commondir].each do |relative|
        override = File.join(mirror, relative)
        File.write(override, '')
        assert_raises(Redmine::GitHost::MirrorRegistry::InvalidRegistry) do
          loader.send(:validate_mirror_path, mirror)
        end
        File.delete(override)
      end

      replace = File.join(mirror, 'refs', 'replace')
      Dir.mkdir(replace)
      assert_raises(Redmine::GitHost::MirrorRegistry::InvalidRegistry) do
        loader.send(:validate_mirror_path, mirror)
      end
      Dir.rmdir(replace)

      packed_refs = File.join(mirror, 'packed-refs')
      File.write(packed_refs, "#{'a' * 40} refs/replace/#{'b' * 40}\n")
      assert_raises(Redmine::GitHost::MirrorRegistry::InvalidRegistry) do
        loader.send(:validate_mirror_path, mirror)
      end
    end
  end
end
