#!/usr/bin/env python3
"""Build an arcade-only Downloader catalog; never download core or ROM binaries."""
import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile


class BuildError(ValueError):
    pass


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def json_bytes(value):
    return (json.dumps(value, indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode()


def safe_path(path):
    if (not isinstance(path, str) or not path or path.startswith(("/", "|"))
            or "\\" in path or ":" in path or any(ord(c) < 32 for c in path)
            or any(p in ("", ".", "..") or p.endswith((" ", ".")) for p in path.split("/"))):
        raise BuildError("Unsafe destination path")
    return path


def public_url(url):
    parsed = urllib.parse.urlsplit(url)
    if (parsed.scheme != "https" or parsed.hostname not in
            ("raw.githubusercontent.com", "github.com", "archive.org")
            or parsed.username or parsed.password or parsed.query or parsed.fragment):
        raise BuildError("Unexpected download URL; review the upstream source")
    return url


def read_database(data):
    if data.startswith(b"PK"):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = archive.namelist()
            if len(names) != 1 or not names[0].endswith(".json"):
                raise BuildError("Database ZIP must contain exactly one JSON file")
            if archive.getinfo(names[0]).file_size > 64 * 1024 * 1024:
                raise BuildError("Database JSON is unexpectedly large")
            data = archive.read(names[0])
    result = json.loads(data)
    if not isinstance(result.get("files"), dict) or not result["files"]:
        raise BuildError("Empty or invalid upstream database")
    if result.get("v", 0) not in (0, 1):
        raise BuildError("Unsupported database schema version")
    return result


def fetch(url, limit=32 * 1024 * 1024):
    public_url(url)
    for attempt in range(3):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "MiSTer-Ongo-Isolated"})
            with urllib.request.urlopen(request, timeout=45) as response:
                public_url(response.url)
                data = response.read(limit + 1)
            if len(data) > limit:
                raise BuildError("Upstream response exceeds its size limit")
            return data
        except (OSError, urllib.error.URLError):
            if attempt == 2:
                raise
            time.sleep(attempt + 1)


def source_url(db, path, spec):
    url = spec.get("url")
    if not url:
        base = db.get("base_files_url", "")
        if not base.endswith("/"):
            raise BuildError("Missing source URL")
        url = base + urllib.parse.quote(path.lstrip("|"), safe="/")
    return public_url(url)


def tags_for(db, spec):
    result = set()
    dictionary = db.get("tag_dictionary", {})
    for tag in spec.get("tags", []):
        if isinstance(tag, str):
            result.add(tag)
        else:
            names = [name for name, number in dictionary.items() if number == tag]
            if not names:
                raise BuildError("Unknown numeric filter tag")
            result.update(names)
    return sorted(result)


def translated_spec(db, path, spec):
    allowed = {"hash", "size", "url", "tags", "path", "overwrite", "tangle"}
    if set(spec) - allowed:
        raise BuildError("Unexpected metadata on a selected file: " + path)
    result = deepcopy(spec)
    if (not re.fullmatch(r"[0-9a-f]{32}", result.get("hash", ""))
            or not isinstance(result.get("size"), int) or result["size"] < 0):
        raise BuildError("Invalid file integrity metadata: " + path)
    result["url"] = source_url(db, path, spec)
    result["tags"] = tags_for(db, spec)
    return result


def arcade_destination(path, root):
    safe_path(path)
    if path.startswith("_Arcade/cores/"):
        if len(PurePosixPath(path).parts) != 3 or not path.lower().endswith(".rbf"):
            raise BuildError("Unexpected arcade core layout: " + path)
        return root + "/cores/" + PurePosixPath(path).name
    if path.startswith("_Arcade/") and path.lower().endswith((".mra", ".mgl")):
        return root + "/" + path.removeprefix("_Arcade/")
    raise BuildError("Unexpected arcade file: " + path)


