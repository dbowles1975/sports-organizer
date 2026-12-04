"""NAS sports organizer. Python 3.13+, standard library only."""
import base64
import csv
import ctypes
import errno
import hmac
import hashlib
import io
import json
import logging
import os
import re
import signal
import sqlite3
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath

from dashboard_auth import DashboardAuth
from nfl_metadata import (
    DEFAULT_BACKGROUND_STYLE, DEFAULT_POSTER_STYLE, Plex, afl_1962_details, background_for, base_url,
    chiefs_game_details, chiefs_preseason_details, chiefs_season_details, collection_image,
    fetch_matchup_image, fetch_team_logo,
    poster_for, validate_artwork_style,
)

LOG = logging.getLogger("organizer")
VERSION = "1.8.4"
VIDEOS = {".mkv", ".mp4", ".avi", ".mov", ".m4v", ".ts", ".m2ts", ".webm"}
SCHEDULE_URL = "https://raw.githubusercontent.com/nflverse/nfldata/master/data/games.csv"


def normalized(value):
    value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    return " ".join(re.findall(r"[a-z0-9]+", value.lower()))


def safe_name(value):
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '', value)
    value = " ".join(value.split()).strip(" .")
    if not value or len(value.encode()) > 220:
        raise ValueError("Resulting name is empty or too long")
    return value


# Full names, common abbreviations, and franchise aliases.
TEAM_ROWS = [
    ("ARI", "Cardinals", "Arizona Cardinals|Phoenix Cardinals"),
    ("ATL", "Falcons", "Atlanta Falcons"),
    ("BAL", "Ravens", "Baltimore Ravens"),
    ("BUF", "Bills", "Buffalo Bills"),
    ("CAR", "Panthers", "Carolina Panthers"),
    ("CHI", "Bears", "Chicago Bears"),
    ("CIN", "Bengals", "Cincinnati Bengals"),
    ("CLE", "Browns", "Cleveland Browns"),
    ("DAL", "Cowboys", "Dallas Cowboys"),
    ("DEN", "Broncos", "Denver Broncos"),
    ("DET", "Lions", "Detroit Lions"),
    ("GB", "Packers", "Green Bay Packers"),
    ("HOU", "Texans", "Houston Texans"),
    ("IND", "Colts", "Indianapolis Colts|Baltimore Colts"),
    ("JAX", "Jaguars", "Jacksonville Jaguars|JAC"),
    ("KC", "Chiefs", "Kansas City Chiefs"),
    ("LA", "Rams", "Los Angeles Rams|St Louis Rams|St. Louis Rams|LAR|STL"),
    ("LAC", "Chargers", "Los Angeles Chargers|San Diego Chargers|SD"),
    ("LV", "Raiders", "Las Vegas Raiders|Oakland Raiders|Los Angeles Raiders|OAK"),
    ("MIA", "Dolphins", "Miami Dolphins"),
    ("MIN", "Vikings", "Minnesota Vikings"),
    ("NE", "Patriots", "New England Patriots"),
    ("NO", "Saints", "New Orleans Saints"),
    ("NYG", "Giants", "New York Giants"),
    ("NYJ", "Jets", "New York Jets"),
    ("PHI", "Eagles", "Philadelphia Eagles"),
    ("PIT", "Steelers", "Pittsburgh Steelers"),
    ("SEA", "Seahawks", "Seattle Seahawks"),
    ("SF", "49ers", "San Francisco 49ers"),
    ("TB", "Buccaneers", "Tampa Bay Buccaneers|Bucaneers"),
    ("TEN", "Titans", "Tennessee Titans|Tennessee Oilers|Houston Oilers|Oilers"),
    ("WAS", "Commanders", "Washington Commanders|Washington Football Team|Washington Redskins|Redskins|Washington|WSH"),
]
TEAMS = {}
SHORT = {}
for code, short, aliases in TEAM_ROWS:
    SHORT[code] = short
    for alias in [code, short, *aliases.split("|")]:
        TEAMS[normalized(alias)] = code
AFC = set("BAL BUF CIN CLE DEN HOU IND JAX KC LAC LV MIA NE NYJ PIT TEN".split())


def team(value):
    key = normalized(value)
    if key not in TEAMS:
        raise ValueError(f"Unknown NFL team: {value}")
    return TEAMS[key]


def is_sportarr_filename(filename):
    return bool(re.search(r"(?i)(?<![a-z0-9])s\d{4}e\d+|sportarr[ ._-]+ev[ ._-]+\d+", Path(filename).stem))


def nfl_parts(filename):
    stem = Path(filename).stem.replace("\\", "")
    if not re.match(r"(?i)^nfl(?=[ ._-])", stem):
        raise ValueError("NFL filename must start with NFL")
    date_pattern = r"(?<!\d)(\d{4})[ ._-](\d{2})[ ._-](\d{2})(?!\d)"
    dates = {date(*(int(part) for part in parts)).isoformat() for parts in re.findall(date_pattern, stem)}
    if len(dates) != 1:
        raise ValueError("NFL filename must include one game date (YYYY-MM-DD) and both teams; Sportarr episode numbers are not weeks")
    # Dates and Sportarr's season/episode codes may appear before or after the
    # event title. Strip dates, then match complete team aliases beside vs/at.
    pairs = nfl_matchup_pairs(re.sub(date_pattern, " ", stem), is_sportarr_filename(filename))
    if len(pairs) != 1:
        raise ValueError("NFL filename must contain one recognizable two-team matchup")
    away, home = pairs.pop()
    if away == home:
        raise ValueError("NFL away and home teams must differ")
    return dates.pop(), away, home


def nfl_matchup_pairs(name, sportarr=False):
    name = re.sub(r"\s*\{edition-[^{}]+\}\s*$", "", name, flags=re.I)
    words = normalized(name.replace("@", " at "))
    pairs = set()
    for separator in re.finditer(r"\s+(?:vs|at)\s+", words):
        left, right = words[:separator.start()], words[separator.end():]
        away = [key for key in TEAMS if left == key or left.endswith(" " + key)]
        home = [key for key in TEAMS if right == key or right.startswith(key + " ")]
        if away and home:
            first, second = TEAMS[max(away, key=len)], TEAMS[max(home, key=len)]
            # Sportarr uses Home vs Away. Preserve the order of other matchups.
            if sportarr and separator.group().strip() == "vs":
                first, second = second, first
            pairs.add((first, second))
    return pairs


def nfl_game(filename, rows):
    gameday, away, home = nfl_parts(filename)
    matches = []
    for row in rows:
        if row["gameday"] != gameday:
            continue
        try:
            # Super Bowl venue designations need not match the user's filename order.
            ordered = (team(row["away_team"]), team(row["home_team"])) == (away, home)
            neutral = row["game_type"] == "SB" and {team(row["away_team"]), team(row["home_team"])} == {away, home}
            if ordered or neutral:
                matches.append(row)
        except ValueError:
            continue
    if len(matches) != 1:
        raise ValueError("No unique schedule match for that date and those teams")
    return matches[0], away, home


def nfl_title(filename, rows):
    row, away, home = nfl_game(filename, rows)
    if is_sportarr_filename(filename):
        # Use the schedule's official away/home designations for neutral-site
        # games too; Sportarr's display order must never dictate output order.
        away, home = team(row["away_team"]), team(row["home_team"])
    return nfl_game_title(row, away, home)


def nfl_game_title(row, away, home):
    season = int(row["season"])
    kind = row["game_type"]
    if kind == "REG":
        label = f"Week {int(row['week']):02d}"
    elif kind == "SB":
        label = f"Super Bowl {season - 1965}"
    elif kind in {"WC", "DIV", "CON"}:
        if (away in AFC) != (home in AFC):
            raise ValueError("Conference mismatch in playoff game")
        conference = "AFC" if away in AFC else "NFC"
        label = conference + " " + {"WC": "Wildcard", "DIV": "Divisional", "CON": "Championship"}[kind]
    else:
        raise ValueError(f"Unsupported game type: {kind}")
    return safe_name(f"{season} - {label} - {SHORT[away]} at {SHORT[home]}")


def organized_nfl_key(name):
    """Identify an organized game, ignoring Plex's optional edition suffix."""
    name = re.sub(r"\s*\{edition-[^{}]+\}\s*$", "", name, flags=re.I)
    name = re.sub(r"(?i)^((?:NFL[ ._-]+)?[0-9]{4}\b.*?super[ ._-]*bowl\b.*?)\s*&\s*", r"\1 vs ", name)
    words = normalized(re.sub(r"[‐‑‒–—−]", " ", name).replace("@", " at "))
    match = re.fullmatch(
        r"(?:nfl )?([0-9]{4}) (week [0-9]{1,2}|(?:afc|nfc) (?:wild ?card|divisional|championship)"
        r"|super ?bowl (?:[0-9]{1,3}|[ivxlcdm]+))(?: game)? (.+) (at|vs) (.+)", words)
    if not match:
        return None
    season, round_name, away, separator, home = match.groups()
    if round_name.startswith("week "):
        round_name = f"week {int(round_name.split()[1])}"
    round_name = round_name.replace("wild card", "wildcard").replace("superbowl", "super bowl")
    neutral = round_name.startswith("super bowl ")
    if separator == "vs" and not neutral:
        return None
    if neutral:
        number = round_name.rsplit(" ", 1)[-1]
        if not number.isdecimal():
            if not re.fullmatch(r"c{0,3}(?:xc|xl|l?x{0,3})(?:ix|iv|v?i{0,3})", number):
                return None
            digits = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100}
            values = [digits[letter] for letter in number]
            number = sum(-value if i + 1 < len(values) and value < values[i + 1] else value
                         for i, value in enumerate(values))
        number = int(number)
        round_name = f"super bowl {number}"
        if int(season) == 1966 + number:
            season = str(1965 + number)
    try:
        teams = (team(away), team(home))
        return season, round_name, *(sorted(teams) if neutral else teams)
    except ValueError:
        return None


PLAYOFF_COLLECTIONS = {
    "afc wildcard": "AFC Wild Card",
    "afc wild card": "AFC Wild Card",
    "afc wildcard round": "AFC Wild Card",
    "afc wild card round": "AFC Wild Card",
    "afc wildcard game": "AFC Wild Card",
    "afc wildcard games": "AFC Wild Card",
    "afc wild card game": "AFC Wild Card",
    "afc wild card games": "AFC Wild Card",
    "afc divisional": "AFC Divisional",
    "afc divisional round": "AFC Divisional",
    "afc championship": "AFC Championship",
    "afc championship game": "AFC Championship",
    "super bowl": "Super Bowl",
    "super bowls": "Super Bowl",
    "afl championship": "AFL Championship",
    "afl championship game": "AFL Championship",
    "preseason": "Preseason",
    "pre season": "Preseason",
    "superbowl": "Super Bowl",
    "superbowls": "Super Bowl",
}


def playoff_artwork_label(*names):
    labels = set()
    for name in names:
        words = normalized(name or "")
        if re.match(r"(?:nfl )?[0-9]{4} (?:week [0-9]{1,2} )?pre ?season\b", words):
            labels.add("Preseason")
            continue
        match = re.match(r"(?:nfl )?[0-9]{4} (?:(afc|nfc|afl|nfl) )?(wild ?card|divisional|championship)\b", words)
        if match:
            conference, round_name = match.groups()
            label = "Wild Card" if round_name.replace(" ", "") == "wildcard" else round_name.title()
            labels.add(f"{conference.upper()} {label}" if conference else label)
            continue
        key = organized_nfl_key(name or "")
        if key and key[1].startswith("super bowl "):
            labels.add(key[1].title())
    return labels.pop() if len(labels) == 1 else None


