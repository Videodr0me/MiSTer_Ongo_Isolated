"""Regression checks for destination isolation, dependency lookup and safe updates."""
from copy import deepcopy
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET

SOURCE = Path(__file__).resolve().parents[1] / "scripts" / "build_database.py"
SPEC = importlib.util.spec_from_file_location("adapter", SOURCE)
adapter = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(adapter)

PUBLISH_SPEC = importlib.util.spec_from_file_location("publisher", SOURCE.with_name("publish_database.py"))
publisher = importlib.util.module_from_spec(PUBLISH_SPEC)
with patch.dict("sys.modules", {"build_database": adapter}):
    PUBLISH_SPEC.loader.exec_module(publisher)


def metadata(data=b"fixture", **extra):
    return {"hash": hashlib.md5(data).hexdigest(), "size": len(data), "tags": [1], **extra}


def database(files):
    return {"files": files, "tag_dictionary": {"arcade": 1},
            "base_files_url": "https://raw.githubusercontent.com/example/release/0123456789abcdef/"}


def fixture():
    ongo = {"source": "ongo", "directory": "_Isolated_Ongo", "minimum_launchers": 1, "minimum_cores": 1,
            "game_directories": ["mame", "hbmame", "Battletoads", "kinst", "kinst2"],
            "dependency_priority": ["official"], "manual_cores": {"private": "Supply separately"}}
    config = {"db_id": "example/arcade", "repository": "example/arcade",
              "maximum_removal_fraction": 0.1, "collections": {"ongo": ongo}}
    mra = b"<misterromdescription><rbf>Example</rbf><rom zip='example.zip'/></misterromdescription>"
    dbs = {"ongo": database({"_Arcade/Example.mra": metadata(mra), "_Arcade/cores/Example_20260101.rbf": metadata(),
                             "games/mame/example.zip": metadata(path="pext"),
                             "_Console/Console.rbf": metadata(), "games/VECTREX/art.bin": metadata(),
                             "Filters/Extra.txt": metadata(), "Scripts/extra.sh": metadata()}),
           "roms": database({}), "official": database({})}
    launchers = {"_Arcade/Example.mra": (mra, ET.fromstring(mra), "Example")}
    return config, dbs, launchers


def compact_fixture():
    config, dbs, launchers = fixture()
    config["collections"]["ongo"]["deferred_launchers"] = json.loads((SOURCE.parents[1] / "adapter.json").read_text())["collections"]["ongo"]["deferred_launchers"]
    paths = ("_Arcade/_alternatives/_Race Drivin'/Race Drivin' (compact, rev 5).mra",
             "_Arcade/_alternatives/_Race Drivin'/Race Drivin' (compact, rev 5, slapstic-free).mra")
    mra = b"<misterromdescription><rbf>RaceDrivin_compact</rbf></misterromdescription>"
    for path in paths:
        dbs["ongo"]["files"][path] = metadata(mra)
        launchers[path] = mra, *adapter.verify_launcher(mra, metadata(mra))
    dbs["ongo"]["files"]["_Arcade/cores/RaceDrivin_cockpit_20261027.rbf"] = metadata(b"cockpit")
    return config, dbs, launchers, paths


