"""Reviewed DDL for the dedicated Owner role-assignment review store.

This table is separate from the reception patient registration store and is
never shared with it. It holds one private, site-and-actor-bound review per
row. Nothing here installs, migrates or accesses a site; the operator command
and any activation stay outside this module.
"""

import re


TABLE = "clinic_ui_role_assignment_review"
SHOW_CREATE = "SHOW CREATE TABLE `clinic_ui_role_assignment_review`"
V1_STATE_CHECK = (
    "`state` = 'pending' AND `request_digest` IS NULL "
    "AND `requested_additions_json` IS NULL AND `outcome_json` IS NULL "
    "AND `receipt_modified` IS NULL OR `state` = 'dispatched' "
    "AND `request_digest` IS NOT NULL AND `requested_additions_json` IS NOT NULL "
    "AND `outcome_json` IS NULL AND `receipt_modified` IS NULL OR `state` = 'applied' "
    "AND `request_digest` IS NOT NULL AND `requested_additions_json` IS NOT NULL "
    "AND `outcome_json` IS NOT NULL AND `receipt_modified` IS NOT NULL OR `state` = 'unknown' "
    "AND `request_digest` IS NOT NULL AND `requested_additions_json` IS NOT NULL "
    "AND `outcome_json` IS NULL AND `receipt_modified` IS NOT NULL"
)
CLOSED_STATE_CHECK = (
    V1_STATE_CHECK + " OR `state` = 'closed' "
    "AND `request_digest` IS NULL AND `requested_additions_json` IS NULL "
    "AND `outcome_json` IS NULL AND `receipt_modified` IS NOT NULL"
)
# Keep bounded text columns for the tuple cursor. Scope columns are BINARY
# compared so case-insensitive collation can never widen a review binding. The
# primary key's declared widths total 832 bytes; require the installer
# profile's DYNAMIC InnoDB table and at least 16 KiB pages. State and receipt
# shape are closed.
CREATE_DDL = f"""CREATE TABLE `clinic_ui_role_assignment_review` (
  `site` varchar(140) NOT NULL,
  `actor` varchar(140) NOT NULL,
  `review_id` varchar(64) NOT NULL,
  `target_user` varchar(140) NOT NULL,
  `target_version` varchar(64) NOT NULL,
  `catalog_digest` varchar(64) NOT NULL,
  `catalog_json` text NOT NULL,
  `roles_json` text NOT NULL,
  `profile_json` text NOT NULL,
  `profile_digest` varchar(64) NOT NULL,
  `allowed_keys_json` text NOT NULL,
  `state` varchar(16) NOT NULL,
  `expires_at` datetime(6) NOT NULL,
  `request_digest` varchar(64) DEFAULT NULL,
  `requested_additions_json` text DEFAULT NULL,
  `outcome_json` text DEFAULT NULL,
  `receipt_modified` datetime(6) DEFAULT NULL,
  `creation` datetime(6) NOT NULL,
  `modified` datetime(6) NOT NULL,
  PRIMARY KEY (`site`,`actor`,`review_id`),
  KEY `ix_role_assignment_target` (`site`,`target_user`,`modified`),
  CONSTRAINT `ck_role_assignment_review_id` CHECK (`review_id` REGEXP '^[0-9a-f]{{64}}$'),
  CONSTRAINT `ck_role_assignment_digest` CHECK (`catalog_digest` REGEXP '^[0-9a-f]{{64}}$' AND `profile_digest` REGEXP '^[0-9a-f]{{64}}$'),
  CONSTRAINT `ck_role_assignment_state` CHECK ({CLOSED_STATE_CHECK})
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_nopad_bin ROW_FORMAT=DYNAMIC"""
V1_CREATE_DDL = CREATE_DDL.replace(CLOSED_STATE_CHECK, V1_STATE_CHECK)

_QUOTED = re.compile(r"('(?:[^']|'')*'|`(?:[^`]|``)*`)")
_TOKEN = re.compile(r"[a-z0-9_]+|[^\s]", re.ASCII)


def _tokens(ddl):
    """Compare every token, ignoring only unquoted keyword case and separators."""
    return tuple(
        token
        for index, part in enumerate(_QUOTED.split(ddl))
        for token in ((part,) if index % 2 else _TOKEN.findall(part.lower()))
    )


_REVIEWED_DEFINITION = _tokens(CREATE_DDL)
_REVIEWED_V1_DEFINITION = _tokens(V1_CREATE_DDL)


def reviewed_definition(rows):
    """DDL-only match.

    This does not prove visibility or absence of database triggers, native
    Frappe callbacks, or request transaction ownership. It is intentionally
    insufficient to enable the production Owner assignment capability.
    """
    return (
        isinstance(rows, (tuple, list)) and len(rows) == 1
        and type(rows[0]) is tuple and len(rows[0]) == 2 and rows[0][0] == TABLE
        and isinstance(rows[0][1], str) and len(rows[0][1]) <= 8192
        and _tokens(rows[0][1]) == _REVIEWED_DEFINITION
    )


def reviewed_v1_definition(rows):
    """Match the exact original v1 table definition before a staged migration."""
    return (
        isinstance(rows, (tuple, list)) and len(rows) == 1
        and type(rows[0]) is tuple and len(rows[0]) == 2 and rows[0][0] == TABLE
        and isinstance(rows[0][1], str) and len(rows[0][1]) <= 8192
        and _tokens(rows[0][1]) == _REVIEWED_V1_DEFINITION
    )