def core_matches(filename, reference):
    """Match Main_MiSTer's case-insensitive prefix plus dot/underscore boundary."""
    filename = filename.lower()
    reference = reference.lower()
    return filename.endswith(".rbf") and any(
        filename.startswith(prefix) and filename[len(prefix):len(prefix) + 1] in (".", "_")
        for prefix in (reference, "arcade-" + reference))


def find_core(db, reference):
    matches = [(path, spec) for path, spec in db["files"].items()
               if path.startswith("_Arcade/cores/") and len(PurePosixPath(path).parts) == 3
               and core_matches(PurePosixPath(path).name, reference) and spec["size"] > 0]
    # Main chooses the lexically greatest matching filename, with case preserved.
    return max(matches, key=lambda item: PurePosixPath(item[0]).name) if matches else None


def verify_launcher(data, spec):
    if len(data) != spec["size"] or hashlib.md5(data).hexdigest() != spec["hash"]:
        raise BuildError("Launcher bytes do not match the upstream hash and size")
    if b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper():
        raise BuildError("XML entity declarations are not accepted")
    try:
        xml = ET.fromstring(data)
    except ET.ParseError as error:
        raise BuildError("Malformed upstream launcher XML") from error
    refs = [node.text.strip() for node in xml.iter("rbf") if node.text and node.text.strip()]
    if len(refs) != 1:
        raise BuildError("Each arcade launcher must contain one RBF reference")
    return xml, refs[0]


def rewrite_mgl(data, reference, root):
    if not reference.lower().startswith("_arcade/cores/") or len(reference.split("/")) != 3:
        raise BuildError("MGL references a core outside the approved arcade tree")
    target = root + "/cores/" + reference.rsplit("/", 1)[1]
    text, count = re.subn(r"(<rbf>)(\s*)" + re.escape(reference) + r"(\s*)(</rbf>)",
                          lambda match: match[1] + match[2] + target + match[3] + match[4],
                          data.decode("utf-8"))
    if count != 1:
        raise BuildError("Cannot safely rewrite the MGL core path")
    return text.encode("utf-8")


def checked_launchers(db, cache):
    paths = [path for path in db["files"] if path.startswith("_Arcade/")
             and path.lower().endswith((".mra", ".mgl"))]
    cache.mkdir(parents=True, exist_ok=True)

    def load(path):
        safe_path(path)
        spec = translated_spec(db, path, db["files"][path])
        target = cache / (spec["hash"] + PurePosixPath(path).suffix.lower())
        cached = target.is_file()
        data = target.read_bytes() if cached else fetch(spec["url"], 4 * 1024 * 1024)
        xml, reference = verify_launcher(data, spec)
        if not cached:
            with tempfile.NamedTemporaryFile(dir=cache, delete=False) as staged:
                staged.write(data)
            try:
                os.replace(staged.name, target)
            finally:
                Path(staged.name).unlink(missing_ok=True)
        return path, (data, xml, reference)

    result = {}
    with ThreadPoolExecutor(max_workers=12) as executor:
        for number, (path, value) in enumerate(executor.map(load, paths), 1):
            result[path] = value
            if number % 200 == 0 or number == len(paths):
                print("Checked launchers: %d/%d (%d%%)" % (number, len(paths), 100 * number / len(paths)), flush=True)
    return result


def check_repository(config, repository):
    expected = config["repository"]
    if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_][A-Za-z0-9_.-]*", expected)
            or expected != config["db_id"] or repository != expected):
        raise BuildError("Repository and database identity must match")


def register(files, folded, path, spec):
    key = safe_path(path).casefold()
    if key in folded and (folded[key] != path or files[folded[key]] != spec):
        raise BuildError("Conflicting destination: " + path)
    folded[key] = path
    files[path] = spec


