"""Source ownership for the three components in the official Core repository."""
from pathlib import Path

TARGETS = {"kernel": "Kernel", "contract-tools": "Contract", "sdk-tools": "SDK"}
RETIRED = {"r4os-kernel": "kernel", "r4os-contract": "contract-tools", "r4os-sdk": "sdk-tools"}


def is_core(repo):
    return repo.get("owner", "").casefold() == "r4osdev" and repo["display_name"] == "r4os-core"


def require_current_sources(repo):
    """Reject a selected source before any compiler may fetch its dependencies."""
    import re
    root = Path(repo)
    locations = [root / 'build.zig.zon', root / 'Cargo.toml']
    if (root / 'module.R4MF').is_file():
        locations.append(root / 'Cargo.lock')
    for path in locations:
        if not path.is_file():
            continue
        text = path.read_text(encoding='utf-8-sig')
        urls = re.findall(r'(?:github\.com[:/]|codeload\.github\.com/|api\.github\.com/repos/)R4OSDev/(r4os-(?:kernel|contract|sdk))(?=\.git|/|["\s]|$)', text, re.I)
        if urls:
            raise ValueError(f'{path.name} still refers to retired Core source {urls[0]}.')


def binding(module, commit, package):
    part = TARGETS[module["id"]]
    if part == "Kernel":
        return {"repository": "R4OSDev/r4os-core", "path": part, "commit": commit}
    manifest = package["manifest"]
    source = manifest["sdk_source"] if part == "SDK" else manifest["sources"]["contract"]
    return {"repository": "R4OSDev/r4os-core", "path": part, "commit": source["commit"],
            "sdk_version": manifest["sdk_version"], "manifest_sha256": package["manifest_sha256"]}


def target_root(workspace, target):
    return Path(workspace) / "Repositories/Core" / TARGETS[target]


def migrate(db, timestamp):
    """Keep old job and package records while retiring their active sources."""
    import json
    rows = db.execute("SELECT name,metadata,directory FROM repositories WHERE connection_id='main'").fetchall()
    official = {entry["display_name"]: row for row in rows
                if (entry := json.loads(row["metadata"])).get("owner", "").casefold() == "r4osdev"}
    if "r4os-core" not in official:
        return
    replacement = official["r4os-core"]["name"]
    for row in db.execute("SELECT id,members FROM release_types").fetchall():
        members = json.loads(row["members"])
        migrated = {target: members.pop(official[name]["name"]) for name, target in RETIRED.items()
                    if name in official and official[name]["name"] in members}
        if not migrated:
            continue
        previous = members.get(replacement, {})
        if previous.get("origin") != "manual":
            targets = [target for target in TARGETS if migrated.get(target, {}).get("selected")
                       and (not migrated[target].get("targets") or target in migrated[target]["targets"])]
            previous = {"selected": bool(targets), "targets": targets, "origin": "manual" if any(
                value.get("origin")=="manual" for value in migrated.values()) else "base"}
        members[replacement] = dict(previous, previous_components=migrated)
        db.execute("UPDATE release_types SET members=?,revision=revision+1,updated=? WHERE id=?",
                   (json.dumps(members), timestamp, row["id"]))
    if any(name in official for name in RETIRED):
        db.execute("INSERT OR IGNORE INTO kv VALUES(?,?)", ("core-default:"+replacement, "true"))
    for name in RETIRED:
        if name not in official:
            continue
        key=official[name]["name"]
        db.execute("INSERT OR IGNORE INTO core_retirements VALUES(?,?,?)", (key, official[name]["directory"], timestamp))
        db.execute("UPDATE repositories SET present=0,enabled=0,local='{}' WHERE name=? AND (present!=0 OR enabled!=0 OR local!='{}')", (key,))
