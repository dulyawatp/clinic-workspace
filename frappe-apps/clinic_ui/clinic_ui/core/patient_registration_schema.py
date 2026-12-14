"""Reviewed DDL for the dedicated production create/receipt store."""

import re


TABLE = "clinic_ui_patient_registration_operation"
SHOW_CREATE = "SHOW CREATE TABLE `clinic_ui_patient_registration_operation`"
# Keep text columns (not VARBINARY) for the tuple cursor. The utf8mb4 key's
# declared widths total 1696 bytes; require the installer profile's DYNAMIC
# InnoDB table and at least 16 KiB pages. Kind and receipt shape are closed.
CREATE_DDL = """CREATE TABLE `clinic_ui_patient_registration_operation` (
  `site` varchar(140) NOT NULL,
  `actor` varchar(140) NOT NULL,
  `kind` varchar(16) NOT NULL,
  `operation_key` varchar(128) NOT NULL,
  `payload_digest` varchar(64) NOT NULL,
  `state` varchar(16) NOT NULL,
  `native_patient_id` varchar(140) DEFAULT NULL,
  `patient_creation` datetime(6) DEFAULT NULL,
  `receipt_modified` datetime(6) DEFAULT NULL,
  `creation` datetime(6) NOT NULL,
  `modified` datetime(6) NOT NULL,
  PRIMARY KEY (`site`,`actor`,`kind`,`operation_key`),
  CONSTRAINT `ck_registration_kind` CHECK (`kind` = 'create'),
  CONSTRAINT `ck_registration_digest` CHECK (`payload_digest` REGEXP '^[0-9a-f]{64}$'),
  CONSTRAINT `ck_registration_receipt` CHECK (
    `state` = 'pending' AND `native_patient_id` IS NULL
    AND `patient_creation` IS NULL AND `receipt_modified` IS NULL
    OR `state` = 'committed' AND `native_patient_id` IS NOT NULL
    AND `patient_creation` IS NOT NULL AND `receipt_modified` IS NOT NULL
  )
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_nopad_bin ROW_FORMAT=DYNAMIC"""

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


def reviewed_definition(rows):
    """DDL-only match. Operator separately establishes trigger visibility/absence."""
    return (
        isinstance(rows, (tuple, list)) and len(rows) == 1
        and type(rows[0]) is tuple and len(rows[0]) == 2 and rows[0][0] == TABLE
        and isinstance(rows[0][1], str) and len(rows[0][1]) <= 4096
        and _tokens(rows[0][1]) == _REVIEWED_DEFINITION
    )
