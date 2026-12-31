# SPDX-License-Identifier: GPL-2.0-or-later
"""SQLite queue definitions shared by initialization and offline export checks."""


def create_content_mail(db):
    db.execute("""
            CREATE TABLE IF NOT EXISTS python_content_notifications(
                id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL, author_id INTEGER NOT NULL,
                kind TEXT NOT NULL CHECK(kind IN ('news','documents','attachments')),
                record_id INTEGER NOT NULL, record_stamp TEXT NOT NULL, attachments TEXT,
                user_id INTEGER NOT NULL, address_id INTEGER NOT NULL, address TEXT NOT NULL,
                message_id TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
                created_on TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, sent_on TEXT)
        """)
    # Upgrade earlier queues in place without losing existing claims or pending mail.
    columns = {row[1] for row in db.execute("PRAGMA table_info(python_content_notifications)")}
    if "comment_id" not in columns:
        db.execute("ALTER TABLE python_content_notifications ADD COLUMN comment_id INTEGER")
    if "comment_stamp" not in columns:
        db.execute("ALTER TABLE python_content_notifications ADD COLUMN comment_stamp TEXT")
    db.execute("""
            CREATE INDEX IF NOT EXISTS python_content_notifications_pending ON python_content_notifications(id)
            WHERE state='pending'
        """)


def create_forum_mail(db):
    db.execute("""
            CREATE TABLE IF NOT EXISTS python_forum_notifications(
                id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL, author_id INTEGER NOT NULL,
                board_id INTEGER NOT NULL, topic_id INTEGER NOT NULL, record_id INTEGER NOT NULL,
                record_stamp TEXT NOT NULL, user_id INTEGER NOT NULL, address_id INTEGER NOT NULL,
                address TEXT NOT NULL, message_id TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
                created_on TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, sent_on TEXT)
        """)
    db.execute("""
            CREATE INDEX IF NOT EXISTS python_forum_notifications_pending ON python_forum_notifications(id)
            WHERE state='pending'
        """)


def create_issue_mail(db):
    db.execute("""
            CREATE TABLE IF NOT EXISTS python_issue_notifications(
                id INTEGER PRIMARY KEY, issue_id INTEGER NOT NULL, issue_stamp TEXT NOT NULL,
                author_id INTEGER NOT NULL, user_id INTEGER NOT NULL, address_id INTEGER NOT NULL,
                address TEXT NOT NULL, message_id TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
                created_on TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, sent_on TEXT)
        """)
    db.execute("""
            CREATE INDEX IF NOT EXISTS python_issue_pending ON python_issue_notifications(id)
            WHERE state='pending'
        """)
    db.execute("""
            CREATE TABLE IF NOT EXISTS python_issue_updates(
                id INTEGER PRIMARY KEY, issue_id INTEGER NOT NULL, issue_stamp TEXT NOT NULL,
                author_id INTEGER NOT NULL, journal_id INTEGER NOT NULL, journal_stamp TEXT NOT NULL,
                actor_id INTEGER NOT NULL, user_id INTEGER NOT NULL, address_id INTEGER NOT NULL,
                address TEXT NOT NULL, message_id TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
                created_on TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, sent_on TEXT)
        """)
    db.execute("""
            CREATE INDEX IF NOT EXISTS python_issue_update_pending ON python_issue_updates(id)
            WHERE state='pending'
        """)


def create_project_jobs(db):
    db.execute("""
            CREATE TABLE IF NOT EXISTS python_project_deletions(
                id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
                as_admin INTEGER NOT NULL, tree_json TEXT NOT NULL, created_on TEXT NOT NULL,
                completed_on TEXT, outcome TEXT)
        """)

    columns = {row[1] for row in db.execute("PRAGMA table_info(python_project_deletions)")}
    for column in ("content_digest", "remote_ip", "batch_id"):
        if column not in columns:
            db.execute(f"ALTER TABLE python_project_deletions ADD COLUMN {column} TEXT")
    db.execute("""
            CREATE TABLE IF NOT EXISTS python_project_notifications(
                id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL, address_id INTEGER NOT NULL,
                address TEXT NOT NULL, message_id TEXT NOT NULL UNIQUE,
                state TEXT NOT NULL DEFAULT 'pending', sent_on TEXT, UNIQUE(job_id,address_id))
        """)


def create_user_mail(db):
    db.execute("""
            CREATE TABLE IF NOT EXISTS python_user_notifications(
                id INTEGER PRIMARY KEY, kind TEXT NOT NULL, actor_login TEXT NOT NULL, subject_login TEXT NOT NULL,
                user_id INTEGER NOT NULL, address_id INTEGER NOT NULL, address TEXT NOT NULL,
                message_id TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
                created_on TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, sent_on TEXT)
        """)
    if "event_address" not in {row[1] for row in db.execute("PRAGMA table_info(python_user_notifications)")}:
        db.execute("ALTER TABLE python_user_notifications ADD COLUMN event_address TEXT")
    db.execute("""
            CREATE INDEX IF NOT EXISTS python_user_pending ON python_user_notifications(id)
            WHERE state='pending'
        """)


def create_webhooks(db):
    db.execute("""
            CREATE TABLE IF NOT EXISTS python_webhook_deliveries(
                id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL, webhook_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL, endpoint_hash BLOB NOT NULL, event TEXT NOT NULL,
                payload BLOB NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, finished_at TEXT)
        """)
    columns = {row[1] for row in db.execute("PRAGMA table_info(python_webhook_deliveries)")}
    if "wiki_page_id" not in columns:
        db.execute("ALTER TABLE python_webhook_deliveries ADD COLUMN wiki_page_id INTEGER")
    if "wiki_snapshot" not in columns:
        db.execute("ALTER TABLE python_webhook_deliveries ADD COLUMN wiki_snapshot BLOB")
    if "issue_snapshot" not in columns:
        db.execute("ALTER TABLE python_webhook_deliveries ADD COLUMN issue_snapshot BLOB")
    db.execute("""
            CREATE INDEX IF NOT EXISTS python_webhook_pending ON python_webhook_deliveries(id)
            WHERE state='pending'
        """)


def create_wiki_mail(db):
    db.execute("""
            CREATE TABLE IF NOT EXISTS python_wiki_notifications(
                id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL, wiki_id INTEGER NOT NULL,
                page_id INTEGER NOT NULL, title TEXT NOT NULL, author_id INTEGER NOT NULL,
                version INTEGER NOT NULL, stamp TEXT NOT NULL, event TEXT NOT NULL, mentioned INTEGER NOT NULL,
                user_id INTEGER NOT NULL, address_id INTEGER NOT NULL, address TEXT NOT NULL,
                message_id TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
                created_on TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, sent_on TEXT)
        """)
    db.execute("""
            CREATE INDEX IF NOT EXISTS python_wiki_pending ON python_wiki_notifications(id) WHERE state='pending'
        """)


QUEUE_GROUPS = (
    create_content_mail,
    create_forum_mail,
    create_issue_mail,
    create_project_jobs,
    create_user_mail,
    create_webhooks,
    create_wiki_mail,
)
