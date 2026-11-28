"""Regression checks for destination isolation, dependency lookup and safe updates."""
from copy import deepcopy
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
import xml.etree.ElementTree as ET

SOURCE = Path(__file__).resolve().parents[1] / "scripts" / "build_database.py"
SPEC = importlib.util.spec_from_file_location("adapter", SOURCE)
adapter = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(adapter)


def metadata(data=b"fixture", **extra):
    return {"hash": hashlib.md5(data).hexdigest(), "size": len(data), "tags": [1], **extra}


def database(files):
    return {"files": files, "tag_dictionary": {"arcade": 1},
            "base_files_url": "https://raw.githubusercontent.com/example/release/0123456789abcdef/"}


def fixture():
    config = {"db_id": "example/arcade", "repository": "example/arcade", "menu_root": "_Ongo",
              "minimum_launchers": 1, "minimum_ongo_cores": 1, "maximum_removal_fraction": 0.1,
              "game_directories": ["mame", "hbmame", "Battletoads", "kinst", "kinst2"],
              "dependency_priority": ["official"], "manual_cores": {"private": "Supply separately"}}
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
    config["deferred_launchers"] = json.loads((SOURCE.parents[1] / "adapter.json").read_text())["deferred_launchers"]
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
        result, report, payloads = adapter.build(config, dbs, launchers)
        self.assertEqual(set(result["files"]), {"_Ongo/_Arcade/Example.mra", "_Ongo/cores/Example_20260101.rbf", "games/mame/example.zip"})
        spec = result["files"]["_Ongo/cores/Example_20260101.rbf"]
        self.assertIn("/_Arcade/cores/Example_20260101.rbf", spec["url"])
        self.assertNotIn("/_Ongo/", spec["url"])
        self.assertEqual(result["files"]["games/mame/example.zip"]["path"], "pext")
        self.assertEqual(result["folders"]["_Ongo/cores"]["path"], "internal")
        self.assertFalse(payloads)

    def test_external_core_has_isolated_destination_and_stable_tangle(self):
        config, dbs, launchers = fixture()
        data, xml, _ = launchers["_Arcade/Example.mra"]
        launchers["_Arcade/Example.mra"] = data, xml, "Other"
        dbs["official"]["files"]["_Arcade/cores/Other.rbf"] = metadata()
        result, report, _ = adapter.build(config, dbs, launchers)
        spec = result["files"]["_Ongo/cores/Other.rbf"]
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
            adapter.build(config, dbs, launchers)

    def test_only_reviewed_compact_launchers_are_deferred_and_reported(self):
        config, dbs, launchers, paths = compact_fixture()
        self.assertEqual(config["deferred_launchers"], {p: "RaceDrivin_compact" for p in paths})
        result, report, _ = adapter.build(config, dbs, launchers)
        for path in paths:
            self.assertNotIn("_Ongo/" + path, result["files"])
        self.assertIn("_Ongo/_Arcade/Example.mra", result["files"])
        self.assertIn("_Ongo/cores/RaceDrivin_cockpit_20261027.rbf", result["files"])
        self.assertEqual(report["counts"]["deferred_launchers"], 2)
        self.assertEqual(report["counts"]["mras"], 1)
        self.assertEqual(report["deferred_launchers"], [
            {"path": path, "destination": "_Ongo/" + path, "reference": "RaceDrivin_compact",
             "reason": "Required core absent from configured catalogs"} for path in paths])

    def test_deferred_launchers_return_when_a_matching_core_is_available(self):
        for source in ("ongo", "official"):
            with self.subTest(source=source):
                config, dbs, launchers, paths = compact_fixture()
                before, _, _ = adapter.build(config, dbs, launchers)
                core = "_Arcade/cores/RaceDrivin_compact_20261128.rbf"
                dbs[source]["files"][core] = metadata(b"compact")
                result, report, _ = adapter.build(config, dbs, launchers, before)
                self.assertIn("_Ongo/cores/RaceDrivin_compact_20261128.rbf", result["files"])
                self.assertEqual(report["deferred_launchers"], [])
                for path in paths:
                    spec = result["files"]["_Ongo/" + path]
                    self.assertEqual(spec["hash"], dbs["ongo"]["files"][path]["hash"])
                    self.assertEqual(spec["url"], adapter.source_url(dbs["ongo"], path, dbs["ongo"]["files"][path]))

    def test_deferred_launchers_return_when_upstream_reference_is_corrected(self):
        config, dbs, launchers, paths = compact_fixture()
        mra = b"<misterromdescription><rbf>Example</rbf></misterromdescription>"
        for path in paths:
            dbs["ongo"]["files"][path] = metadata(mra)
            launchers[path] = mra, *adapter.verify_launcher(mra, metadata(mra))
        result, report, _ = adapter.build(config, dbs, launchers)
        self.assertEqual(report["deferred_launchers"], [])
        for path in paths:
            self.assertIn("_Ongo/" + path, result["files"])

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
                    adapter.build(config, dbs, launchers)

    def test_deferral_requires_a_nonempty_matching_core_to_end(self):
        for filename, data in (("RaceDrivin_compact_20261128.rbf", b""),
                               ("RaceDrivin_compact2_20261128.rbf", b"different core")):
            with self.subTest(filename=filename):
                config, dbs, launchers, paths = compact_fixture()
                dbs["ongo"]["files"]["_Arcade/cores/" + filename] = metadata(data)
                _, report, _ = adapter.build(config, dbs, launchers)
                self.assertEqual(report["counts"]["deferred_launchers"], 2)

    def test_deferral_preserves_restricted_core_and_removal_guards(self):
        config, dbs, launchers, paths = compact_fixture()
        core = "_Arcade/cores/RaceDrivin_compact_20261128.rbf"
        dbs["official"]["files"][core] = metadata(b"restricted", tags=["coinopcollectionbeta"])
        with self.assertRaisesRegex(adapter.BuildError, "restricted core"):
            adapter.build(config, dbs, launchers)
        dbs["official"]["files"][core] = metadata(b"public")
        before, _, _ = adapter.build(config, dbs, launchers)
        del dbs["official"]["files"][core]
        with self.assertRaisesRegex(adapter.BuildError, "Large removal"):
            adapter.build(config, dbs, launchers, before)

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
                    adapter.build(config, dbs, launchers)
                config["core_aliases"] = {reference.casefold(): target}
                result, report, payloads = adapter.build(config, dbs, launchers)
                alias = "_Ongo/cores/" + reference + ".rbf"
                original = result["files"][adapter.arcade_destination(source, "_Ongo")]
                for field in ("hash", "size", "url", "tags", "path"):
                    self.assertEqual(result["files"][alias][field], original[field])
                self.assertIn("upstream_core", result["files"][alias]["tangle"])
                self.assertIn("ongo_alias_" + reference.casefold(), result["files"][alias]["tangle"])
                self.assertTrue(adapter.core_matches(alias.rsplit("/", 1)[-1], reference))
                self.assertEqual(result["files"]["_Ongo/_Arcade/Example.mra"]["hash"], metadata(mra)["hash"])
                self.assertEqual(report["core_aliases"][0]["source"], source)
                self.assertEqual(report["counts"]["core_aliases"], 1)
                self.assertFalse(payloads)

    def test_core_alias_retires_when_upstream_reference_or_filename_is_fixed(self):
        for fix in ("reference", "filename"):
            with self.subTest(fix=fix):
                config, dbs, launchers = fixture()
                config["core_aliases"] = {"oldname": "Example"}
                mra = b"<misterromdescription><rbf>OldName</rbf></misterromdescription>"
                dbs["ongo"]["files"]["_Arcade/Example.mra"] = metadata(mra)
                launchers["_Arcade/Example.mra"] = mra, *adapter.verify_launcher(mra, metadata(mra))
                before, _, _ = adapter.build(config, dbs, launchers)
                self.assertIn("_Ongo/cores/OldName.rbf", before["files"])
                if fix == "reference":
                    mra = mra.replace(b"OldName", b"Example")
                    dbs["ongo"]["files"]["_Arcade/Example.mra"] = metadata(mra)
                    launchers["_Arcade/Example.mra"] = mra, *adapter.verify_launcher(mra, metadata(mra))
                else:
                    dbs["ongo"]["files"]["_Arcade/cores/OldName_20261028.rbf"] = metadata(b"fixed")
                result, report, _ = adapter.build(config, dbs, launchers)
                self.assertNotIn("_Ongo/cores/OldName.rbf", result["files"])
                self.assertEqual(report["core_aliases"], [])

    def test_core_alias_requires_exact_nonempty_upstream_target(self):
        for target in ("Missing", "Example2", "Empty"):
            with self.subTest(target=target):
                config, dbs, launchers = fixture()
                config["core_aliases"] = {"oldname": target}
                data, xml, _ = launchers["_Arcade/Example.mra"]
                launchers["_Arcade/Example.mra"] = data, xml, "OldName"
                dbs["ongo"]["files"]["_Arcade/cores/Empty.rbf"] = metadata(b"")
                with self.assertRaisesRegex(adapter.BuildError, "alias target missing"):
                    adapter.build(config, dbs, launchers)

    def test_normal_public_dependency_takes_precedence_over_alias(self):
        config, dbs, launchers = fixture()
        config["core_aliases"] = {"other": "Example"}
        data, xml, _ = launchers["_Arcade/Example.mra"]
        launchers["_Arcade/Example.mra"] = data, xml, "Other"
        dbs["official"]["files"]["_Arcade/cores/Other_20261028.rbf"] = metadata(b"public")
        result, report, _ = adapter.build(config, dbs, launchers)
        self.assertIn("_Ongo/cores/Other_20261028.rbf", result["files"])
        self.assertNotIn("_Ongo/cores/Other.rbf", result["files"])
        self.assertEqual(report["core_aliases"], [])

    def test_known_private_core_is_reported(self):
        config, dbs, launchers = fixture()
        data, xml, _ = launchers["_Arcade/Example.mra"]
        launchers["_Arcade/Example.mra"] = data, xml, "Private"
        _, report, _ = adapter.build(config, dbs, launchers)
        self.assertEqual(report["counts"]["manual_core_launchers"], 1)

    def test_restricted_dependency_tags_are_normalized(self):
        config, dbs, launchers = fixture()
        data, xml, _ = launchers["_Arcade/Example.mra"]
        launchers["_Arcade/Example.mra"] = data, xml, "Other"
        dbs["official"]["files"]["_Arcade/cores/Other.rbf"] = metadata(tags=["coinopcollectionbeta"])
        with self.assertRaisesRegex(adapter.BuildError, "restricted core"):
            adapter.build(config, dbs, launchers)

    def test_empty_core_excluded_and_not_a_dependency(self):
        config, dbs, launchers = fixture()
        dbs["ongo"]["files"]["_Arcade/cores/Empty_20260101.rbf"] = metadata(b"")
        result, report, _ = adapter.build(config, dbs, launchers)
        self.assertNotIn("_Ongo/cores/Empty_20260101.rbf", result["files"])
        self.assertEqual(len(report["excluded_files"]), 1)

    def test_rom_collision_requires_identical_content(self):
        config, dbs, launchers = fixture()
        dbs["roms"]["files"]["|games/mame/example.zip"] = metadata(b"different")
        with self.assertRaisesRegex(adapter.BuildError, "ROM conflicts"):
            adapter.build(config, dbs, launchers)
        dbs["roms"]["files"]["|games/mame/example.zip"] = metadata()
        result, report, _ = adapter.build(config, dbs, launchers)
        self.assertNotIn("games/mame/example.zip", result["files"])
        self.assertEqual(report["shared_roms"], ["games/mame/example.zip"])

    def test_case_insensitive_collision_rejected(self):
        config, dbs, launchers = fixture()
        dbs["ongo"]["files"]["_Arcade/example.mra"] = metadata()
        with self.assertRaisesRegex(adapter.BuildError, "Conflicting destination"):
            adapter.build(config, dbs, launchers)

    def test_mgl_rewrite_preserves_game_files(self):
        config, dbs, launchers = fixture()
        mgl = b'<mistergamedescription><rbf>_Arcade/cores/Example</rbf><setname>Battletoads</setname><file path="rom.bin"/></mistergamedescription>'
        dbs["ongo"]["files"]["_Arcade/Example.mgl"] = metadata(mgl)
        dbs["ongo"]["files"]["games/Battletoads/rom.bin"] = metadata()
        launchers["_Arcade/Example.mgl"] = mgl, ET.fromstring(mgl), "_Arcade/cores/Example"
        result, _, payloads = adapter.build(config, dbs, launchers)
        rewritten = next(iter(payloads.values()))
        self.assertIn(b"<rbf>_Ongo/cores/Example</rbf>", rewritten)
        self.assertIn(b'path="rom.bin"', rewritten)
        self.assertEqual(result["files"]["_Ongo/_Arcade/Example.mgl"]["hash"], hashlib.md5(rewritten).hexdigest())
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
        previous, _, _ = adapter.build(config, dbs, launchers)
        previous["timestamp"] = 1234567890
        unchanged, _, _ = adapter.build(config, dbs, launchers, previous)
        self.assertEqual(unchanged["timestamp"], previous["timestamp"])
        del dbs["ongo"]["files"]["games/mame/example.zip"]
        with self.assertRaisesRegex(adapter.BuildError, "Large removal"):
            adapter.build(config, dbs, launchers, previous)

    def test_output_zip_roundtrip_and_manifest_identity(self):
        config, dbs, launchers = fixture()
        manifest, report, payloads = adapter.build(config, dbs, launchers)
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
