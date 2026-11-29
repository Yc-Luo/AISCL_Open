"""Canonical student identifiers shared by enrollment and sign-in."""

import re
import unicodedata


def normalize_student_number(value: str) -> str:
    number = unicodedata.normalize("NFKC", value).strip().upper()
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9_-]{0,39}", number):
        raise ValueError("Invalid student number")
    return number
