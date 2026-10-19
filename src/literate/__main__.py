"""Command-line entry point. The real CLI arrives with backlog item H0-8."""

import sys

from literate import __version__


def main(argv: list[str] | None = None) -> int:
    """Print the version and exit. Replaced by the full CLI in H0-8.

    Args:
        argv: Arguments after the program name; ``None`` means ``sys.argv[1:]``.

    Returns:
        Process exit status: ``0`` on success.
    """
    args = sys.argv[1:] if argv is None else argv
    if args and args[0] in {"--version", "-V"}:
        print(f"literate {__version__}")
        return 0
    print(f"literate {__version__}: the CLI is not implemented yet (backlog H0-8).")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
