# Tag

A small self-hosted web app that keeps your movie and TV library's metadata complete. Point it at your media folders and it fills in whatever is missing, in the file names Kodi, Jellyfin, Emby and Plex (with local assets) understand:

- **Movies:** `movie.nfo`, `clearlogo.png`, `poster.jpg`, `fanart.jpg`
- **TV shows:** `tvshow.nfo`, `clearlogo.png`, `poster.jpg`, `fanart.jpg`, `banner.jpg`, `seasonNN-poster.jpg` (and season banners when one exists), plus each episode's `<video>.nfo` and `<video>-thumb.jpg`

Artwork comes from [fanart.tv](https://fanart.tv), [TMDB](https://www.themoviedb.org) and [TheTVDB](https://thetvdb.com); NFO details from TMDB and TheTVDB.

![Tag's library page](screenshot.png)

## What it does

- **Fills in, never replaces.** Tag creates files that don't exist, and never replaces a picture you already have.
- **Completes the NFOs you have.** If a movie, show or episode NFO lacks its cast, rating, director, writers, runtime or other details, Tag adds them. It only adds: what is already in the file is never changed, the result is checked against the original before it is saved, and the old file is kept in Earlier versions. A detail you take out again stays out. An episode is completed only when its title or air date confirms that TMDB means the same one. Movie and show ratings are IMDb's when Radarr or Sonarr is connected and knows them; episode ratings are IMDb's from the ratings file IMDb publishes daily. Otherwise they are TMDB's. Movies and shows also get a link to their YouTube trailer (TMDB's, else Radarr's or TheTVDB's, else a season's, and only one that still plays). If there is none yet, Tag keeps looking: weekly at first, later monthly. This needs a TMDB key and automatic filling; Settings › Complete existing NFOs turns it off.
- **Works as things arrive.** New movie folders and new episodes are filled in about a minute after they settle. Anything no provider has yet is checked again daily for a week, then weekly, then monthly.
- **Lets you choose.** Each title opens to its details: clear logo, poster, background and NFO, and for shows each season (season posters and banners, then each episode's picture and NFO). Missing items are buttons that open the right picker. Pick from every option the providers have, or upload your own.
- **Marks TV intros and credits.** Each episode gets an `.edl` file with its intro and, when Tag is sure, where its credits start (each as `start end 3`), so players that read .edl files can offer Skip or move on to the next episode. Tag listens for the theme and closing music the episodes of a season share, so the times fit your own files (needs `fpcalc` and `ffmpeg`, included in the Docker image; under a minute per episode on a small NAS, once). When listening can't tell, it asks the free community databases TheIntroDB and IntroDB. Settings › TV intros and credits turns it off.
- **Gets only the artwork you want.** In Settings, each kind (clear logos, posters, backgrounds, banners, season posters, season banners, episode pictures) is set to Get or Off. A kind that is off is not fetched and not counted as missing.
- **Cleans up what you switched off.** Settings can remove the files of kinds that are off: it counts them first, asks once, and only removes files with the names Tag uses. A copy of each goes to Earlier versions, so any of them can be put back.
- **Edits NFOs safely.** The NFO editor changes only the fields you edit and keeps everything else in the file. "Fill from TMDB/TheTVDB" proposes values; "Edit XML" edits the file directly.
- **Keeps backups.** Whenever Tag replaces a file because you asked it to, the old one is kept in its data folder. Each title's Earlier versions lists them, and you can put one back. Settings shows how much space these copies take, and can delete them for good when you no longer want them.
- **Easy to pick up again.** The front page says how many titles need attention and what is missing; searches, filters and open titles are in the address, so Back, Forward and reloading keep your place.
- **Stays quick with a big library.** The lists load 100 titles at a time and fetch more as you scroll. Search, filters and sorting still cover the whole library.
- **Shows what's missing.** Each row lists what's missing, and the Needs attention filter shows only incomplete titles. The Movies and TV Shows buttons have a green or red light for the health of their folders.
- **Light and dark.** Tag follows your system's light or dark appearance, or you can pick one in Settings.

## Before you start

- **Your own API keys** (all free for personal use, check each site's terms):
  - fanart.tv: a personal API key from your [fanart.tv account](https://fanart.tv/get-an-api-key/)
  - TMDB: an API key or read access token from your [TMDB account settings](https://www.themoviedb.org/settings/api)
  - TheTVDB: an API key from [TheTVDB](https://thetvdb.com/api-information)
- **Folders named the usual way:** one folder per movie (`Inception (2010)/Inception (2010).mkv`), one per show with `Season 1` or `Specials` folders and `S01E02` in episode file names. Existing NFOs with TMDB, IMDb or TVDB IDs are used first; otherwise Tag searches by the folder's title and year and asks you when it isn't sure. A TVDB ID in a show's folder name (`tvdb-355567`) also works.
- **Docker** (Docker Compose), on a NAS or any always-on computer. Tag is light: it runs comfortably with a 192 MB memory limit and uses almost no CPU when idle.

## Install

```bash
git clone https://github.com/dsnyder-cloud/tag.git
cd tag
mkdir -p data
```

Edit `compose.yaml`:

1. Under `volumes`, change `/path/to/your/media` to the folder that holds your `Movies` and `TV Shows` folders.
2. Set `user` to the user and group that own your media (run `id` on the server and use the `uid:gid` numbers it shows for the account that owns your media). Tag writes its files as this user.

Then:

```bash
docker compose up -d --build
```

Open `http://YOUR-SERVER-ADDRESS:8787`, click the gear, and:

1. Paste your three API keys and press **Check keys**.
2. Under **Folders to watch**, check the folders and whether each is Movies or TV Shows (add more with **Add a folder**).
3. Save. Tag scans the folders and starts filling in. You can watch the rows change.

To stop automatic filling, set **Fill in missing items** to Only when I ask in Settings; everything is then done only when you press a button.

## Important: home network only

Tag has **no login**. Anyone who can open its page can change files in your media folders. Run it on your home network only and don't expose its port to the internet (no port forwarding). If you want to reach it from outside, use a VPN to your home network.

Tag only answers requests addressed to an IP address or `localhost`. If you open it by a host name, add that name to `TAG_ALLOWED_HOSTS` in `compose.yaml`.

## Radarr and Sonarr

If you use them, turn off their metadata (Settings › Metadata in each), or they may rewrite NFOs and pictures that Tag filled in or you edited. Tag can also use them to identify folders and for IMDb ratings: uncomment the `RADARR_*` and `SONARR_*` lines in `compose.yaml` and put each API key in a file in `./secrets`.

## Updating

```bash
git pull
docker compose up -d --build
```

Settings, backups and the library state are in `./data`.

**Updating from 1.10.0 or 1.11.0:** once, TMDB ratings that Tag itself added to episodes are replaced by IMDb's where IMDb has one (TMDB's stays in the file as the second rating). Ratings from anywhere else are left alone, and the old files are kept.

**Updating from a version before 1.10.0:** Tag now also adds missing details to NFO files you already have, and starts about a minute after the update. The old files are kept in `./data/backups`. If you don't want this, set `"details": false` in `./data/settings.json` before updating (create the file with `{"details": false}` if it isn't there), or turn off **Complete existing NFOs** in Settings.

## Development

Python 3.9 or newer (the container uses 3.13) and one package, Pillow (pinned in `requirements.txt`); no frontend build step. Run the tests with:

```bash
python3 -m unittest discover -s tests
```

## Credits and licence

Tag is a personal side project, shared as-is under the [MIT licence](LICENSE). It is not affiliated with fanart.tv, TMDB, TheTVDB or IMDb.

Intro times come from TheIntroDB (theintrodb.org) and IntroDB (introdb.app); Tag sends them only each show's TheTVDB/IMDb id and the season and episode numbers. This product uses the TMDB API but is not endorsed or certified by TMDB. Metadata and artwork are also provided by TheTVDB (please consider supporting them) and fanart.tv; images remain the property of their creators. Episode ratings: information courtesy of IMDb (https://www.imdb.com), used with permission, from its [non-commercial datasets](https://developer.imdb.com/non-commercial-datasets/), which are for personal, non-commercial use only.
