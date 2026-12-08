#!/usr/bin/env python3
"""Install the Agent Browser into a local Herdr desktop profile (Python 3.9+)."""

import argparse
from contextlib import ExitStack, contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shlex
import stat
import sys
from tempfile import NamedTemporaryFile


NAME = "agent-browser"
MOD = Path("mods") / NAME
LAYOUT = Path("layouts") / (NAME + ".json")
PACKAGE = Path(__file__).resolve().parent / MOD
RECEIPT = ".agent-browser-install.json"


class InstallError(Exception):
    pass


def read_file(path):
    if path.is_symlink():
        raise InstallError(f"Move the symbolic link at {path} aside and retry.")
    if path.exists() and not path.is_file():
        raise InstallError(f"Expected a regular file at {path}.")
    return path.read_bytes() if path.exists() else None


def json_object(path, raw):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate key {key!r}")
            result[key] = value
        return result

    try:
        data = json.loads(raw, object_pairs_hook=unique)
        if not isinstance(data, dict):
            raise ValueError("expected an object")
    except (UnicodeError, ValueError) as exc:
        raise InstallError(f"Check the JSON in {path} ({exc}).") from exc
    return data


def encoded(data):
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def layout_nodes(layout, source):
    if not isinstance(layout, dict):
        raise InstallError(f"Missing layout tree in {source}.")
    ids = set()
    pending = [(layout, [], 0)]
    while pending:
        node, ancestors, position = pending.pop()
        node_id = node.get("id")
        route = ancestors + [[node_id if node_id is not None else position, node.get("type")]]
        if node_id is not None:
            if not isinstance(node_id, str) or node_id in ids:
                raise InstallError(f"Check duplicate or invalid node IDs in {source}, or use --layout main.")
            ids.add(node_id)
        children = node.get("children", [])
        if not isinstance(children, list) or not all(isinstance(c, dict) for c in children):
            raise InstallError(f"Invalid layout children in {source}. Try --layout main.")
        yield node, route
        pending.extend((child, route, index) for index, child in enumerate(children))


def click_basis(node, route, field, value):
    # The path and block content distinguish an old panel from a new use of its ID.
    basis = [route, node.get("content"), node.get(field)]
    if field == "size":
        basis.extend([node.get("min"), node.get("max")])
    if field == "active":
        selected = next(child for child in node["children"] if child.get("id") == value)
        basis.extend([selected.get("type"), selected.get("content")])
    return basis


def valid_click(node, field, value):
    if field == "hidden":
        return type(value) is bool
    if field == "active":
        return node.get("type") == "stack" and isinstance(value, str) and any(
            child.get("id") == value for child in node.get("children", []))
    if field == "size" and isinstance(value, dict) and len(value) == 1:
        unit, amount = next(iter(value.items()))
        return (unit in ("px", "weight") and type(amount) in (float, int)
                and 0 <= amount <= sys.float_info.max and (unit == "px" or amount > 0))
    return False


def source_clicks(source):
    path = source.parent / ".state" / source.name
    if not path.is_file() or path.is_symlink():
        return []
    try:
        state = json_object(path, path.read_bytes())
        changes = state.get("nodes")
        if not isinstance(changes, dict):
            return []
        result = []
        for node, route in layout_nodes(state.get("file"), path):
            key = node.get("id")
            values = changes.get(key)
            if key in ("spaces", "agents") or not isinstance(values, dict):
                continue
            for field, value in values.items():
                if valid_click(node, field, value):
                    result.append({"node": key, "field": field, "value": value,
                                   "basis": click_basis(node, route, field, value)})
        return result
    except (OSError, InstallError) as exc:
        print(f"Skipped saved clicks in {path}: {exc}", file=sys.stderr)
        return []


