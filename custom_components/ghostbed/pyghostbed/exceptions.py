"""Exceptions raised by pyghostbed."""


class GhostBedError(Exception):
    """Base class for pyghostbed errors."""


class FrameError(GhostBedError):
    """A frame could not be encoded or decoded."""


class GhostBedConnectionError(GhostBedError):
    """The bed could not be reached, or the connection was lost."""
