"""devops-utils: a set of utility tools for DevOps."""

__author__ = "Cláudio Ferreira Carneiro"
__email__ = "claudiofcarneiro@gmail.com"

__all__ = ["__author__", "__email__", "__version__"]


def __getattr__(name: str) -> str:
    """Look the version up on first use; reading package metadata is slow."""
    if name != "__version__":
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("devops-utils")
    except PackageNotFoundError:
        return "0.0.0"