def make_layout(source, clicks):
    layout = json_object(source, source.read_bytes())
    nodes = {}
    parent = None
    for node, route in layout_nodes(layout, source):
        if node.get("id") is not None:
            nodes[node["id"]] = (node, route)
        if node.get("type") in ("row", "column"):
            lists = [c.get("id") for c in node.get("children", []) if c.get("type") == "block" and
                     isinstance(c.get("content"), dict) and c["content"].get("mod")]
            if "spaces" in lists and "agents" in lists:
                parent = node
    if parent is None:
        raise InstallError(f"{source} needs sibling mod blocks with IDs spaces and agents. Try --layout main.")

    inherited = []
    for click in clicks:
        if not isinstance(click, dict) or not isinstance(click.get("node"), str):
            continue
        target = nodes.get(click["node"])
        if target is None or click["node"] in ("spaces", "agents"):
            continue
        node, route = target
        field = click.get("field")
        value = click.get("value")
        if valid_click(node, field, value) and click.get("basis") == click_basis(node, route, field, value):
            node[field] = value
            inherited.append(click)

    block_id = NAME
    suffix = 2
    while block_id in nodes:
        block_id = f"{NAME}-{suffix}"
        suffix += 1
    replacement = {"id": block_id, "type": "block", "content": {"mod": NAME}}
    children = parent["children"]
    indexes = [i for i, child in enumerate(children) if child.get("id") in ("spaces", "agents")]
    first, second = indexes
    sizes = [children[i].get("size", {"weight": 1}) for i in indexes]
    for unit in ("weight", "px"):
        if all(isinstance(s, dict) and isinstance(s.get(unit), (int, float)) for s in sizes):
            replacement["size"] = {unit: sum(s[unit] for s in sizes)}
            break
    children[first] = replacement
    del children[second]
    return encoded(layout), inherited


def merge_hook(path, raw, bridge):
    config = json_object(path, raw) if raw is not None else {}
    hooks = config.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise InstallError(f"Expected a hooks object in {path}.")
    groups = hooks.setdefault("SessionStart", [])
    if not isinstance(groups, list):
        raise InstallError(f"Expected a SessionStart array in {path}.")
    command = shlex.join(["python3", str(bridge), "hook", "codex"])
    for group in groups:
        if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
            raise InstallError(f"Check SessionStart hook groups in {path}.")
        for hook in group["hooks"]:
            if isinstance(hook, dict) and hook.get("type") == "command" and hook.get("command") == command:
                return raw
    groups.append({"hooks": [{"type": "command", "command": command}]})
    return encoded(config)


def managed_paths():
    files = {}
    for src in sorted(PACKAGE.rglob("*")):
        rel = src.relative_to(PACKAGE)
        if any(p.startswith(".") or p == "__pycache__" for p in rel.parts) or src.suffix in (".pyc", ".pyo"):
            continue
        if src.is_symlink():
            raise InstallError(f"Unexpected symbolic link in the distribution at {src}.")
        if src.is_file():
            files[(MOD / rel).as_posix()] = src.read_bytes()
    for name in ("mod.json", "main.js", "bridge.py", "codex_adapter.py", "claude_adapter.py", "reply_state.py"):
        if (MOD / name).as_posix() not in files:
            raise InstallError(f"Missing {PACKAGE / name}. Run the installer from the complete distribution.")
    return files


def digest(data):
    return hashlib.sha256(data).hexdigest()


def owned_path(app, key):
    rel = Path(key)
    if rel != LAYOUT and (MOD not in rel.parents or ".." in rel.parts):
        raise InstallError(f"Invalid managed path {key!r} in {app / RECEIPT}.")
    for parent in rel.parents:
        if (app / parent).is_symlink():
            raise InstallError(f"Move the symbolic link at {app / parent} aside and retry.")
    return app / rel


def write_file(path, data, mode):
    if data is None:
        path.unlink()
        return
    with NamedTemporaryFile(dir=path.parent, prefix=".agent-browser-", delete=False) as temp:
        tmp = Path(temp.name)
        try:
            temp.write(data)
            temp.flush()
            os.fchmod(temp.fileno(), mode)
            os.replace(tmp, path)
        finally:
            if tmp.exists():
                tmp.unlink()


def apply(changes):
    written = []
    created_dirs = []
    try:
        for path, before, after in changes:
            if before == after:
                continue
            if read_file(path) != before:
                raise InstallError(f"{path} changed during installation. Retry.")
            mode = stat.S_IMODE(path.stat().st_mode) if before is not None else 0o600
            for directory in reversed(path.parents):
                if not directory.exists():
                    directory.mkdir()
                    created_dirs.append(directory)
            write_file(path, after, mode)
            written.append((path, before, after, mode))
    except (OSError, InstallError, KeyboardInterrupt):
        for path, before, after, mode in reversed(written):
            if read_file(path) == after:
                write_file(path, before, mode)
        for directory in reversed(created_dirs):
            if directory.is_dir() and not any(directory.iterdir()):
                directory.rmdir()
        raise


