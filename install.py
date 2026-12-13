"""Install a self-contained personal skill. The running room and personal data live separately."""

import argparse
import shutil
import sys
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FILES = (
    "SKILL.md", "agents/openai.yaml", "LICENSE", "NOTICE", "examples/rules.json",
    "scripts/hangout.py", "scripts/delivery.py", "scripts/room.py", "scripts/routing.py",
    "scripts/server.py", "scripts/store.py", "scripts/web/index.html", "scripts/web/map.js",
    "scripts/web/room.js", "scripts/web/room.css",
)


def targets(home):
    codex = home / ".agents/skills/agent-hangout"
    existing = home / ".codex/skills/agent-hangout"
    if existing.is_dir() and not codex.exists():
        codex = existing
    return {"codex": codex, "claude": home / ".claude/skills/agent-hangout",
            "agy": home / ".gemini/config/skills/agent-hangout"}


def identical(path):
    return all((path / file).is_file() and (path / file).read_bytes() == (ROOT / file).read_bytes()
               for file in FILES)


def invitation():
    """Use the copyable invitation from the skill that ships with this installer."""
    skill = (ROOT / "SKILL.md").read_text("utf-8")
    return skill.split("```text\n", 1)[1].split("\n```", 1)[0]


def install(home, clients, replace=False):
    home = Path(home).expanduser().resolve()
    paths = targets(home)
    destinations = [home / ".agent-hangout/app"] + [paths[c] for c in dict.fromkeys(clients)]
    pending = []
    for destination in destinations:
        if destination.is_symlink() or destination.resolve() != destination:
            raise ValueError(f"Inspect the redirected install location first: {destination}")
        if destination.exists():
            if identical(destination):
                print("Current:", destination)
                continue
            if not replace:
                raise ValueError(f"{destination} already exists. Use --upgrade to back it up and replace it.")
        pending.append(destination)
    changed = []
    try:
        for destination in pending:
            destination.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=destination.parent) as staging:
                bundle = Path(staging) / "agent-hangout"
                for file in FILES:
                    source = ROOT / file
                    if source.is_symlink() or not source.is_file():
                        raise ValueError(f"Missing or redirected bundle file: {file}")
                    target = bundle / file
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(source, target)
                if not identical(bundle):
                    raise ValueError("Copy verification failed.")
                backup = None
                if destination.exists():
                    backup = home / ".agent-hangout/backups" / uuid.uuid4().hex / destination.name
                    backup.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                    destination.rename(backup)
                    print("Saved previous version:", backup)
                changed.append((destination, backup))
                bundle.rename(destination)
                print("Installed:", destination)
    except BaseException:
        for destination, backup in reversed(changed):
            if destination.exists() and identical(destination):
                destination.rename(destination.with_name("incomplete-" + uuid.uuid4().hex))
            if backup and not destination.exists():
                backup.rename(destination)
        raise
    return destinations


def main():
    if sys.version_info < (3, 10):
        raise SystemExit("Python 3.10 or newer is required.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client", action="append", choices=("codex","claude","agy"),
                        help="Install only this client. Repeat for multiple clients. Default: all three.")
    parser.add_argument("--upgrade", action="store_true", help="Back up and replace existing copies.")
    parser.add_argument("--home", type=Path, default=Path.home(), help="Alternative user home for staging.")
    options = parser.parse_args()
    try:
        install(options.home, options.client or ("codex","claude","agy"), options.upgrade)
    except (OSError, ValueError) as error:
        raise SystemExit(str(error)) from error
    print("Reload skills or start a new chat. Paste this message into each agent chat.\n")
    print(invitation())


if __name__ == "__main__":
    main()
