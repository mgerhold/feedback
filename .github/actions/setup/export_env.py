"""Pass the variables that the Nix dev shell added or changed to later steps.

Runs inside `nix develop`. The argument is a file with the environment outside
the shell, written by `env -0`. The result is appended to `$GITHUB_ENV`.
"""

import os
import sys
import uuid
from pathlib import Path

# These are only valid while `nix develop` runs, or mean nothing outside it.
SKIP = {
    "TMPDIR",
    "TMP",
    "TEMP",
    "TEMPDIR",
    "NIX_BUILD_TOP",
    "SHLVL",
    "PWD",
    "OLDPWD",
    "_",
}


def main() -> None:
    outer: dict[str, str] = {}
    for entry in Path(sys.argv[1]).read_text(encoding="utf-8").split("\0"):
        name, sep, value = entry.partition("=")
        if sep and name:
            outer[name] = value

    lines: list[str] = []
    for name, value in os.environ.items():
        if name in SKIP or outer.get(name) == value:
            continue
        delimiter = f"EOF_{uuid.uuid4()}"
        lines.append(f"{name}<<{delimiter}\n{value}\n{delimiter}\n")

    with Path(os.environ["GITHUB_ENV"]).open("a", encoding="utf-8") as file:
        file.write("".join(lines))


if __name__ == "__main__":
    main()