def equivalent_source_url(old, new):
    if old == new:
        return True
    parts = [urllib.parse.urlsplit(public_url(url)) for url in (old, new)]
    if any(part.hostname != "raw.githubusercontent.com" for part in parts):
        return False
    left, right = [part.path.lstrip("/").split("/", 3) for part in parts]
    return (len(left) == len(right) == 4 and left[:2] == right[:2] and left[3] == right[3]
            and all(re.fullmatch(r"[0-9a-f]{40}", path[2]) for path in (left, right)))


def verify_legacy_mgl(old, new, payloads, base):
    if not new["url"].startswith(base):
        raise BuildError("Unexpected migrated MGL origin")
    data = payloads.get(new["url"][len(base):])
    if data is None:
        raise BuildError("Missing migrated MGL payload")
    _, ref = verify_launcher(data, new)
    target = b"_Isolated_Ongo/cores/Battletoads"
    if ref.encode() != target or data.count(target) != 1:
        raise BuildError("Unexpected migrated Battletoads core")
    before = data.replace(target, b"_Ongo/cores/Battletoads", 1)
    verify_launcher(before, old)
    for spec, value in ((old, before), (new, data)):
        if spec["url"] != base + "launchers/" + sha256(value) + ".mgl":
            raise BuildError("Unexpected generated MGL content address")
    ignored = {"url", "hash", "size"}
    if {k: v for k, v in old.items() if k not in ignored} != {k: v for k, v in new.items() if k not in ignored}:
        raise BuildError("Migrated MGL metadata changed")


def compare_previous(manifest, previous, maximum_removal_fraction, payloads=None):
    if previous is None:
        return
    if any(manifest[key] != previous.get(key) for key in ("db_id", "db_url")):
        raise BuildError("Database identity changed")
    old = previous["files"]
    current = manifest["files"]
    before = set(old)
    legacy = {p for p in before if p.split("/")[0].casefold() == "_ongo"}
    if legacy and any(p.casefold().startswith("_isolated_") for p in before):
        raise BuildError("Mixed legacy and isolated layout in previous database")
    for path in sorted(legacy):
        if path.startswith("_Ongo/_Arcade/") and path.lower().endswith((".mra", ".mgl")):
            dest = arcade_destination(path.removeprefix("_Ongo/"), "_Isolated_Ongo")
        elif path.startswith("_Ongo/cores/"):
            dest = arcade_destination("_Arcade/" + path.removeprefix("_Ongo/"), "_Isolated_Ongo")
        else:
            raise BuildError("Unrecognized legacy path: " + path)
        if dest in before or dest not in current:
            raise BuildError("Missing or duplicate migration partner: " + path)
        was, new = old[path], current[dest]
        if path == "_Ongo/_Arcade/Battletoads (srg320).mgl":
            verify_legacy_mgl(was, new, payloads or {}, manifest["db_url"].removesuffix("db.json.zip"))
        elif (dict(was, url=None) != dict(new, url=None) or not equivalent_source_url(was["url"], new["url"])):
            raise BuildError("Migrated file or source changed: " + path)
        before.remove(path)
        before.add(dest)

    def guard(paths, label):
        removed = paths.difference(current)
        if len(removed) > len(paths) * maximum_removal_fraction:
            raise BuildError("Large removal blocked in %s: %d of %d paths" % (label, len(removed), len(paths)))
    guard(before, "catalog")
    for root in {p.split("/")[0] for p in before if p.startswith("_Isolated_")}:
        group = {p for p in before if p.startswith(root + "/")}
        guard(group, root)
        guard({p for p in group if p.lower().endswith((".mra", ".mgl"))}, root + " launchers")


def collection_roots(collections):
    roots = set()
    if not collections:
        raise BuildError("At least one arcade collection is required")
    for name, policy in collections.items():
        root = policy["directory"]
        if (not re.fullmatch(r"[a-z0-9][a-z0-9_]*", name)
                or not re.fullmatch(r"_Isolated_[A-Za-z0-9][A-Za-z0-9_-]*", root)
                or root.casefold() in roots):
            raise BuildError("Invalid or duplicate isolated collection directory: " + root)
        for field in ("minimum_launchers", "minimum_cores"):
            if type(policy[field]) is not int or policy[field] < 1:
                raise BuildError("A collection requires positive minimum counts")
        roots.add(root.casefold())


