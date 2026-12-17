"""Structured input contract for ANSYS automation cases."""

from .loader import CaseBundle, load_case_file, parse_case_dict
from .models import CaseSpec

__all__ = ["CaseBundle", "CaseSpec", "load_case_file", "parse_case_dict"]
