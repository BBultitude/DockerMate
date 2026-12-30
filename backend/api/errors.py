"""Shared text for API responses to errors we did not expect.

The real exception goes to the log (logger.exception); the browser only gets this, so internals
(paths, Docker daemon text, stack traces) are never sent to a client.
"""

UNEXPECTED_ERROR = "Unexpected error. Details are in the DockerMate log."