def reviewed_unused_rom(policy, path, source, standard, launchers):
    review = policy.get("unused_rom_conflicts", {}).get(path)
    if not review or not re.fullmatch(r"games/mame/[^/]+\.zip", path):
        return False
    for key, spec in (("source", source), ("standard", standard)):
        if review.get(key) != {"hash": spec["hash"], "size": spec["size"]}:
            return False
    # Conservatively reject any launcher reference, including part overrides and ZIP alternatives.
    name = PurePosixPath(path).name.casefold()
    return not any(name in value.casefold()
                   for group in launchers.values() for _, xml, _ in group.values()
                   for node in xml.iter() for value in node.attrib.values())


def shared_games(collections, dbs, launchers):
    normal = {p.lstrip("|").casefold(): spec for p, spec in dbs["roms"]["files"].items()}
    files, folded, shared = {}, {}, {}
    excluded = {key: [] for key in collections}
    for key, policy in collections.items():
        source = dbs[policy["source"]]
        shared[key] = []
        allowed = tuple("games/" + safe_path(name) + "/" for name in policy.get("game_directories", []))
        for path, original in source["files"].items():
            if not path.startswith(allowed):
                continue
            spec = translated_spec(source, path, original)
            spec["path"] = "pext"
            other = normal.get(path.casefold())
            if other is not None:
                if (spec["hash"], spec["size"]) != (other["hash"], other["size"]):
                    if reviewed_unused_rom(policy, path, spec, other, launchers):
                        excluded[key].append({"path": path, "reason": "Unused archive conflicts with standard ROMs"})
                        continue
                    raise BuildError("ROM conflicts with the standard Arcade ROMs database: " + path)
                shared[key].append(path)
            else:
                register(files, folded, path, spec)
    archives = {PurePosixPath(p).name.casefold() for p in (*normal, *files)
                if p.casefold().startswith(("games/mame/", "games/hbmame/"))}
    return files, archives, shared, excluded


