"""Render the native Patient contact-index DDL; this module never executes SQL."""


def add_indexes_sql():
    return (
        "ALTER TABLE `tabPatient` NOWAIT "
        "ADD INDEX `clinic_patient_mobile_idx` (`mobile`), "
        "ADD INDEX `clinic_patient_email_idx` (`email`), "
        "ALGORITHM=NOCOPY, LOCK=NONE"
    )


def drop_indexes_sql():
    return (
        "ALTER TABLE `tabPatient` NOWAIT "
        "DROP INDEX `clinic_patient_mobile_idx`, "
        "DROP INDEX `clinic_patient_email_idx`, "
        "ALGORITHM=NOCOPY, LOCK=NONE"
    )
