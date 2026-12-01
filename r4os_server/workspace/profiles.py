"""Discover production targets; the selected SDK validates them before building."""
import json
from pathlib import Path
import re
import tempfile
from contextlib import contextmanager
import subprocess
import tomllib

from .process import clean_env, Cancelled
from .store import identifier, under

IGNORED = {"Tests", "Test", "Smoke", "Templates", "Examples", "ThirdParty", "Legal", ".git"}


def english_cache(local):
    """Display previously cached system labels without rewriting owner content."""
    labels = {
        "kernel": ("Produktionskernel", "Production kernel"),
        "recovery": ("Recovery-Kernel", "Recovery kernel"),
        "contract-tools": ("Contract-Werkzeuge", "Contract tools"),
        "sdk-tools": ("SDK-Werkzeuge", "SDK tools"),
        "distribution-tools": ("Image-Werkzeuge", "Image tools"),
    }
    for module in local.get("modules", []):
        prior, translated = labels.get(module.get("id"), (None, None))
        if prior and "manifest" not in module and module.get("name") == prior:
            module["name"] = translated
    details = {
        "Lokale Änderungen bleiben erhalten.": "Local changes have been preserved.",
        "Repository enthält noch keine Commits.": "The repository has no commits yet.",
        "Lokaler Branch entspricht nicht dem Standardbranch.": "The local branch differs from the default branch.",
        "Die Remote-Adresse weicht vom öffentlichen Katalog ab.": "The remote address differs from the public catalogue.",
        "Ziel ist kein verwalteter Git-Checkout.": "The destination is not a managed Git checkout.",
    }
    if local.get("detail") in details:
        local["detail"] = details[local["detail"]]
    profile = local.get("profile", {})
    if profile.get("reason") == "Dieses Repository besitzt kein unterstütztes Einzelprojekt-Buildziel.":
        profile["reason"] = "This repository has no supported individual build target."
    for item in profile.get("dependencies", []):
        if item.get("purpose") == "Quellimport":
            item["purpose"] = "Source import"
    return local


def fields(path):
    result = {}
    for raw in Path(path).read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            result.setdefault(key, []).append(value)
    return result


def package_version(root):
    path = Path(root) / "build.zig.zon"
    if path.exists():
        match = re.search(r'\.version\s*=\s*"([^"]+)"', path.read_text())
        if match:
            return match[1]
    return ""


def plan_profile(package, module, plan):
    """Use the profile selected by the SDK, including explicit generation pins."""
    rust = plan.get('rust_project') or {}
    if not isinstance(rust, dict):
        raise ValueError('The SDK returned an invalid Rust project plan.')
    declared = [value for value in (plan.get('sdk_profile'), plan.get('build_profile'), rust.get('profile')) if value is not None]
    if declared:
        if any(not isinstance(value, str) or not value for value in declared) or len(set(declared)) != 1:
            raise ValueError('The SDK plan declares invalid or conflicting build profiles.')
        profile = declared[0]
    else:
        choices = [key for key, value in package['manifest']['profiles'].items()
                   if value['role'] == 'module' and value['language'] == module['language']
                   and value.get('kind', module['kind']) == module['kind']]
        if len(choices) != 1:
            raise ValueError('The SDK does not resolve this module to one profile.')
        profile = choices[0]
    definition = package['manifest']['profiles'].get(profile)
    if definition is None:
        raise ValueError('The catalog profile is not declared by this SDK.')
    if (definition['role'] != 'module' or definition['language'] != module['language']
            or definition.get('kind', module['kind']) != module['kind']):
        raise ValueError('The SDK profile does not match the module kind and language.')
    return profile


def peer_paths(module, owner_relative):
    """Resolve role and spelling from paths in the module's own manifest."""
    from .builds import ROLES
    from os.path import normpath
    prefixes = {role: prefix for prefix, role in ROLES.items() if prefix != 'r4os-games-'}
    folder = owner_relative / Path(module['manifest']).parent
    paths = [item.split(':', 1)[1] for item in module.get('zig_modules', [])]
    paths.extend(module.get('includes', []))
    paths.extend(module.get('sources', []))
    for item in paths:
        path = Path(normpath(folder / item))
        if len(path.parts) >= 3 and path.parts[0] in prefixes:
            slug = prefixes[path.parts[0]] + path.parts[1].lower()
            yield slug, Path(*path.parts[:2])


