"""``python -m memkeep`` (used by the stdio shim to start the daemon)."""

from memkeep.cli import main

if __name__ == "__main__":
    main()