def build_collection(key, config, dbs, launchers, games, known_roms, repository):
    root = config["directory"]
    source = dbs[config["source"]]
    priority = config.get("dependency_priority", [])
    manual = config.get("manual_cores", {})
    files, folded, payloads = {}, {}, {}
    report = {"external_dependencies": [], "manual_cores": [], "unlisted_roms": [],
              "excluded_files": [], "core_aliases": [], "deferred_launchers": []}

    def put(path, spec):
        if key != "ongo" and "tangle" in spec:
            spec["tangle"] = ["isolated_" + key + "_" + tag for tag in spec["tangle"]]
        register(files, folded, path, spec)

    for path, original in source["files"].items():
        if not path.startswith("_Arcade/"):
            continue
        if path == "_Arcade/cores/.gitkeep" and original["size"] == 0 and original["hash"] == hashlib.md5(b"").hexdigest():
            report["excluded_files"].append({"path": path, "reason": "Empty packaging marker"})
            continue
        destination = arcade_destination(path, root)
        if path.lower().endswith(".rbf") and original["size"] == 0:
            report["excluded_files"].append({"path": path, "reason": "Empty upstream RBF"})
            continue
        spec = translated_spec(source, path, original)
        spec["path"] = "internal"
        put(destination, spec)
    if len(launchers) < config["minimum_launchers"]:
        raise BuildError("Too few upstream arcade launchers: " + key)
    core_count = sum(p.startswith(root + "/cores/") for p in files)
    if core_count < config["minimum_cores"]:
        raise BuildError("Too few nonempty upstream arcade cores: " + key)
    expected = {p for p in source["files"] if p.startswith("_Arcade/") and p.lower().endswith((".mra", ".mgl"))}
    if set(launchers) != expected:
        raise BuildError("Incomplete launcher verification: " + key)

    references = defaultdict(list)
    for path, (data, xml, reference) in launchers.items():
        destination = arcade_destination(path, root)
        if path.lower().endswith(".mgl"):
            rewritten = rewrite_mgl(data, reference, root)
            payload_path = "launchers/" + sha256(rewritten) + ".mgl"
            payloads[payload_path] = rewritten
            files[destination].update(hash=hashlib.md5(rewritten).hexdigest(), size=len(rewritten),
                                      url="https://raw.githubusercontent.com/" + repository + "/db/" + payload_path)
            setname = xml.findtext("setname")
            if not setname or "/" in setname or "\\" in setname:
                raise BuildError("MGL game directory needs review")
            for node in xml.iter("file"):
                game_path = "games/" + setname + "/" + safe_path(node.attrib["path"])
                if game_path not in games:
                    raise BuildError("MGL game file is not included: " + game_path)
        elif "/" in reference or "\\" in reference or ":" in reference:
            raise BuildError("MRA core reference contains an unexpected path")
        core = reference.rsplit("/", 1)[-1]
        if (config.get("deferred_launchers", {}).get(path) == core
                and not any(find_core(dbs[name], core) for name in (config["source"], *priority))):
            del files[destination]
            report["deferred_launchers"].append({"path": path, "destination": destination, "reference": core,
                                                 "reason": "Required core absent from configured catalogs"})
            continue
        references[core].append(destination)
        # ZIP alternatives are fallbacks; a group needs at least one catalog entry.
        missing_groups = []
        for node in xml.iter():
            if "zip" not in node.attrib:
                continue
            choices = [z.strip() for z in node.attrib["zip"].split("|") if z.strip()]
            if choices and not any(PurePosixPath(z).name.casefold() in known_roms for z in choices):
                missing_groups.append(choices)
        if missing_groups:
            report["unlisted_roms"].append({"launcher": destination, "zip_alternatives": missing_groups})

    for core, users in sorted(references.items()):
        if find_core(source, core):
            continue
        found = None
        for name in priority:
            match = find_core(dbs[name], core)
            if match:
                found = name, match
                break
        if found:
            name, (path, original) = found
            spec = translated_spec(dbs[name], path, original)
            normalized_tags = {tag.lower().replace("-", "").replace("_", "") for tag in spec["tags"]}
            if normalized_tags & {"jtbeta", "coinopcollectionbeta", "coinopcollectionalpha"}:
                raise BuildError("A dependency has become a restricted core: " + core)
            spec["path"] = "internal"
            spec["tangle"] = sorted(set(spec.get("tangle", [])) | {key + "_dependency_" + core.lower()})
            destination = arcade_destination(path, root)
            put(destination, spec)
            report["external_dependencies"].append({"reference": core, "database": name,
                                                     "source": path, "destination": destination,
                                                     "launchers": users})
        elif core.casefold() in config.get("core_aliases", {}):
            target = config["core_aliases"][core.casefold()]
            match = find_core(source, target)
            if not match:
                raise BuildError("Reviewed core alias target missing: " + core + " -> " + target)
            path, original = match
            spec = translated_spec(source, path, original)
            spec["path"] = "internal"
            spec["tangle"] = sorted(set(spec.get("tangle", [])) | {key + "_alias_" + core.casefold()})
            # Supply an exact compatibility filename without changing the upstream MRA or RBF bytes.
            destination = arcade_destination("_Arcade/cores/" + core + ".rbf", root)
            put(destination, spec)
            report["core_aliases"].append({"reference": core, "target_reference": target,
                                           "source": path, "destination": destination, "launchers": users})
        elif core.casefold() in manual:
            report["manual_cores"].append({"reference": core, "instructions": manual[core.casefold()],
                                           "launchers": users})
        else:
            raise BuildError("Unresolved core dependency: " + core)

    # Assert each automatic reference resolves in the final directory as Main would.
    for core, users in references.items():
        candidates = [p for p in files if p.startswith(root + "/cores/")
                      and core_matches(PurePosixPath(p).name, core)]
        if not candidates and core.casefold() not in manual:
            raise BuildError("Final core lookup failed: " + core)
        if any(p.lower().endswith(".mgl") for p in users) and not any(
                PurePosixPath(p).name.lower().startswith((core.lower() + ".", core.lower() + "_")) for p in candidates):
            raise BuildError("Final MGL core lookup failed: " + core)
    counts = {"source_cores": core_count, "cores": sum(p.startswith(root + "/cores/") for p in files),
              "mras": sum(p.lower().endswith(".mra") for p in files),
              "mgls": sum(p.lower().endswith(".mgl") for p in files)}
    return files, report, counts, payloads


