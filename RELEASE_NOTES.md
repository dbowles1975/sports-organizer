# Sports Organizer 1.8.6

- Automatically applies Game Thumbs backgrounds to new NFL games when Plex supplies unlocked artwork during its scan.

## Sports Organizer 1.8.5

- Aligns NFL Collections checkboxes with their labels and wraps the controls on narrow screens.

## Sports Organizer 1.8.4

- Adds optional 16:9 logo backgrounds for NFL collections alongside posters.
- Supports bulk poster-only, background-only, or combined updates.

## Sports Organizer 1.8.3

- Attaches an available game poster to NFL completion notifications in Pushover.
- Adds an optional Sports Organizer link using the PUSHOVER_URL setting.

## Sports Organizer 1.8.2

- Adds exclusive Missing and Failed filters to the NFL Library table.
- Adds an authenticated library summary API and matches more existing games by matchup and date.
- Focuses the dashboard description on NFL recordings.

## Sports Organizer 1.8.1

- Adds bottom banners for AFL Championship and Preseason game and collection artwork.
- Lists each failed bulk game update with its title, Plex item ID, and error.

## Sports Organizer 1.8.0

- Organizes the dashboard into NFL Library, NFL Collections, and Artwork Styles, with the running version in the header.
- Shows missing Chiefs games from the available schedule in NFL Library and supports bulk collection poster updates.
- Moves playoff banners to the bottom of posters and backgrounds and recognizes additional historical Super Bowl and Wild Card collection titles.

## Sports Organizer 1.7.4

- Updates Super Bowl I and IV artwork without a schedule match, including short titles and titles using the game year.
- Adds Chiefs logo posters with playoff banners for AFC Wild Card, AFC Divisional, AFC Championship, and Super Bowl collections.

## Sports Organizer 1.7.3

- Adds playoff-round and numbered Super Bowl banners to Game Thumbs posters and backgrounds.
- Applies banners to new game artwork and bulk artwork updates for existing games.

## Sports Organizer 1.7.2

- Matches Super Bowl I and Super Bowl IV for artwork and basic metadata, including titles without team names.
- Selects both Metadata and Artwork when choosing a manual match. Either option can be cleared before applying.

## Sports Organizer 1.7.1

- Generates game posters and backgrounds from team names in Plex titles, filenames, or folders when a schedule match is unavailable.
- Finds Washington games under historical team names and saves manual matches when Plex metadata is already current.
- Centers full team and Chiefs quarterback collection logos on padded portrait posters.

## Sports Organizer 1.7.0

- Combines pending and completed NFL games into one searchable, sortable library table.
- Lets selected games receive independent metadata and artwork updates, including games already completed.
- Reports poster and background uploads separately and accepts the existing spelling `Bucaneers` for matching.

## Sports Organizer 1.6.6

- Searches existing Plex games and saves manually selected NFL schedule matches after applying a preview.
- Uses the Chiefs logo for Highlights posters and offers logo posters for team and Chiefs starting-QB collections.
- Matches Super Bowl names with Roman numerals, reversed teams, calendar years, and Plex edition suffixes while preserving existing Editions.
- Removes Service health and Preview a rename from the dashboard. Their API endpoints remain available.

## Sports Organizer 1.6.5

- Updates existing Plex games in place and removes file and folder renames from backfill.
- Adds Continue without rename to clear legacy rename records when the original video is unchanged.
- Reports poster and background counts separately and identifies failed artwork steps.

## Sports Organizer 1.6.4

- Sorts completed backfills by game date or last update.
- Selects individual completed games across pages or all completed games at once.
- Reapplies artwork and metadata or artwork alone after checking eligible games and asking for confirmation.

## Sports Organizer 1.6.3

- Refreshes dashboard sign-in with a responsive branded card and inline errors.
- Adds a season filter, game-date sorting, and an all-games view with backfill status.
- Adds artwork-only backfill for identifiable historical matchups when you prefer to leave Plex metadata and file paths in place.

## Sports Organizer 1.6.2

- Matches Chiefs preseason games from Wikipedia's schedule table when detailed game summaries are unavailable.
- Enables Game Thumbs artwork for matched historical games using current franchise logos.
- Preserves existing Super Bowl Editions when applying metadata.
- Adds Redo for completed backfills and keeps backfill tables compact with a separate View changes panel.