class AdapterTests(unittest.TestCase):
    def test_arcade_only_and_original_download_urls(self):
        config, dbs, launchers = fixture()
        result, report, payloads = adapter.build(config, dbs, {"ongo": launchers})
        self.assertEqual(set(result["files"]), {"_Isolated_Ongo/Example.mra", "_Isolated_Ongo/cores/Example_20260101.rbf", "games/mame/example.zip"})
        spec = result["files"]["_Isolated_Ongo/cores/Example_20260101.rbf"]
        self.assertIn("/_Arcade/cores/Example_20260101.rbf", spec["url"])
        self.assertNotIn("/_Ongo/", spec["url"])
        self.assertEqual(result["files"]["games/mame/example.zip"]["path"], "pext")
        self.assertEqual(result["folders"]["_Isolated_Ongo/cores"]["path"], "internal")
        self.assertFalse(payloads)

    def test_external_core_has_isolated_destination_and_stable_tangle(self):
        config, dbs, launchers = fixture()
        data, xml, _ = launchers["_Arcade/Example.mra"]
        launchers["_Arcade/Example.mra"] = data, xml, "Other"
        dbs["official"]["files"]["_Arcade/cores/Other.rbf"] = metadata()
        result, report, _ = adapter.build(config, dbs, {"ongo": launchers})
        spec = result["files"]["_Isolated_Ongo/cores/Other.rbf"]
        self.assertIn("ongo_dependency_other", spec["tangle"])
        self.assertNotIn("_Arcade/cores/Other.rbf", result["files"])
        self.assertEqual(report["counts"]["dependency_cores"], 1)

    def test_main_matching_boundaries_and_pinned_versions(self):
        for filename in ("Example.rbf", "example_20260101.rbf", "Arcade-Example_20260101.rbf"):
            self.assertTrue(adapter.core_matches(filename, "Example"))
        self.assertFalse(adapter.core_matches("Example2_20260101.rbf", "Example"))
        self.assertTrue(adapter.core_matches("zerowing_20240404.rbf", "zerowing_20240404"))
        self.assertFalse(adapter.core_matches("zerowing_20260701.rbf", "zerowing_20240404"))

    def test_unknown_core_blocks_generation(self):
        config, dbs, launchers = fixture()
        data, xml, _ = launchers["_Arcade/Example.mra"]
        launchers["_Arcade/Example.mra"] = data, xml, "Unknown"
        with self.assertRaisesRegex(adapter.BuildError, "Unresolved"):
            adapter.build(config, dbs, {"ongo": launchers})

    def test_only_reviewed_compact_launchers_are_deferred_and_reported(self):
        config, dbs, launchers, paths = compact_fixture()
        self.assertEqual(config["collections"]["ongo"]["deferred_launchers"], {p: "RaceDrivin_compact" for p in paths})
        result, report, _ = adapter.build(config, dbs, {"ongo": launchers})
        for path in paths:
            self.assertNotIn("_Isolated_Ongo/" + path.removeprefix("_Arcade/"), result["files"])
        self.assertIn("_Isolated_Ongo/Example.mra", result["files"])
        self.assertIn("_Isolated_Ongo/cores/RaceDrivin_cockpit_20261027.rbf", result["files"])
        self.assertEqual(report["counts"]["deferred_launchers"], 2)
        self.assertEqual(report["counts"]["mras"], 1)
        self.assertEqual(report["deferred_launchers"], [
            {"path": path, "destination": "_Isolated_Ongo/" + path.removeprefix("_Arcade/"), "reference": "RaceDrivin_compact",
             "reason": "Required core absent from configured catalogs"} for path in paths])

    def test_deferred_launchers_return_when_a_matching_core_is_available(self):
        for source in ("ongo", "official"):
            with self.subTest(source=source):
                config, dbs, launchers, paths = compact_fixture()
                before, _, _ = adapter.build(config, dbs, {"ongo": launchers})
                core = "_Arcade/cores/RaceDrivin_compact_20261128.rbf"
                dbs[source]["files"][core] = metadata(b"compact")
                result, report, _ = adapter.build(config, dbs, {"ongo": launchers}, before)
                self.assertIn("_Isolated_Ongo/cores/RaceDrivin_compact_20261128.rbf", result["files"])
                self.assertEqual(report["deferred_launchers"], [])
                for path in paths:
                    spec = result["files"]["_Isolated_Ongo/" + path.removeprefix("_Arcade/")]
                    self.assertEqual(spec["hash"], dbs["ongo"]["files"][path]["hash"])
                    self.assertEqual(spec["url"], adapter.source_url(dbs["ongo"], path, dbs["ongo"]["files"][path]))

    def test_deferred_launchers_return_when_upstream_reference_is_corrected(self):
        config, dbs, launchers, paths = compact_fixture()
        mra = b"<misterromdescription><rbf>Example</rbf></misterromdescription>"
        for path in paths:
            dbs["ongo"]["files"][path] = metadata(mra)
            launchers[path] = mra, *adapter.verify_launcher(mra, metadata(mra))
        result, report, _ = adapter.build(config, dbs, {"ongo": launchers})
        self.assertEqual(report["deferred_launchers"], [])
        for path in paths:
            self.assertIn("_Isolated_Ongo/" + path.removeprefix("_Arcade/"), result["files"])

    def test_deferral_does_not_cover_unreviewed_paths_or_references(self):
        for change in ("path", "reference"):
            with self.subTest(change=change):
                config, dbs, launchers, paths = compact_fixture()
                path = "_Arcade/Unreviewed compact.mra" if change == "path" else paths[0]
                reference = "RaceDrivin_compact" if change == "path" else "OtherMissingCore"
                mra = ("<misterromdescription><rbf>" + reference + "</rbf></misterromdescription>").encode()
                dbs["ongo"]["files"][path] = metadata(mra)
                launchers[path] = mra, *adapter.verify_launcher(mra, metadata(mra))
                with self.assertRaisesRegex(adapter.BuildError, "Unresolved"):
                    adapter.build(config, dbs, {"ongo": launchers})

    def test_deferral_requires_a_nonempty_matching_core_to_end(self):
        for filename, data in (("RaceDrivin_compact_20261128.rbf", b""),
                               ("RaceDrivin_compact2_20261128.rbf", b"different core")):
            with self.subTest(filename=filename):
                config, dbs, launchers, paths = compact_fixture()
                dbs["ongo"]["files"]["_Arcade/cores/" + filename] = metadata(data)
                _, report, _ = adapter.build(config, dbs, {"ongo": launchers})
                self.assertEqual(report["counts"]["deferred_launchers"], 2)

    def test_deferral_preserves_restricted_core_and_removal_guards(self):
        config, dbs, launchers, paths = compact_fixture()
        core = "_Arcade/cores/RaceDrivin_compact_20261128.rbf"
        dbs["official"]["files"][core] = metadata(b"restricted", tags=["coinopcollectionbeta"])
        with self.assertRaisesRegex(adapter.BuildError, "restricted core"):
            adapter.build(config, dbs, {"ongo": launchers})
        dbs["official"]["files"][core] = metadata(b"public")
        before, _, _ = adapter.build(config, dbs, {"ongo": launchers})
        del dbs["official"]["files"][core]
        with self.assertRaisesRegex(adapter.BuildError, "Large removal"):
            adapter.build(config, dbs, {"ongo": launchers}, before)

    def test_deferred_launchers_still_require_valid_hashes_and_xml(self):
        for invalid in ("hash", "xml"):
            with self.subTest(invalid=invalid):
                config, dbs, launchers, paths = compact_fixture()
                if invalid == "xml":
                    dbs["ongo"]["files"][paths[0]] = metadata(b"<malformed>")
                with tempfile.TemporaryDirectory() as folder:
                    cache = Path(folder)
                    for path, (data, _, _) in launchers.items():
                        spec = dbs["ongo"]["files"][path]
                        (cache / (spec["hash"] + ".mra")).write_bytes(data)
                    bad = dbs["ongo"]["files"][paths[0]]
                    (cache / (bad["hash"] + ".mra")).write_bytes(b"tampered" if invalid == "hash" else b"<malformed>")
                    with self.assertRaisesRegex(adapter.BuildError, "hash and size" if invalid == "hash" else "Malformed"):
                        adapter.checked_launchers(dbs["ongo"], cache)

    def test_reviewed_core_aliases_preserve_upstream_files(self):
        pairs = (("Arcade-Agress", "bazset_Agress"), ("PlumpPop_BAZSET_B01", "bazset_PlumpPop"),
                 ("Tee_d_Off_bazset", "bazset_TeedOff"), ("mastkin", "bazset_MastersofKin"))
        for reference, target in pairs:
            with self.subTest(reference=reference):
                config, dbs, launchers = fixture()
                mra = ("<misterromdescription><rbf>" + reference + "</rbf></misterromdescription>").encode()
                dbs["ongo"]["files"]["_Arcade/Example.mra"] = metadata(mra)
                launchers["_Arcade/Example.mra"] = mra, *adapter.verify_launcher(mra, metadata(mra))
                source = "_Arcade/cores/" + target + "_20261026.rbf"
                dbs["ongo"]["files"][source] = metadata(b"reviewed core", tangle=["upstream_core"])
                with self.assertRaisesRegex(adapter.BuildError, "Unresolved"):
                    adapter.build(config, dbs, {"ongo": launchers})
                config["collections"]["ongo"]["core_aliases"] = {reference.casefold(): target}
                result, report, payloads = adapter.build(config, dbs, {"ongo": launchers})
                alias = "_Isolated_Ongo/cores/" + reference + ".rbf"
                original = result["files"][adapter.arcade_destination(source, "_Isolated_Ongo")]
                for field in ("hash", "size", "url", "tags", "path"):
                    self.assertEqual(result["files"][alias][field], original[field])
                self.assertIn("upstream_core", result["files"][alias]["tangle"])
                self.assertIn("ongo_alias_" + reference.casefold(), result["files"][alias]["tangle"])
                self.assertTrue(adapter.core_matches(alias.rsplit("/", 1)[-1], reference))
                self.assertEqual(result["files"]["_Isolated_Ongo/Example.mra"]["hash"], metadata(mra)["hash"])
                self.assertEqual(report["core_aliases"][0]["source"], source)
                self.assertEqual(report["counts"]["core_aliases"], 1)
                self.assertFalse(payloads)

    def test_core_alias_retires_when_upstream_reference_or_filename_is_fixed(self):
        for fix in ("reference", "filename"):
            with self.subTest(fix=fix):
                config, dbs, launchers = fixture()
                config["collections"]["ongo"]["core_aliases"] = {"oldname": "Example"}
                mra = b"<misterromdescription><rbf>OldName</rbf></misterromdescription>"
                dbs["ongo"]["files"]["_Arcade/Example.mra"] = metadata(mra)
                launchers["_Arcade/Example.mra"] = mra, *adapter.verify_launcher(mra, metadata(mra))
                before, _, _ = adapter.build(config, dbs, {"ongo": launchers})
                self.assertIn("_Isolated_Ongo/cores/OldName.rbf", before["files"])
                if fix == "reference":
                    mra = mra.replace(b"OldName", b"Example")
                    dbs["ongo"]["files"]["_Arcade/Example.mra"] = metadata(mra)
                    launchers["_Arcade/Example.mra"] = mra, *adapter.verify_launcher(mra, metadata(mra))
                else:
                    dbs["ongo"]["files"]["_Arcade/cores/OldName_20261028.rbf"] = metadata(b"fixed")
                result, report, _ = adapter.build(config, dbs, {"ongo": launchers})
                self.assertNotIn("_Isolated_Ongo/cores/OldName.rbf", result["files"])
                self.assertEqual(report["core_aliases"], [])

    def test_core_alias_requires_exact_nonempty_upstream_target(self):
        for target in ("Missing", "Example2", "Empty"):
            with self.subTest(target=target):
                config, dbs, launchers = fixture()
                config["collections"]["ongo"]["core_aliases"] = {"oldname": target}
                data, xml, _ = launchers["_Arcade/Example.mra"]
                launchers["_Arcade/Example.mra"] = data, xml, "OldName"
                dbs["ongo"]["files"]["_Arcade/cores/Empty.rbf"] = metadata(b"")
                with self.assertRaisesRegex(adapter.BuildError, "alias target missing"):
                    adapter.build(config, dbs, {"ongo": launchers})

    def test_normal_public_dependency_takes_precedence_over_alias(self):
        config, dbs, launchers = fixture()
        config["collections"]["ongo"]["core_aliases"] = {"other": "Example"}
        data, xml, _ = launchers["_Arcade/Example.mra"]
        launchers["_Arcade/Example.mra"] = data, xml, "Other"
        dbs["official"]["files"]["_Arcade/cores/Other_20261028.rbf"] = metadata(b"public")
        result, report, _ = adapter.build(config, dbs, {"ongo": launchers})
        self.assertIn("_Isolated_Ongo/cores/Other_20261028.rbf", result["files"])
        self.assertNotIn("_Isolated_Ongo/cores/Other.rbf", result["files"])
        self.assertEqual(report["core_aliases"], [])

    def test_known_private_core_is_reported(self):
        config, dbs, launchers = fixture()
        data, xml, _ = launchers["_Arcade/Example.mra"]
        launchers["_Arcade/Example.mra"] = data, xml, "Private"
        _, report, _ = adapter.build(config, dbs, {"ongo": launchers})
        self.assertEqual(report["counts"]["manual_core_launchers"], 1)

    def test_restricted_dependency_tags_are_normalized(self):
        config, dbs, launchers = fixture()
        data, xml, _ = launchers["_Arcade/Example.mra"]
        launchers["_Arcade/Example.mra"] = data, xml, "Other"
        dbs["official"]["files"]["_Arcade/cores/Other.rbf"] = metadata(tags=["coinopcollectionbeta"])
        with self.assertRaisesRegex(adapter.BuildError, "restricted core"):
            adapter.build(config, dbs, {"ongo": launchers})

    def test_empty_core_excluded_and_not_a_dependency(self):
        config, dbs, launchers = fixture()
        dbs["ongo"]["files"]["_Arcade/cores/Empty_20260101.rbf"] = metadata(b"")
        result, report, _ = adapter.build(config, dbs, {"ongo": launchers})
        self.assertNotIn("_Isolated_Ongo/cores/Empty_20260101.rbf", result["files"])
        self.assertEqual(len(report["excluded_files"]), 1)

    def test_rom_collision_requires_identical_content(self):
        config, dbs, launchers = fixture()
        dbs["roms"]["files"]["|games/mame/example.zip"] = metadata(b"different")
        with self.assertRaisesRegex(adapter.BuildError, "ROM conflicts"):
            adapter.build(config, dbs, {"ongo": launchers})
        dbs["roms"]["files"]["|games/mame/example.zip"] = metadata()
        result, report, _ = adapter.build(config, dbs, {"ongo": launchers})
        self.assertNotIn("games/mame/example.zip", result["files"])
        self.assertEqual(report["shared_roms"], ["games/mame/example.zip"])

    def test_unused_ongo_rom_collisions(self):
        cases = (
            ("games/mame/wbml.zip",
             ("a5da561949f02ac1545212f8b4e0ab12", 1165828),
             ("e2835052c18effebf546fec85add7f30", 1222077)),
            ("games/mame/batsugun.zip",
             ("c2bef4241374eb936d9eddaa6b17ecc7", 5745525),
             ("759d120801d19d2ed8ce330f35a48493", 5745057)),
        )
        policy = json.loads((SOURCE.parents[1] / "adapter.json").read_text())["collections"]["ongo"]
        for path, (src_hash, src_size), (std_hash, std_size) in cases:
            with self.subTest(path=path):
                config, dbs, launchers = fixture()
                config["collections"]["ongo"]["unused_rom_conflicts"] = policy.get("unused_rom_conflicts", {})
                source = dbs["ongo"]["files"][path] = metadata(hash=src_hash, size=src_size)
                standard = dbs["roms"]["files"]["|" + path] = metadata(hash=std_hash, size=std_size)
                result, report, _ = adapter.build(config, dbs, {"ongo": launchers})
                self.assertNotIn(path, result["files"])
                self.assertNotIn(path, report["shared_roms"])
                self.assertIn(path, [row["path"] for row in report["excluded_files"]])

                for entry in (source, standard):
                    for key, changed in (("hash", "f" * 32), ("size", 1)):
                        with patch.dict(entry, {key: changed}), self.assertRaisesRegex(adapter.BuildError, "ROM conflicts"):
                            adapter.build(config, dbs, {"ongo": launchers})

                # A part override in the other collection must also stop the exclusion.
                config["collections"]["jlrh"] = {"directory": "_Isolated_jlrh", "source": "jlrh",
                                                   "minimum_launchers": 1, "minimum_cores": 1}
                alt = "_Arcade/_alternatives/_Example/Example.mra"
                archive_upper = path.rsplit("/", 1)[-1].upper().encode()
                data = (b"<misterromdescription><rbf>Example</rbf><rom zip='other.zip'>"
                        b"<part name='file' zip='alt.zip|/mame/" + archive_upper + b"'/></rom></misterromdescription>")
                dbs["jlrh"] = database({alt: metadata(data), "_Arcade/cores/Example.rbf": metadata()})
                with self.assertRaisesRegex(adapter.BuildError, "ROM conflicts"):
                    adapter.build(config, dbs, {"ongo": launchers, "jlrh": {alt: (data, ET.fromstring(data), "Example")}})

                del dbs["roms"]["files"]["|" + path]
                del config["collections"]["jlrh"]
                result, _, _ = adapter.build(config, dbs, {"ongo": launchers})
                self.assertEqual(result["files"][path]["hash"], source["hash"])

    @patch("time.sleep")
    def test_verify_publication_after_stale_ref(self, sleep):
        def result(sha):
            return {"object": {"sha": sha}}

        read = Mock(side_effect=[result("old"), result("new")])
        publisher.verify_publication(read, "old", "new")
        self.assertEqual(read.call_count, 2)
        self.assertTrue(all(c.args == ("git/ref/heads/db",) and not c.kwargs for c in read.call_args_list))
        for sha, expected_calls in (("other", 1), ("old", 4)):
            read = Mock(return_value=result(sha))
            with self.assertRaisesRegex(adapter.BuildError, "verification failed"):
                publisher.verify_publication(read, "old", "new")
            self.assertEqual(read.call_count, expected_calls)

    def test_case_insensitive_collision_rejected(self):
        config, dbs, launchers = fixture()
        dbs["ongo"]["files"]["_Arcade/example.mra"] = metadata()
        with self.assertRaisesRegex(adapter.BuildError, "Conflicting destination"):
            adapter.build(config, dbs, {"ongo": launchers})

    def test_mgl_rewrite_preserves_game_files(self):
        config, dbs, launchers = fixture()
        mgl = b'<mistergamedescription><rbf>_Arcade/cores/Example</rbf><setname>Battletoads</setname><file path="rom.bin"/></mistergamedescription>'
        dbs["ongo"]["files"]["_Arcade/Example.mgl"] = metadata(mgl)
        dbs["ongo"]["files"]["games/Battletoads/rom.bin"] = metadata()
        launchers["_Arcade/Example.mgl"] = mgl, ET.fromstring(mgl), "_Arcade/cores/Example"
        result, _, payloads = adapter.build(config, dbs, {"ongo": launchers})
        rewritten = next(iter(payloads.values()))
        self.assertIn(b"<rbf>_Isolated_Ongo/cores/Example</rbf>", rewritten)
        self.assertIn(b'path="rom.bin"', rewritten)
        self.assertEqual(result["files"]["_Isolated_Ongo/Example.mgl"]["hash"], hashlib.md5(rewritten).hexdigest())
        self.assertIn("games/Battletoads/rom.bin", result["files"])

    def test_launcher_tampering_and_xml_entities_rejected(self):
        with self.assertRaises(adapter.BuildError):
            adapter.verify_launcher(b"tampered", metadata(b"original"))
        xml = b'<!DOCTYPE x [<!ENTITY x "bad">]><x><rbf>Example</rbf></x>'
        with self.assertRaises(adapter.BuildError):
            adapter.verify_launcher(xml, metadata(xml))

    def test_destination_and_url_safety(self):
        for path in ("../bad", "/absolute", "_Ongo//empty", "_Ongo/../escape", "games\\bad", "_Ongo/trailing."):
            with self.assertRaises(adapter.BuildError):
                adapter.safe_path(path)
        for url in ("http://archive.org/file", "https://example.invalid/file", "https://archive.org/file?token=value"):
            with self.assertRaises(adapter.BuildError):
                adapter.public_url(url)

    def test_mass_deletion_guard_and_stable_timestamp(self):
        config, dbs, launchers = fixture()
        previous, _, _ = adapter.build(config, dbs, {"ongo": launchers})
        previous["timestamp"] = 1234567890
        unchanged, _, _ = adapter.build(config, dbs, {"ongo": launchers}, previous)
        self.assertEqual(unchanged["timestamp"], previous["timestamp"])
        del dbs["ongo"]["files"]["games/mame/example.zip"]
        with self.assertRaisesRegex(adapter.BuildError, "Large removal"):
            adapter.build(config, dbs, {"ongo": launchers}, previous)

    def test_two_collections_keep_their_own_cores_and_share_one_rom(self):
        config, dbs, launch = fixture()
        config["collections"]["jlrh"] = {"directory": "_Isolated_jlrh", "source": "jlrh",
                                          "minimum_launchers": 1, "minimum_cores": 1}
        core = "_Arcade/cores/Example_20260101.rbf"
        mra = "_Arcade/Example.mra"
        dbs["jlrh"] = database({mra: metadata(launch[mra][0]), core: metadata(b"another core", tangle=["Example"]),
                                "_Arcade/cores/.gitkeep": metadata(b""), "ROMS.md": metadata(),
                                "games/mame/other.zip": metadata()})
        launchers = {"ongo": launch, "jlrh": dict(launch)}
        result, report, _ = adapter.build(config, dbs, launchers)
        self.assertNotEqual(result["files"]["_Isolated_Ongo/cores/Example_20260101.rbf"]["hash"],
                            result["files"]["_Isolated_jlrh/cores/Example_20260101.rbf"]["hash"])
        self.assertEqual(result["files"]["_Isolated_jlrh/cores/Example_20260101.rbf"]["tangle"],
                         ["isolated_jlrh_Example"])
        self.assertEqual([p for p in result["files"] if p.startswith("games/")], ["games/mame/example.zip"])
        self.assertFalse(report["unlisted_roms"])
        self.assertEqual(report["collections"]["jlrh"]["counts"]["mras"], 1)
        dbs["jlrh"]["files"]["_Arcade/cores/.gitkeep"] = metadata(b"new format")
        with self.assertRaisesRegex(adapter.BuildError, "Unexpected arcade core layout"):
            adapter.build(config, dbs, launchers)
        del dbs["jlrh"]["files"]["_Arcade/cores/.gitkeep"]
        dbs["jlrh"]["files"]["_Arcade/cores/Other.rbf"] = dbs["jlrh"]["files"].pop(core)
        with self.assertRaisesRegex(adapter.BuildError, "Unresolved core"):
            adapter.build(config, dbs, launchers)
        config["collections"]["jlrh"]["directory"] = "_Isolated_ONGO"
        with self.assertRaisesRegex(adapter.BuildError, "duplicate"):
            adapter.build(config, dbs, launchers)

    def test_removing_small_collection_or_its_launchers_blocks_update(self):
        config, dbs, launch = fixture()
        result, _, _ = adapter.build(config, dbs, {"ongo": launch})
        old = deepcopy(result)
        old["files"].update({"games/mame/test%d.zip" % i: metadata() for i in range(100)})
        old["files"]["_Isolated_jlrh/Game.mra"] = metadata()
        old["files"].update({"_Isolated_jlrh/cores/Game%d.rbf" % i: metadata() for i in range(15)})
        for include_cores in (False, True):
            current = dict(old, files={p: s for p, s in old["files"].items()
                                       if not p.startswith("_Isolated_jlrh/") or include_cores and "/cores/" in p})
            with self.assertRaisesRegex(adapter.BuildError, "Large removal.*_Isolated_jlrh"):
                adapter.compare_previous(current, old, 0.2)

    def test_legacy_upgrade_requires_matching_data_and_source(self):
        config, dbs, launch = fixture()
        now, _, _ = adapter.build(config, dbs, {"ongo": launch})
        prior = dict(now, files={})
        for path, spec in now["files"].items():
            name = path.replace("_Isolated_Ongo/cores/", "_Ongo/cores/").replace("_Isolated_Ongo/", "_Ongo/_Arcade/")
            prior["files"][name] = dict(spec)
        path = "_Ongo/_Arcade/Example.mra"
        dest = "_Isolated_Ongo/Example.mra"
        source = "https://raw.githubusercontent.com/example/list/"
        prior["files"][path]["url"] = source + "a" * 40 + "/entry.mra"
        now["files"][dest]["url"] = source + "b" * 40 + "/entry.mra"
        adapter.compare_previous(now, prior, 0.1)
        for field, value in (("hash", "f" * 32), ("url", "https://archive.org/entry.mra")):
            wrong = deepcopy(now)
            wrong["files"][dest][field] = value
            with self.assertRaisesRegex(adapter.BuildError, "Migrated file"):
                adapter.compare_previous(wrong, prior, 0.1)
        absent = deepcopy(now)
        del absent["files"][dest]
        with self.assertRaisesRegex(adapter.BuildError, "migration partner"):
            adapter.compare_previous(absent, prior, 0.1)
        prior["files"]["_Isolated_jlrh/New.mra"] = metadata()
        with self.assertRaisesRegex(adapter.BuildError, "Mixed"):
            adapter.compare_previous(now, prior, 0.1)

    def test_only_battletoads_core_path_can_change_in_legacy_mgl(self):
        base = "https://raw.githubusercontent.com/example/arcade/db/"
        old_path = "_Ongo/_Arcade/Battletoads (srg320).mgl"
        new_path = "_Isolated_Ongo/Battletoads (srg320).mgl"
        before = b"<mistergamedescription><rbf>_Ongo/cores/Battletoads</rbf><file path='rom'/></mistergamedescription>"
        after = before.replace(b"_Ongo/cores", b"_Isolated_Ongo/cores")
        def catalog(path, data):
            payload = "launchers/" + adapter.sha256(data) + ".mgl"
            spec = metadata(data, url=base + payload)
            return {"db_id": "example/arcade", "db_url": base + "db.json.zip", "files": {path: spec}}, {payload: data}
        prior, _ = catalog(old_path, before)
        good, blobs = catalog(new_path, after)
        adapter.compare_previous(good, prior, 0.1, blobs)
        bad, blobs = catalog(new_path, after.replace(b"path='rom'", b"path='bad'"))
        with self.assertRaisesRegex(adapter.BuildError, "hash and size"):
            adapter.compare_previous(bad, prior, 0.1, blobs)

    def test_both_installers_and_fork_notice_use_the_same_database(self):
        import configparser
        config, dbs, launch = fixture()
        config["update_notice"] = "docs/Isolated Arcade/UPDATE.txt"
        db, report, blobs = adapter.build(config, dbs, {"ongo": launch})
        path = config["update_notice"]
        notice = db["files"][path]
        payload = notice["url"].removeprefix("https://raw.githubusercontent.com/example/arcade/db/")
        self.assertEqual(payload, "notices/" + adapter.sha256(blobs[payload]) + ".txt")
        self.assertEqual(notice["hash"], hashlib.md5(blobs[payload]).hexdigest())
        self.assertEqual(blobs[payload].decode(), (SOURCE.parents[1] / "UPDATE.txt").read_text(encoding="utf-8"))
        self.assertFalse(any(p.endswith(".ini") for p in db["files"]))
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder)
            adapter.write_output(out, db, report, blobs, None)
            ini = (out / "downloader_isolated.ini").read_bytes()
            self.assertEqual(ini, (out / "downloader_ongo_isolated.ini").read_bytes())
            parsed = configparser.ConfigParser()
            parsed.read_string(ini.decode())
            self.assertEqual(parsed.sections(), ["example/arcade"])
            self.assertEqual(parsed["example/arcade"]["db_url"], db["db_url"])
        with self.assertRaisesRegex(adapter.BuildError, "identity"):
            adapter.check_repository(config, "another/repository")
        config["update_notice"] = "downloader.ini"
        with self.assertRaisesRegex(adapter.BuildError, "notice"):
            adapter.build(config, dbs, {"ongo": launch})

    def test_output_zip_roundtrip_and_manifest_identity(self):
        config, dbs, launchers = fixture()
        manifest, report, payloads = adapter.build(config, dbs, {"ongo": launchers})
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder)
            adapter.write_output(output, manifest, report, payloads, None)
            self.assertEqual(adapter.read_database((output / "db.json.zip").read_bytes()), manifest)
            state = json.loads((output / ".build-state.json").read_text())
            for path, digest in state["files"].items():
                self.assertEqual(adapter.sha256((output / path).read_bytes()), digest)
        other = deepcopy(manifest)
        other["db_id"] = "wrong/identity"
        with self.assertRaisesRegex(adapter.BuildError, "identity"):
            adapter.compare_previous(manifest, other, 0.1)


if __name__ == "__main__":
    unittest.main()
