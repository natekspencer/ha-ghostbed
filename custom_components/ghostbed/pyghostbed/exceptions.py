"""Exceptions raised by pyghostbed."""


class GhostBedError(Exception):
    """Base class for pyghostbed errors."""


class FrameError(GhostBedError):
    """A frame could not be encoded or decoded."""


class GhostBedConnectionError(GhostBedError):
    """The bed could not be reached, or the connection was lost."""


class GhostBedAuthError(GhostBedError):
    """The account refused the sign-in, so the user has to sign in again."""
