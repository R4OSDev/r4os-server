"""Source ownership for the three components in the official Core repository."""
from pathlib import Path

TARGETS = {"kernel": "Kernel", "contract-tools": "Contract", "sdk-tools": "SDK"}
RETIRED = {"r4os-kernel": "kernel", "r4os-contract": "contract-tools", "r4os-sdk": "sdk-tools"}


def is_core(repo):
    return repo.get("owner", "").casefold() == "r4osdev" and repo["display_name"] == "r4os-core"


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
