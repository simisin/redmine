# Ruby plugin attachment compatibility

Rails Active Storage is enabled for Ruby plugins. This compatibility slice
verifies a plugin attachment declared with `has_one_attached`; other attachment
patterns remain unverified. Redmine's existing `Attachment` model, `files/`
layout, and authenticated attachment routes continue to operate separately.
Run the core database migrations before migrating a plugin that uses Active
Storage:

```sh
RAILS_ENV=production bundle exec rails db:migrate
RAILS_ENV=production bundle exec rake redmine:plugins:migrate
```

The default Active Storage service stores files under
`files/active_storage/`. Keep this directory outside the web server's public
document root and include it, together with the `active_storage_*` tables, in
backup and restore procedures. If Redmine's attachment storage is redirected
to another path, back up both locations. The test environment uses
`tmp/storage/`.

On POSIX systems, the Active Storage directory must belong to the service
account and allow access only to that account. The application checks the
ownership and permissions of the parent path, follows any `files/` symlink
to its private target, and pins the verified canonical directory for the
local service. On Windows, restrict the corresponding NTFS ACL to the
service identity and administrators and verify it during deployment; POSIX
mode checks do not validate Windows ACLs.

Keep ERB-derived paths in `config/storage.yml` JSON-encoded so YAML parses
them as quoted strings. Test paths containing ` #`, newlines, and backslashes
with Rails' configuration parser. The parsed local DiskService root must
match the validated canonical directory exactly.

The default Rails blob and direct-upload routes are disabled. A signed blob
URL alone does not establish Redmine authorization. Plugins that expose
Active Storage files must provide routes that check the current user's
permissions for the owning record. Keep the route denial and Redmine's
attachment/document route tests in any future storage change.

The Active Storage table migration follows the Rails 8.1.4.1 generator.
Its upstream MIT notice is preserved in
`doc/licenses/active-storage.txt`; the Redmine project license remains
GPL-2.0-or-later in `LICENSE.txt`.

DMSF 5.2.0 passed a limited isolated migration, autoload, attachment
read/write, and unauthorized signed-URL probe. This does not certify all DMSF
features or other Ruby plugins. SQLite has been tested locally;
PostgreSQL, MySQL, and Windows hosted CI are required before publishing
this compatibility change.

The first-party `redmine_test_plugin_contract` fixture provides a separate
regression gate for the Rails plugin host: its route performs an authorized
issue update, denies a read-only member update without a database write, and its
listener changes the persisted result of a core issue creation request.
The Python front controller test checks that the same plugin path and write
request are forwarded unchanged to a private backend and are not counted as
a Python read promotion. Its backend is synthetic; these tests do not prove
an end-to-end Puma deployment, third-party plugin behavior, or compatibility
of the pinned 30-plugin set. Repeat the route, hook, write, denial, migration,
and combined-plugin checks against each unchanged pinned plugin on isolated
data before certifying compatibility.
