# SPDX-License-Identifier: GPL-2.0-or-later
"""Process one signed delivery alongside a version 2 approval service."""

import os
from contextlib import contextmanager

from python_catalog import WriteOperation
from python_core_git_application_proof import endpoint
from python_core_git_sync import NativeSync, _repo
from python_core_git_worker_common import connection, require
from tools import git_host_push_head_apply_policy as policy
from tools import git_host_rails_broker_client as broker


class ScheduledPush(NativeSync):
    """Restrict the signed importer to the first due delivery on a pinned branch."""

    def __init__(self, *args, roles, config, loader):
        super().__init__(*args)
        self.roles = roles
        self.signed_schedule = config
        self.load_schedule = loader
        self.database_identity = endpoint(self.database)
        self.policy = policy.load_policy()
        self.binding = self.policy.binding(config.connection_id)
        self.remote = self.binding["remote"]
        self.mirror = self.checkpoint = self.selection = self.after = None
        accounts = (roles.fetch_uid, roles.broker_uid, roles.resolver_uid, roles.rails_uid,
                    config.operator_uid, self.policy.provider_uid)
        require(roles.version == 2 and roles.rails_uid == os.geteuid() and all(accounts)
                and len(set(accounts)) == len(accounts) and config.operator_uid == self.mirrors.owner_uid
                and config.version == 3 and config.connection_id in self.policy.connection_ids
                and self.binding["repository_id"] == config.repository_id
                and self.binding["ref"] == config.ref and self.binding["provider"] == config.provider)

    def _check(self, db):
        cfg = self.signed_schedule
        if self.load_schedule is not None:
            require(self.load_schedule() == cfg)
        require(broker.load_policy() == self.roles and policy.load_policy() == self.policy
                and endpoint(self.database) == self.database_identity)
        c = connection(db, cfg.connection_id)
        require(c and c["identity"] == cfg.identity and all(c[key] == self.binding[key] for key in (
            "project_id", "repository_id", "provider", "provider_instance", "external_repository_id")))
        repo = _repo(db, cfg.repository_id)
        require(repo and repo["url"] == self.binding["mirror"] and repo["git_host_checkpoint_ref"] == cfg.ref)
        path = self._mirror(repo)
        info = path.lstat()
        mirror = (path, info.st_dev, info.st_ino)
        if self.mirror is None:
            self.mirror = mirror
            self.checkpoint = repo["git_host_checkpoint_sha"]
        require(self.mirror == mirror and self.checkpoint)
        # The application importer checks the opposite queue under this same lock.
        require(not self.selected or not db.execute("""SELECT 1 FROM git_host_push_head_applications
            WHERE (git_host_connection_id=? OR repository_id=?) AND status IN ('pending','failed') LIMIT 1""",
            (cfg.connection_id, cfg.repository_id)).fetchone())
        return repo["git_host_checkpoint_sha"]

    @contextmanager
    def _transaction(self, rid, operation=None):
        require(rid == self.signed_schedule.repository_id)
        with super()._transaction(rid, operation) as db:
            require(self._check(db) == self.checkpoint)
            yield db
            # A second target read must not silently replace the original receipt.
            if self.selection is None:
                self.selection = self.selected.copy()
            require(self.selected == self.selection)
            current = self._check(db)
            if operation is WriteOperation.IMPORT_GIT_PUSH:
                require(current == self.after)
            else:
                require(current == self.checkpoint)

    def call(self, command, args, deadline, locked):
        cfg = self.signed_schedule
        if command == "next":
            allowed = self.selection is None and args == (cfg.connection_id, cfg.repository_id)
        elif command == "target":
            allowed = args[:2] == (cfg.connection_id, cfg.repository_id) and args[2] in (self.selection or {})
        else:
            allowed = command in ("import", "satisfy", "fail") and args[0] in (self.selection or {})
        if not allowed:
            raise self.worker.SyncError("bridge_failed")
        try:
            result = super().call(command, args, deadline, locked)
            if command == "next" and result["status"] == "ready":
                self.after = result["after"]
            return result
        except broker.BrokerError as exc:
            raise self.worker.SyncError("binding_mismatch") from exc