@contextmanager
def manifest_view(context, root, module, repo, tools):
    from . import builds, catalog, toolsets
    if not repo or not module.get('manifest'):
        yield Path(root)
        return
    raw = Path(module['manifest']).parent
    refs = [line.split(':', 1)[1] for line in module.get('zig_modules', [])] + module.get('includes', [])
    if all((root / raw / item).exists() for item in refs):
        yield root
        return
    location = builds.owner_relative(repo['display_name'], module, repo['name'] if repo['connection_id'] != 'main' else None)
    with tempfile.TemporaryDirectory() as temporary:
        base = Path(temporary)
        owner = base / location
        owner.mkdir(parents=True)
        for item in Path(root).iterdir():
            if item.name != '.git':
                (owner / item.name).symlink_to(item, target_is_directory=item.is_dir())
        roots = toolsets.package_paths(context.store, tools)
        links = {Path('Core/SDK'):roots['SDK'], Path('Core/Contract'):roots['Contract'], Path('Libraries'):roots['Libraries']}
        for slug, relative in peer_paths(module, location):
            if relative != location and slug != repo['display_name']:
                other = context.store.source_repository(slug, repo['connection_id'])
                links[relative] = catalog.repository_path(context.store, other)
        for relative, target in links.items():
            destination = base / relative
            if not destination.exists() and not destination.is_symlink():
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.symlink_to(target, target_is_directory=True)
        yield owner


def validate(context, root, discovered, *, repo=None):
    from . import toolsets, sdk_packages
    try:
        from . import builds
        if repo is None:
            repo = next((item for item in context.store.repositories()
                         if (context.store.root/'Repositories'/item['directory']).resolve() == Path(root).resolve()), None)
        if repo: _,tools,package,_=builds.selection(context.store,repo['name'])
        else:
            _,tools=toolsets.active(context.store);package=sdk_packages.get(context.store,tools['sdk_id'])
        catalog = toolsets.prepare_metadata_parser(context,package['id'])
    except ValueError:
        for module in discovered['modules']:
            module.update(validated=False, supported=False, reason='Select and set up a verified SDK, then refresh this repository.')
        return discovered
    errors = list(discovered['profile']['errors'])
    for module in discovered['modules']:
        try:
            if module.get('manifest'):
                with manifest_view(context, Path(root), module, repo, tools) as owner:
                    text, _ = context.run([catalog, 'plan', '--manifest', owner/module['manifest']], quiet=True, timeout=30)
                plan = json.loads(text)['plan']
                for key in ('kind','name','language'):
                    if module[key] != plan[key]: raise ValueError('Manifest differs from the SDK plan: '+key)
                profile = plan_profile(package, module, plan)
                module.update(scope=plan.get('image_scope',module.get('scope','none')), optimization=plan.get('optimization'),
                              sdk_profile=sdk_packages.provenance(package,profile), supported=True, validated=True,
                              validation_toolset=tools['id'], reason='')
            else:
                if module['id']=='distribution-tools' and 'Get-R4SdkBuildContext' not in (Path(root)/'Tools/Distribution.ps1').read_text(encoding='utf-8-sig'):
                    raise ValueError('Update the Distribution source to an SDK-profile-aware revision before building.')
                if module['id']=='kernel' and 'RustToolchain.json' in (Path(root)/module.get('source_subdir','')/'Build.ps1').read_text(encoding='utf-8-sig'):
                    raise ValueError('Update the Kernel source to an SDK-profile-aware revision before building.')
                role = 'native' if module['id'].startswith('native-') else 'kernel' if module['id'] == 'kernel' else 'recovery' if module['id'] == 'recovery' else 'host'
                choices = [key for key,value in package['manifest']['profiles'].items() if value['role'] == role]
                if len(choices) != 1: raise ValueError('The SDK has no unambiguous profile for this owner build.')
                module.update(sdk_profile=sdk_packages.provenance(package,choices[0]),supported=True,validated=True,reason='')
        except Cancelled: raise
        except (OSError, ValueError, RuntimeError, KeyError) as error:
            module.update(supported=False, validated=False, reason=str(error));errors.append(module['id']+': '+str(error))
    discovered['profile'].update(ready=bool(discovered['modules']) and not errors, errors=errors)
    if errors: discovered['profile']['reason']='; '.join(errors)
    return discovered


