"""memorylib - a version-controlled reasoning database.

Public API::

    from memorylib import MemoryLibrary, ManualClock

    lib = MemoryLibrary()
    src = lib.add_source("Q1 budget sheet", "Alpha: 40, Beta: 30, Gamma: 25")
    lib.assert_fact("Team Alpha", "budget", 40, valid_from="2026-03-01",
                    source_id=src, excerpt="Alpha: 40")
    ...
"""

from .clock import ManualClock, SystemClock, normalize_ts
from .errors import (BranchExists, ConflictedValue, InsufficientEvidence,
                     MemoryLibError, NotFound)
from .library import MAIN_BRANCH, MemoryLibrary
from .rules import ReadView

__version__ = "0.1.0"

__all__ = [
    "MemoryLibrary", "ManualClock", "SystemClock", "normalize_ts",
    "MemoryLibError", "NotFound", "BranchExists",
    "InsufficientEvidence", "ConflictedValue", "ReadView", "MAIN_BRANCH",
]