def nfl_preview(row, away, home, game_details=None):
    venue = (row.get("stadium") or "").strip()
    neutral = row.get("location") == "Neutral"
    matchup = f"{SHORT[away]} vs. {SHORT[home]}" if neutral else f"{SHORT[away]} at {SHORT[home]}"
    preview = f"{matchup} on {row['gameday']}"
    if venue:
        preview += f" at {venue}"
    details = [preview + "."]
    roof = (row.get("roof") or "").strip().lower()
    venue_conditions = {"dome": "Indoor venue", "closed": "Roof closed", "open": "Roof open",
                        "outdoors": "Outdoor venue"}
    conditions = [venue_conditions[roof]] if roof in venue_conditions else []
    if roof not in {"dome", "closed"}:
        temperature = (row.get("temp") or "").strip()
        wind = (row.get("wind") or "").strip()
        if re.fullmatch(r"-?[0-9]+", temperature):
            conditions.append(f"{temperature} °F")
        if wind.isdecimal():
            conditions.append(f"wind {wind} mph")
    if game_details:
        lines = [venue or matchup, "", f"Date: {row['gameday']}"]
        for label in ("game time", "game weather", "game attendance", "referee"):
            if label in game_details:
                name, value = game_details[label]
                lines.append(f"{name}: {value}")
            elif label == "game weather" and conditions:
                lines.append(f"Game conditions: {', '.join(conditions)}")
        for label, (name, value) in game_details.items():
            if label.startswith("tv announcers"):
                lines.append(f"{name}: {value}")
        lines.extend(["", "Sources: Wikipedia and nflverse."])
        return "\n".join(lines)
    if conditions:
        details.append(", ".join(conditions) + ".")
    details.append("Source: nflverse.")
    return " ".join(details)


def ufc_number(filename):
    numbers = {int(value) for value in re.findall(r"(?i)(?<![a-z0-9])ufc[ ._-]+(?:ppv[ ._#-]*)?(\d+)(?=[ ._:-]|$)", Path(filename).stem)}
    if len(numbers) != 1:
        raise ValueError("UFC filename must include one explicit PPV event number, such as UFC 103; Sportarr episode numbers are not event numbers")
    return numbers.pop()


def ufc_part(filename):
    stem = Path(filename).stem
    words = normalized(stem)
    label = None
    if re.search(r"\bearly\s*(?:prelims?|preliminary)(?:\s+card)?\b", words):
        label = "Early Prelims-featurette"
    elif re.search(r"\b(?:prelims?|preliminary)(?:\s+card)?\b", words):
        label = "Prelims-featurette"
    parts = {int(value) for value in re.findall(r"(?i)(?:\bs\d+e\d+[ ._-]*|(?<![a-z0-9]))pt[ ._-]*(\d+)(?!\d)", stem)}
    if not parts:
        return label
    if len(parts) != 1 or not parts <= {1, 2, 3}:
        raise ValueError("Unknown or conflicting UFC part markers; expected pt1, pt2, or pt3")
    numbered = {1: "Early Prelims-featurette", 2: "Prelims-featurette", 3: None}[parts.pop()]
    if label is not None and label != numbered:
        raise ValueError("UFC part marker conflicts with prelim label; needs review")
    return numbered


def verified_copy_move(source, destination, record_copy=None):
    """NAS fallback: exclusively create, verify bytes, journal, then unlink."""
    before = source.stat()
    signature = lambda stat: (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)
    created = False
    try:
        with source.open("rb") as incoming:
            with destination.open("x+b") as output:
                created = True
                digest = hashlib.sha256()
                while block := incoming.read(4 * 1024 * 1024):
                    output.write(block)
                    digest.update(block)
                output.flush()
                os.fsync(output.fileno())
                output.seek(0)
                copied = hashlib.file_digest(output, "sha256").digest()
                if copied != digest.digest() or os.fstat(output.fileno()).st_size != before.st_size:
                    raise ValueError("NAS copy verification failed; incoming file retained")
        if signature(source.stat()) != signature(before):
            raise ValueError("Incoming file changed during copy; incoming file retained")
        if record_copy:
            record_copy(destination)
        source.unlink()
    except Exception:
        # Never remove a destination that existed before this operation.
        if created:
            try:
                destination.unlink()
            except OSError:
                pass  # Any remaining partial copy is retained for review.
        raise


def rename_no_replace(source, destination, record_copy=None):
    """Atomic rename without replacing a file created by another writer."""
    if sys.platform.startswith("linux"):
        libc = ctypes.CDLL(None, use_errno=True)
        rename = getattr(libc, "renameat2", None)
        if rename is None:
            verified_copy_move(source, destination, record_copy)
            return
        rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        rename.restype = ctypes.c_int
        if rename(-100, os.fsencode(source), -100, os.fsencode(destination), 1) != 0:
            code = ctypes.get_errno()
            if code in {errno.ENOSYS, errno.EINVAL, errno.EOPNOTSUPP}:
                LOG.info("Protected rename unavailable; using verified copy-and-remove for %s", destination.name)
                verified_copy_move(source, destination, record_copy)
                return
            raise OSError(code, os.strerror(code), str(destination))
    elif os.name == "nt":
        source.rename(destination)  # Windows rename refuses an existing destination.
    else:
        raise ValueError("Protected moves require Linux or Windows")


def ufc_title(filename, results):
    number = ufc_number(filename)
    candidates = []
    for movie in results:
        title = movie.get("title", "")
        match = re.match(r"(?i)^UFC\s+(\d+)\b\s*[:\-–—]?\s*(.*)$", title)
        if not match or int(match[1]) != number:
            continue
        # Main card only; separate preliminary-card entries must not win a match.
        if re.search(r"(?i)\b(prelims?|preliminary|countdown|weigh.?in|press conference)\b", title):
            continue
        suffix = re.sub(r"(?i)\s+vs\.?\s+", " vs. ", match[2]).strip()
        release = movie.get("release_date", "")
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", release) or " vs. " not in suffix:
            continue
        candidates.append((movie, suffix, release[:4]))
    # Deduplicate paginated results by TMDB ID.
    candidates = list({str(item[0]["id"]): item for item in candidates}.values())
    if len(candidates) != 1:
        raise ValueError("No unique TMDB main-event match; needs review")
    movie, suffix, year = candidates[0]
    # Require each fighter named by TMDB to also appear in the incoming filename.
    incoming = set(normalized(Path(filename).stem).split())
    fighters = suffix.split(" vs. ")
    if ufc_part(filename) is None and not all(set(normalized(fighter).split()) <= incoming for fighter in fighters):
        raise ValueError("TMDB fighters do not match the incoming filename; needs review")
    return safe_name(f"UFC {number} {suffix} ({year})")


def request_json(url, *, headers=None, data=None):
    request = urllib.request.Request(url, headers=headers or {}, data=data)
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.load(response)


@dataclass
class Config:
    data: Path
    routes: dict
    token: str
    mode: str = "webhook"
    dry_run: bool = True
    stable_seconds: int = 120
    poll_seconds: int = 30
    tmdb_token: str = ""
    pushover_enabled: bool = False
    pushover_user: str = ""
    pushover_token: str = ""
    game_thumbs_url: str = ""
    plex_url: str = ""
    plex_token: str = ""
    plex_nfl_library_id: str = ""
    plex_nfl_root: str = "/nfl/CHIEFS"
    dashboard_username: str = ""
    dashboard_password_hash: str = ""
    plex_scan_wait: int = 30
    pushover_url: str = ""

    @classmethod
    def env(cls):
        return cls(
            Path(os.getenv("DATA_DIR", "/data")),
            {"nfl": (Path(os.getenv("NFL_INCOMING_DIR", "/nfl/DOWNLOAD")), Path(os.getenv("NFL_DESTINATION_DIR", "/nfl/CHIEFS"))),
             "ufc": (Path(os.getenv("UFC_INCOMING_DIR", "/ufc/DOWNLOAD")), Path(os.getenv("UFC_DESTINATION_DIR", "/ufc/COMPLETE")))},
            os.environ.get("API_TOKEN", ""),
            os.getenv("WATCH_MODE", "webhook"),
            os.getenv("DRY_RUN", "true").lower() == "true",
            int(os.getenv("STABLE_SECONDS", "120")),
            int(os.getenv("POLL_SECONDS", "30")),
            os.getenv("TMDB_READ_ACCESS_TOKEN", ""),
            os.getenv("PUSHOVER_ENABLED", "false").lower() == "true",
            os.getenv("PUSHOVER_USER_KEY", ""),
            os.getenv("PUSHOVER_API_TOKEN", ""),
            os.getenv("GAME_THUMBS_URL", ""),
            os.getenv("PLEX_URL", ""),
            os.getenv("PLEX_TOKEN", ""),
            os.getenv("PLEX_NFL_LIBRARY_ID", ""),
            os.getenv("PLEX_NFL_ROOT", "/nfl/CHIEFS"),
            os.getenv("DASHBOARD_USERNAME", ""),
            os.getenv("DASHBOARD_PASSWORD_HASH", ""),
            int(os.getenv("PLEX_SCAN_WAIT_SECONDS", "30")),
            os.getenv("PUSHOVER_URL", "").strip(),
        )


class GamePredatesSchedule(ValueError):
    pass


AFL_1962_NAMES = {"1962 afl championship texans chiefs at oilers",
                  "1962 afl championship dallas texans at houston oilers"}


# Verified against the Packers championship history and the Chiefs NFL media guide.
HISTORICAL_SUPER_BOWLS = {
    (1966, 1): ("1967-01-15", "Los Angeles Memorial Coliseum, Los Angeles, California", "Packers", "Green Bay Packers"),
    (1969, 4): ("1970-01-11", "Tulane Stadium, New Orleans, Louisiana", "Vikings", "Kansas City Chiefs media guide"),
}


def historical_super_bowl(names):
    matches = set()
    for name in names:
        words = normalized(re.sub(r"\s*\{edition-[^{}]+\}\s*$", "", name, flags=re.I))
        for (season, number), (_, _, opponent, _) in HISTORICAL_SUPER_BOWLS.items():
            numeral = {1: "i", 4: "iv"}[number]
            years = rf"(?:{season}|{season + 1})"
            bowl = rf"super ?bowl (?:0?{number}|{numeral})"
            if re.fullmatch(rf"(?:nfl )?(?:{years} (?:{bowl}|super ?bowl)|{bowl}(?: {years})?)", words):
                matches.add((season, number))
                continue
            expected = {"KC", team(opponent)}
            for title in (name, re.sub(rf"^{season + 1}\b", str(season), name)):
                if organized_nfl_key(title) == (str(season), f"super bowl {number}", *sorted(expected)):
                    matches.add((season, number))
            reversed_title = re.fullmatch(rf"(?:nfl )?{years} (.+) {bowl}", normalized(name.replace("&", " and ")))
            if reversed_title:
                matchup = re.sub(r"\band\b", "vs", reversed_title[1])
                if any(set(pair) == expected for pair in nfl_matchup_pairs(matchup)):
                    matches.add((season, number))
    if len(matches) != 1:
        return None
    season, number = matches.pop()
    game_date, venue, opponent, source = HISTORICAL_SUPER_BOWLS[season, number]
    return season, number, game_date, venue, opponent, source


def wikipedia_backfill_game(names):
    if any(normalized(name) in AFL_1962_NAMES for name in names):
        details = afl_1962_details(date.today())
        if not details:
            raise ValueError("Wikipedia did not provide verified details for the 1962 AFL Championship")
        return ("1962 - AFL Championship - Dallas Texans at Houston Oilers", "1962-12-23",
                "Jeppesen Stadium, Houston, Texas", details, ["Oilers"], ["Chiefs", "Titans"])
    matches = set()
    for name in names:
        words = normalized(re.sub(r"[‐‑‒–—−]", " ", name).replace("@", " at "))
        words = re.sub(r"^(\d{4}) week (\d{1,2}) pre ?season ", r"\1 preseason week \2 ", words)
        match = re.fullmatch(r"(?:nfl )?([0-9]{4}) pre ?season (?:week )?([0-9]{1,2}) (.+) at (.+)", words)
        if match:
            season, week, away, home = match.groups()
            matches.add((int(season), int(week), team(away), team(home)))
    if not matches:
        return None
    if len(matches) != 1:
        raise ValueError("The file and folder identify different preseason games")
    season, week, away, home = matches.pop()
    if "KC" not in (away, home):
        raise ValueError("Wikipedia preseason matching is available for Chiefs games")
    opponent = SHORT[home if away == "KC" else away]
    try:
        details = chiefs_preseason_details(season, week, opponent, away == "KC")
    except OSError:
        raise ValueError("Could not reach Wikipedia to verify this Chiefs preseason game") from None
    if not details:
        raise ValueError("Wikipedia did not provide one verified match for this Chiefs preseason game")
    published = details["date"][1]
    if not re.search(r"[0-9]{4}$", published):
        published += f", {season}"
    game_date = datetime.strptime(published, "%B %d, %Y").date().isoformat()
    if not game_date.startswith(f"{season}-"):
        raise ValueError("Wikipedia preseason date does not match the season")
    teams = [SHORT[away], SHORT[home]]
    title = f"{season} - Preseason - Week {week:02d} - {teams[0]} at {teams[1]}"
    return title, game_date, details.get("venue", ("", None))[1], details, [opponent], teams


