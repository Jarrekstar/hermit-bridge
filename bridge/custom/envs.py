"""Environment / `.env` reader compatible with redde-push's `envs.key` and `envs.find`."""
from __future__ import annotations

import os
import re
from pathlib import Path

from . import bridge_ref


def _env(path: Path, wanted) -> dict[str, str]:
    found: dict[str, str] = {}
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return found
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        name, value = line.split("=", 1)
        name = name.strip()
        if not wanted(name):
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if value:
            found[name] = value
    return found


def _search_roots(root: Path) -> list[tuple[str, Path]]:
    roots: list[tuple[str, Path]] = []
    seen: set[Path] = set()
    candidates = [Path(root)]
    # When custom state lives in `~/.hermes/app-bridge`, also read credentials from `~/.hermes/.env`.
    real = bridge_ref.hermes_home()
    if real != Path(root):
        candidates.append(real)
    for base in candidates:
        try:
            resolved = base.resolve()
        except OSError:
            resolved = base
        if resolved in seen:
            continue
        seen.add(resolved)
        roots.append(("default", base))
        profiles_dir = base / "profiles"
        if profiles_dir.is_dir():
            for h in sorted(profiles_dir.iterdir()):
                if h.is_dir():
                    roots.append((h.name, h))
    return roots


def key(root: Path, names: tuple[str, ...]) -> str | None:
    """First of `names` set in os.environ or in `.env` (main profile first)."""
    for name in names:
        if os.environ.get(name, "").strip():
            return os.environ[name].strip()
    for _, home in _search_roots(Path(root)):
        values = _env(home / ".env", lambda n: n in names)
        found = next((values[n] for n in names if values.get(n)), None)
        if found:
            return found
    return None


def find(
    root: Path,
    urls: tuple[str, ...],
    keys: tuple[str, ...],
    users: tuple[str, ...] = (),
    key_pattern: str | None = None,
) -> dict | None:
    """Return {url, key, user, profile} from first profile (or env) that defines both url and key."""
    shape = re.compile(key_pattern) if key_pattern else None

    def wanted(name: str) -> bool:
        return name in urls or name in keys or name in users or bool(shape and shape.fullmatch(name))

    env_vals = {k: v.strip() for k, v in os.environ.items() if wanted(k) and v.strip()}
    for profile, home in _search_roots(Path(root)):
        values = _env(home / ".env", wanted)
        if profile == "default":
            values = {**env_vals, **values}
        url = next((values[n] for n in urls if values.get(n)), "")
        tok = next((values[n] for n in keys if values.get(n)), "")
        if not tok and shape:
            tok = next((v for k, v in values.items() if shape.fullmatch(k) and v), "")
        user = next((values[n] for n in users if values.get(n)), "")
        if url and tok:
            return {"url": url.rstrip("/"), "key": tok, "user": user, "profile": profile}
    return None
