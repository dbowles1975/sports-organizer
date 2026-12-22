import io
import tempfile
import time
import unittest
from contextlib import closing
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch
from xml.etree import ElementTree as ET

from PIL import Image

from nfl_metadata import Plex, SeasonGameDetails, background_for, chiefs_game_details, chiefs_preseason_details, poster_for
from organizer import Config, Organizer, handler_for, nfl_preview, organized_nfl_key, playoff_artwork_label, wikipedia_backfill_game
from dashboard_auth import DashboardAuth, password_digest
from test_organizer import game


class MetadataTests(unittest.TestCase):
    def test_historical_championship_and_preseason_artwork_labels(self):
        for title, label in (
            ("1969 - AFL Championship - Chiefs at Raiders", "AFL Championship"),
            ("2018 - Preseason - Week 03 - Chiefs at Bears", "Preseason"),
            ("2018 - Week 03 - Pre-Season - Chiefs at Bears", "Preseason"),
            ("2018 - Week 03 - Chiefs at Bears", None),
        ):
            with self.subTest(title=title):
                self.assertEqual(playoff_artwork_label(title), label)

    def test_unified_library_preserves_independent_artwork_and_metadata_actions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = Config(root / "data", {"nfl": (root, root)}, "x" * 24, dry_run=False,
                            game_thumbs_url="http://game-thumbs")
            with closing(Organizer(config)) as service:
                service.plex = Plex("http://plex:32400", "secret", "23")
                title = "2021 - AFC Championship - Bengals at Chiefs"
                video = ET.fromstring(f'<Video ratingKey="5" librarySectionID="23" title="{title}"><Media>'
                                      f'<Part file="/nfl/{title}.mkv"/></Media></Video>')
                service.plex.videos_page = Mock(return_value=([video], 1))
                service.plex.game_details = Mock(return_value=video)
                service.plex.upload_poster = Mock()
                service.plex.upload_background = Mock()
                service.plex.apply_game_changes = Mock()
                service.schedule_rows = Mock(return_value=[dict(
                    game(day="2022-01-30", season="2021", kind="CON", away="CIN", home="KC"),
                    home_qb_name="Patrick Mahomes")])
                service.schedule_rows.return_value.append(
                    game(day="2022-01-23", season="2021", kind="DIV", away="BUF", home="KC"))
                items = service.backfill_library_items()
                self.assertEqual(items[0]["status"], "Pending backfill")
                self.assertEqual([item["id"] for item in items if "Bengals" in item["title"]], ["5"])
                missing = next(item for item in items if "Bills" in item["title"])
                self.assertEqual((missing["status"], missing["id"], missing["date"]),
                                 ("Missing", None, "2022-01-23"))
                self.assertEqual(service.library_summary(), {"in_library": 1, "missing": 3, "unmatched": 0})
                unorganized = ET.Element("Video", ratingKey="6", title="Playoffs: Bills at Chiefs",
                                         originallyAvailableAt="2022-01-23")
                ET.SubElement(ET.SubElement(unorganized, "Media"), "Part", file="/nfl/Broadcast.mkv")
                highlights = ET.Element("Video", ratingKey="7", title="Chiefs Highlights")
                ET.SubElement(ET.SubElement(highlights, "Media"), "Part", file="/nfl/Clip.mkv")
                service.plex.videos_page.return_value = ([video, unorganized, highlights], 3)
                self.assertEqual(service.library_summary(), {"in_library": 2, "missing": 2, "unmatched": 0})
                service.plex.videos_page.return_value = ([video], 1)
                with patch("organizer.poster_for") as poster, patch("organizer.background_for") as background:
                    art = service.backfill_preview(0, library_item="5", artwork_only=True)["items"][0]
                    self.assertEqual(art["changes"], {})
                    service.backfill_apply("5", art["signature"], artwork_only=True)
                    self.assertEqual(poster.call_args.kwargs["label"], "AFC Championship")
                    self.assertEqual(background.call_args.kwargs["label"], "AFC Championship")
                self.assertEqual(service.backfill_library_items()[0]["status"], "Artwork updated")
                service.plex.apply_game_changes.assert_not_called()
                with patch("organizer.chiefs_game_details", return_value={}):
                    meta = service.backfill_preview(0, library_item="5", metadata_only=True)["items"][0]
                    self.assertIsNone(meta["poster"])
                    self.assertIsNone(meta["background"])
                    service.backfill_apply("5", meta["signature"], metadata_only=True)
                self.assertEqual(service.backfill_library_items()[0]["status"], "Completed")
                self.assertTrue(service.backfill_preview(0, library_item="5", artwork_only=True)["items"][0]["redo"])
                service.plex.upload_poster.assert_called_once()
                service.plex.upload_background.assert_called_once()
                service.plex.apply_game_changes.assert_called_once()

    def test_artwork_uses_unmatched_plex_title_without_loading_schedule(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = Config(root / "data", {"nfl": (root, root)}, "x" * 24,
                            dry_run=False, game_thumbs_url="http://game-thumbs")
            with closing(Organizer(config)) as service:
                service.plex = Plex("http://plex:32400", "secret", "23")
                video = ET.fromstring(
                    '<Video ratingKey="5" librarySectionID="23" title="Preseason: Redskins vs. Chiefs"><Media>'
                    '<Part file="/nfl/Old Games/game.mkv"/></Media></Video>')
                service.plex.game_details = Mock(return_value=video)
                service.plex.upload_poster = Mock()
                service.plex.upload_background = Mock()
                service.plex.apply_game_changes = Mock()
                service.schedule_rows = Mock(side_effect=AssertionError("Artwork should not load the schedule"))
                with patch("organizer.poster_for") as poster, patch("organizer.background_for"):
                    item = service.backfill_preview(0, library_item="5", artwork_only=True)["items"][0]
                    self.assertEqual(item["changes"], {})
                    result = service.backfill_apply("5", item["signature"], artwork_only=True)
                    self.assertEqual(result["uploaded"], ["poster", "background"])
                    self.assertEqual(poster.call_args.args[2:], ("Commanders", "Chiefs"))
                service.plex.apply_game_changes.assert_not_called()

    def test_historical_super_bowl_artwork_without_schedule_match(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = Config(root / "data", {"nfl": (root, root)}, "x" * 24,
                            dry_run=False, game_thumbs_url="http://game-thumbs")
            with closing(Organizer(config)) as service:
                service.plex = Plex("http://plex:32400", "secret", "23")
                service.plex.upload_poster = Mock()
                service.plex.upload_background = Mock()
                service.schedule_rows = Mock(side_effect=AssertionError("Artwork should not load the schedule"))
                for index, (title, opponent, label, date) in enumerate((
                    ("Super Bowl I (1967)", "Packers", "Super Bowl 1", "1967-01-15"),
                    ("Super Bowl IV", "Vikings", "Super Bowl 4", "1970-01-11"),
                    ("1966 - Super Bowl I - Chiefs & Packers", "Packers", "Super Bowl 1", "1967-01-15"),
                    ("1969 - Super Bowl IV - Chiefs & Vikings", "Vikings", "Super Bowl 4", "1970-01-11"),
                    ("1969 - Vikings and Chiefs - Super Bowl IV", "Vikings", "Super Bowl 4", "1970-01-11"),
                    ("1969 - Vikings and Chiefs - Super Bowl IV", "Vikings", "Super Bowl 4", "1970-01-11"),
                ), start=1):
                    key = str(index)
                    video = ET.Element("Video", ratingKey=key, librarySectionID="23", title=title)
                    ET.SubElement(ET.SubElement(video, "Media"), "Part", file=f"/nfl/{index}/{title}.mkv")
                    service.plex.game_details = Mock(return_value=video)
                    with patch("organizer.poster_for") as poster, patch("organizer.background_for"):
                        item = service.backfill_preview(0, library_item=key, artwork_only=True)["items"][0]
                        self.assertEqual(item["date"], date)
                        service.backfill_apply(key, item["signature"], artwork_only=True)
                        self.assertEqual(service.plex.upload_poster.call_args.args[0], key)
                        self.assertEqual(poster.call_args.args[2:], ("Chiefs", opponent))
                        self.assertEqual(poster.call_args.kwargs["label"], label)

    def test_backfill_accepts_existing_buccaneers_misspelling(self):
        self.assertEqual(organized_nfl_key("2012 - Week 06 - Chiefs at Bucaneers"),
                         ("2012", "week 6", "KC", "TB"))

    def test_manual_match_is_signed_and_saved_for_later_redo(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with closing(Organizer(Config(root / "data", {"nfl": (root, root)}, "x" * 24, dry_run=False))) as service:
                service.plex = Plex("http://plex:32400", "secret", "23")
                video = ET.fromstring('<Video ratingKey="9" librarySectionID="23" title="Mystery game"><Media>'
                                      '<Part file="/nfl/Unknown clip.mkv"/></Media></Video>')
                service.plex.videos_page = Mock(return_value=([video], 1))
                service.plex.game_details = Mock(return_value=video)
                service.plex.apply_game_changes = Mock()
                service.schedule_rows = Mock(return_value=[dict(game(week="9"), away_team="WAS",
                                                                home_qb_name="Patrick Mahomes")])
                with patch("organizer.chiefs_game_details", return_value={}):
                    review = service.backfill_preview(0, query="unknown clip")["items"][0]
                    self.assertEqual((review["id"], review["status"]), ("9", "Pending review"))
                    match = service.search_schedule_matches("Redskins Chiefs")[0]["id"]
                    self.assertEqual(service.search_schedule_matches("Commanders Chiefs")[0]["id"], match)
                    item = service.backfill_preview(0, manual_item="9", manual_match=match,
                                                    replace_existing=True)["items"][0]
                    self.assertEqual(item["changes"]["editionTitle.value"], "Week 09 - Commanders at Chiefs")
                    for name, value in item["changes"].items():
                        if name.endswith(".value"):
                            video.set(name.removesuffix(".value"), value)
                        elif name.startswith("collection["):
                            ET.SubElement(video, "Collection", tag=value)
                    item = service.backfill_preview(0, manual_item="9", manual_match=match,
                                                    replace_existing=True, metadata_only=True)["items"][0]
                    self.assertEqual(item["changes"], {})
                    self.assertTrue(item["signature"])
                    service.backfill_apply("9", item["signature"], manual_match=match,
                                           replace_existing=True, metadata_only=True)
                    item = service.backfill_preview(0, redo_item="9", replace_existing=True)["items"][0]
                    self.assertEqual(item["status"], "Up to date")
                    video.attrib.pop("editionTitle")
                    item = service.backfill_preview(0, manual_item="9", manual_match=match)["items"][0]
                    self.assertTrue(item["signature"])
                    self.assertTrue(service.backfill_preview(0, redo_item="9")["items"][0]["signature"])

    def test_highlights_and_team_collection_use_team_logos(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = Config(root / "data", {"nfl": (root, root)}, "x" * 24,
                            dry_run=False, game_thumbs_url="http://game-thumbs")
            with closing(Organizer(config)) as service:
                service.plex = Plex("http://plex:32400", "secret", "23")
                video = ET.fromstring('<Video ratingKey="9" librarySectionID="23" title="Season Highlights"><Media>'
                                      '<Part file="/nfl/Season Highlights.mkv"/></Media></Video>')
                service.plex.videos_page = Mock(return_value=([video], 1))
                service.plex.game_details = Mock(return_value=video)
                service.plex.upload_poster = Mock()
                service.plex.apply_game_changes = Mock()
                service.plex.collections = Mock(return_value=[
                    ET.fromstring('<Directory ratingKey="10" title="Falcons"/>'),
                    ET.fromstring('<Directory ratingKey="11" title="Patrick Mahomes"/>'),
                    ET.fromstring('<Directory ratingKey="12" title="Other collection"/>'),
                    ET.fromstring('<Directory ratingKey="13" title="AFC Wildcard Game"/>'),
                    ET.fromstring('<Directory ratingKey="14" title="AFC Divisional"/>'),
                    ET.fromstring('<Directory ratingKey="15" title="AFC Championship"/>'),
                    ET.fromstring('<Directory ratingKey="16" title="Super Bowl"/>'),
                ])
                service.schedule_rows = Mock(return_value=[dict(game(), home_qb_name="Patrick Mahomes")])
                logo_data = BytesIO()
                Image.new("RGBA", (100, 50), "red").save(logo_data, format="PNG")
                posters = {}
                def capture_poster(key, path):
                    with Image.open(path) as image:
                        posters[key] = image.copy()
                service.plex.upload_poster.side_effect = capture_poster
                backgrounds = {}

                def capture_background(key, path):
                    with Image.open(path) as image:
                        backgrounds[key] = image.copy()

                service.plex.upload_background = Mock(side_effect=capture_background)
                with patch("organizer.fetch_team_logo", return_value=(logo_data.getvalue(), ".png")) as logo:
                    item = service.backfill_preview(0)["items"][0]
                    self.assertIn("Chiefs logo", item["poster"])
                    self.assertEqual(item["changes"], {})
                    self.assertIsNone(item["background"])
                    service.backfill_apply("9", item["signature"])
                    collections = service.team_collections()
                    self.assertEqual([item["title"] for item in collections],
                                     ["AFC Championship", "AFC Divisional", "AFC Wildcard Game", "Falcons",
                                      "Patrick Mahomes", "Super Bowl"])
                    self.assertEqual([item["label"] for item in collections if "label" in item],
                                     ["AFC Championship", "AFC Divisional", "AFC Wild Card", "Super Bowl"])
                    service.set_collection_logo("10")
                    service.set_collection_logo("11")
                    self.assertEqual(service.set_collection_logo("13", background=True)["uploaded"],
                                     ["poster", "background"])
                    self.assertEqual(service.set_collection_logo("10", poster=False, background=True)["uploaded"],
                                     ["background"])
                    self.assertEqual([call.args[1] for call in logo.call_args_list],
                                     ["Chiefs", "Falcons", "Chiefs", "Chiefs", "Falcons"])
                    self.assertEqual(backgrounds["13"].size, (1600, 900))
                    self.assertEqual(backgrounds["10"].size, (1600, 900))
                    self.assertNotEqual(backgrounds["13"].getpixel((800, 845)), backgrounds["10"].getpixel((800, 845)))
                    self.assertNotEqual(posters["13"].getpixel((300, 845)), posters["11"].getpixel((300, 845)))
                service.plex.apply_game_changes.assert_not_called()
                self.assertEqual([call.args[0] for call in service.plex.upload_poster.call_args_list], ["9", "10", "11", "13"])
                for key in ("10", "11"):
                    poster = posters[key]
                    self.assertEqual(poster.size, (600, 900))
                    self.assertEqual(poster.getpixel((59, 450)), poster.getpixel((540, 450)))
                    self.assertEqual(poster.crop((60, 330, 540, 570)).getextrema(), ((255, 255), (0, 0), (0, 0)))

    def test_super_bowl_matches_edition_suffix_roman_number_and_reversed_teams(self):
        expected = organized_nfl_key("2019 - Super Bowl 54 - 49ers at Chiefs")
        self.assertIsNotNone(expected)
        self.assertEqual(organized_nfl_key("2020 - Super Bowl LIV - Chiefs vs. 49ers {edition-International}"),
                         expected)
        self.assertEqual(organized_nfl_key("2019 - Superbowl 54 - 49ers at Chiefs {edition-US}"), expected)
        self.assertIsNone(organized_nfl_key("2019 - Week 01 - Chiefs vs. 49ers"))

    def test_legacy_rename_stays_stopped_and_can_clear_unchanged_video(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old = root / "Chiefs at Panthers .mkv"
            new = root / "Chiefs at Panthers.mkv"
            old.write_bytes(b"video")
            with closing(Organizer(Config(root / "data", {"nfl": (root, root)}, "x" * 24, dry_run=False))) as service:
                service.plex = Mock()
                service.db.execute("""INSERT INTO backfill_renames
                    (library,item,source,destination,title,fingerprint,replace_existing,phase)
                    VALUES(?,?,?,?,?,?,0,'rename')""",
                    (service.backfill_library(), "319789", f"/nfl/CHIEFS/{old.name}",
                     f"/nfl/CHIEFS/{new.name}", "Chiefs at Panthers", service.fingerprint(old)))
                service.db.commit()
                service.run_once()
                self.assertEqual(service.backfill_rename_status()[0]["phase"], "rename")
                self.assertFalse(new.exists())
                service.plex.scan_folder.assert_not_called()
                with self.assertRaisesRegex(ValueError, "no longer renames"):
                    service.backfill_preview(0, rename_files=True)
                old.rename(new)
                with self.assertRaisesRegex(ValueError, "may have moved"):
                    service.cancel_backfill_rename("319789")
                new.rename(old)
                self.assertEqual(service.cancel_backfill_rename("319789")["status"], "rename cleared")
                self.assertEqual(service.backfill_rename_status(), [])
                self.assertEqual(old.read_bytes(), b"video")

    def test_completed_can_sort_by_game_date_and_replace_only_artwork(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = Config(root / "data", {"nfl": (root, root)}, "x" * 24, dry_run=False,
                            game_thumbs_url="http://game-thumbs")
            with closing(Organizer(config)) as service:
                service.plex = Plex("http://plex:32400", "secret", "23")
                title = "2021 - AFC Championship - Bengals at Chiefs"
                path = f"/nfl/{title}.mkv"
                earlier = "/nfl/2021 - Week 01 - Browns at Chiefs.mkv"
                service.record_backfill_completion("5", path, title)
                service.record_backfill_completion("6", earlier, "Browns at Chiefs")
                service.db.commit()
                service.schedule_rows = Mock(return_value=[
                    game(day="2022-01-30", season="2021", kind="CON", away="CIN", home="KC"),
                    game(day="2021-09-12", season="2021", week="1", away="CLE", home="KC"),
                ])
                self.assertEqual([item["id"] for item in service.backfill_completed(0, "game", "desc")["items"]],
                                 ["5", "6"])
                video = ET.fromstring(f'<Video ratingKey="5" librarySectionID="23" title="{title}" '
                                      f'thumb="/poster/1" art="/art/1"><Media><Part file="{path}"/></Media></Video>')
                service.plex.game_details = Mock(return_value=video)
                service.plex.upload_poster = Mock()
                service.plex.upload_background = Mock()
                service.plex.apply_game_changes = Mock()
                with patch("organizer.poster_for"), patch("organizer.background_for"):
                    item = service.backfill_preview(0, replace_existing=True, redo_item="5", artwork_only=True)["items"][0]
                    self.assertEqual(item["changes"], {})
                    self.assertIn("Replace", item["poster"])
                    service.backfill_apply("5", item["signature"], replace_existing=True, redo=True, artwork_only=True)
                service.plex.upload_poster.assert_called_once()
                service.plex.upload_background.assert_called_once()
                service.plex.apply_game_changes.assert_not_called()

    def test_historical_artwork_only_does_not_write_metadata_or_mark_complete(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = Config(root / "data", {"nfl": (root, root)}, "x" * 24, dry_run=False,
                            game_thumbs_url="http://game-thumbs")
            with closing(Organizer(config)) as service:
                service.plex = Plex("http://plex:32400", "secret", "23")
                video = ET.fromstring('<Video ratingKey="5" librarySectionID="23" title="Oilers at Chiefs">'
                                      '<Media><Part file="/nfl/1980 - Week 06 - Oilers at Chiefs.mkv"/></Media></Video>')
                service.plex.videos_page = Mock(return_value=([video], 1))
                service.plex.game_details = Mock(return_value=video)
                service.plex.upload_poster = Mock()
                service.plex.upload_background = Mock()
                service.plex.apply_game_changes = Mock()
                service.schedule_rows = Mock(return_value=[game(season="1999")])
                with patch("organizer.wikipedia_historical_week") as wiki, patch("organizer.poster_for") as poster, \
                     patch("organizer.background_for") as background:
                    item = service.backfill_preview(0, historical_artwork_only=True)["items"][0]
                    self.assertEqual(item["status"], "Artwork only")
                    self.assertEqual(item["changes"], {})
                    self.assertNotIn("rename_to", item)
                    self.assertEqual(service.backfill_apply("5", item["signature"], historical_artwork_only=True)["status"],
                                     "artwork updated")
                    wiki.assert_not_called()
                    self.assertEqual(poster.call_args.args[2:], ("Titans", "Chiefs"))
                    self.assertEqual(background.call_args.args[2:], ("Titans", "Chiefs"))
                service.plex.apply_game_changes.assert_not_called()
                self.assertEqual(service.backfill_completed(0)["items"], [])

    def test_backfill_season_keeps_january_playoff_and_sorts_actual_game_date(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with closing(Organizer(Config(root / "data", {"nfl": (root, root)}, "x" * 24))) as service:
                service.plex = Plex("http://plex:32400", "secret", "23")
                titles = ["2021 - AFC Championship - Bengals at Chiefs",
                          "2021 - Week 01 - Browns at Chiefs", "2022 - Week 1 - Chiefs at Cardinals"]
                videos = [ET.fromstring(f'<Video ratingKey="{i}" title="{title}" year="2022"><Media>'
                                        f'<Part file="/nfl/{title}.mkv"/></Media></Video>')
                          for i, title in enumerate(titles, 1)]
                service.schedule_rows = Mock(return_value=[
                    game(day="2022-01-30", season="2021", kind="CON", week="21", away="CIN", home="KC"),
                    game(day="2021-09-12", season="2021", week="1", away="CLE", home="KC"),
                    game(day="2022-09-11", season="2022", week="1", away="KC", home="ARI"),
                ])
                service.plex.videos_page = Mock(return_value=(videos, len(videos)))
                service.plex.game_details = Mock(side_effect=lambda key: videos[int(key) - 1])
                self.assertEqual(service.backfill_available_seasons(), [2022, 2021])
                with patch("organizer.chiefs_game_details", return_value={}):
                    items = service.backfill_preview(0, season=2021, date_order="asc")["items"]
                self.assertEqual([item["date"] for item in items], ["2021-09-12", "2022-01-30"])
                self.assertEqual(items[-1]["title"], titles[0])
                self.assertTrue(items[-1]["signature"])

    def test_chiefs_preseason_can_use_schedule_table_without_game_details(self):
        parser = SeasonGameDetails()
        parser.feed("""<h2>Preseason</h2><h3>Schedule</h3><table>
            <tr><th>Week</th><th>Date</th><th>Opponent</th><th>Result</th><th>Venue</th></tr>
            <tr><th>3</th><td>August 25</td><td>at <a>Chicago Bears</a></td><td>L 20–27</td>
            <td>Soldier Field</td></tr></table><h2>Regular season</h2>""")
        with patch("nfl_metadata.chiefs_season_details", return_value=parser.sections):
            item = wikipedia_backfill_game(["2018 - Week 03 - Preseason - Chiefs at Bears"])
            self.assertEqual(item[:3], ("2018 - Preseason - Week 03 - Chiefs at Bears",
                                       "2018-08-25", "Soldier Field"))
            self.assertNotIn("result", item[3])
            self.assertEqual(chiefs_preseason_details(2018, 3, "Bears", False), {})

    def test_super_bowl_keeps_existing_edition_during_replacement(self):
        plex = Plex("http://plex:32400", "secret", "23")
        title = "2019 - Super Bowl 54 - 49ers at Chiefs"
        details = ET.fromstring('<Video editionTitle="International broadcast"/>')
        changes, _ = plex.game_changes(details, title, "2020-02-02", replace_existing=True)
        self.assertNotIn("editionTitle.value", changes)
        self.assertEqual(changes["title.value"], title)
        details.attrib.pop("editionTitle")
        changes, _ = plex.game_changes(details, title, "2020-02-02", replace_existing=True)
        self.assertEqual(changes["editionTitle.value"], "Super Bowl 54 - 49ers at Chiefs")

    def test_historical_oilers_name_keeps_era_identity(self):
        from organizer import wikipedia_historical_week
        fields = {"date": ("Date", "October 12"), "referee": ("Referee", "Bob McElwee")}
        sections = [("Preseason", {}), ("Week 6: vs. Houston Oilers", fields), ("Regular season", {}),
                    ("Week 6: vs. Houston Oilers", fields)]
        with patch("organizer.chiefs_season_details", return_value=sections):
            result = wikipedia_historical_week(organized_nfl_key("1980 - Week 06 - Oilers at Chiefs"))
        self.assertEqual(result, ("1980 - Week 06 - Oilers at Chiefs", "1980-10-12",
                                  None, fields, ["Oilers"], ["Titans", "Chiefs"]))

    def test_artwork_styles_persist_and_preview_uses_custom_style(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = Config(root / "data", {"nfl": (root, root)}, "x" * 24,
                            game_thumbs_url="http://game-thumbs")
            with closing(Organizer(config)) as service:
                self.assertEqual(service.artwork_styles(), {"poster": 99, "background": 6})
                service.save_artwork_styles(5, 103)
                with self.assertRaises(ValueError):
                    service.save_artwork_styles(5, True)
            with closing(Organizer(config)) as service:
                self.assertEqual(service.artwork_styles(), {"poster": 5, "background": 103})
                png = b"\x89PNG\r\n\x1a\nIEND\xaeB\x60\x82"
                with patch("nfl_metadata.urllib.request.urlopen", return_value=io.BytesIO(png)) as request:
                    self.assertEqual(service.artwork_preview("background", 103), (png, ".png"))
                self.assertEqual(request.call_args.args[0].full_url,
                                 "http://game-thumbs/nfl/Chiefs/Falcons/thumb?aspect=16-9&style=103")

    def test_missing_games_checks_paths_across_pages_and_filters_by_team(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with closing(Organizer(Config(root / "data", {"nfl": (root, root)}, "x" * 24))) as service:
                service.schedule_rows = Mock(return_value=[
                    game(day="2020-02-02", season="2019", kind="SB", away="SF", home="KC"),
                    game(day="2019-09-19", season="2019", week="2", away="DEN", home="KC"),
                    game(day="2019-09-19", season="2019", week="2", away="NYJ", home="BUF"),
                ])
                service.plex = Mock()
                owned = ET.fromstring('<Video><Media><Part file="/nfl/2019 - Superbowl 54 - 49ers at Chiefs/game.mkv"/></Media></Video>')
                unknown = ET.fromstring('<Video><Media><Part file="/nfl/2019/Unknown.mkv"/></Media></Video>')
                service.plex.videos_page.side_effect = [([owned], 2), ([unknown], 2)]
                self.assertEqual(service.missing_games(2019, "Chiefs"), {
                    "items": [{"title": "2019 - Week 02 - Broncos at Chiefs", "date": "2019-09-19"}],
                    "matched": 1, "unmatched": 1,
                })
                service.plex.apply_game_changes.assert_not_called()

    def test_wikipedia_backfill_matches_preseason_and_historical_championship(self):
        parser = SeasonGameDetails()
        parser.feed("""<h2>Preseason</h2><h3>Game summaries</h3><h4>Week 3: at Chicago Bears</h4>
            <ul><li>Date: August 25</li><li>Referee: Clete Blakeman</li><li>Winner: Bears</li></ul>
            <h2>Regular season</h2><h4>Week 3: at Chicago Bears</h4><ul><li>Date: September 25</li></ul>""")
        with patch("nfl_metadata.chiefs_season_details", return_value=parser.sections):
            self.assertEqual(chiefs_preseason_details(2018, 3, "Bears", False), {})
            item = wikipedia_backfill_game(["2018 - Preseason - Week 03 - Chiefs at Bears"])
            self.assertEqual(item[1], "2018-08-25")
            self.assertEqual(item[3]["referee"][1], "Clete Blakeman")
            self.assertNotIn("winner", item[3])
        with patch("organizer.afl_1962_details", return_value={"date": ("Date", "December 23, 1962")}):
            item = wikipedia_backfill_game(["1962 - AFL Championship - Texans Chiefs at Oilers"])
        self.assertEqual(item[:3], ("1962 - AFL Championship - Dallas Texans at Houston Oilers",
                                    "1962-12-23", "Jeppesen Stadium, Houston, Texas"))
        self.assertEqual(item[-1], ["Chiefs", "Titans"])
    def test_backfill_recognizes_historical_washington_short_name(self):
        self.assertEqual(organized_nfl_key("2017 - Week 04 - Redskins at Chiefs"),
                         ("2017", "week 4", "WAS", "KC"))

    def test_backfill_accepts_game_after_playoff_round(self):
        self.assertEqual(organized_nfl_key("2017 - AFC Wildcard Game -Titans at Chiefs"),
                         organized_nfl_key("2017 - AFC Wildcard - Titans at Chiefs"))
        self.assertEqual(organized_nfl_key("2017 - AFC Wildcard Game -Titans at Chiefs"),
                         ("2017", "afc wildcard", "TEN", "KC"))

    def test_backfill_can_hide_old_games_without_hiding_current_warnings(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with closing(Organizer(Config(root / "data", {"nfl": (root, root)}, "x" * 24))) as service:
                service.plex = Mock()
                movies = [
                    ET.fromstring(f'<Video ratingKey="{index}" title="{title}"><Media>'
                                  f'<Part file="/nfl/{title}.mkv"/></Media></Video>')
                    for index, title in enumerate(("1962 - AFL Championship - Texans at Oilers",
                                                  "1999 - Unknown matchup",
                                                  "2018 - Preseason - Week 03 - Chiefs at Bears"), start=1)
                ]
                service.schedule_rows = Mock(return_value=[game(season="1999")])
                service.plex.videos_page.return_value = (movies, 4)
                service.plex.game_details.side_effect = lambda key: movies[int(key) - 1]
                with patch("organizer.chiefs_preseason_details", return_value={}):
                    self.assertEqual(len(service.backfill_preview(0)["items"]), 3)
                    filtered = service.backfill_preview(0, hide_pre_schedule=True)
                self.assertEqual([item["title"] for item in filtered["items"]],
                                 ["1999 - Unknown matchup", "2018 - Preseason - Week 03 - Chiefs at Bears"])
                self.assertIn("Wikipedia did not provide one verified match", filtered["items"][1]["warning"])
                self.assertEqual(filtered["next"], 3)

    def test_backfill_can_replace_artwork_for_non_chiefs_game(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = Config(root / "data", {"nfl": (root, root)}, "x" * 24, dry_run=False,
                            game_thumbs_url="http://game-thumbs")
            with closing(Organizer(config)) as service:
                service.plex = Plex("http://plex:32400", "secret", "23")
                video = ET.fromstring(
                    '<Video ratingKey="5" librarySectionID="23" title="Manual title" thumb="/poster/1" '
                    'art="/art/1"><Field name="title" locked="1"/>'
                    '<Media><Part file="/nfl/other/2026 - Week 01 - Jets at Bills.mkv"/></Media></Video>'
                )
                service.schedule_rows = Mock(return_value=[game(week="1", home="BUF")])
                service.plex.videos_page = Mock(return_value=([video], 1))
                service.plex.game_details = Mock(return_value=video)
                service.plex.apply_game_changes = Mock()
                default = service.backfill_preview(0)["items"][0]
                self.assertIsNone(default["poster"])
                self.assertIsNone(default["background"])
                self.assertNotIn("title.value", default["changes"])
                replacement = service.backfill_preview(0, True)["items"][0]
                self.assertIn("Replace", replacement["poster"])
                self.assertIn("Replace", replacement["background"])
                self.assertEqual(replacement["changes"]["title.value"], "2026 - Week 01 - Jets at Bills")
                with self.assertRaisesRegex(ValueError, "Preview this item again"):
                    service.backfill_apply("5", replacement["signature"])
                video.set("thumb", "/poster/2")
                with self.assertRaisesRegex(ValueError, "Preview this item again"):
                    service.backfill_apply("5", replacement["signature"], True)
                service.plex.apply_game_changes.assert_not_called()

    def test_dashboard_session_requires_csrf_and_does_not_authenticate_webhooks(self):
        salt = b"x" * 16
        password_hash = f"scrypt:{salt.hex()}:{password_digest('test-password', salt).hex()}"
        auth = DashboardAuth("dave", password_hash)
        self.assertEqual(auth.login("dave", "wrong")[0], 401)
        status, session, cookie = auth.login("dave", "test-password")
        self.assertEqual(status, 200)
        self.assertIn("Secure; HttpOnly; SameSite=Strict", cookie)
        service = Mock(dashboard_auth=auth)
        service.c.token = "x" * 24
        handler = object.__new__(handler_for(service))
        handler.respond = Mock()
        handler.read_json = Mock(return_value={})
        handler.command = "POST"
        handler.headers = {"Cookie": cookie.split(";")[0]}
        handler.path = "/jobs/20/retry-metadata"
        handler.dispatch()
        self.assertEqual(handler.respond.call_args.args[0], 403)
        handler.headers["X-CSRF-Token"] = session["csrf"]
        handler.dispatch()
        self.assertEqual(handler.respond.call_args.args[0], 202)
        handler.path = "/webhooks/sportarr/nfl"
        handler.dispatch()
        self.assertEqual(handler.respond.call_args.args[0], 401)
        handler.path = "/dashboard/logout"
        handler.dispatch()
        self.assertEqual(handler.respond.call_args.args[0], 200)
        self.assertEqual(auth.session(handler.headers["Cookie"]), ("", ""))

    def test_completed_game_scans_and_waits_before_writing_plex_metadata(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            incoming, output = root / "incoming", root / "output"
            incoming.mkdir()
            output.mkdir()
            config = Config(root / "data", {"nfl": (incoming, output)}, "x" * 24, dry_run=False,
                            plex_scan_wait=30)
            with closing(Organizer(config)) as service:
                service.schedule_rows = Mock(return_value=[dict(game(), home_qb_name="Patrick Mahomes")])
                service.plex = Mock()
                source = incoming / "nfl.2026.11.08.new.york.jets.vs.kansas.city.chiefs.mkv"
                source.write_bytes(b"video")
                job_id = service.enqueue("nfl", source.name)["id"]
                service.run_once()
                job = service.get_job(job_id)
                self.assertEqual(job["status"], "completed")
                self.assertEqual(job["plex_scan_requested"], 1)
                self.assertGreater(job["metadata_after"], time.time() + 20)
                service.plex.scan_folder.assert_called_once()
                service.run_once()
                service.plex.update_game.assert_not_called()
                service.update(job_id, metadata_after=0)
                with patch("organizer.chiefs_game_details", return_value={}):
                    service.run_once()
                service.plex.scan_folder.assert_called_once()
                service.plex.update_game.assert_called_once()
                self.assertEqual(service.get_job(job_id)["metadata"], "completed")

    def test_plex_adds_landscape_background_only_when_missing(self):
        with tempfile.TemporaryDirectory() as folder:
            plex = Plex("http://plex:32400", "secret", "23")
            details = ET.fromstring('<Video><Field name="title" locked="1"/></Video>')
            plex.game_details = Mock(return_value=details)
            plex.request = Mock()
            png = b"\x89PNG\r\n\x1a\nIEND\xaeB\x60\x82"
            with patch("nfl_metadata.urllib.request.urlopen", return_value=io.BytesIO(png)) as request:
                def background():
                    return background_for(Path(folder), "http://game-thumbs", "Chiefs", "Falcons")
                details.set("art", "/existing/background")
                plex.write_game("20", "Chiefs at Falcons", "2026-11-15", None, background=background)
                self.assertEqual(request.call_args.args[0].full_url,
                                 "http://game-thumbs/nfl/Chiefs/Falcons/thumb?aspect=16-9&style=6")
                plex.request.assert_called_with("/library/metadata/20/arts", method="POST",
                                                data=png, content_type="image/png")
                ET.SubElement(details, "Field", name="art", locked="1")
                plex.request.reset_mock()
                plex.write_game("20", "Chiefs at Falcons", "2026-11-15", None, background=background)
                request.assert_called_once()
                self.assertFalse(any(call.args[0].endswith("/arts") for call in plex.request.call_args_list))

    def test_backfill_previews_without_writing_and_preserves_manual_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = Config(root / "data", {"nfl": (root, root)}, "x" * 24, dry_run=False,
                            plex_nfl_root="/nfl/CHIEFS")
            with closing(Organizer(config)) as service:
                service.plex = Plex("http://plex:32400", "secret", "23")
                video = ET.fromstring(
                    '<Video ratingKey="20" librarySectionID="23" title="Manual title" summary="Manual summary">'
                    '<Media><Part file="/nfl/CHIEFS/2026 – Week 9 – New York Jets at Kansas City Chiefs/game.mkv"/></Media>'
                    '<Collection tag="Favorites"/></Video>'
                )
                row = dict(game(week="9"), home_qb_name="Patrick Mahomes")
                service.schedule_rows = Mock(return_value=[row])
                service.plex.videos_page = Mock(return_value=([video], 1))
                service.plex.game_details = Mock(return_value=video)
                service.plex.apply_game_changes = Mock()
                with patch("organizer.chiefs_game_details", return_value={}):
                    item = service.backfill_preview(0)["items"][0]
                    self.assertEqual(item["changes"]["editionTitle.value"], "Week 09 - Jets at Chiefs")
                    self.assertNotIn("title.value", item["changes"])
                    self.assertNotIn("summary.value", item["changes"])
                    self.assertEqual(item["changes"]["collection[0].tag.tag"], "Favorites")
                    service.plex.apply_game_changes.assert_not_called()
                    part = video.find("Media/Part")
                    self.assertIsNotNone(part)
                    original_path = part.get("file")
                    part.set("file", "/nfl/CHIEFS/2026.Week.9.NYJ@KC.mkv")
                    self.assertEqual(service.backfill_preview(0)["items"][0]["changes"], item["changes"])
                    part.set("file", "/nfl/CHIEFS/2026 - Week 8 - Broncos at Chiefs/2026 - Week 9 - Jets at Chiefs.mkv")
                    self.assertIn("one consistent NFL game", service.backfill_preview(0)["items"][0]["warning"])
                    part.set("file", original_path)
                    video.set("editionTitle", "Manual edition")
                    with self.assertRaisesRegex(ValueError, "Preview this item again"):
                        service.backfill_apply("20", item["signature"])
                    service.plex.apply_game_changes.assert_not_called()
                    del video.attrib["editionTitle"]
                    self.assertEqual(service.backfill_apply("20", item["signature"])["status"], "updated")
                    self.assertEqual(service.backfill_preview(0)["items"], [])
                    all_games = service.backfill_preview(0, include_completed=True)["items"]
                    self.assertEqual(all_games[0]["status"], "Completed")
                    self.assertNotIn("signature", all_games[0])
                    self.assertEqual(service.backfill_completed(0)["items"][0]["id"], "20")
                    self.assertEqual(service.backfill_apply("20", item["signature"])["status"], "already completed")
                    service.plex.apply_game_changes.assert_called_once()
                    redo = service.backfill_preview(0, redo_item="20")["items"][0]
                    self.assertNotEqual(redo["signature"], item["signature"])
                    self.assertEqual(service.backfill_apply("20", redo["signature"], redo=True)["status"], "updated")
                    with self.assertRaisesRegex(ValueError, "Preview this item again"):
                        service.backfill_apply("20", redo["signature"], redo=True)
                    self.assertEqual(len(service.backfill_completed(0)["items"]), 1)
                    self.assertEqual(service.plex.apply_game_changes.call_count, 2)
            with closing(Organizer(config)) as reopened:
                self.assertEqual(reopened.backfill_completed(0)["items"][0]["path"], original_path)

    def test_wikipedia_details_match_date_and_ignore_scores(self):
        parser = SeasonGameDetails()
        parser.feed("""<h4>Week 10: at Atlanta Falcons</h4><table><tr><td>35–13</td></tr></table>
            <ul><li><b>Date</b>: November 15</li><li>Game time: 1:00 p.m. EST</li>
            <li>Game attendance: 72,045</li><li>Referee: Alan Eck</li>
            <li>TV announcers (CBS): Jim Nantz</li><li>Winner: Chiefs</li></ul>
            <h4>Week 11: vs. Arizona Cardinals</h4><ul><li>Date: November 22</li></ul>""")
        with patch("nfl_metadata.chiefs_season_details", return_value=parser.sections):
            self.assertEqual(chiefs_game_details(2026, "2026-11-22", "Falcons"), {})
            details = chiefs_game_details(2026, "2026-11-15", "Falcons")
        row = {"gameday": "2026-11-15", "stadium": "Mercedes-Benz Stadium", "roof": "closed"}
        summary = nfl_preview(row, "KC", "ATL", details)
        self.assertIn("Game attendance: 72,045", summary)
        self.assertIn("TV announcers (CBS): Jim Nantz", summary)
        self.assertIn("Game conditions: Roof closed", summary)
        self.assertNotIn("35–13", summary)
        self.assertNotIn("Winner", summary)

    def test_preview_uses_game_conditions_without_result_fields(self):
        row = {"gameday": "2026-11-15", "stadium": "Mercedes-Benz Stadium", "roof": "closed",
               "temp": "62", "wind": "8", "away_score": "35", "home_score": "13", "result": "22"}
        self.assertEqual(nfl_preview(row, "KC", "ATL"),
                         "Chiefs at Falcons on 2026-11-15 at Mercedes-Benz Stadium. Roof closed. Source: nflverse.")
        row.update(roof="outdoors", location="Neutral")
        self.assertEqual(nfl_preview(row, "KC", "ATL"),
                         "Chiefs vs. Falcons on 2026-11-15 at Mercedes-Benz Stadium. "
                         "Outdoor venue, 62 °F, wind 8 mph. Source: nflverse.")

    def test_artwork_rejects_nonimages_and_keeps_existing_poster(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            with patch("nfl_metadata.urllib.request.urlopen", return_value=io.BytesIO(b"<html>")):
                with self.assertRaisesRegex(ValueError, "JPEG or PNG"):
                    poster_for(folder, "http://game-thumbs", "Jets", "Chiefs")
            self.assertEqual(list(folder.iterdir()), [])
            jpeg = b"\xff\xd8\xfftest\xff\xd9"
            with patch("nfl_metadata.urllib.request.urlopen", return_value=io.BytesIO(jpeg)) as request:
                poster = poster_for(folder, "http://game-thumbs", "Jets", "Chiefs")
                self.assertEqual(request.call_args.args[0].full_url,
                                 "http://game-thumbs/nfl/Jets/Chiefs/cover?style=99")
            self.assertEqual(poster.read_bytes(), jpeg)
            with patch("nfl_metadata.urllib.request.urlopen") as request:
                self.assertEqual(poster_for(folder, "http://game-thumbs", "Jets", "Chiefs"), poster)
                request.assert_not_called()

    def test_plex_matches_exact_path_and_preserves_locked_fields(self):
        plex = Plex("http://plex:32400", "secret", "9")
        plex.request = Mock(side_effect=[
            b'<MediaContainer totalSize="2"><Video ratingKey="1"><Media><Part file="/wrong/game.mkv"/></Media></Video></MediaContainer>',
            b'<MediaContainer totalSize="2"><Video ratingKey="2"><Media><Part file="/nfl/game.mkv"/></Media></Video></MediaContainer>',
            b'<MediaContainer><Video><Field name="title" locked="1"/><Collection tag="Favorites"/></Video></MediaContainer>',
            b"",
        ])
        plex.update_game("/nfl/game.mkv", "2026 - Week 10 - Chiefs at Falcons", "2026-11-15", None,
                         summary="Game recap", collections=["Falcons", "Patrick Mahomes", "favorites"])
        args, kwargs = plex.request.call_args
        self.assertEqual(args[0], "/library/sections/9/all")
        self.assertEqual(args[1]["id"], "2")
        self.assertEqual(args[1]["titleSort.value"], "2026 - Week 10 - Chiefs at Falcons")
        self.assertEqual(args[1]["editionTitle.value"], "Week 10 - Chiefs at Falcons")
        self.assertEqual(args[1]["summary.value"], "Game recap")
        self.assertEqual([args[1][f"collection[{i}].tag.tag"] for i in range(3)],
                         ["Favorites", "Falcons", "Patrick Mahomes"])
        self.assertNotIn("collection[3].tag.tag", args[1])
        self.assertNotIn("title.value", args[1])
        self.assertEqual(kwargs["method"], "PUT")

    def test_retry_enriches_completed_video_without_moving_again(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            incoming = root / "incoming"
            output = root / "output"
            incoming.mkdir()
            output.mkdir()
            config = Config(root / "data", {"nfl": (incoming, output)}, "x" * 24,
                            dry_run=False, game_thumbs_url="http://game-thumbs")
            with closing(Organizer(config)) as service:
                service.schedule_rows = Mock(return_value=[game()])
                source = incoming / "nfl.2026.11.08.new.york.jets.vs.kansas.city.chiefs.mkv"
                source.write_bytes(b"video")
                job_id = service.enqueue("nfl", source.name)["id"]
                with patch("organizer.poster_for", side_effect=ValueError("unavailable")):
                    service.run_once()
                job = service.get_job(job_id)
                self.assertEqual(job["status"], "completed")
                self.assertEqual(job["metadata"], "pending")
                self.assertEqual(job["metadata_attempts"], 1)
                destination = Path(job["destination"])
                self.assertFalse(source.exists())
                self.assertEqual(destination.read_bytes(), b"video")
                service.update(job_id, metadata="failed")
                service.retry_metadata(job_id)
                with patch("organizer.poster_for") as poster:
                    service.run_once()
                    poster.assert_called_once_with(destination.parent, "http://game-thumbs", "Jets", "Chiefs", style=99, label=None)
                self.assertEqual(service.get_job(job_id)["metadata"], "completed")
                self.assertEqual(destination.read_bytes(), b"video")


if __name__ == "__main__":
    unittest.main()
