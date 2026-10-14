"""The Orvane exception hierarchy.

Every package raises subclasses of `OrvaneError`, so a caller can always handle
Orvane failures explicitly instead of catching bare `Exception`. Subclasses are
added by the package that needs them, named with an `Error` suffix.

Messages must never contain secrets or untrusted text verbatim.
"""


class OrvaneError(Exception):
    """Base class for every error Orvane raises on purpose."""
