-- SPDX-License-Identifier: GPL-2.0-or-later
-- Run in the Redmine database as the schema administrator after migrations.
-- Only the definer needs TRIGGER. Workers receive EXECUTE on this function.
CREATE FUNCTION python_git_application_guards() RETURNS JSON
READS SQL DATA SQL SECURITY DEFINER
RETURN (
  SELECT JSON_ARRAYAGG(JSON_ARRAY(EVENT_OBJECT_TABLE, TRIGGER_NAME, EVENT_MANIPULATION,
                                  ACTION_TIMING, ACTION_ORIENTATION, ACTION_STATEMENT))
  FROM information_schema.TRIGGERS
  WHERE TRIGGER_SCHEMA = DATABASE() AND EVENT_OBJECT_SCHEMA = DATABASE()
    AND EVENT_OBJECT_TABLE IN ('git_host_push_head_applications',
                               'git_host_push_head_application_reconciliations')
);