## Sports Organizer 1.6.1

- Matches historical Chiefs regular-season games using verified Wikipedia game details when the primary schedule has no coverage.
- Keeps the historical opponent name and uses spoiler-free details for Plex summaries.

## Sports Organizer 1.6.0

- Adds opt-in file and folder renames with path previews, destination protection, and a Plex scan before metadata updates.
- Adds separate poster and background style pickers, with Game Thumbs samples and custom style numbers.
- Adds automated jobs, pending and completed backfill, and missing-games views, plus an Update all option and an older-games filter.
- Adds Wikipedia matching for Chiefs preseason games and the 1962 AFL Championship, and recognizes more historical names and playoff spellings.

## Sports Organizer 1.5.0

- Expands backfill to any game in the configured NFL Plex library that matches the schedule.
- Fills missing metadata and artwork by default, with an explicit replacement option for selected games.
- Preserves existing Collections and video files in both modes.
- Identifies games that predate the available schedule as needing a verified historical match.

## Sports Organizer 1.4.0

- Adds username and password sign-in, expiring sessions, and sign-out for the dashboard. Set `DASHBOARD_USERNAME` and `DASHBOARD_PASSWORD_HASH` when upgrading. API clients and Sportarr webhooks continue using `API_TOKEN`.
- Adds the Sports Organizer logo, favicon, and a phone layout with labeled job cards.
- Scans the NFL game folder in Plex after a move and waits 30 seconds by default before checking the exact path and applying metadata. Configure the delay with `PLEX_SCAN_WAIT_SECONDS`.
- Adds missing 16:9 Game Thumbs backgrounds in style 6 while preserving existing Plex backgrounds.
- Recognizes more existing NFL file and folder names during backfill.

## Sports Organizer 1.3.1

- Adds the authenticated `GET /jobs/summary` endpoint for completed and active job totals in compact dashboard widgets.

## Sports Organizer 1.3.0

- Adds a web dashboard for service health, rename previews, job history, and retries.
- Adds read-only Plex previews and selected updates for existing Chiefs games. Backfill preserves video files, existing posters and collections, and manually entered metadata.
- Keeps the existing data mount and API token when upgrading.

## Sports Organizer 1.2.1

- Adds Plex Edition without the season-year prefix.
- Adds spoiler-free NFL summaries with Wikipedia game details for Chiefs games when available, and nflverse as a fallback.
- Adds the opponent and Kansas City's actual starting quarterback to Plex Collections while preserving existing entries.
- Supports metadata retries on completed games without moving the video again.

## Sports Organizer 1.1.4

First GitHub/GHCR release of the previously tested local organizer.

- NFL Sportarr Home vs Away inputs produce Away at Home titles, verified against the schedule.
- Two-digit regular-season weeks in both folder and video names.
- Postseason labels, season-year handling, and numeric Super Bowl names.
- UFC TMDB titles and years; main card, early prelims, and prelims share one event folder.
- NAS verified-copy fallback when protected atomic rename is unsupported; source removed only after verification.
- QNAP-compatible UID 500 / GID 100 defaults, configurable for other NAS accounts.
- Pushover messages now use Sports Organizer as the title and put completion details in the body.
- File-operation errors include the affected path when available.
- Container publishing for linux/amd64 and linux/arm64; test suite runs on Linux and Windows.
- Portainer-ready stack, source archive, logo assets, and explicit roadmap.

## Upgrade from the locally built image

Preserve the existing local application-data directory, NAS mounts, and private credentials. In the existing stack, replace the local image with `ghcr.io/dbowles1975/sports-organizer:1.1.4` (or `:latest`), remove `build: .` and `pull_policy: never` if present, and redeploy with image pulling enabled. Keep user 500:100 and host port 8383.

If the GHCR package is private, configure Portainer registry authentication or make the image package public from its GitHub package settings. The source repository's visibility does not necessarily determine image-package visibility.

The first startup adds no new NAS operations by itself. Existing review/previewed jobs require explicit retry. Do not rename destination folders during copy/verification; wait for completed status or the success notification.

## Not included yet

See ROADMAP.md for remaining work.
