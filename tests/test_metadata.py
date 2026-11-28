import io
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch
from xml.etree import ElementTree as ET

from nfl_metadata import Plex, SeasonGameDetails, background_for, chiefs_game_details, poster_for
from organizer import Config, Organizer, handler_for, nfl_preview
from dashboard_auth import DashboardAuth, password_digest
from test_organizer import game


class MetadataTests(unittest.TestCase):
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
                plex.write_game("20", "Chiefs at Falcons", "2026-11-15", None, background=background)
                self.assertEqual(request.call_args.args[0].full_url,
                                 "http://game-thumbs/nfl/Chiefs/Falcons/thumb?aspect=16-9&style=6")
                plex.request.assert_called_with("/library/metadata/20/arts", method="POST",
                                                data=png, content_type="image/png")
                details.set("art", "/existing/background")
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
                    service.plex.apply_game_changes.assert_called_once()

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
                    poster.assert_called_once_with(destination.parent, "http://game-thumbs", "Jets", "Chiefs")
                self.assertEqual(service.get_job(job_id)["metadata"], "completed")
                self.assertEqual(destination.read_bytes(), b"video")


if __name__ == "__main__":
    unittest.main()
