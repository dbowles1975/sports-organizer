"""Post-move NFL artwork and Plex library updates."""
import os
import re
import tempfile
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date
from functools import lru_cache
from html.parser import HTMLParser
from io import BytesIO
from pathlib import PurePosixPath

from PIL import Image, ImageDraw, ImageFont, ImageOps


class SeasonGameDetails(HTMLParser):
    """Read only labeled game details from sections of a season article."""

    fields = re.compile(r"^(Date|Game time|Game weather|Game attendance|Referee|"
                        r"TV announcers(?:\s*\([^)]*\))?):\s*(.+)$", re.I)

    def __init__(self):
        super().__init__()
        self.sections = []
        self.heading = None
        self.item = None
        self.active = None
        self.preseason = False
        self.table_depth = 0
        self.columns = []
        self.row = None
        self.cell = None

    def handle_starttag(self, tag, attrs):
        if tag in {"h2", "h3", "h4", "h5", "h6"}:
            self.heading = []
        elif tag == "li" and self.active is not None:
            self.item = []
        if tag == "table" and self.preseason:
            self.table_depth += 1
            if self.table_depth == 1:
                self.columns = []
        elif self.table_depth == 1:
            if tag == "tr":
                self.row = []
            elif tag in {"td", "th"} and self.row is not None:
                self.cell = []

    def handle_data(self, data):
        if self.heading is not None:
            self.heading.append(data)
        if self.item is not None:
            self.item.append(data)
        if self.cell is not None and self.table_depth == 1:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in {"h2", "h3", "h4", "h5", "h6"} and self.heading is not None:
            self.active = {}
            heading = " ".join("".join(self.heading).split())
            self.sections.append((heading, self.active))
            if re.match(r"^Pre[ -]?season\b", heading, re.I):
                self.preseason = True
            elif tag == "h2":
                self.preseason = False
            self.heading = None
            self.item = None
        elif tag == "li" and self.item is not None:
            match = self.fields.fullmatch(" ".join("".join(self.item).split()))
            if match:
                label, value = match.groups()
                self.active[label.lower()] = (label, value)
            self.item = None
        if tag in {"td", "th"} and self.table_depth == 1 and self.cell is not None:
            self.row.append(" ".join("".join(self.cell).split()))
            self.cell = None
        elif tag == "tr" and self.table_depth == 1 and self.row is not None:
            self.preseason_schedule_row(self.row)
            self.row = None
        elif tag == "table" and self.table_depth:
            self.table_depth -= 1

    def preseason_schedule_row(self, row):
        labels = [cell.casefold() for cell in row]
        if {"week", "date", "opponent"} <= set(labels):
            self.columns = labels
            return
        if not self.columns or len(row) != len(self.columns):
            return
        data = dict(zip(self.columns, row))
        if not re.fullmatch(r"[0-9]{1,2}", data["week"]) or not data["date"] or not data["opponent"]:
            return
        opponent = data["opponent"]
        if not re.match(r"^(?:at|vs\.?)\s", opponent, re.I):
            opponent = "vs. " + opponent
        fields = {"date": ("Date", data["date"])}
        for key, label, output in (("venue", "Venue", "venue"), ("attendance", "Game attendance", "game attendance"),
                                   ("time", "Game time", "game time")):
            if data.get(key):
                fields[output] = label, data[key]
        self.sections.append((f"Preseason schedule: Week {int(data['week'])}: {opponent}", fields))


@lru_cache(maxsize=8)
def chiefs_season_details(season, refresh_day):
    return wikipedia_game_sections(f"{season}_Kansas_City_Chiefs_season")


def wikipedia_game_sections(page):
    url = "https://en.wikipedia.org/wiki/" + page
    request = urllib.request.Request(url, headers={"User-Agent": "SportsOrganizer/1.2 (https://github.com/dbowles1975/sports-organizer)"})
    with urllib.request.urlopen(request, timeout=8) as response:
        html = response.read(6_000_001)
    if len(html) > 6_000_000:
        raise ValueError("Wikipedia season article exceeds size limit")
    parser = SeasonGameDetails()
    parser.feed(html.decode("utf-8"))
    parser.close()
    return parser.sections


