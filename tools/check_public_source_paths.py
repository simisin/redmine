"""Reject tracked paths that must stay out of the public repository."""

from pathlib import Path
import subprocess


PROHIBITED_COMPONENTS = frozenset({"docs", "claude.md"})


def is_prohibited_path(path: bytes) -> bool:
    """Match path components without relying on the checkout filesystem."""
    text = path.decode("utf-8", errors="surrogateescape")
    components = text.replace("\\", "/").casefold().split("/")
    if any(component in PROHIBITED_COMPONENTS for component in components):
        return True
    if not components[-1].endswith(".md"):
        return False
    direct = text.split("/")
    return text != "README.md" and not (len(direct) == 2 and direct[0] == "md")


def main() -> int:
    repository = Path(__file__).resolve().parent.parent
    try:
        result = subprocess.run(
            ["git", "-C", str(repository), "ls-files", "--cached", "-z"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    except OSError:
        print("Could not inspect tracked source paths.")
        return 2

    if result.returncode != 0:
        print("Could not inspect tracked source paths.")
        return 2

    prohibited = {
        path for path in result.stdout.split(b"\0") if path and is_prohibited_path(path)
    }
    if prohibited:
        print(f"Prohibited tracked source paths: {len(prohibited)}. Remove them before merging.")
        return 1

    print("Tracked public source paths passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