def build(config, dbs, launchers, previous=None):
    check_repository(config, config["repository"])
    collections = config["collections"]
    collection_roots(collections)
    files, archives, shared, excluded = shared_games(collections, dbs, launchers)
    folded = {p.casefold(): p for p in files}
    games = set(files)
    report = {"collections": {}}
    payloads = {}
    for key, policy in collections.items():
        entries, details, counts, blobs = build_collection(
            key, policy, dbs, launchers[key], games, archives, config["repository"])
        for path, spec in entries.items():
            register(files, folded, path, spec)
        payloads.update(blobs)
        details["excluded_files"].extend(excluded[key])
        details["shared_roms"] = shared[key]
        report["collections"][key] = {"directory": policy["directory"], "source": policy["source"],
                                      "counts": {**counts, **{k: len(v) for k, v in details.items()}},
                                      "excluded_files": details["excluded_files"], "shared_roms": details["shared_roms"]}
        for field, rows in details.items():
            report.setdefault(field, []).extend(rows)

    base = "https://raw.githubusercontent.com/" + config["repository"] + "/db/"
    notice = config.get("update_notice")
    if notice:
        if not re.fullmatch(r"docs/[A-Za-z0-9 _-]+/[A-Za-z0-9 _-]+\.txt", notice):
            raise BuildError("Update notice must be a text file under docs")
        data = (Path(__file__).resolve().parents[1] / "UPDATE.txt").read_text(encoding="utf-8").encode("utf-8")
        payload = "notices/" + sha256(data) + ".txt"
        payloads[payload] = data
        register(files, folded, notice, {"hash": hashlib.md5(data).hexdigest(), "size": len(data),
                                         "url": base + payload, "tags": ["arcade", "documentation"], "path": "internal"})
    folders = {}
    folder_names = {}
    for path, spec in files.items():
        for parent in PurePosixPath(path).parents:
            if str(parent) == ".":
                continue
            key = str(parent).casefold()
            if key in folded or folder_names.setdefault(key, str(parent)) != str(parent):
                raise BuildError("File or case variant conflicts with folder: " + str(parent))
            info = folders.setdefault(str(parent), {"path": spec["path"], "tags": set()})
            if info["path"] != spec["path"]:
                raise BuildError("Inconsistent storage flags")
            info["tags"].update(spec["tags"])
    for info in folders.values():
        info["tags"] = sorted(info["tags"])
    manifest = {"db_id": config["db_id"], "db_url": base + "db.json.zip",
                "v": 1, "timestamp": int(time.time()), "files": files, "folders": folders}
    compare_previous(manifest, previous, config["maximum_removal_fraction"], payloads)
    if previous and all(manifest[k] == previous.get(k) for k in ("db_id", "db_url", "v", "files", "folders")):
        manifest["timestamp"] = previous["timestamp"]
    report["database_id"] = config["db_id"]
    report["counts"] = {"files": len(files), "mras": sum(p.lower().endswith(".mra") for p in files),
                        "mgls": sum(p.lower().endswith(".mgl") for p in files),
                        "dependency_cores": len(report["external_dependencies"]),
                        "core_aliases": len(report["core_aliases"]),
                        "deferred_launchers": len(report["deferred_launchers"]),
                        "rom_archives": sum(p.startswith(("games/mame/", "games/hbmame/")) for p in files),
                        "manual_core_launchers": sum(len(r["launchers"]) for r in report["manual_cores"]),
                        "unlisted_rom_launchers": len(report["unlisted_roms"])}
    for key, row in report["collections"].items():
        report["counts"][key + "_cores"] = row["counts"]["source_cores"]
    report["validation_scope"] = "Launcher hashes, XML, destination paths and catalog dependencies. ROM bytes and hardware behavior are not tested."
    return manifest, report, payloads


