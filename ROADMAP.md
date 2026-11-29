# Project roadmap

Checked items are implemented. Unchecked items are planned and are not included in the running service yet.

## Working organizer

- [x] Docker service, authenticated API, health, job history, previews, scans, retries.
- [x] Sportarr webhooks and optional polling of completed single-video staging copies.
- [x] NFL Home vs Away Sportarr input converted to Away at Home output, using actual schedule dates.
- [x] Season year, two-digit weeks, conference playoff rounds, numeric Super Bowl editions.
- [x] UFC title/year lookup through TMDB; early prelims and prelims in the main event folder.
- [x] Protected moves, NAS verified-copy fallback, restart journal, existing destination protection.
- [x] QNAP account defaults UID 500 / GID 100 (configurable).
- [x] Pushover completion messages with retries and Sports Organizer as the heading.
- [x] Sports Organizer logo and 128x128 transparent Pushover icon.
- [x] GitHub build/release workflow and GHCR image deployment definitions.

## Dashboard and usability

- [x] Authenticated web dashboard backed by the existing API.
- [x] Keep job table headers horizontal and allow horizontal scrolling on narrow screens.
- [x] Username and password sign-in with secure dashboard sessions.
- [x] Logo in the dashboard and favicon derived from the transparent icon.
- [x] Phone layout that shows jobs as labeled cards.
- [ ] Copy/verification byte progress and clear per-stage status.
- [x] Job previews, errors, retry buttons, move status filter and history.
- [ ] Persistent settings, master notification switch, success/error selection, errors-only mode.
- [ ] Independent retry of artwork, Plex, and notification steps without moving videos again.
- [ ] Less routine health-check logging and more detailed failure-stage reporting.
- [ ] Safe configuration/history export without including credentials by default.

## NFL artwork

- [x] Game Thumbs artwork with a configurable base URL, separate poster and background styles, and dashboard previews.
- [x] Save verified JPEG or PNG artwork beside newly organized NFL games.
- [ ] TheSportsDB game-specific landscape artwork, then home-team background fallback, as `background.jpg`.
- [ ] Preserve existing custom artwork by default; separate image failures from video-move success.
- [ ] Verify actual provider coverage and connectivity during implementation.

## NFL-only Plex integration

- [x] Scan the game folder after the move, wait before applying metadata, and match the exact mapped Plex path.
- [x] Title and sort title equal filename without extension, retaining hyphens.
- [x] Edition equals title with the season-year prefix removed (including postseason labels).
- [x] Content rating `E`; studio `NFL`.
- [x] Spoiler-free summary with source attribution.
- [x] Collections for the Chiefs’ opponent and Kansas City’s actual starting quarterback when verified.
- [ ] Preserve pre-existing collections; lock edited metadata fields where supported.
- [ ] Apply poster/background through Plex; retry failed metadata tasks independently.
- [ ] Stack settings for Plex URL, private token, library ID, and organizer-to-Plex path mapping.
- [ ] Keep UFC on its existing TMDB workflow. Edition changes require Plex Pass.

## Existing and historical media

- [x] Read-only backfill preview and explicit apply, with separate pending and completed views.
- [x] Preserve manual metadata/artwork unless replacement is explicitly selected.
- [x] Opt-in backfill renames with protected destination checks and a Plex scan before updating metadata.
- [x] Check for missing games in the Plex library against a selected nflverse season.
- [ ] Establish historical sources for games before 1999; do not assume modern playoff formats.
- [ ] Historical franchise names and actual home starting QB; flag missing/ambiguous records instead of guessing.
- [ ] Test representative games across decades before processing the full collection.

## Input workflow

Sportarr standardizes downloaded releases. Sports Organizer processes separate completed library copies, not active torrent seeding data. Direct `.torrent` downloading and hardlink seeding management are outside the implemented scope.
