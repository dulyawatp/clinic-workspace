"""Pure criteria helpers for advisory native Patient duplicate lookup."""

from clinic_ui.core.patient_write import (
    MOBILE_DIGITS_RE as _MOBILE_DIGITS_RE,
    WriteInputError as _WriteInputError,
)


def mobile_spellings(canonical_mobile):
    """Return the four supported native mobile spellings in stable order."""
    if (
        not isinstance(canonical_mobile, str)
        or _MOBILE_DIGITS_RE.fullmatch(canonical_mobile) is None
    ):
        raise _WriteInputError("mobile is invalid")

    first_length = len(canonical_mobile) - 7
    first = canonical_mobile[:first_length]
    middle = canonical_mobile[first_length:-4]
    last = canonical_mobile[-4:]
    dashed = "{}-{}-{}".format(first, middle, last)
    spaced = "{} {} {}".format(first, middle, last)
    parenthesized = "({}) {}-{}".format(first, middle, last)
    return canonical_mobile, dashed, spaced, parenthesized


def contact_criteria(fields):
    """Return independent indexed contact criteria, intended to combine by OR."""
    criteria = (
        ("mobile", "in", mobile_spellings(fields["mobile"])),
    )
    email = fields.get("email")
    if email is not None and email.strip():
        criteria += (("email", "=", email),)
    return criteria


def email_matches(stored, submitted):
    """Check exact email text after trimming edges, ignoring letter case only."""
    if not isinstance(stored, str) or not isinstance(submitted, str):
        return False
    stored_text = stored.strip()
    submitted_text = submitted.strip()
    if not stored_text or not submitted_text:
        return False
    return stored_text.casefold() == submitted_text.casefold()