def wikipedia_historical_week(key):
    season, round_name, away, home = key
    if "KC" not in (away, home) or not round_name.startswith("week "):
        return None
    week = int(round_name.split()[1])
    direction = r"at" if away == "KC" else r"vs\.?"
    opponent = home if away == "KC" else away
    regular = False
    matches = []
    for heading, fields in chiefs_season_details(int(season), date.today()):
        if re.match(r"^Regular season\b", heading, re.I):
            regular = True
        elif re.match(r"^(?:Postseason|Playoffs|Standings|References)\b", heading, re.I):
            regular = False
        match = re.fullmatch(rf"Week\s+0?{week}:\s+{direction}\s+(.+)", heading, re.I)
        if regular and match and "date" in fields and TEAMS.get(normalized(match[1])) == opponent:
            matches.append((match[1], fields))
    if len(matches) != 1:
        return None
    team_name, fields = matches[0]
    published = fields["date"][1]
    if not re.search(r"[0-9]{4}$", published):
        published += f", {int(season) + int(published.startswith('January '))}"
    game_date = datetime.strptime(published, "%B %d, %Y").date()
    if game_date.year != int(season) and (game_date.year != int(season) + 1 or game_date.month != 1):
        return None
    nickname = team_name.split()[-1]
    matchup = f"Chiefs at {nickname}" if away == "KC" else f"{nickname} at Chiefs"
    return (f"{season} - Week {week:02d} - {matchup}", game_date.isoformat(), None, fields, [nickname],
            [SHORT[away], SHORT[home]])