def chiefs_preseason_details(season, week, opponent, chiefs_away):
    preseason = False
    matches = []
    schedule = []
    direction = r"at" if chiefs_away else r"vs\.?"
    pattern = rf"^Week\s+0?{week}:\s+{direction}\s+.*\b{re.escape(opponent)}\b"
    for heading, fields in chiefs_season_details(season, date.today()):
        if heading.startswith("Preseason schedule: "):
            if re.search(pattern, heading.removeprefix("Preseason schedule: "), re.I):
                schedule.append(fields)
            continue
        if re.match(r"^Pre[ -]?season\b", heading, re.I):
            preseason = True
        elif re.match(r"^(?:Regular season|Postseason)\b", heading, re.I):
            preseason = False
        if not preseason:
            continue
        if re.search(pattern, heading, re.I):
            if "date" in fields:
                matches.append(fields)
    if len(matches) == 1:
        return {**schedule[0], **matches[0]} if len(schedule) == 1 and schedule[0]["date"] == matches[0]["date"] else matches[0]
    return schedule[0] if not matches and len(schedule) == 1 else {}


@lru_cache(maxsize=2)
def afl_1962_details(refresh_day):
    sections = wikipedia_game_sections("1962_American_Football_League_Championship_Game")
    matches = [fields for heading, fields in sections
               if fields.get("date", ("", ""))[1] == "December 23, 1962"]
    return matches[0] if len(matches) == 1 else {}


def chiefs_game_details(season, game_date, opponent):
    played = date.fromisoformat(game_date)
    month_day = f"{played:%B} {played.day}"
    matches = []
    for heading, fields in chiefs_season_details(season, date.today()):
        if heading.startswith("Preseason schedule: ") or not re.search(rf"\b{re.escape(opponent)}\b", heading, re.I):
            continue
        published = fields.get("date", ("", ""))[1]
        if published.casefold() not in {month_day.casefold(), f"{month_day}, {played.year}".casefold()}:
            continue
        matches.append(fields)
    return matches[0] if len(matches) == 1 else {}


def base_url(value):
    url = urllib.parse.urlsplit(value)
    if (url.scheme not in {"http", "https"} or not url.hostname or
            url.username is not None or url.password is not None or url.query or url.fragment):
        raise ValueError("Service URLs must be HTTP(S) base URLs without credentials or query parameters")
    return value.rstrip("/")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


DEFAULT_POSTER_STYLE = 99
DEFAULT_BACKGROUND_STYLE = 6


def poster_for(folder, base, away, home, *, style=DEFAULT_POSTER_STYLE, label=None):
    return matchup_image(folder, base, away, home, "poster", style, label)


def background_for(folder, base, away, home, *, style=DEFAULT_BACKGROUND_STYLE, label=None):
    return matchup_image(folder, base, away, home, "fanart", style, label)


def validate_artwork_style(style):
    if type(style) is not int or not 1 <= style <= 9999:
        raise ValueError("Enter a Game Thumbs style number between 1 and 9999")
    return style


def fetch_matchup_image(base, away, home, name, style):
    style = validate_artwork_style(style)
    endpoint = f"/cover?style={style}" if name == "poster" else f"/thumb?aspect=16-9&style={style}"
    route = "/nfl/" + "/".join(urllib.parse.quote(name, safe="") for name in (away, home))
    return fetch_game_thumbs_image(base + route + endpoint, name)


def fetch_team_logo(base, team):
    return fetch_game_thumbs_image(base + "/nfl/" + urllib.parse.quote(team, safe="") + "/logo", "team logo")