@contextmanager
def locked_directory(path):
    # Lock the directory inode so simultaneous installers share a lock without a sidecar.
    fd = os.open(path, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def install(app, codex, layout_name):
    receipt_path = app / RECEIPT
    old_receipt = read_file(receipt_path)
    owned = {}
    receipt = {}
    if old_receipt is not None:
        receipt = json_object(receipt_path, old_receipt)
        if receipt.get("format") != 1 or not isinstance(receipt.get("files"), dict):
            raise InstallError(f"Unrecognized install record at {receipt_path}. Move it aside and retry.")
        owned = receipt["files"]
    else:
        for dest in (app / MOD, app / LAYOUT, app / "layouts/.state" / (NAME + ".json")):
            if dest.is_symlink() or dest.exists():
                raise InstallError(f"A personal file or directory already exists at {dest}. Move it aside and retry.")

    if layout_name is None and old_receipt is not None:
        layout_name = receipt.get("base")
    if layout_name is None:
        shared_path = app / "shared.json"
        shared = shared_path.read_bytes() if shared_path.is_file() else b"{}"
        layout_name = json_object(shared_path, shared).get("layout", "main")
    if (not isinstance(layout_name, str) or not layout_name or layout_name.startswith(".")
            or Path(layout_name).name != layout_name or layout_name == NAME):
        raise InstallError("Choose a source layout by name, e.g. --layout main.")
    source = app / "layouts" / (layout_name + ".json")
    if not source.is_file():
        raise InstallError(f"Missing {source}. Start Herdr desktop once or select another source with --layout main.")

    files = managed_paths()
    # Seed a new clone once. Later clicks in the source layout belong only to the source.
    clicks = receipt.get("clicks", []) if receipt.get("base") == layout_name else source_clicks(source)
    if not isinstance(clicks, list):
        raise InstallError(f"Invalid saved click list in {receipt_path}.")
    files[LAYOUT.as_posix()], inherited = make_layout(source, clicks)
    changes = []
    for key in sorted(owned.keys() | files.keys()):
        dest = owned_path(app, key)
        before = read_file(dest)
        if before is not None and (key not in owned or digest(before) != owned[key]):
            raise InstallError(f"Local file at {dest} conflicts with the install. Save your copy elsewhere and retry.")
        changes.append((dest, before, files.get(key)))
    if codex is not None:
        hooks = codex / "hooks.json"
        before = read_file(hooks)
        changes.append((hooks, before, merge_hook(hooks, before, app / MOD / "bridge.py")))
    new_receipt = {"format": 1, "base": layout_name, "clicks": inherited,
                   "files": {k: digest(v) for k, v in files.items()}}
    changes.append((receipt_path, old_receipt, encoded(new_receipt)))
    apply(changes)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app-home", type=Path, default=os.environ.get("HERDR_APP_HOME", "~/.config/herdr-app"),
                        help="Herdr profile directory (default: $HERDR_APP_HOME or ~/.config/herdr-app)")
    parser.add_argument("--codex-home", type=Path, default=os.environ.get("CODEX_HOME", "~/.codex"),
                        help="Codex profile directory (default: $CODEX_HOME or ~/.codex)")
    parser.add_argument("--layout", metavar="NAME", help="Base layout (default: current layout on first install, original base on upgrade)")
    parser.add_argument("--no-codex-hook", action="store_true", help="Skip Codex hook configuration")
    args = parser.parse_args()
    app = args.app_home.expanduser().resolve()
    codex = None if args.no_codex_hook else args.codex_home.expanduser().resolve()
    try:
        if not (app / "layouts").is_dir():
            raise InstallError(f"Start Herdr desktop once or use --app-home to select its profile. Missing {app / 'layouts'}.")
        lock_dirs = {app}
        if codex is not None:
            codex.mkdir(mode=0o700, parents=True, exist_ok=True)
            lock_dirs.add(codex)
        with ExitStack() as locks:
            for path in sorted(lock_dirs):
                locks.enter_context(locked_directory(path))
            install(app, codex, args.layout)
    except (OSError, InstallError) as exc:
        parser.exit(1, f"Install failed: {exc}\n")

    print(f"Installed Agent Browser in {app}.")
    print("Activate the layout in Herdr with:")
    prefix = "" if app == Path(os.environ.get("HERDR_APP_HOME", "~/.config/herdr-app")).expanduser().resolve() \
        else f"HERDR_APP_HOME={shlex.quote(str(app))} "
    print(f"  {prefix}herdr-app do layout.switch --name agent-browser")
    if codex is not None:
        print("Open /hooks in Codex, review and trust the Agent Browser SessionStart command, then start a new session.")


if __name__ == "__main__":
    main()