class Organizer:
    def __init__(self, config):
        self.c = config
        self.dashboard_auth = DashboardAuth(config.dashboard_username, config.dashboard_password_hash)
        if not 1 <= config.plex_scan_wait <= 3600:
            raise ValueError("PLEX_SCAN_WAIT_SECONDS must be between 1 and 3600")
        if len(config.token) < 24:
            raise ValueError("API_TOKEN must contain at least 24 characters")
        if config.mode not in {"webhook", "poll", "both"}:
            raise ValueError("WATCH_MODE must be webhook, poll, or both")
        if config.stable_seconds < 1 or config.poll_seconds < 1:
            raise ValueError("Polling and stability intervals must be positive")
        if config.pushover_enabled and not (config.pushover_user and config.pushover_token):
            raise ValueError("Pushover is enabled but credentials are missing")
        self.game_thumbs = base_url(config.game_thumbs_url) if config.game_thumbs_url else ""
        plex_settings = (config.plex_url, config.plex_token, config.plex_nfl_library_id)
        if any(plex_settings) and not all(plex_settings):
            raise ValueError("Set PLEX_URL, PLEX_TOKEN and PLEX_NFL_LIBRARY_ID together")
        self.plex = Plex(*plex_settings) if all(plex_settings) else None
        if self.plex and (not config.plex_nfl_root.startswith("/") or ".." in config.plex_nfl_root.split("/")):
            raise ValueError("PLEX_NFL_ROOT must be an absolute Plex container path")
        config.data.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(config.data / "history.sqlite3", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute('''CREATE TABLE IF NOT EXISTS jobs (
            id INTEGER PRIMARY KEY, sport TEXT NOT NULL, filename TEXT NOT NULL,
            fingerprint TEXT NOT NULL, status TEXT NOT NULL, title TEXT,
            destination TEXT, error TEXT, notification TEXT NOT NULL DEFAULT 'none',
            notify_attempts INTEGER NOT NULL DEFAULT 0, notify_after REAL NOT NULL DEFAULT 0,
            created REAL NOT NULL, updated REAL NOT NULL,
            UNIQUE(sport, filename, fingerprint))''')
        self.db.execute("""CREATE TABLE IF NOT EXISTS backfill_history (
            library TEXT NOT NULL, item TEXT NOT NULL, path TEXT NOT NULL,
            title TEXT NOT NULL, completed_at REAL NOT NULL,
            PRIMARY KEY (library, item, path))""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS artwork_styles (
            id INTEGER PRIMARY KEY CHECK (id = 1), poster INTEGER NOT NULL, background INTEGER NOT NULL)""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS backfill_matches (
            library TEXT NOT NULL, item TEXT NOT NULL, path TEXT NOT NULL, match_id TEXT NOT NULL,
            PRIMARY KEY (library, item, path))""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS backfill_artwork_history (
            library TEXT NOT NULL, item TEXT NOT NULL, path TEXT NOT NULL,
            PRIMARY KEY (library, item, path))""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS backfill_renames (
            library TEXT NOT NULL, item TEXT NOT NULL, source TEXT NOT NULL, destination TEXT NOT NULL,
            title TEXT NOT NULL, fingerprint TEXT NOT NULL, replace_existing INTEGER NOT NULL,
            phase TEXT NOT NULL DEFAULT 'rename', next_check REAL NOT NULL DEFAULT 0,
            attempts INTEGER NOT NULL DEFAULT 0, error TEXT, PRIMARY KEY (library, item))""")
        self.db.commit()
        if "destination_fingerprint" not in {row[1] for row in self.db.execute("PRAGMA table_info(jobs)")}:
            self.db.execute("ALTER TABLE jobs ADD COLUMN destination_fingerprint TEXT")
            self.db.commit()
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(jobs)")}
        for name, definition in (
            ("metadata", "TEXT NOT NULL DEFAULT 'none'"),
            ("metadata_attempts", "INTEGER NOT NULL DEFAULT 0"),
            ("metadata_after", "REAL NOT NULL DEFAULT 0"),
            ("metadata_error", "TEXT"),
            ("plex_scan_requested", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if name not in columns:
                self.db.execute(f"ALTER TABLE jobs ADD COLUMN {name} {definition}")
        self.db.commit()
        self.seen = {}
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.last_poll = 0
        self.worker_error = None
        self.backfill_lock = threading.Lock()
        self.thread = None
        self.schedule = None
        self.schedule_loaded = 0
        self.recover()

    def update(self, job_id, **values):
        if values.get("status") == "completed" and not self.c.dry_run and (self.game_thumbs or self.plex):
            if self.get_job(job_id)["sport"] == "nfl":
                values["metadata"] = "pending"
                values["plex_scan_requested"] = 0
        values["updated"] = time.time()
        with self.lock:
            self.db.execute("UPDATE jobs SET " + ", ".join(k + "=?" for k in values) + " WHERE id=?",
                            [*values.values(), job_id])
            self.db.commit()

    def jobs(self, limit=100):
        with self.lock:
            return [dict(row) for row in self.db.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,))]

    def job_counts(self):
        with self.lock:
            row = self.db.execute("""
                SELECT COUNT(CASE WHEN status = 'completed' AND metadata <> 'pending' THEN 1 END) AS completed,
                       COUNT(CASE WHEN status IN ('queued', 'moving')
                                   OR (status = 'completed' AND metadata = 'pending') THEN 1 END) AS active
                FROM jobs
            """).fetchone()
        return dict(row)

    def artwork_styles(self):
        with self.lock:
            row = self.db.execute("SELECT poster, background FROM artwork_styles WHERE id=1").fetchone()
        return dict(row) if row else {"poster": DEFAULT_POSTER_STYLE, "background": DEFAULT_BACKGROUND_STYLE}

    def save_artwork_styles(self, poster, background):
        validate_artwork_style(poster)
        validate_artwork_style(background)
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO artwork_styles(id, poster, background) VALUES(1, ?, ?)",
                            (poster, background))
            self.db.commit()
        return {"poster": poster, "background": background}

    def artwork_preview(self, kind, style):
        if not self.game_thumbs:
            raise ValueError("Configure GAME_THUMBS_URL before previewing styles")
        name = "poster" if kind == "poster" else "fanart"
        try:
            return fetch_matchup_image(self.game_thumbs, "Chiefs", "Falcons", name, style)
        except OSError as exc:
            raise ValueError("Game Thumbs preview: " + self.error_text(exc)) from None

    def get_job(self, job_id):
        with self.lock:
            row = self.db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if row is None:
                raise ValueError("Unknown job ID")
            return dict(row)

    def source(self, sport, filename):
        if sport not in self.c.routes:
            raise ValueError("sport must be nfl or ufc")
        if not isinstance(filename, str) or not filename or '/' in filename or '\\' in filename or filename in {'.', '..'}:
            raise ValueError("Supply a filename only, without directories")
        if filename.startswith('.') or Path(filename).suffix.lower() not in VIDEOS:
            raise ValueError("Not a supported video file")
        root = self.c.routes[sport][0]
        path = root / filename
        if path.is_symlink() or path.resolve().parent != root.resolve():
            raise ValueError("Symlinks and paths outside the incoming folder are not allowed")
        if not path.is_file():
            raise ValueError("File does not exist in the incoming folder")
        return path

    @staticmethod
    def fingerprint(path):
        stat = path.stat()
        if stat.st_size == 0:
            raise ValueError("Empty video file")
        return f"{stat.st_dev}:{stat.st_ino}:{stat.st_size}:{stat.st_mtime_ns}"

    def enqueue(self, sport, filename):
        with self.lock:
            try:
                path = self.source(sport, filename)
            except ValueError:
                # A sender may retry after the first request moved the source.
                # Validate sport/name before looking up a completed job.
                if sport in self.c.routes and isinstance(filename, str) and '/' not in filename and '\\' not in filename:
                    missing = not (self.c.routes[sport][0] / filename).exists()
                    if missing:
                        row = self.db.execute("SELECT * FROM jobs WHERE sport=? AND filename=? AND status='completed' ORDER BY id DESC LIMIT 1",
                                              (sport, filename)).fetchone()
                        if row:
                            return dict(row)
                raise
            fp = self.fingerprint(path)
            now = time.time()
            self.db.execute("INSERT OR IGNORE INTO jobs(sport,filename,fingerprint,status,created,updated) VALUES(?,?,?,'queued',?,?)",
                            (sport, filename, fp, now, now))
            self.db.commit()
            row = self.db.execute("SELECT * FROM jobs WHERE sport=? AND filename=? AND fingerprint=?",
                                  (sport, filename, fp)).fetchone()
        self.wake.set()
        return dict(row)

    def schedule_rows(self):
        if self.schedule is not None and time.time() - self.schedule_loaded < 21600:
            return self.schedule
        cache = self.c.data / "nfl-schedule.csv"
        text = None
        if cache.exists() and time.time() - cache.stat().st_mtime < 21600:
            text = cache.read_text(encoding="utf-8")
        if text is None:
            try:
                with urllib.request.urlopen(SCHEDULE_URL, timeout=20) as response:
                    text = response.read(10_000_000).decode("utf-8-sig")
                rows = self.validate_schedule(text)
                temporary = cache.with_suffix(".tmp")
                temporary.write_text(text, encoding="utf-8")
                temporary.replace(cache)
            except Exception:
                if not cache.exists():
                    raise ValueError("NFL schedule unavailable and no cached schedule exists") from None
                LOG.warning("Using cached NFL schedule because refresh failed")
                text = cache.read_text(encoding="utf-8")
        self.schedule = self.validate_schedule(text)
        self.schedule_loaded = time.time()
        return self.schedule

    @staticmethod
    def validate_schedule(text):
        reader = csv.DictReader(io.StringIO(text))
        if not {"gameday", "season", "game_type", "week", "away_team", "home_team"} <= set(reader.fieldnames or []):
            raise ValueError("Invalid NFL schedule columns")
        rows = list(reader)
        if not rows:
            raise ValueError("Empty NFL schedule")
        return rows

    def title(self, sport, filename):
        if sport == "nfl":
            return nfl_title(filename, self.schedule_rows())
        if not self.c.tmdb_token:
            raise ValueError("TMDB_READ_ACCESS_TOKEN is required for UFC")
        number = ufc_number(filename)
        cache = self.c.data / f"tmdb-{number}.json"
        if cache.exists() and time.time() - cache.stat().st_mtime < 86400:
            results = json.loads(cache.read_text())
        else:
            results = []
            for page in range(1, 6):
                query = urllib.parse.urlencode({"query": f"UFC {number}", "language": "en-US", "page": page})
                data = request_json("https://api.themoviedb.org/3/search/movie?" + query,
                                    headers={"Authorization": "Bearer " + self.c.tmdb_token})
                results.extend(data.get("results", []))
                if data.get("total_pages", 1) <= page:
                    break
            else:
                raise ValueError("Too many TMDB results; needs review")
            temporary = cache.with_suffix(".tmp")
            temporary.write_text(json.dumps(results))
            temporary.replace(cache)
        return ufc_title(filename, results)

    def preview(self, sport, filename):
        with self.lock:
            path = self.source(sport, filename)
            title = self.title(sport, filename)
            part = ufc_part(filename) if sport == "ufc" else None
            destination = self.c.routes[sport][1] / title / ((part or title) + path.suffix)
            return {"sport": sport, "filename": filename, "title": title, "destination": str(destination),
                    "part": part or "main", "folder_exists": destination.parent.exists(), "dry_run": self.c.dry_run}

    @staticmethod
    def check_destination(sport, destination):
        folder = destination.parent
        if folder.is_symlink():
            raise ValueError("Destination folder cannot be a symlink")
        if folder.exists():
            if sport != "ufc" or not folder.is_dir():
                raise ValueError("Destination folder already exists; nothing overwritten")
            # One video per card, even if an alternate copy has another extension.
            if any(p.stem.casefold() == destination.stem.casefold() and p.suffix.lower() in VIDEOS for p in folder.iterdir()):
                raise ValueError("This UFC card already exists; nothing overwritten")
        if destination.exists() or destination.is_symlink():
            raise ValueError("Destination file already exists; nothing overwritten")

    def recover(self):
        # A journal entry is committed before the atomic move. Reconcile a crash
        # between the move and the subsequent database commit.
        for job in self.jobs(1_000_000):
            if job["status"] != "moving":
                continue
            source = self.c.routes[job["sport"]][0] / job["filename"]
            destination = Path(job["destination"])
            expected = job.get("destination_fingerprint") or job["fingerprint"]
            if not source.exists() and destination.is_file() and self.fingerprint(destination) == expected:
                self.update(job["id"], status="completed", error=None,
                            notification="pending" if self.c.pushover_enabled else "disabled")
            elif source.is_file() and not destination.exists():
                # UFC folders may hold other completed cards; retain them.
                if job["sport"] != "ufc":
                    try:
                        destination.parent.rmdir()
                    except OSError:
                        pass
                self.update(job["id"], status="queued", error=None)
            else:
                self.update(job["id"], status="review", error="Interrupted move needs review; no files changed during recovery")

    def process(self, job):
        job_id = job["id"]
        try:
            source = self.source(job["sport"], job["filename"])
            if self.fingerprint(source) != job["fingerprint"]:
                raise ValueError("File changed after completion was reported; submit again when finished")
            plan = self.preview(job["sport"], job["filename"])
            destination = Path(plan["destination"])
            self.check_destination(job["sport"], destination)
            self.update(job_id, title=plan["title"], destination=str(destination))
            if self.c.dry_run:
                self.update(job_id, status="previewed", error=None)
                return
            root = self.c.routes[job["sport"]][1]
            if not root.is_dir():
                raise ValueError("Destination root is missing; check the NAS mount")
            if root.resolve() != destination.parent.parent.resolve():
                raise ValueError("Destination escapes configured root")
            if source.stat().st_dev != root.stat().st_dev:
                raise ValueError("Source and destination must be on one mounted filesystem; check volume mappings")
            # Persist intent before changing the filesystem, allowing restart recovery.
            self.update(job_id, status="moving", error=None, destination_fingerprint=None)
            created_folder = False
            try:
                destination.parent.mkdir()
                created_folder = True
            except FileExistsError:
                if job["sport"] != "ufc":
                    raise
            if job["sport"] == "ufc":
                self.check_destination(job["sport"], destination)
            try:
                if self.fingerprint(source) != job["fingerprint"]:
                    raise ValueError("File changed during processing")
                rename_no_replace(source, destination,
                    lambda copied: self.update(job_id, destination_fingerprint=self.fingerprint(copied)))
            except Exception:
                if created_folder:
                    try:
                        destination.parent.rmdir()
                    except OSError:
                        pass
                raise
            self.update(job_id, status="completed", error=None,
                        notification="pending" if self.c.pushover_enabled else "disabled")
            LOG.info("Completed job %s: %s", job_id, destination)
        except Exception as exc:
            # If a rename already succeeded, keep 'moving' for recovery rather than
            # re-running it. A database failure here must never delete a video.
            current = self.get_job(job_id)
            if current["status"] == "moving" and current["destination"] and Path(current["destination"]).is_file():
                LOG.exception("Move journal needs recovery for job %s", job_id)
            else:
                self.update(job_id, status="review", error=self.error_text(exc))
                LOG.warning("Job %s needs review: %s", job_id, self.error_text(exc))

    @staticmethod
    def error_text(exc):
        # Provider exceptions can contain URLs; avoid persisting credentials.
        if isinstance(exc, urllib.error.HTTPError):
            return f"Metadata provider returned HTTP {exc.code}; check credentials or retry later"
        if isinstance(exc, ValueError):
            return str(exc)
        if isinstance(exc, OSError) and exc.filename:
            return f"{type(exc).__name__}: {exc.strerror or 'filesystem operation failed'}: {exc.filename}"
        if isinstance(exc, OSError):
            return f"{type(exc).__name__}: filesystem or network operation failed"
        return f"{type(exc).__name__}: processing failed"

    def notification_poster(self, job):
        if job["sport"] != "nfl":
            return {}
        destination = Path(job["destination"])
        root = self.c.routes["nfl"][1]
        if (not destination.is_file() or destination.is_symlink() or destination.parent.is_symlink()
                or destination.parent.parent.resolve() != root.resolve()):
            return {}
        poster = next((path for suffix in (".jpg", ".jpeg", ".png")
                       if (path := destination.parent / ("poster" + suffix)).is_file()), None)
        if poster is None and self.game_thumbs:
            title = destination.stem
            matchup = title.rsplit(" - ", 1)[-1].split(" at ", 1)
            if len(matchup) == 2:
                poster = poster_for(destination.parent, self.game_thumbs, *matchup,
                                    style=self.artwork_styles()["poster"], label=playoff_artwork_label(title))
        if poster is None or poster.is_symlink() or not poster.is_file():
            return {}
        limit = 5 * 1024 * 1024
        with poster.open("rb") as image:
            data = image.read(limit + 1)
        if len(data) > limit:
            return {}
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            mime_type = "image/png"
        elif data.startswith(b"\xff\xd8\xff"):
            mime_type = "image/jpeg"
        else:
            return {}
        return {"attachment_base64": base64.b64encode(data).decode("ascii"), "attachment_type": mime_type}

    def notify(self, job):
        if not self.c.pushover_enabled:
            self.update(job["id"], notification="disabled")
            return
        try:
            payload = {"token": self.c.pushover_token, "user": self.c.pushover_user,
                       "title": "Sports Organizer",
                       "message": ("Completed: " + job["title"] + "\nMoved to:\n" + job["destination"])[:1000]}
            if self.c.pushover_url:
                payload.update(url=self.c.pushover_url, url_title="Sports Organizer")
            try:
                payload.update(self.notification_poster(job))
            except (OSError, ValueError) as exc:
                LOG.warning("Pushover poster unavailable for job %s: %s", job["id"], self.error_text(exc))
            response = request_json("https://api.pushover.net/1/messages.json",
                                    data=urllib.parse.urlencode(payload).encode())
            if response.get("status") != 1:
                raise ValueError("Pushover did not accept notification")
            self.update(job["id"], notification="sent")
        except Exception:
            attempts = job["notify_attempts"] + 1
            self.update(job["id"], notification="failed" if attempts >= 5 else "pending",
                        notify_attempts=attempts, notify_after=time.time() + min(3600, 60 * 2 ** attempts))
            LOG.warning("Pushover attempt %s failed for job %s; video remains completed", attempts, job["id"])

    def retry_metadata(self, job_id):
        if self.c.dry_run or not (self.game_thumbs or self.plex):
            raise ValueError("Metadata requires DRY_RUN=false and a configured provider")
        with self.lock:
            job = self.get_job(job_id)
            if job["sport"] != "nfl" or job["status"] != "completed":
                raise ValueError("Metadata retry requires a completed NFL job")
            if job["metadata"] != "pending":
                self.update(job_id, metadata="pending", metadata_attempts=0, metadata_after=0,
                            metadata_error=None, plex_scan_requested=0)
        self.wake.set()
        return self.get_job(job_id)

    def enrich(self, job):
        if self.c.dry_run or not (self.game_thumbs or self.plex):
            return
        try:
            destination = Path(job["destination"])
            root = self.c.routes["nfl"][1]
            if (not destination.is_file() or destination.is_symlink() or
                    destination.parent.parent.resolve() != root.resolve() or destination.parent.is_symlink()):
                raise ValueError("Completed NFL video is missing or outside the configured destination")
            game_date, _, _ = nfl_parts(job["filename"])
            title = destination.stem
            matchup = title.rsplit(" - ", 1)[-1].split(" at ", 1)
            if len(matchup) != 2:
                raise ValueError("Completed NFL filename has no recognized matchup")
            if self.plex and not job.get("plex_scan_requested"):
                plex_folder = PurePosixPath(self.c.plex_nfl_root) / destination.parent.name
                self.plex.scan_folder(plex_folder)
                self.update(job["id"], plex_scan_requested=1, metadata_after=time.time() + self.c.plex_scan_wait,
                            metadata_error=None)
                return
            poster = None
            artwork_error = None
            styles = self.artwork_styles()
            label = playoff_artwork_label(title)
            if self.game_thumbs:
                try:
                    poster = poster_for(destination.parent, self.game_thumbs, *matchup, style=styles["poster"], label=label)
                except Exception as exc:
                    artwork_error = self.error_text(exc)
            if self.plex:
                target = str(PurePosixPath(self.c.plex_nfl_root) / destination.parent.name / destination.name)
                summary = None
                basic_summary = None
                collections = []
                game_error = None
                try:
                    row, _, _ = nfl_game(job["filename"], self.schedule_rows())
                    summary, basic_summary, collections, game_error = self.plex_game_data(row)
                except ValueError as exc:
                    game_error = str(exc)
                def load_background():
                    try:
                        return background_for(destination.parent, self.game_thumbs, *matchup, style=styles["background"], label=label)
                    except (OSError, ValueError) as exc:
                        raise ValueError("Background artwork: " + self.error_text(exc)) from None

                self.plex.update_game(target, title, game_date, poster, summary=summary,
                                      basic_summary=basic_summary, collections=collections,
                                      background=load_background if self.game_thumbs else None, scan_missing=False)
                if game_error:
                    raise ValueError(game_error)
            if artwork_error:
                raise ValueError("Artwork: " + artwork_error)
            self.update(job["id"], metadata="completed", metadata_error=None)
        except Exception as exc:
            attempts = job["metadata_attempts"] + 1
            error = self.error_text(exc)
            self.update(job["id"], metadata="pending" if attempts < 6 else "failed",
                        metadata_attempts=attempts, metadata_after=time.time() + min(300, 15 * 2 ** (attempts - 1)),
                        metadata_error=error)
            LOG.warning("NFL metadata job %s attempt %s: %s", job["id"], attempts, error)

    def plex_game_data(self, row):
        away, home = team(row["away_team"]), team(row["home_team"])
        details = {}
        collections = []
        warning = None
        if "KC" in (away, home):
            side, opponent = ("away", home) if away == "KC" else ("home", away)
            collections.append(SHORT[opponent])
            starter = (row.get(side + "_qb_name") or "").strip()
            if starter:
                collections.append(starter)
            else:
                warning = "Kansas City's starting quarterback is unavailable in nflverse"
            try:
                details = chiefs_game_details(int(row["season"]), row["gameday"], SHORT[opponent])
            except (OSError, ValueError):
                LOG.info("Wikipedia game details unavailable for %s", row["gameday"])
        basic_summary = nfl_preview(row, away, home) if details else None
        return nfl_preview(row, away, home, details), basic_summary, collections, warning

    def backfill_index(self, rows):
        index = {}
        for row in rows:
            try:
                away, home = team(row["away_team"]), team(row["home_team"])
                title = nfl_game_title(row, away, home)
            except ValueError:
                continue
            index.setdefault(organized_nfl_key(title), []).append(row)
        return index

    def missing_games(self, season, team_name):
        if not self.plex:
            raise ValueError("Configure Plex before checking for missing games")
        if type(season) is not int or not 1900 <= season <= 2100 or not isinstance(team_name, str):
            raise ValueError("Enter a valid season and team")
        team_code = team(team_name) if team_name.strip() else None
        rows = [row for row in self.schedule_rows() if row["season"] == str(season)]
        if not rows:
            raise ValueError("The loaded NFL schedule has no games for that season")
        index = self.backfill_index(rows)
        expected = {}
        for key, matches in index.items():
            if len(matches) != 1 or (team_code and team_code not in key[2:]):
                continue
            row = matches[0]
            if date.fromisoformat(row["gameday"]) < date.today():
                expected[key] = {"title": nfl_game_title(row, team(row["away_team"]), team(row["home_team"])),
                                 "date": row["gameday"]}
        found = set()
        unmatched = 0
        start = 0
        while True:
            videos, total = self.plex.videos_page(start)
            for video in videos:
                paths = [PurePosixPath(part.get("file")) for part in video.findall("Media/Part") if part.get("file")]
                candidates = set()
                for path in paths:
                    if path.suffix.lower() not in VIDEOS:
                        continue
                    keys = {key for name in (path.stem, path.parent.name) if (key := organized_nfl_key(name))}
                    if not keys and re.match(r"(?i)^nfl[ ._-]", path.name):
                        try:
                            row, away, home = nfl_game(path.name, rows)
                            keys.add(organized_nfl_key(nfl_game_title(row, away, home)))
                        except ValueError:
                            pass
                    candidates.update(keys)
                if len(candidates) == 1 and next(iter(candidates)) in index:
                    found.update(candidates & expected.keys())
                elif any(re.search(rf"(?<!\d){season}(?!\d)", str(path)) for path in paths):
                    unmatched += 1
            start += len(videos)
            if not videos or start >= total:
                break
        return {"items": sorted((value for key, value in expected.items() if key not in found),
                                key=lambda value: (value["date"], value["title"])),
                "matched": len(found), "unmatched": unmatched}

    def backfill_plan(self, details, rows, index, replace_existing=False, hide_pre_schedule=False,
                      historical_artwork_only=False, artwork_only=False, manual_match=None):
        paths = {part.get("file") for part in details.findall("Media/Part") if part.get("file")}
        if len(paths) != 1:
            raise ValueError("Expected one file for this Plex item")
        path = PurePosixPath(paths.pop())
        if not path.is_absolute() or ".." in path.parts or path.suffix.lower() not in VIDEOS:
            raise ValueError("Plex item does not have a supported video path")
        if "highlights" in normalized(path.stem).split():
            if manual_match is not None:
                raise ValueError("Highlights use the Chiefs logo and do not need a schedule match")
            covers = self.backfill_artwork(details, ["Chiefs"], replace_existing)
            artwork = None
            if covers and "poster" in covers["images"]:
                artwork = {"images": ["poster"], "logo": "Chiefs", "only": True}
            return str(path), {}, artwork, "Highlights use the Chiefs logo. Game metadata is unchanged."
        if not artwork_only and manual_match is None and details.get("ratingKey"):
            with self.lock:
                stored = self.db.execute("SELECT match_id FROM backfill_matches WHERE library=? AND item=? AND path=?",
                                         (self.backfill_library(), details.get("ratingKey"), str(path))).fetchone()
            if stored:
                manual_match = stored["match_id"]
        forced_row = None
        if manual_match is not None:
            matches = [row for row in rows if self.schedule_match_id(row) == manual_match]
            if len(matches) != 1:
                raise ValueError("The selected schedule match is no longer unique")
            forced_row = matches[0]
        names = [path.stem, path.parent.name]
        bowl = historical_super_bowl([*names, details.get("title") or ""]) if forced_row is None else None
        years = [int(match[1]) for name in names if (match := re.match(r"^(?:NFL[ ._-]+)?([0-9]{4})\b", name, re.I))]
        predates = years and rows and max(years) < min(int(row["season"]) for row in rows)
        if predates and hide_pre_schedule and manual_match is None and not artwork_only and not bowl:
            raise GamePredatesSchedule("This game predates the available NFL schedule and needs a verified historical match")
        keys = {key for name in names if (key := organized_nfl_key(name)) is not None}
        if len(keys) > 1 and manual_match is None and not artwork_only:
            raise ValueError("The organized file or folder name does not identify one consistent NFL game")
        if artwork_only or (manual_match is None and predates and historical_artwork_only):
            key = next(iter(keys), None)
            if forced_row is not None:
                teams = [SHORT[team(forced_row[side])] for side in ("away_team", "home_team")]
            elif artwork_only or bowl:
                artwork_names = [*names, details.get("title") or ""]
                if any(normalized(name) in AFL_1962_NAMES for name in artwork_names):
                    teams = ["Chiefs", "Titans"]
                else:
                    pairs = {pair for name in artwork_names
                             for pair in nfl_matchup_pairs(name.replace("&", " vs ") if bowl else name,
                                                           is_sportarr_filename(name))
                             if pair[0] != pair[1]}
                    if bowl and (not pairs or all(set(pair) == {"KC", team(bowl[4])} for pair in pairs)):
                        pairs = {("KC", team(bowl[4]))}
                    if len(pairs) != 1:
                        raise ValueError("Artwork needs one consistent matchup in the Plex title, video file, or folder")
                    teams = [SHORT[code] for code in pairs.pop()]
            elif key and key[2] != key[3]:
                matches = index.get(key, [])
                codes = key[2:] if len(matches) != 1 else (team(matches[0]["away_team"]), team(matches[0]["home_team"]))
                teams = [SHORT[code] for code in codes]
            elif not key and any(normalized(name) in AFL_1962_NAMES for name in names):
                teams = ["Chiefs", "Titans"]
            elif not key and re.match(r"(?i)^nfl[ ._-]", path.name):
                _, away, home = nfl_game(path.name, rows)
                teams = [SHORT[away], SHORT[home]]
            else:
                raise ValueError("Artwork needs two recognizable teams in the file or folder name")
            if forced_row is not None:
                label = playoff_artwork_label(nfl_game_title(forced_row, team(forced_row["away_team"]),
                                                             team(forced_row["home_team"])))
            elif bowl:
                label = f"Super Bowl {bowl[1]}"
            else:
                label = playoff_artwork_label(*names, details.get("title"))
            artwork = self.backfill_artwork(details, teams, replace_existing, label=label)
            if artwork:
                artwork["only"] = True
            warning = ("Artwork only. Plex metadata and video path will stay as-is." if artwork else
                       "No artwork proposed. Check Game Thumbs and whether Plex already has artwork.")
            return str(path), {}, artwork, warning
        historical = None
        if forced_row is not None:
            row = forced_row
        elif bowl:
            season, number, game_date, venue, opponent, source = bowl
            if any(set(pair) != {"KC", team(opponent)} for name in [*names, details.get("title") or ""]
                   for pair in nfl_matchup_pairs(name.replace("&", " vs "), is_sportarr_filename(name))):
                raise ValueError("The named teams do not match the historical Super Bowl")
            historical = (f"{season} - Super Bowl {number} - Chiefs at {opponent}", game_date, venue,
                          {"date": ("Date", game_date)}, [opponent], ["Chiefs", opponent])
        elif predates:
            historical = wikipedia_historical_week(next(iter(keys))) if keys else wikipedia_backfill_game(names)
            if not historical:
                raise GamePredatesSchedule("This game predates the available NFL schedule and needs a verified historical match")
        elif keys:
            matches = index.get(next(iter(keys)), [])
            if len(matches) != 1:
                raise ValueError("The organized file or folder name does not identify one consistent NFL game")
            row = matches[0]
        else:
            historical = wikipedia_backfill_game(names)
            if not historical:
                if not re.match(r"(?i)^nfl[ ._-]", path.name):
                    raise ValueError("Use a season, week or playoff round, and matchup in the video or folder name")
                row, _, _ = nfl_game(path.name, rows)
        if historical:
            title, game_date, venue, fields, collections, teams = historical
            lines = [venue or title]
            for name in ("date", "game time", "game weather", "game attendance", "referee"):
                if name in fields:
                    label, value = fields[name]
                    lines.append(f"{label}: {value}")
            lines.extend(f"{label}: {value}" for name, (label, value) in fields.items() if name.startswith("tv announcers"))
            summary = "\n".join([*lines, "", f"Source: {source if bowl else 'Wikipedia'}."])
            basic_summary = None
            warning = None
        else:
            teams = [SHORT[team(row[key])] for key in ("away_team", "home_team")]
            title = nfl_game_title(row, team(row["away_team"]), team(row["home_team"]))
            game_date = row["gameday"]
            summary, basic_summary, collections, warning = self.plex_game_data(row)
        changes, locked = self.plex.game_changes(details, title, game_date, summary=summary,
                                                 basic_summary=basic_summary, collections=collections,
                                                 preserve_existing=not replace_existing,
                                                 replace_existing=replace_existing)
        artwork = self.backfill_artwork(details, teams, replace_existing, locked, playoff_artwork_label(title))
        return str(path), changes, artwork, warning

    def backfill_artwork(self, details, teams, replace_existing, locked=None, label=None):
        if locked is None:
            locked = {field.get("name") for field in details.findall("Field") if field.get("locked") == "1"}
        if self.game_thumbs and teams:
            images = []
            if replace_existing or (not details.get("thumb") and not {"thumb", "poster"} & locked):
                images.append("poster")
            if replace_existing or (not details.get("art") and "art" not in locked):
                images.append("background")
            if images:
                artwork = {"images": images, "teams": teams, "styles": self.artwork_styles()}
                if label:
                    artwork["label"] = label
                return artwork
        return None

    @staticmethod
    def schedule_match_id(row):
        return ":".join(row[key] for key in ("gameday", "away_team", "home_team"))

    def search_schedule_matches(self, query):
        if not isinstance(query, str) or not 2 <= len(query.strip()) <= 100:
            raise ValueError("Enter at least two characters to find a schedule match")
        words = normalized(query).split()
        if not words:
            return []
        matches = []
        for row in self.schedule_rows():
            try:
                title = nfl_game_title(row, team(row["away_team"]), team(row["home_team"]))
            except ValueError:
                continue
            codes = {team(row["away_team"]), team(row["home_team"])}
            aliases = " ".join(alias for alias, code in TEAMS.items() if code in codes)
            searchable = normalized(f"{title} {row['gameday']} {aliases}")
            if all(word in searchable for word in words):
                matches.append({"id": self.schedule_match_id(row), "title": title, "date": row["gameday"]})
        return sorted(matches, key=lambda match: match["date"], reverse=True)[:30]

    def team_collections(self):
        if not self.plex or not self.game_thumbs:
            raise ValueError("Configure Plex and Game Thumbs to update collection posters")
        try:
            rows = self.schedule_rows()
        except (OSError, ValueError):
            rows = []
        chiefs_quarterbacks = {
            normalized(row.get(side + "_qb_name") or "")
            for row in rows for side in ("away", "home") if row.get(side + "_team") == "KC"
        }
        chiefs_quarterbacks.discard("")
        collections = []
        for entry in self.plex.collections():
            title = entry.get("title", "")
            key = entry.get("ratingKey", "")
            name = normalized(title)
            code = TEAMS.get(name)
            if not re.fullmatch(r"[1-9][0-9]*", key):
                continue
            if code and name != normalized(code):
                collections.append({"id": key, "title": title, "team": SHORT[code]})
            elif label := PLAYOFF_COLLECTIONS.get(name):
                collections.append({"id": key, "title": title, "team": "Chiefs", "label": label})
            elif name in chiefs_quarterbacks:
                collections.append({"id": key, "title": title, "team": "Chiefs"})
        return sorted(collections, key=lambda entry: entry["title"].casefold())

    def set_collection_logo(self, key, *, poster=True, background=False):
        if type(poster) is not bool or type(background) is not bool or not (poster or background):
            raise ValueError("Choose a collection poster, background, or both")
        if self.c.dry_run:
            raise ValueError("Applying changes requires DRY_RUN=false")
        matches = [item for item in self.team_collections() if item["id"] == key]
        if len(matches) != 1:
            raise ValueError("This item is not a recognized team, Chiefs QB, or playoff collection in the configured NFL library")
        collection = matches[0]
        uploaded = []
        stage = "Download collection logo"
        try:
            data, _ = fetch_team_logo(self.game_thumbs, collection["team"])
            with tempfile.TemporaryDirectory() as folder:
                for kind, enabled, upload in (("poster", poster, self.plex.upload_poster),
                                              ("background", background, self.plex.upload_background)):
                    if enabled:
                        stage = f"Update collection {kind}"
                        image = Path(folder) / f"{kind}.png"
                        collection_image(data, image, label=collection.get("label"), background=kind == "background")
                        upload(key, image)
                        uploaded.append(kind)
        except (OSError, ValueError) as exc:
            partial = f" ({', '.join(uploaded)} already uploaded)" if uploaded else ""
            raise ValueError(f"{stage}: {self.error_text(exc)}{partial}") from None
        return {"id": key, "status": "updated", "uploaded": uploaded}

    def backfill_signature(self, key, path, changes, artwork, details, replace_existing, redo=False, manual_match=None):
        current = [details.get(field) for field in ("thumb", "art")]
        current.extend(details.get(field.removesuffix(".value")) for field in sorted(changes) if field.endswith(".value"))
        current.extend((node.get("name"), node.get("locked")) for node in details.findall("Field"))
        message = json.dumps([key, path, changes, artwork, current, replace_existing, redo, manual_match], sort_keys=True).encode()
        return hmac.new(self.c.token.encode(), b"plex-backfill:" + message, "sha256").hexdigest()

    def backfill_library(self):
        return json.dumps([self.c.plex_url.rstrip("/"), self.c.plex_nfl_library_id])

    def rename_paths(self, source, destination):
        root = Path(self.c.routes["nfl"][1])
        plex_root = PurePosixPath(self.c.plex_nfl_root)
        paths = []
        for path in (source, destination):
            relative = PurePosixPath(path).relative_to(plex_root)
            if len(relative.parts) not in (1, 2) or ".." in relative.parts:
                raise ValueError("Renames require a file or game folder directly under the mapped NFL root")
            local = root.joinpath(*relative.parts)
            if local.is_symlink() or local.parent.is_symlink() or not local.resolve().is_relative_to(root.resolve()):
                raise ValueError("Renames cannot follow symlinks outside the mapped game folder")
            paths.append(local)
        return paths

    def rename_record(self, key, details):
        paths = {part.get("file") for part in details.findall("Media/Part") if part.get("file")}
        path = paths.pop() if len(paths) == 1 else ""
        with self.lock:
            return self.db.execute("""SELECT * FROM backfill_renames
                WHERE library=? AND (item=? OR source=? OR destination=?)""",
                (self.backfill_library(), key, path, path)).fetchone()

    def record_backfill_completion(self, key, path, title):
        self.db.execute("""INSERT INTO backfill_history VALUES(?,?,?,?,?)
                        ON CONFLICT(library,item,path) DO UPDATE SET title=excluded.title, completed_at=excluded.completed_at""",
                        (self.backfill_library(), key, path, title, time.time()))

    def backfill_completed(self, start, sort="updated", order="desc"):
        if type(start) is not int or start < 0:
            raise ValueError("Invalid history page")
        if sort not in ("updated", "game") or order not in ("asc", "desc"):
            raise ValueError("Invalid completed sort")
        if sort == "game":
            rows = self.schedule_rows()
            index = self.backfill_index(rows)
            with self.lock:
                history = [dict(row) for row in self.db.execute(
                    """SELECT item AS id, path, title, completed_at FROM backfill_history
                       WHERE library=? ORDER BY completed_at DESC, item, path""",
                    (self.backfill_library(),)).fetchall()]
            for item in history:
                path = PurePosixPath(item["path"])
                keys = {key for name in (path.stem, path.parent.name) if (key := organized_nfl_key(name))}
                matches = index.get(next(iter(keys)), []) if len(keys) == 1 else []
                item["date"] = matches[0]["gameday"] if len(matches) == 1 else ""
            dated = sorted((item for item in history if item["date"]), key=lambda item: item["date"],
                           reverse=order == "desc")
            history = dated + [item for item in history if not item["date"]]
            return {"items": history[start:start + 10], "next": start + 10 if start + 10 < len(history) else None}
        direction = "ASC" if order == "asc" else "DESC"
        with self.lock:
            rows = self.db.execute(
                f"""SELECT item AS id, path, title, completed_at FROM backfill_history
                    WHERE library=? ORDER BY completed_at {direction}, item, path LIMIT 11 OFFSET ?""",
                (self.backfill_library(), start)).fetchall()
        return {"items": [dict(row) for row in rows[:10]], "next": start + 10 if len(rows) > 10 else None}

    def backfill_was_completed(self, key, details):
        paths = {part.get("file") for part in details.findall("Media/Part") if part.get("file")}
        if len(paths) != 1:
            return False
        with self.lock:
            row = self.db.execute(
                "SELECT completed_at FROM backfill_history WHERE library=? AND item=? AND path=?",
                (self.backfill_library(), key, paths.pop())).fetchone()
        return row["completed_at"] if row else None

    def backfill_inventory(self):
        start = 0
        while True:
            videos, total = self.plex.videos_page(start)
            yield from videos
            start += len(videos)
            if not videos or start >= total:
                break

    @staticmethod
    def backfill_video_names(video):
        paths = [PurePosixPath(part.get("file")) for part in video.findall("Media/Part") if part.get("file")]
        return [name for path in paths for name in (path.stem, path.parent.name)]

    def backfill_seasons(self, video):
        names = self.backfill_video_names(video)
        seasons = set()
        for name in names:
            key = organized_nfl_key(name)
            if key:
                seasons.add(int(key[0]))
            elif match := re.match(r"^(?:NFL[ ._-]+)?(?:S(?=[0-9]{4}E))?([0-9]{4})(?:\b|E[0-9])", name, re.I):
                seasons.add(int(match[1]))
        plex_year = video.get("year", "")
        if not seasons and re.fullmatch(r"[0-9]{4}", plex_year):
            seasons.add(int(plex_year))
        return seasons

    def backfill_available_seasons(self):
        if not self.plex:
            raise ValueError("Configure Plex before checking seasons")
        return sorted({season for video in self.backfill_inventory() for season in self.backfill_seasons(video)}, reverse=True)

    def backfill_library_items(self):
        if not self.plex:
            raise ValueError("Configure Plex before opening the NFL library")
        rows = self.schedule_rows()
        index = self.backfill_index(rows)
        with self.lock:
            completed = {(row["item"], row["path"]) for row in self.db.execute(
                "SELECT item,path FROM backfill_history WHERE library=?", (self.backfill_library(),))}
            artwork_updated = {(row["item"], row["path"]) for row in self.db.execute(
                "SELECT item,path FROM backfill_artwork_history WHERE library=?", (self.backfill_library(),))}
            legacy_paths = {path for row in self.db.execute(
                "SELECT source,destination FROM backfill_renames WHERE library=?", (self.backfill_library(),))
                            for path in (row["source"], row["destination"])}
            saved_matches = {(row["item"], row["path"]): row["match_id"] for row in self.db.execute(
                "SELECT item,path,match_id FROM backfill_matches WHERE library=?", (self.backfill_library(),))}
        by_match_id = {self.schedule_match_id(row): key for key, matches in index.items() for row in matches}
        by_matchup = {
            (row["gameday"], team(row["away_team"]), team(row["home_team"])): key
            for key, matches in index.items() if len(matches) == 1 for row in matches
        }
        expected = {
            key: {"id": None, "title": nfl_game_title(matches[0], team(matches[0]["away_team"]),
                                                    team(matches[0]["home_team"])), "paths": [],
                  "seasons": [int(key[0])], "date": matches[0]["gameday"], "status": "Missing"}
            for key, matches in index.items()
            if "KC" in key[2:] and len(matches) == 1 and matches[0]["gameday"] <= date.today().isoformat()
        }
        for (season, number), (day, _, opponent, _) in HISTORICAL_SUPER_BOWLS.items():
            title = f"{season} - Super Bowl {number} - Chiefs at {opponent}"
            expected.setdefault(organized_nfl_key(title), {"id": None, "title": title, "paths": [],
                                "seasons": [season], "date": day, "status": "Missing"})
        found = set()
        items = []
        for video in self.backfill_inventory():
            key = video.get("ratingKey", "")
            if not re.fullmatch(r"[1-9][0-9]*", key):
                continue
            paths = {part.get("file") for part in video.findall("Media/Part") if part.get("file")}
            names = self.backfill_video_names(video)
            keys = {match for name in names if (match := organized_nfl_key(name))}
            saved = {by_match_id[match_id] for path in paths if (match_id := saved_matches.get((key, path))) in by_match_id}
            bowl = historical_super_bowl([*names, video.get("title") or ""])
            if saved:
                keys = saved
            elif bowl:
                season, number, _, _, opponent, _ = bowl
                keys = {(str(season), f"super bowl {number}", *sorted(("KC", team(opponent))))}
            elif not keys:
                title_key = organized_nfl_key(video.get("title") or "")
                if title_key:
                    keys.add(title_key)
                else:
                    for path in paths:
                        try:
                            day, away, home = nfl_parts(PurePosixPath(path).name)
                        except ValueError:
                            continue
                        match_key = by_matchup.get((day, away, home))
                        if not match_key:
                            neutral_key = by_matchup.get((day, home, away))
                            if neutral_key and neutral_key[1].startswith("super bowl "):
                                match_key = neutral_key
                        if match_key:
                            keys.add(match_key)
            if not saved and not bowl and not (len(keys) == 1 and next(iter(keys)) in index):
                day = video.get("originallyAvailableAt") or ""
                date_matches = set()
                for name in [*names, video.get("title") or ""]:
                    for away, home in nfl_matchup_pairs(name, is_sportarr_filename(name)):
                        candidate = by_matchup.get((day, away, home))
                        if not candidate:
                            reverse = by_matchup.get((day, home, away))
                            if reverse and reverse[1].startswith("super bowl "):
                                candidate = reverse
                        if candidate:
                            date_matches.add(candidate)
                if len(date_matches) == 1:
                    keys = date_matches
            verified = len(keys) == 1 and (bool(bowl) or len(index.get(next(iter(keys)), [])) == 1)
            matched_key = next(iter(keys)) if verified else None
            highlights = any("highlights" in normalized(name).split()
                             for name in [video.get("title") or "", *(PurePosixPath(path).stem for path in paths)])
            if matched_key and not highlights:
                found.add(matched_key)
            is_completed = any((key, path) in completed for path in paths)
            has_artwork_update = any((key, path) in artwork_updated for path in paths)
            items.append({"id": key, "title": video.get("title", ""), "paths": sorted(paths),
                          "highlight": highlights, "schedule_matched": bool(matched_key),
                          "seasons": [int(matched_key[0])] if matched_key else sorted(self.backfill_seasons(video)),
                          "date": expected[matched_key]["date"] if matched_key in expected else self.backfill_video_date(video, index),
                          "status": ("Pending review" if paths & legacy_paths else
                                     "Completed" if is_completed else "Artwork updated" if has_artwork_update else
                                     "Pending backfill" if verified or highlights else "Pending review")})
        items.extend(item for key, item in expected.items() if key not in found)
        return items

    def library_summary(self):
        items = self.backfill_library_items()
        games = [item for item in items if item["id"] and not item["highlight"]]
        return {"in_library": len(games),
                "missing": sum(item["status"] == "Missing" for item in items),
                "unmatched": sum(not item["schedule_matched"] for item in games)}

    def backfill_video_date(self, video, index):
        names = self.backfill_video_names(video)
        if bowl := historical_super_bowl([*names, video.get("title") or ""]):
            return bowl[2]
        keys = {key for name in names if (key := organized_nfl_key(name))}
        if len(keys) == 1:
            matches = index.get(next(iter(keys)), [])
            if len(matches) == 1:
                return matches[0]["gameday"]
        value = video.get("originallyAvailableAt", "")
        return value if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value) else ""

    def backfill_preview(self, start, replace_existing=False, hide_pre_schedule=False, rename_files=False, redo_item=None,
                         season=None, date_order="", include_completed=False, historical_artwork_only=False,
                         artwork_only=False, query="", manual_item=None, manual_match=None, library_item=None,
                         metadata_only=False):
        if not self.plex:
            raise ValueError("Configure Plex before scanning the NFL library")
        if type(start) is not int or start < 0:
            raise ValueError("Invalid library page")
        if type(replace_existing) is not bool:
            raise ValueError("Invalid replacement setting")
        if type(hide_pre_schedule) is not bool:
            raise ValueError("Invalid schedule filter")
        if rename_files is not False:
            raise ValueError("Backfill no longer renames videos or folders")
        if season is not None and (type(season) is not int or not 1900 <= season <= 2100):
            raise ValueError("Invalid NFL season")
        if date_order not in ("", "asc", "desc"):
            raise ValueError("Invalid date sort order")
        if type(include_completed) is not bool or type(historical_artwork_only) is not bool:
            raise ValueError("Invalid backfill view setting")
        if not isinstance(query, str) or len(query) > 200:
            raise ValueError("Invalid library search query")
        if type(metadata_only) is not bool or (metadata_only and artwork_only):
            raise ValueError("Choose metadata, artwork, or both")
        if library_item is not None and (redo_item is not None or manual_item is not None or not isinstance(library_item, str)):
            raise ValueError("Choose one Plex library item")
        if (manual_item is None) != (manual_match is None) or (manual_item is not None and redo_item is not None):
            raise ValueError("Choose a Plex item and a schedule match")
        if manual_item is not None and (not isinstance(manual_item, str) or not isinstance(manual_match, str)):
            raise ValueError("Invalid manual match")
        rows = [] if artwork_only and manual_match is None else self.schedule_rows()
        index = self.backfill_index(rows)
        redo = redo_item is not None
        target = library_item if library_item is not None else manual_item if manual_item is not None else redo_item
        if type(artwork_only) is not bool or (artwork_only and target is None):
            raise ValueError("Artwork only requires a selected game")
        if target is not None:
            details = self.plex.game_details(target)
            if details.get("librarySectionID") != self.plex.section.rsplit("/", 1)[-1]:
                raise ValueError("Plex item is outside the configured library")
            completed_at = self.backfill_was_completed(target, details)
            if redo and not completed_at:
                raise ValueError("The completed item's video path changed. Preview it under pending backfill.")
            redo = bool(completed_at)
            videos, total = [details], 1
        elif season is not None or date_order or query:
            words = normalized(query).split()
            inventory = [video for video in self.backfill_inventory()
                         if (season is None or season in self.backfill_seasons(video)) and
                         all(word in normalized(" ".join([video.get("title", ""), *self.backfill_video_names(video)]))
                             for word in words)]
            if date_order:
                dated = [(self.backfill_video_date(video, index), video) for video in inventory]
                known = sorted((item for item in dated if item[0]), key=lambda item: item[0], reverse=date_order == "desc")
                inventory = [video for _, video in known] + [video for day, video in dated if not day]
            videos, total = inventory[start:start + 10], len(inventory)
        else:
            videos, total = self.plex.videos_page(start, size=10)
        items = []
        for video in videos:
            key = target if target is not None else video.get("ratingKey", "")
            try:
                details = video if target is not None else self.plex.game_details(key)
                existing_rename = self.rename_record(key, details)
                if existing_rename:
                    items.append({"id": key, "title": video.get("title"), "date": self.backfill_video_date(details, index),
                                  "status": "Pending review",
                                  "warning": "Choose Continue without rename below the table before applying updates. " +
                                  (existing_rename["error"] or "Legacy rename stopped.")})
                    continue
                if not redo and self.backfill_was_completed(key, details):
                    if include_completed:
                        item_seasons = self.backfill_seasons(details)
                        if not (hide_pre_schedule and item_seasons and max(item_seasons) < min(int(row["season"]) for row in rows)):
                            items.append({"id": key, "title": video.get("title"), "date": self.backfill_video_date(details, index),
                                          "status": "Completed"})
                    continue
                path, changes, artwork, warning = self.backfill_plan(
                    details, rows, index, replace_existing, hide_pre_schedule and not redo, historical_artwork_only,
                    artwork_only, manual_match)
                if metadata_only:
                    artwork = None
                poster_action = "Replace" if details.get("thumb") else "Add"
                background_action = "Replace" if details.get("art") else "Add"
                save_match = manual_match is not None and not artwork_only
                if manual_match is not None and not metadata_only and not (artwork and "poster" in artwork["images"]):
                    poster_note = ("Set GAME_THUMBS_URL to add a poster." if not self.game_thumbs else
                                   "No poster proposed. Enable replacement to update an existing or locked Plex poster.")
                    warning = " ".join(filter(None, (warning, poster_note)))
                items.append({"id": key, "title": video.get("title"), "path": path,
                              "manual_match": manual_match, "redo": redo,
                              "date": self.backfill_video_date(details, index),
                              "status": ("Artwork only" if artwork and artwork.get("only") else
                                         "Pending backfill" if changes or artwork or save_match else
                                         "Pending review" if warning else "Up to date"),
                              "changes": {name: value for name, value in changes.items() if not name.endswith(".locked")},
                              "poster": (f"{poster_action} Game Thumbs Chiefs logo as poster" if artwork.get("logo") else
                                         f"{poster_action} Game Thumbs poster (style {artwork['styles']['poster']})")
                              if artwork and "poster" in artwork["images"] else None,
                              "background": f"{background_action} Game Thumbs background (style {artwork['styles']['background']})"
                              if artwork and "background" in artwork["images"] else None,
                              "warning": warning,
                              "signature": self.backfill_signature(key, path, changes, artwork, details, replace_existing,
                                                                   completed_at if redo else False, manual_match)
                              if changes or artwork or save_match else None})
            except (ValueError, OSError) as exc:
                if hide_pre_schedule and isinstance(exc, GamePredatesSchedule):
                    continue
                items.append({"id": key, "title": video.get("title"), "date": self.backfill_video_date(video, index),
                              "status": "Pending review",
                              "warning": self.error_text(exc)})
        following = start + len(videos)
        return {"items": items, "next": following if videos and following < total else None}

    def backfill_apply(self, key, signature, replace_existing=False, rename_files=False, redo=False,
                       historical_artwork_only=False, artwork_only=False, manual_match=None, metadata_only=False):
        if self.c.dry_run or not self.plex:
            raise ValueError("Applying changes requires DRY_RUN=false and configured Plex")
        if any(type(value) is not bool for value in (replace_existing, rename_files, redo, historical_artwork_only, artwork_only)):
            raise ValueError("Invalid backfill setting")
        if rename_files:
            raise ValueError("Backfill no longer renames videos or folders")
        if type(metadata_only) is not bool or (metadata_only and artwork_only):
            raise ValueError("Choose metadata, artwork, or both")
        if manual_match is not None and not isinstance(manual_match, str):
            raise ValueError("Invalid manual match")
        with self.backfill_lock:
            details = self.plex.game_details(key)
            section = details.get("librarySectionID")
            if section != self.plex.section.rsplit("/", 1)[-1]:
                raise ValueError("Plex item is outside the configured library")
            completed = self.backfill_was_completed(key, details)
            if redo and not completed:
                raise ValueError("The completed item's video path changed. Preview it under pending backfill.")
            if completed and not redo:
                return {"id": key, "status": "already completed"}
            if self.rename_record(key, details):
                raise ValueError("Clear the legacy rename before applying backfill")
            rows = [] if artwork_only and manual_match is None else self.schedule_rows()
            path, changes, artwork, _ = self.backfill_plan(
                details, rows, self.backfill_index(rows), replace_existing,
                historical_artwork_only=historical_artwork_only, artwork_only=artwork_only, manual_match=manual_match)
            if metadata_only:
                artwork = None
            expected = self.backfill_signature(key, path, changes, artwork, details, replace_existing,
                                               completed if redo else False, manual_match)
            if not hmac.compare_digest(signature, expected):
                raise ValueError("Plex details changed. Preview this item again before applying.")
            uploaded = self.apply_backfill_metadata(key, changes, artwork)
            if artwork and artwork.get("only"):
                if uploaded:
                    with self.lock:
                        self.db.execute("INSERT OR IGNORE INTO backfill_artwork_history VALUES(?,?,?)",
                                        (self.backfill_library(), key, path))
                        self.db.commit()
                return {"id": key, "status": "artwork updated", "uploaded": uploaded}
            with self.lock:
                if manual_match is not None:
                    self.db.execute("""INSERT INTO backfill_matches VALUES(?,?,?,?)
                        ON CONFLICT(library,item,path) DO UPDATE SET match_id=excluded.match_id""",
                        (self.backfill_library(), key, path, manual_match))
                self.record_backfill_completion(key, path, details.get("title") or PurePosixPath(path).stem)
                self.db.commit()
        return {"id": key, "status": "updated", "uploaded": uploaded}

    def apply_backfill_metadata(self, key, changes, artwork):
        uploaded = []
        stage = "Prepare artwork"
        try:
            if artwork:
                with tempfile.TemporaryDirectory() as folder:
                    for kind, download, upload in (
                        ("poster", poster_for, self.plex.upload_poster),
                        ("background", background_for, self.plex.upload_background),
                    ):
                        if kind not in artwork["images"]:
                            continue
                        stage = f"Download {kind} from Game Thumbs"
                        if artwork.get("logo"):
                            data, suffix = fetch_team_logo(self.game_thumbs, artwork["logo"])
                            image = Path(folder) / ("logo" + suffix)
                            image.write_bytes(data)
                        else:
                            image = download(Path(folder), self.game_thumbs, *artwork["teams"],
                                             style=artwork["styles"][kind], label=artwork.get("label"))
                        stage = f"Upload {kind} to Plex"
                        upload(key, image)
                        uploaded.append(kind)
            if changes:
                stage = "Update Plex metadata"
                self.plex.apply_game_changes(key, changes)
        except (OSError, ValueError) as exc:
            partial = f" ({', '.join(uploaded)} already uploaded)" if uploaded else ""
            message = f"{stage} failed: {self.error_text(exc)}{partial}"
            LOG.warning("Plex backfill item %s: %s", key, message)
            raise ValueError(message) from None
        return uploaded

    def backfill_rename_status(self):
        with self.lock:
            records = self.db.execute("""SELECT item AS id, title, source, destination, phase, error FROM backfill_renames
                WHERE library=? ORDER BY next_check, item""", (self.backfill_library(),)).fetchall()
        return [dict(row) for row in records]

    def cancel_backfill_rename(self, key):
        with self.backfill_lock, self.lock:
            identity = (self.backfill_library(), key)
            record = self.db.execute("""SELECT * FROM backfill_renames
                WHERE library=? AND item=?""", identity).fetchone()
            if record is None:
                raise ValueError("No legacy rename was found for this game")
            source, destination = self.rename_paths(record["source"], record["destination"])
            intermediate = source.with_name(destination.name)
            other_paths = {destination, intermediate} - {source}
            if (not source.is_file() or self.fingerprint(source) != record["fingerprint"] or
                    any(path.exists() or path.is_symlink() for path in other_paths)):
                raise ValueError("The video may have moved or changed. Check the old and new paths before clearing the rename.")
            self.db.execute("DELETE FROM backfill_renames WHERE library=? AND item=?", identity)
            self.db.commit()
        return {"id": key, "status": "rename cleared"}

    def poll(self):
        now = time.monotonic()
        present = set()
        for sport, (root, _) in self.c.routes.items():
            if not root.is_dir():
                LOG.warning("Incoming folder unavailable: %s", root)
                continue
            for path in root.iterdir():
                if path.name.startswith('.') or path.suffix.lower() not in VIDEOS or not path.is_file() or path.is_symlink():
                    continue
                try:
                    key = (sport, path.name)
                    present.add(key)
                    fp = self.fingerprint(path)
                    previous = self.seen.get(key)
                    if previous is None or previous[0] != fp:
                        self.seen[key] = (fp, now)
                    elif now - previous[1] >= self.c.stable_seconds and time.time() - path.stat().st_mtime >= self.c.stable_seconds:
                        self.enqueue(sport, path.name)
                except (OSError, ValueError):
                    continue
        self.seen = {key: value for key, value in self.seen.items() if key in present}

    def retry(self, job_id):
        with self.lock:
            job = self.get_job(job_id)
            if job["status"] not in {"review", "previewed"}:
                raise ValueError("Only review or previewed jobs can be retried")
            source = self.source(job["sport"], job["filename"])
            if self.fingerprint(source) != job["fingerprint"]:
                raise ValueError("File changed; submit a new completion webhook")
            self.update(job_id, status="queued", error=None)
        self.wake.set()
        return self.get_job(job_id)

    def sportarr(self, sport, body):
        if sport not in self.c.routes:
            raise ValueError("sport must be nfl or ufc")
        event = body.get("eventType")
        if event == "Test":
            return {"message": "Sportarr webhook connected; no files queued"}
        if event != "Download":
            return {"message": "Ignored event; only completed imports are accepted"}
        episode = body.get("episodeFile")
        if not isinstance(episode, dict):
            raise ValueError("Sportarr Download payload must include episodeFile")
        filename = episode.get("relativePath") or episode.get("path")
        if not isinstance(filename, str) or not filename:
            raise ValueError("Sportarr payload does not contain a filename")
        # Look ONLY in the configured flat staging folder; never operate on
        # the managed-library path supplied by Sportarr.
        filename = filename.replace("\\", "/").rsplit("/", 1)[-1]
        return self.enqueue(sport, filename)

    def run_once(self):
        with self.lock:
            if self.c.mode in {"poll", "both"} and time.monotonic() - self.last_poll >= self.c.poll_seconds:
                self.poll()
                self.last_poll = time.monotonic()
            rows = self.db.execute("SELECT * FROM jobs WHERE status='queued' ORDER BY id LIMIT 20").fetchall()
        for row in rows:
            self.process(dict(row))
        with self.lock:
            rows = self.db.execute("SELECT * FROM jobs WHERE status='completed' AND notification='pending' AND notify_after<=? LIMIT 10", (time.time(),)).fetchall()
        for row in rows:
            self.notify(dict(row))
        if not self.c.dry_run and (self.game_thumbs or self.plex):
            with self.lock:
                job = self.db.execute(
                    "SELECT * FROM jobs WHERE status='completed' AND metadata='pending' AND metadata_after<=? "
                    "ORDER BY metadata_after, id LIMIT 1", (time.time(),)).fetchone()
            if job:
                self.enrich(dict(job))

    def start(self):
        def loop():
            while not self.stop.is_set():
                self.wake.clear()
                try:
                    self.run_once()
                    self.worker_error = None
                except Exception:
                    self.worker_error = "Worker operation failed; check logs and NAS mounts"
                    LOG.exception("Worker operation failed")
                self.wake.wait(1)
        self.thread = threading.Thread(target=loop, name="organizer", daemon=True)
        self.thread.start()

    def close(self):
        self.stop.set()
        self.wake.set()
        if self.thread:
            self.thread.join()
        self.db.close()


