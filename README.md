# Isolated Ongo and jlrh arcade collections for MiSTer

## **UPDATE**

Open `_Isolated_Ongo` or `_Isolated_jlrh` in the MiSTer menu. Each folder has its own game launchers, `_alternatives/` and `cores/`. The two collections share compatible ROM ZIPs in `games/mame/`. For example, each has its own *Sauro* core and both use the same `sauro.zip`.

**Already using Ongo Isolated?** Run **Scripts > Update All** as usual. Your existing `downloader_ongo_isolated.ini` automatically receives both collections through the same database. You can keep that filename or rename your existing copy to `downloader_isolated.ini` to preserve your settings. Keep just one entry for this database.

| Old location | New location |
| --- | --- |
| `_Ongo/_Arcade/` | `_Isolated_Ongo/` |
| `_Ongo/cores/` | `_Isolated_Ongo/cores/` |
| jlrh games and cores | `_Isolated_jlrh/` and `_Isolated_jlrh/cores/` |

Downloader installs its tracked files at their new paths and removes its old tracked entries. The first update may download them again. Copy any personal files you want to keep before cleaning up the old folder. If you installed a CV1000 core yourself, copy its RBF into `_Isolated_Ongo/cores/`. Re-select favorites that point to an old path.

To read the [update notice](https://github.com/Videodr0me/MiSTer_Ongo_Isolated/blob/main/UPDATE.txt) on your MiSTer, open **Help > Isolated Arcade > UPDATE.txt** from the main system menu. The on-screen text viewer uses `fb_terminal=1`. You can also open `docs/Isolated Arcade/UPDATE.txt` directly from the card.

If you find this isolated downloader useful, please support my work on [Buy Me a Coffee](https://buymeacoffee.com/Videodr0me).

## Install

1. Copy [downloader_isolated.ini](https://raw.githubusercontent.com/Videodr0me/MiSTer_Ongo_Isolated/db/downloader_isolated.ini) to the root of the MiSTer SD card, alongside `downloader.ini`.
2. Keep the normal MiSTer distributions and **Arcade ROMs Database** enabled. If you enabled Ongo's or jlrh's standalone database, disable its entry to avoid a second set of launchers in the regular arcade menu. Review the standalone installation's files before choosing to uninstall it.
3. Run **Scripts > Update All**, then open either collection.

The adapter puts Ongo's HBMAME archives in `games/hbmame/`, Battletoads data in `games/Battletoads/` and Killer Instinct disk images in `games/kinst/` and `games/kinst2/`. Game data follows your regular SD/USB preference. The standard Arcade Organizer handles the normal `_Arcade` tree. jlrh's [ROM list](https://github.com/jlrh/jlrh-misterfpga-db/blob/main/ROMS.md) gives the archive and version each game needs.

## Games that need extra attention

- **CV1000** needs Raki's separately obtained `ikacore_CV1k` RBF in `_Isolated_Ongo/cores/`.
- **Race Drivin' Compact** has two launchers waiting for `RaceDrivin_compact`. They return automatically when Ongo or an approved dependency source provides a matching core.
- If a game asks for a missing archive, check its launcher's ROM requirements. The [catalog report](https://github.com/Videodr0me/MiSTer_Ongo_Isolated/blob/db/report.json) lists known missing archive references, manual cores and deferred games.

The adapter checks its sources hourly. Update All uses the latest successfully published catalog. Core and ROM downloads come from their original sources. The adapter verifies launcher hashes, XML and core dependencies before publishing. Ongo can use public dependency cores from the standard distribution, JTCORES and Coin-Op Collection. Both collections retain the upstream MRA bytes and RBFs. The generated Battletoads MGL points to its isolated core. See [Ongo's migration notes](https://github.com/OngoGablogian/MiSTer_Ongo#important-info) for the optional exhaustive file-checking setting.

## Fork this adapter and add another collection

1. Fork the repository on GitHub with **Copy the default branch only** selected. Clone your fork. In `adapter.json`, set `repository` and `db_id` to your fork's `OWNER/REPO`.

2. Add the source manifest and collection settings to the existing `sources` and `collections` objects. Give your list its own top-level folder and choose minimum counts that fit its catalog. Use the upstream manifest's own ID and URL in this example.

   ```json
   {
     "sources": {
       "mylist": {
         "id": "UPSTREAM/ARCADE-LIST",
         "url": "https://raw.githubusercontent.com/UPSTREAM/ARCADE-LIST/db/db.json.zip"
       }
     },
     "collections": {
       "mylist": {
         "source": "mylist",
         "directory": "_Isolated_MyList",
         "minimum_launchers": 10,
         "minimum_cores": 2
       }
     }
   }
   ```

3. Keep the list scoped to arcade launchers and cores. Configure any additional shared game directories or public dependency sources explicitly. Preserve upstream credits and licenses. Update the README links and `UPDATE.txt` for your fork. To omit the on-device notice, remove `update_notice` from the configuration.

4. For a new fork with no published catalog, run the tests and build the first catalog in an empty directory outside your checkout. Use Python 3.10 or later.

   ```sh
   python -B -m unittest discover -s tests -v
   python -B scripts/build_database.py --output ../first-db --cache ../launcher-cache --bootstrap
   ```

5. Review `report.json`, the INI and generated payload URLs. They should identify your fork. In `../first-db`, run `git init -b db`. Stage `db.json.zip`, `report.json`, `README.md`, `LICENSE.upstream`, both INIs, and any `launchers/` and `notices/` folders. Keep `.build-state.json` local. Commit the reviewed output and push `db:refs/heads/db` to your fork.

6. Enable GitHub Actions and run **Update arcade database** with permission to write to your fork's `db` branch. Install `downloader_isolated.ini` from that branch after the workflow succeeds. If you switch an existing installation to your fork, replace its old database entry so only the fork manages these folders. For subsequent local builds use `--previous-url` with your fork's published catalog.

[GitHub's guide to forks](https://docs.github.com/en/pull-requests/how-tos/work-with-forks/fork-a-repo) and [workflow controls](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/disable-and-enable-workflows).

## Credits

OngoGablogian curates the [Ongo collection](https://github.com/OngoGablogian/MiSTer_Ongo). jlrh publishes the [jlrh arcade ports](https://github.com/jlrh/jlrh-misterfpga-db). The original authors retain their credits and licenses. The adapter code uses the MIT license. The generated catalog includes the [upstream notice for the adapted launcher](https://github.com/Videodr0me/MiSTer_Ongo_Isolated/blob/main/LICENSE.upstream).
