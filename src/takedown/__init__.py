"""Takedown watches GitHub's DMCA repository and reports matching notices to Discord.

https://github.com/EthanC/Takedown
"""

from importlib.metadata import PackageNotFoundError, version

PROJECT_URL: str = "https://github.com/EthanC/Takedown"

try:
    __version__: str = version("takedown")
except PackageNotFoundError:  # pragma: no cover - only when run from a bare checkout.
    __version__ = "0.0.0"
