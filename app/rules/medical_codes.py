import re
from typing import Literal

CPT_RE = re.compile(r"[0-9]{4}[0-9FT]")
HCPCS_RE = re.compile(r"[A-V][0-9]{4}")
ICD10_RE = re.compile(r"[A-TV-Z][0-9][0-9A-Z](\.[0-9A-Z]{1,4})?")


def normalize_code(raw: str) -> str:
    return raw.strip().upper()


def classify_procedure_code(code: str) -> Literal["CPT", "HCPCS"] | None:
    if CPT_RE.fullmatch(code):
        return "CPT"
    if HCPCS_RE.fullmatch(code):
        return "HCPCS"
    return None


def is_valid_icd10(code: str) -> bool:
    return ICD10_RE.fullmatch(code) is not None