def collection_image(logo_data, path, *, label=None, background=False):
    with Image.open(BytesIO(logo_data)) as source:
        logo = source.convert("RGBA")
    bounds = logo.getbbox()
    if bounds is None:
        raise ValueError("Game Thumbs returned an empty collection logo")
    canvas_size, logo_size = ((1600, 900), (880, 600)) if background else ((600, 900), (480, 600))
    logo = ImageOps.contain(logo.crop(bounds), logo_size, Image.Resampling.LANCZOS)
    image = Image.new("RGBA", canvas_size, "#252a32")
    image.alpha_composite(logo, ((image.width - logo.width) // 2, (image.height - logo.height) // 2))
    if label:
        draw_playoff_banner(image, label)
    image.convert("RGB").save(path)


def fetch_game_thumbs_image(url, name):
    request = urllib.request.Request(url, headers={"Accept": "image/*"})
    limit = 16 * 1024 * 1024
    with urllib.request.urlopen(request, timeout=15) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"Game Thumbs {name} exceeds 16 MiB")
    if data.startswith(b"\xff\xd8\xff") and data.endswith(b"\xff\xd9"):
        suffix = ".jpg"
    elif data.startswith(b"\x89PNG\r\n\x1a\n") and data.endswith(b"IEND\xaeB\x60\x82"):
        suffix = ".png"
    else:
        raise ValueError(f"Game Thumbs did not return a JPEG or PNG {name}")
    return data, suffix


def label_playoff_image(data, label):
    with Image.open(BytesIO(data)) as source:
        image = source.convert("RGBA")
    draw_playoff_banner(image, label)
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def draw_playoff_banner(image, label):
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=max(1, round(min(image.size) * 0.046)))
    text = label.upper()
    left, top, right, bottom = draw.textbbox((0, 0), text, font=font)
    padding = max(1, round(font.size / 2))
    width, height = right - left + 2 * padding, bottom - top + 2 * padding
    x, y = (image.width - width) // 2, image.height - height - max(1, round(image.height * 0.04))
    draw.rounded_rectangle((x, y, x + width, y + height), radius=padding // 2, fill="#141920")
    draw.text((x + padding - left, y + padding - top), text, fill="white", font=font)


def matchup_image(folder, base, away, home, name, style, label=None):
    for suffix in (".jpg", ".jpeg", ".png"):
        existing = folder / (name + suffix)
        if existing.is_file():
            return existing
    data, suffix = fetch_matchup_image(base, away, home, name, style)
    if label:
        data, suffix = label_playoff_image(data, label), ".png"
    image = folder / (name + suffix)
    with tempfile.NamedTemporaryFile(dir=folder, prefix=f".{name}-", delete=False) as pending:
        temporary = pending.name
        try:
            with pending:
                pending.write(data)
            os.chmod(temporary, 0o644)
            try:
                if os.name == "nt":
                    os.rename(temporary, image)
                else:
                    os.link(temporary, image)
            except FileExistsError:
                pass
        finally:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass
    return image


class Plex:
    def __init__(self, url, token, section):
        self.url = base_url(url)
        if not re.fullmatch(r"[1-9][0-9]*", section):
            raise ValueError("PLEX_NFL_LIBRARY_ID must be a positive numeric ID")
        self.section = "/library/sections/" + section
        self.headers = {"X-Plex-Token": token, "Accept": "application/xml"}
        self.opener = urllib.request.build_opener(NoRedirect)

    def request(self, path, params=None, *, method="GET", data=None, content_type=None):
        suffix = "?" + urllib.parse.urlencode(params) if params else ""
        headers = dict(self.headers)
        if content_type:
            headers["Content-Type"] = content_type
        request = urllib.request.Request(self.url + path + suffix, data=data, headers=headers, method=method)
        with self.opener.open(request, timeout=15) as response:
            return response.read()

    def videos_page(self, start, size=100):
        data = self.request(self.section + "/all", {
            "type": 1, "X-Plex-Container-Start": start, "X-Plex-Container-Size": size,
        })
        page = ET.fromstring(data)
        videos = page.findall("Video")
        return videos, int(page.get("totalSize", str(start + len(videos))))

    def collections(self):
        return ET.fromstring(self.request(self.section + "/collections")).findall("Directory")

    def find_video(self, file_path):
        start = 0
        matched = []
        while True:
            videos, total = self.videos_page(start)
            matched.extend(video for video in videos if any(
                part.get("file") == file_path for part in video.findall("Media/Part")))
            start += len(videos)
            if not videos or start >= total:
                break
        if len(matched) > 1:
            raise ValueError("More than one Plex movie matches the exact file path")
        return matched[0] if matched else None

    def update_game(self, target, title, game_date, poster, *, summary=None, basic_summary=None, collections=(),
                    background=None, scan_missing=True):
        target = PurePosixPath(target)
        video = self.find_video(str(target))
        if video is None:
            if scan_missing:
                self.scan_folder(target.parent)
            raise ValueError("Waiting for Plex to discover the file in the configured NFL movie library")
        key = video.get("ratingKey", "")
        self.write_game(key, title, game_date, poster, summary=summary, basic_summary=basic_summary,
                        collections=collections, background=background)

    def scan_folder(self, folder):
        self.request(self.section + "/refresh", {"path": str(folder)})

    def game_details(self, key):
        if not re.fullmatch(r"[1-9][0-9]*", key):
            raise ValueError("Plex returned an invalid movie ID")
        details = ET.fromstring(self.request("/library/metadata/" + key)).find("Video")
        if details is None:
            raise ValueError("Plex entry disappeared before the update")
        return details

    def game_changes(self, details, title, game_date, *, summary=None, basic_summary=None, collections=(),
                     preserve_existing=False, replace_existing=False):
        locked = {field.get("name") for field in details.findall("Field") if field.get("locked") == "1"}
        values = {"title": title, "titleSort": title, "originallyAvailableAt": game_date,
                  "contentRating": "E", "studio": "NFL"}
        edition = re.sub(r"^[0-9]{4} - ", "", title)
        existing_super_bowl_edition = (
            bool((details.get("editionTitle") or "").strip())
            and re.match(r"^Super Bowl [0-9]+(?:\s|$)", edition, re.I)
        )
        if edition != title and not existing_super_bowl_edition:
            values["editionTitle"] = edition
        if summary:
            values["summary"] = summary
        changes = {}
        for field, value in values.items():
            upgrade_summary = field == "summary" and basic_summary and details.get("summary") == basic_summary
            if preserve_existing and details.get(field) and not upgrade_summary:
                continue
            if (field not in locked or upgrade_summary or replace_existing) and (
                    not replace_existing or details.get(field) != value):
                changes[field + ".value"] = value
                changes[field + ".locked"] = 1
        if collections:
            existing = [node.attrib["tag"] for node in details.findall("Collection") if node.get("tag")]
            original_count = len(existing)
            seen = {name.casefold() for name in existing}
            for name in collections:
                if name.casefold() not in seen:
                    existing.append(name)
                    seen.add(name.casefold())
            if len(existing) > original_count:
                changes["collection.locked"] = 1
                for index, name in enumerate(existing):
                    changes[f"collection[{index}].tag.tag"] = name
        return changes, locked

    def write_game(self, key, title, game_date, poster, *, summary=None, basic_summary=None, collections=(),
                   background=None):
        details = self.game_details(key)
        changes, locked = self.game_changes(details, title, game_date, summary=summary,
                                            basic_summary=basic_summary, collections=collections)
        self.apply_game_changes(key, changes)
        if poster is not None and "thumb" not in locked and "poster" not in locked:
            self.upload_poster(key, poster)
        # Plex may populate art during its scan even when no background was chosen manually.
        if background is not None and "art" not in locked:
            self.upload_background(key, background())

    def upload_poster(self, key, poster):
        self.upload_image(key, "posters", poster)

    def upload_background(self, key, background):
        self.upload_image(key, "arts", background)

    def upload_image(self, key, kind, image):
        content_type = "image/png" if image.suffix == ".png" else "image/jpeg"
        self.request(f"/library/metadata/{key}/{kind}", method="POST",
                     data=image.read_bytes(), content_type=content_type)

    def apply_game_changes(self, key, changes):
        if changes:
            self.request(self.section + "/all", {"id": key, "type": 1, **changes}, method="PUT")
