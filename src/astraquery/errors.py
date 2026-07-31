class AstraQueryError(Exception):
    """A user-facing astraquery error."""


class GitError(AstraQueryError):
    """A Git command failed."""


class SpecError(AstraQueryError):
    """An ASTRA document cannot be interpreted."""


class QueryError(AstraQueryError):
    """A query is invalid or ambiguous."""
