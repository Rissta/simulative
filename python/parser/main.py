import sys

from supervisor import prevent_idle_sleep, supervise


def main():
    if len(sys.argv) > 1 and sys.argv[1] in {"plan", "collect"}:
        with prevent_idle_sleep():
            return supervise(sys.argv[1:])
    from cli import main as run_once

    return run_once()


if __name__ == "__main__":
    raise SystemExit(main())