def write_output(output, manifest, report, payloads, previous_hash):
    output.mkdir(parents=True, exist_ok=True)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        info = zipfile.ZipInfo("db.json", (2020, 1, 1, 0, 0, 0))
        info.compress_type = zipfile.ZIP_DEFLATED
        archive.writestr(info, json_bytes(manifest))
    contents = {"db.json.zip": buffer.getvalue(), "report.json": json_bytes(report), **payloads}
    contents["LICENSE.upstream"] = (Path(__file__).resolve().parents[1] / "LICENSE.upstream").read_bytes()
    installer = ("[" + manifest["db_id"] + "]\n"
                 "db_url = " + manifest["db_url"] + "\n"
                 "description = Isolated arcade collections\n").encode()
    contents["downloader_isolated.ini"] = installer
    contents["downloader_ongo_isolated.ini"] = installer
    contents["README.md"] = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8").encode("utf-8")
    for path, data in contents.items():
        target = output / safe_path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    (output / ".build-state.json").write_bytes(json_bytes({"previous_manifest_sha256": previous_hash,
        "files": {path: sha256(data) for path, data in contents.items()}}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path(__file__).resolve().parents[1] / "adapter.json")
    parser.add_argument("--repository", help="Check that the configured identity matches the publishing repository")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    previous_group = parser.add_mutually_exclusive_group(required=True)
    previous_group.add_argument("--previous", type=Path)
    previous_group.add_argument("--previous-url")
    previous_group.add_argument("--bootstrap", action="store_true")
    args = parser.parse_args()
    repo_root = Path(__file__).resolve().parents[1]
    for path in (args.output, args.cache):
        if path.resolve() == repo_root or repo_root in path.resolve().parents:
            raise BuildError("Keep generated output and caches outside the source repository")
    config = json.loads(args.config.read_text(encoding="utf-8"))
    check_repository(config, args.repository or config["repository"])
    previous_bytes = args.previous.read_bytes() if args.previous else fetch(args.previous_url) if args.previous_url else None
    previous = read_database(previous_bytes) if previous_bytes else None

    def load(pair):
        name, spec = pair
        data = fetch(spec["url"])
        db = read_database(data)
        if db.get("db_id") != spec["id"]:
            raise BuildError("Upstream database identity mismatch: " + name)
        return name, (db, {"url": spec["url"], "db_id": db["db_id"], "sha256": sha256(data), "timestamp": db["timestamp"]})

    with ThreadPoolExecutor(max_workers=5) as executor:
        sources = dict(executor.map(load, config["sources"].items()))
    dbs = {name: value[0] for name, value in sources.items()}
    launchers = {key: checked_launchers(dbs[policy["source"]], args.cache)
                 for key, policy in config["collections"].items()}
    manifest, report, payloads = build(config, dbs, launchers, previous)
    report["sources"] = {name: value[1] for name, value in sources.items()}
    write_output(args.output, manifest, report, payloads, sha256(previous_bytes) if previous_bytes else None)
    print(json.dumps(report["counts"], sort_keys=True))


if __name__ == "__main__":
    main()
