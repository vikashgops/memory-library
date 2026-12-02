"""Exceptions raised by the memory library."""


class MemoryLibError(Exception):
    """Base class for all library errors."""


class NotFound(MemoryLibError):
    """A requested fact, source, entity, conclusion or conflict does not exist."""


class BranchExists(MemoryLibError):
    """A branch with that name already exists."""


class InsufficientEvidence(MemoryLibError):
    """A derivation rule could not find the facts it needs.

    Raised inside rule functions; the dependency engine turns it into an
    *invalid* conclusion instead of crashing.
    """


class ConflictedValue(MemoryLibError):
    """Two or more active facts disagree about a single value.

    The library never picks a winner on its own: the conflict is returned
    (or marks the conclusion *conflicted*) until a human resolves it.

    ``candidates`` is a list of fact dicts that disagree.
    """

    def __init__(self, message: str, candidates=None):
        super().__init__(message)
        self.candidates = candidates or []