def handler_for(service):
    class Handler(BaseHTTPRequestHandler):
        server_version = "SportsOrganizer/" + VERSION

        def setup(self):
            super().setup()
            self.connection.settimeout(30)

        def log_message(self, format, *args):
            # Do not log headers, tokens, payloads, or untrusted request URLs.
            if self.command == "GET" and self.path == "/health" and len(args) > 1 and args[1] == "200":
                return
            LOG.info("API request from %s", self.client_address[0])

        def respond(self, status, value, cookie=None):
            body = json.dumps(value).encode()
            self.send_body(status, body, "application/json", cookie)

        def send_body(self, status, body, content_type, cookie=None):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            if cookie:
                self.send_header("Set-Cookie", cookie)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        def dispatch(self):
            path = urllib.parse.urlsplit(self.path).path
            if self.command == "GET" and path == "/":
                page = Path(__file__).with_name("dashboard.html").read_bytes().replace(b"__APP_VERSION__", VERSION.encode("ascii"))
                self.send_body(200, page, "text/html; charset=utf-8")
                return
            assets = {"/logo.png": "logo.png", "/favicon.png": "pushover-icon-128.png"}
            if self.command == "GET" and path in assets:
                self.send_body(200, (Path(__file__).with_name("assets") / assets[path]).read_bytes(), "image/png")
                return
            auth = service.dashboard_auth
            session_key, csrf = auth.session(self.headers.get("Cookie", ""))
            try:
                if self.command == "POST" and path == "/dashboard/login":
                    if self.headers.get("X-Dashboard-Login") != "1":
                        self.respond(403, {"error": "Open the dashboard to sign in"})
                        return
                    body = self.read_json()
                    self.respond(*auth.login(body.get("username"), body.get("password")))
                    return
                if self.command == "GET" and path == "/dashboard/session":
                    self.respond(200, {"csrf": csrf})
                    return
                bearer = hmac.compare_digest(self.headers.get("Authorization", "").encode(),
                                             ("Bearer " + service.c.token).encode())
                artwork_preview = re.fullmatch(r"/artwork/preview/(poster|background)/([0-9]{1,4})", path)
                ui_path = path in {"/health", "/jobs", "/preview", "/backfill/preview", "/backfill/apply", "/backfill/completed",
                                   "/library/missing", "/artwork/styles", "/backfill/renames", "/backfill/seasons",
                                   "/backfill/renames/cancel", "/backfill/matches", "/artwork/team-collections",
                                   "/backfill/library",
                                   "/dashboard/logout"} or artwork_preview or re.fullmatch(r"/jobs/\d+(?:/retry(?:-metadata)?)?", path)
                if not bearer and not (session_key and ui_path):
                    self.respond(401, {"error": "Sign in to the dashboard or supply a bearer token"})
                    return
                if self.command == "POST" and (not bearer or path == "/dashboard/logout") and (
                        not csrf or not hmac.compare_digest(self.headers.get("X-CSRF-Token", "").encode(), csrf.encode())):
                    self.respond(403, {"error": "Dashboard request could not be verified"})
                    return
                if self.command == "POST" and path == "/dashboard/logout":
                    self.respond(200, {"signed_out": True}, auth.logout(session_key))
                    return
                if self.command == "GET":
                    if path == "/backfill/library":
                        self.respond(200, {"items": service.backfill_library_items()})
                        return
                    if path == "/artwork/styles":
                        self.respond(200, {**service.artwork_styles(), "available": bool(service.game_thumbs)})
                        return
                    if path == "/artwork/team-collections":
                        self.respond(200, {"items": service.team_collections()})
                        return
                    if path == "/backfill/renames":
                        self.respond(200, {"items": service.backfill_rename_status()})
                        return
                    if path == "/backfill/seasons":
                        self.respond(200, {"seasons": service.backfill_available_seasons()})
                        return
                    if artwork_preview:
                        data, suffix = service.artwork_preview(artwork_preview[1], int(artwork_preview[2]))
                        self.send_body(200, data, "image/png" if suffix == ".png" else "image/jpeg")
                        return
                    if path == "/health":
                        roots = {sport: {"incoming": str(src), "incoming_available": src.is_dir(),
                                         "destination": str(dst), "destination_available": dst.is_dir()}
                                 for sport, (src, dst) in service.c.routes.items()}
                        healthy = bool(service.thread and service.thread.is_alive()) and not service.worker_error and all(
                            r["incoming_available"] and r["destination_available"] for r in roots.values())
                        self.respond(200 if healthy else 503, {"version": VERSION, "healthy": healthy, "dry_run": service.c.dry_run,
                            "watch_mode": service.c.mode, "routes": roots, "worker_error": service.worker_error})
                        return
                    if path == "/jobs":
                        self.respond(200, {"jobs": service.jobs()})
                        return
                    if path == "/library/summary":
                        self.respond(200, service.library_summary())
                        return
                    if path == "/jobs/summary":
                        self.respond(200, service.job_counts())
                        return
                    match = re.fullmatch(r"/jobs/(\d+)", path)
                    if match:
                        self.respond(200, service.get_job(int(match[1])))
                        return
                if self.command == "POST":
                    body = self.read_json()
                    if path == "/artwork/styles":
                        self.respond(200, service.save_artwork_styles(body["poster"], body["background"]))
                        return
                    if path == "/artwork/team-collections":
                        self.respond(200, service.set_collection_logo(body["id"], poster=body.get("poster", True),
                                                                       background=body.get("background", False)))
                        return
                    if path == "/backfill/matches":
                        self.respond(200, {"items": service.search_schedule_matches(body["query"])})
                        return
                    if path == "/preview":
                        self.respond(200, service.preview(body["sport"], body["filename"]))
                        return
                    if path == "/backfill/preview":
                        self.respond(200, service.backfill_preview(body.get("start", 0),
                                                                 body.get("replace_existing", False),
                                                                 body.get("hide_pre_schedule", False),
                                                                 body.get("rename_files", False),
                                                                 body.get("redo_item"), body.get("season"),
                                                                 body.get("date_order", ""), body.get("include_completed", False),
                                                                 body.get("historical_artwork_only", False), body.get("artwork_only", False),
                                                                 body.get("query", ""), body.get("manual_item"), body.get("manual_match"),
                                                                 body.get("library_item"), body.get("metadata_only", False)))
                        return
                    if path == "/backfill/apply":
                        self.respond(200, service.backfill_apply(body["id"], body["signature"],
                                                               body.get("replace_existing", False), body.get("rename_files", False),
                                                               body.get("redo", False),
                                                               body.get("historical_artwork_only", False), body.get("artwork_only", False),
                                                               body.get("manual_match"), body.get("metadata_only", False)))
                        return
                    if path == "/backfill/completed":
                        self.respond(200, service.backfill_completed(body.get("start", 0), body.get("sort", "updated"),
                                                                    body.get("order", "desc")))
                        return
                    if path == "/backfill/renames/cancel":
                        self.respond(200, service.cancel_backfill_rename(body["id"]))
                        return
                    if path == "/library/missing":
                        self.respond(200, service.missing_games(body["season"], body.get("team", "")))
                        return
                    if path == "/webhooks/complete":
                        if body.get("transfer_complete") is not True:
                            raise ValueError("transfer_complete must be true; call only after the transfer finishes")
                        self.respond(202, service.enqueue(body["sport"], body["filename"]))
                        return
                    match = re.fullmatch(r"/webhooks/sportarr/(nfl|ufc)", path)
                    if match:
                        self.respond(202, service.sportarr(match[1], body))
                        return
                    if path == "/scan":
                        with service.lock:
                            service.poll()
                        self.respond(202, {"message": "Scan complete; files must satisfy the stability interval before queueing"})
                        return
                    match = re.fullmatch(r"/jobs/(\d+)/retry-metadata", path)
                    if match:
                        self.respond(202, service.retry_metadata(int(match[1])))
                        return
                    match = re.fullmatch(r"/jobs/(\d+)/retry", path)
                    if match:
                        self.respond(202, service.retry(int(match[1])))
                        return
                self.respond(404, {"error": "Unknown endpoint"})
            except (ValueError, KeyError, TypeError) as exc:
                self.respond(400, {"error": str(exc)})
            except Exception:
                LOG.warning("API operation failed", exc_info=True)
                self.respond(500, {"error": "Operation failed; check service logs"})

        def read_json(self):
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 <= length <= 8192:
                raise ValueError("Request body must be at most 8192 bytes")
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise ValueError("Expected a JSON object")
            return body

        do_GET = dispatch
        do_POST = dispatch

    return Handler


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    service = Organizer(Config.env())
    server = ThreadingHTTPServer(("0.0.0.0", 8080), handler_for(service))
    service.start()
    def shutdown(signum, frame):
        threading.Thread(target=server.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    LOG.info("Started v%s: mode=%s dry_run=%s", VERSION, service.c.mode, service.c.dry_run)
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        server.server_close()
        service.close()


if __name__ == "__main__":
    main()
