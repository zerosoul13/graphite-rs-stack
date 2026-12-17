"""Allow ``python3 -m conformance``."""

from .cli import main


if __name__ == "__main__":
    raise SystemExit(main())
