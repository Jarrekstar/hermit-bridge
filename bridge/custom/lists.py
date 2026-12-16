"""Persistent lists store (`lists.json`) backing parcels, place-pinned errands, and the Home Hub Mini App."""
from __future__ import annotations

import json
import os
import secrets
import time
from contextlib import contextmanager
from pathlib import Path

FILE = "lists.json"
TITLE = 80
TEXT = 200
KINDS = ("shopping", "todo", "watch", "gifts", "general")
KIND_LOOKS = {
    "shopping": ("🛒", "green"),
    "todo": ("✅", "blue"),
    "watch": ("🎬", "purple"),
    "gifts": ("🎁", "orange"),
    "general": ("📝", "gray"),
}
COLORS = ("blue", "green", "orange", "purple", "red", "yellow", "gray")


def path(home: Path) -> Path:
    return Path(home) / "redde-push" / FILE


@contextmanager
def _locked(home: Path):
    folder = Path(home) / "redde-push"
    folder.mkdir(parents=True, exist_ok=True)
    handle = open(os.open(folder / "lists.lock", os.O_WRONLY | os.O_CREAT, 0o600), "w")
    try:
        try:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
        except (ImportError, OSError):
            pass
        yield
    finally:
        handle.close()


def _clean(text, most: int) -> str:
    return " ".join(str(text or "").split())[:most].strip()


def _item_id() -> str:
    return secrets.token_hex(4)


def _list_id() -> str:
    return secrets.token_hex(4)


def guess(title: str) -> tuple[str, str, str]:
    low = (title or "").casefold()
    if any(w in low for w in ("shop", "grocer", "buy", "errand", "parcel", "pickup", "market", "store")):
        return "shopping", *KIND_LOOKS["shopping"]
    if any(w in low for w in ("watch", "movie", "film", "show", "series")):
        return "watch", *KIND_LOOKS["watch"]
    if any(w in low for w in ("gift", "present", "wish")):
        return "gifts", *KIND_LOOKS["gifts"]
    if any(w in low for w in ("todo", "to-do", "to do", "task")):
        return "todo", *KIND_LOOKS["todo"]
    return "general", *KIND_LOOKS["general"]


def look(kept: dict) -> dict:
    guessed, emoji, color = guess(str(kept.get("title") or ""))
    kind = kept.get("kind") if kept.get("kind") in KINDS else guessed
    if kind != guessed:
        emoji, color = KIND_LOOKS[kind]
    return {
        "kind": kind,
        "emoji": str(kept.get("emoji") or "")[:4] or emoji,
        "color": kept.get("color") if kept.get("color") in COLORS else color,
    }


def load(home: Path) -> list[dict]:
    try:
        data = json.loads(path(home).read_text())
    except (OSError, ValueError):
        return []
    raw = data.get("lists") if isinstance(data, dict) else data
    return [entry for entry in raw or [] if isinstance(entry, dict) and entry.get("id")]


def save(home: Path, lists: list[dict]) -> None:
    target = path(home)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps({"lists": lists}, ensure_ascii=False, indent=1))
    os.chmod(tmp, 0o600)
    os.replace(tmp, target)


def _texts(items) -> list[str]:
    if isinstance(items, str):
        items = [items]
    return [t for t in (_clean(i, TEXT) for i in items or [] if not isinstance(i, (dict, list))) if t]


def _find(lists: list[dict], which) -> dict | None:
    which = _clean(which, TITLE)
    if not which:
        return lists[0] if len(lists) == 1 else None
    for kept in lists:
        if kept.get("id") == which:
            return kept
    folded = which.casefold()
    for kept in lists:
        if str(kept.get("title") or "").casefold() == folded:
            return kept
    loose = [k for k in lists if folded.rstrip("s") in str(k.get("title") or "").casefold()]
    return loose[0] if len(loose) == 1 else None


def _new_items(texts: list[str], by: str, now: int) -> list[dict]:
    return [{"id": _item_id(), "text": t, "done": False, "added": now, "by": by} for t in texts]