def scan(root, name, *, archive=False, core_repository=False):
    root = Path(root)
    if core_repository or name=='r4os-recovery': files=[]
    elif archive: files=[p.relative_to(root).as_posix() for p in sorted(root.rglob('*.R4MF'))]
    else:
        result = subprocess.run(['git','-C',root,'ls-files','-z','--','*.R4MF'],env=clean_env(),capture_output=True,check=True,timeout=15)
        files=result.stdout.decode('utf-8').split('\0')
    modules, errors = [], []
    for relative in files:
        if not relative or any(part in IGNORED for part in Path(relative).parts) or ("Fixtures" in Path(relative).parts and not relative.startswith("Fixtures/StandardChild/")):
            continue
        try:
            values = fields(under(root, relative))
            if values.get("R4OS_MODULE_MANIFEST") != ["2"]:
                raise ValueError("Manifest version is not supported: " + relative)
            get = lambda key, default="": values.get(key, [default])[0]
            module_name, kind = identifier(get("NAME")), get("KIND")
            if kind not in ("R4X", "R4L", "R4D", "R4P"):
                raise ValueError("Unknown module type: " + kind)
            scope = get("IMAGE_SCOPE").lower()
            if scope not in ("slim", "full", "test", "none"):
                raise ValueError("Invalid IMAGE_SCOPE: " + relative)
            modules.append({"id": module_name, "name": module_name, "kind": kind, "version": get("VERSION"),
                            "language": get("LANGUAGE"), "scope": scope, "manifest": relative,
                            "target": get("TARGET"), "role": get("MODULE_ROLE", get("APP_CLASS")),
                            "imports": values.get("IMPORT", []), "exports": values.get("EXPORT", []), "sources": values.get("SOURCE", []),
                            "native_archives": values.get("NATIVE_ARCHIVE", []), "includes": values.get("C_INCLUDE", []),
                            "zig_modules": values.get("ZIG_MODULE", []),
                            "validated": False})
        except (OSError, ValueError) as error:
            errors.append(str(error))
    special = {
        "r4os-recovery": [("recovery", "Recovery kernel", "ELF", "Zig")],
        "r4os-distribution": [("distribution-tools", "Image tools", "HostTools", "Zig")],
    }
    if core_repository:
        from .core import TARGETS
        labels = {"kernel": ("Production kernel","ELF","Rust"), "contract-tools": ("Contract tools","HostTools","Zig"),
                  "sdk-tools": ("SDK tools","HostTools","Zig")}
        for target, part in TARGETS.items():
            label, kind, language = labels[target]
            component = root / part
            if not (component / 'build.zig.zon').is_file() and not (component / 'Cargo.toml').is_file():
                errors.append('Missing Core component: '+part)
                continue
            item = {"id": target, "name": label, "kind": kind, "language": language, "scope": "none", "validated": False, "source_subdir": part}
            from . import build_targets
            try:
                item = build_targets.versioned(item, lambda path: (root/path).read_text(encoding='utf-8-sig') if (root/path).is_file() else None)
            except ValueError as error:
                errors.append(str(error))
            modules.append(item)
    for key, label, kind, language in special.get(name, []):
        modules.append({"id": key, "name": label, "kind": kind, "language": language, "scope": "none", "validated": False})
    if name=='r4os-libraries':
        for script in sorted(root.glob('*/Tools/Build.ps1')):
            unit=script.parent.parent.name
            modules.append({'id':'native-'+unit.lower(),'name':unit+' native libraries','kind':'Native','language':'C++','scope':'none','validated':False})
    dependencies = []
    for path in [root / "build.zig.zon", *[root / Path(module["manifest"]).parent / "build.zig.zon" for module in modules if "manifest" in module]]:
        if path.exists():
            for repo, commit in re.findall(r"https://github.com/R4OSDev/([A-Za-z0-9_.-]+)/archive/([0-9a-f]{40})", path.read_text()):
                item = {"repository": repo, "commit": commit, "source": str(path.relative_to(root))}
                if item not in dependencies:
                    dependencies.append(item)
    roles = {"Apps": "r4os-app-", "Services": "r4os-service-", "Diagnostics": "r4os-diagnostic-", "Drivers": "r4os-driver-", "Protocols": "r4os-protocol-", "Subsystems": "r4os-subsystem-"}
    for module in modules:
        if "manifest" not in module:
            continue
        folder = root / Path(module["manifest"]).parent
        if not (folder / "build.zig").is_file() and (root / "build.zig").is_file():
            folder = root
        texts = [(folder / "build.zig").read_text() if (folder / "build.zig").is_file() else "", "\n".join(module["zig_modules"])]
        required = {roles[role] + owner.lower() for role, owner in re.findall(r'(?:\.\./)+(Apps|Services|Diagnostics|Drivers|Protocols|Subsystems)/([A-Za-z0-9_-]+)/', "\n".join(texts))}
        zone = folder / "build.zig.zon"
        if zone.is_file():
            required |= {repo for repo in re.findall(r'https://github.com/R4OSDev/([A-Za-z0-9_.-]+)/archive/', zone.read_text()) if repo not in {"r4os-core", "r4os-libraries"}}
        from .builds import owner_relative
        try:
            relative = owner_relative(name, module)
        except ValueError:
            relative = Path('Projects') / name
        required.update(slug for slug, _ in peer_paths(module, relative))
        module["source_repositories"] = sorted(required - {name})
        for repo in module["source_repositories"]:
            item = {"repository": repo, "purpose": "Source import", "source": module["manifest"]}
            if item not in dependencies:
                dependencies.append(item)
    cargo_package_version = ""
    cargo = root / "Cargo.toml"
    if cargo.is_file():
        manifest = tomllib.loads(cargo.read_text())
        cargo_package_version = manifest.get("package", {}).get("version", "")
        for package, spec in manifest.get("dependencies", {}).items():
            if not isinstance(spec, dict):
                continue
            entry = {"package": package, "source": "Cargo.toml"}
            for key in ("git", "rev", "path", "version", "features"):
                if key in spec:
                    entry[key] = spec[key]
            if len(entry) > 2:
                dependencies.append(entry)
    return {"modules": modules, "profile": {"detected": bool(modules), "errors": errors, "dependencies": dependencies,
             "package_version": package_version(root), "cargo_package_version": cargo_package_version,
             "reason": "" if modules else "This repository has no supported individual build target."}}