def _find_item(items: list[dict], needle: str) -> dict | None:
    clean = _clean(needle, TEXT)
    if not clean:
        return None
    for item in items:
        if item.get("id") == clean:
            return item
    folded = clean.casefold()
    for item in items:
        if str(item.get("text") or "").casefold() == folded:
            return item
    for item in items:
        if folded in str(item.get("text") or "").casefold():
            return item
    return None


def change(home: Path, args: dict, by: str = "default", now: float | None = None) -> dict:
    """Apply one list mutation (`make`, `add`, `check`, `uncheck`, `remove`, `delete`) under the lock."""
    now_f = time.time() if now is None else float(now)
    now_i = int(now_f)
    args = args if isinstance(args, dict) else {}
    action = str(args.get("action") or "").strip().lower()
    said: dict = {}

    with _locked(home):
        all_lists = load(home)
        if action == "make":
            title = _clean(args.get("title") or args.get("list"), TITLE)
            if not title:
                return {"error": "Give a list title."}
            existing = _find(all_lists, title)
            items = _texts(args.get("items"))
            if existing is not None:
                if items:
                    existing.setdefault("items", []).extend(_new_items(items, by, now_i))
                    existing["updated"] = now_i
                    save(home, all_lists)
                said = {"already_there": existing["id"], "id": existing["id"], "title": existing["title"]}
            else:
                kind = args.get("kind") if args.get("kind") in KINDS else guess(title)[0]
                created = {
                    "id": _list_id(),
                    "title": title,
                    "kind": kind,
                    "items": _new_items(items, by, now_i),
                    "updated": now_i,
                }
                all_lists.append(created)
                save(home, all_lists)
                said = {"made": created["id"], "id": created["id"], "title": title, "added": len(items)}
        elif action == "add":
            kept = _find(all_lists, args.get("list") or args.get("title"))
            if kept is None:
                return {"error": f"No list called {args.get('list')!r}."}
            items = _texts(args.get("items"))
            if not items:
                return {"error": "No items to add."}
            new_rows = _new_items(items, by, now_i)
            kept.setdefault("items", []).extend(new_rows)
            kept["updated"] = now_i
            save(home, all_lists)
            said = {"id": kept["id"], "title": kept["title"], "added": len(new_rows), "items": [r["id"] for r in new_rows]}
        elif action in ("check", "uncheck"):
            kept = _find(all_lists, args.get("list") or args.get("title"))
            if kept is None:
                return {"error": f"No list called {args.get('list')!r}."}
            want_done = action == "check"
            targets = args.get("items") or ([args["item"]] if args.get("item") else [])
            if isinstance(targets, str):
                targets = [targets]
            changed = 0
            for needle in targets:
                row = _find_item(kept.get("items") or [], str(needle))
                if row is not None and bool(row.get("done")) != want_done:
                    row["done"] = want_done
                    if want_done:
                        row["done_at"] = now_i
                    else:
                        row.pop("done_at", None)
                    changed += 1
            kept["updated"] = now_i
            save(home, all_lists)
            said = {"id": kept["id"], "title": kept["title"], "changed": changed}
        elif action == "remove":
            kept = _find(all_lists, args.get("list") or args.get("title"))
            if kept is None:
                return {"error": f"No list called {args.get('list')!r}."}
            targets = args.get("items") or ([args["item"]] if args.get("item") else [])
            if isinstance(targets, str):
                targets = [targets]
            removed = 0
            for needle in targets:
                row = _find_item(kept.get("items") or [], str(needle))
                if row is not None:
                    kept["items"].remove(row)
                    removed += 1
            kept["updated"] = now_i
            save(home, all_lists)
            said = {"id": kept["id"], "title": kept["title"], "removed": removed}
        elif action == "delete":
            kept = _find(all_lists, args.get("list") or args.get("title"))
            if kept is None:
                return {"error": f"No list called {args.get('list')!r}."}
            all_lists.remove(kept)
            save(home, all_lists)
            said = {"deleted": kept["id"]}
        else:
            return {"error": f"Unknown list action {action!r}."}

    if action == "check" and "error" not in said:
        try:
            from . import parcels
            parcels.collected_from_list(home, now_f)
        except Exception:
            pass
    return said
