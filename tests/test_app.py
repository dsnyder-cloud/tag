import gzip
import hashlib
import http.client
import http.server
import json
import os
from pathlib import Path
import re
import shutil
import struct
import tempfile
import time
import threading
import unittest
from unittest import mock
import urllib.parse
import zlib

import app


def png(red=100):
    def chunk(kind, value):
        return struct.pack(">I", len(value)) + kind + value + struct.pack(">I", zlib.crc32(kind+value) & 0xffffffff)
    return app.PNG_SIGNATURE + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 1, 8, 6, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(bytes([0, red, 0, 0, 255, 0, 0, 0, 0]))) + chunk(b"IEND", b"")


def jpeg(width=1920, height=1080, fill=b"pixels"):
    sof = b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, height, width, 1) + b"\x01\x11\x00"
    return b"\xff\xd8" + b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00" + sof + b"\xff\xda" + struct.pack(">H", 8) + b"\x01\x01\x00\x00\x3f\x00" + fill + b"\xff\xd9"


def candidate(identifier="1", lang="en", width=800, height=310, likes=2):
    return {"id": identifier, "lang": lang, "width": str(width), "height": str(height), "likes": str(likes), "url": "https://assets.fanart.tv/fanart/movies/1/hdmovielogo/test.png"}


class FakeServices:
    def __init__(self):
        self.art = {"movie": app.rank_candidates({"hdmovielogo": [candidate()]}), "tv": app.rank_candidates({"hdtvlogo": [candidate()]}, "tv")}
        self.lookup = []
        self.existing = []
        self.calls = []
        self.failure = None
    def artwork(self, identity, media_type="movie"):
        self.calls.append((identity, media_type))
        if self.failure:
            raise self.failure
        return self.art[media_type]
    def download(self, url):
        return png()
    def fanart_payload(self, identity, media_type="movie"):
        self.calls.append(("fanart.tv", identity, media_type))
        image = lambda i, w, h, lang="", **extra: {"id": i, "url": "https://assets.fanart.tv/fanart/" + i + ".jpg", "width": str(w), "height": str(h), "likes": "1", "lang": lang, **extra}
        if media_type == "tv":
            return {"showbackground": [image("41", 1920, 1080)], "tvposter": [image("21", 1000, 1426, "en")], "tvbanner": [image("22", 1000, 185, "en")],
                    "seasonposter": [image("31", 1000, 1426, "en", season="1"), image("32", 1000, 1426, "en", season="2")], "seasonbanner": [image("33", 1000, 185, "en", season="1")]}
        return {"moviebackground": [image("7", 1920, 1080)], "movie4kbackground": [image("8", 3840, 2160)],
                "movieposter": [image("9", 1000, 1426, "en"), image("10", 2000, 2852, "fr")]}
    def tmdb_images(self, identity, media_type="movie", tmdb_hint=None, season=None, episode=None):
        self.calls.append(("TMDB", identity, media_type, tmdb_hint, season, episode))
        if getattr(self, "tmdb_error", None):
            raise self.tmdb_error
        return {"backdrops": [{"file_path": "/abcdEF12.jpg", "width": 2560, "height": 1440, "vote_count": 9, "iso_639_1": None}],
                "posters": [{"file_path": "/posterAB12.jpg", "width": 2000, "height": 3000, "vote_count": 3, "iso_639_1": "en"}],
                "stills": [{"file_path": "/stillAB12.jpg", "width": 1920, "height": 1080, "vote_count": 1, "iso_639_1": None}]}
    def tvdb_series_artworks(self, tvdb_id):
        self.calls.append(("TheTVDB", tvdb_id))
        return [{"id": 5, "type": 2, "image": "https://artworks.thetvdb.com/banners/posters/x.jpg", "thumbnail": "https://artworks.thetvdb.com/banners/posters/x_t.jpg", "width": 680, "height": 1000, "language": "eng"},
                {"id": 6, "type": 1, "image": "https://artworks.thetvdb.com/banners/graphical/b.jpg", "width": 758, "height": 140, "language": "eng"},
                {"id": 7, "type": 2, "image": "https://evil.example/x.jpg", "width": 680, "height": 1000}]
    def tvdb_season(self, tvdb_id, season):
        self.calls.append(("TheTVDB season", tvdb_id, season))
        return {"id": 99, "artwork": [{"id": 8, "type": 7, "image": "https://artworks.thetvdb.com/banners/seasons/s1.jpg", "width": 680, "height": 1000, "language": "eng"}],
                "episodes": [{"id": 700, "number": 1, "name": "Le pilote", "aired": "2021-09-24", "overview": "Premier.", "runtime": 60, "image": "https://artworks.thetvdb.com/banners/episodes/1/700.jpg"},
                             {"id": 701, "number": 2, "name": "Preparing to Live", "image": "https://artworks.thetvdb.com/banners/episodes/1/701.jpg"}]}
    def tvdb_series(self, tvdb_id):
        return {"name": "Fondation", "year": "2021", "firstAired": "2021-09-24", "overview": "Original", "status": {"name": "Continuing"}, "genres": [{"name": "Drama"}],
                "originalNetwork": {"name": "Apple TV+"}, "remoteIds": [{"sourceName": "IMDB", "id": "tt0804484"}], "contentRatings": [{"country": "usa", "name": "TV-14"}]}
    def tvdb_translation(self, record, identity):
        return {"series": {"name": "Foundation", "overview": "English overview."}, "episodes": {"name": "The Emperor's Peace", "overview": "Hari Seldon."}}.get(record, {})
    def trailer(self, kind, tmdb_id, data, tvdb_id=None):
        self.trailers_asked = getattr(self, "trailers_asked", 0) + 1
        found = app.tmdb_videos(data.get("videos"))
        return "plugin://plugin.video.youtube/play/?video_id=" + found[0] if found else ""
    def tmdb_details(self, identity, tmdb_hint=None):
        return {"id": 550, "title": "Fight Club", "original_title": "Fight Club", "release_date": "1999-10-15", "tagline": "Mischief.", "overview": "A ticking bomb.", "runtime": 139,
                "imdb_id": "tt0137523", "genres": [{"name": "Drama"}], "production_companies": [{"name": "Fox 2000"}], "production_countries": [{"name": "United States of America"}],
                "credits": {"crew": [{"name": "David Fincher", "job": "Director", "department": "Directing"}, {"name": "Jim Uhls", "job": "Screenplay", "department": "Writing"}]},
                "release_dates": {"results": [{"iso_3166_1": "US", "release_dates": [{"certification": "R"}]}]}}
    def download_fanart(self, url):
        self.calls.append(("download", url))
        return jpeg(3840, 2160, url.encode())
    def radarr_movies(self, media_type="movie"):
        return self.existing
    def matches(self, movie):
        return self.lookup
    def imdb_ready(self):
        return True
    def imdb_episode(self, tmdb_id, tvdb_id, found, at, title, aired):
        return ""
    def imdb_rating(self, imdb_id):
        return []


class TestTag(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="tag-unit-", dir=os.environ.get("TMPDIR"))
        self.base = Path(self.temp.name)
        self.root, self.tv, self.data = self.base/"Movies", self.base/"TV Shows", self.base/"data"
        self.root.mkdir()
        self.tv.mkdir()
        self.services = FakeServices()
        self.application = None
    def tearDown(self):
        if self.application:
            self.application.close()
        self.temp.cleanup()
    def create_app(self, **kwargs):
        self.application = app.App(self.root, self.data, self.services, tv_root=kwargs.pop("tv_root", False), **kwargs)
        return self.application
    def movie(self, name="Example (2020)", nfo=True):
        folder = self.root/name
        folder.mkdir()
        (folder/"movie.mkv").write_bytes(b"movie-fixture")
        if nfo:
            (folder/"movie.nfo").write_text('<movie><title>Example</title><year>2020</year><uniqueid type="tmdb">550</uniqueid></movie>')
        return folder
    def series(self, name="Foundation (2021)", nfo=True):
        folder = self.tv/name
        folder.mkdir()
        season = folder/"Season 01"
        season.mkdir()
        (season/"S01E01.mkv").write_bytes(b"episode-fixture")
        if nfo:
            (folder/"tvshow.nfo").write_text('<tvshow><title>Foundation</title><year>2021</year><uniqueid type="tvdb">366972</uniqueid></tvshow>')
        return folder
    def settled(self, service):
        service.scan(now=100)
        service.scan(now=161)
        return service.library()["movies"][0]
    def test_library_pages_search_filter_and_sort_on_the_server(self):
        names = [f"Film {n} ({2000 + n})" for n in range(1, 251)] + ["Été (1999)", "rocky 2 (1979)", "Rocky 10 (2030)"]
        for name in names:
            self.movie(name, nfo=False)
        self.series()
        service = self.create_app(auto_fetch=False, tv_root=self.tv)
        service.scan(now=100)
        service.scan(now=161)  # settled, so nothing is being worked on
        page = service.library("movie")
        self.assertEqual((len(page["movies"]), page["total"], page["offset"], page["stats"]["all"]), (100, 253, 0, 253))
        self.assertTrue(all(m["media_type"] == "movie" for m in page["movies"]))
        titles = [m["folder"] for m in service.library("movie", limit="all")["movies"]]
        self.assertEqual(titles[:3], ["Été (1999)", "Film 1 (2001)", "Film 2 (2002)"])  # accents ignored, numbers by value
        self.assertLess(titles.index("rocky 2 (1979)"), titles.index("Rocky 10 (2030)"))
        second = service.library("movie", offset=100, limit=100)["movies"]
        self.assertEqual([m["folder"] for m in second], titles[100:200])
        self.assertEqual(len(service.library("movie", offset=200, limit=100)["movies"]), 53)
        found = service.library("movie", q="  ROCKY ")
        self.assertEqual(([m["folder"] for m in found["movies"]], found["total"], found["stats"]["all"]), (["rocky 2 (1979)", "Rocky 10 (2030)"], 2, 253))
        self.assertEqual(found["view"], {"q": "ROCKY", "filter": "all", "sort": "title"})
        self.assertEqual(found["stats"]["results"]["titles"], 2)  # Fill for these results, counted over all of them
        self.assertEqual(len(found["stats"]["results"]["ids"]), 2)
        self.assertNotIn("results", page["stats"])
        self.assertEqual(service.library("movie", q="1979")["total"], 1)  # the year and folder are searched too
        self.assertEqual(page["stats"]["attention"], 253)  # no NFO, logo, poster or background yet
        self.assertEqual(page["stats"]["fill"]["titles"], 253)
        self.assertEqual(page["stats"]["fill"]["assets"]["nfo"], 253)
        self.assertEqual(service.library("movie", filter="person")["total"], 0)
        tv = service.library("tv")
        self.assertEqual(([m["folder"] for m in tv["movies"]], tv["stats"]["all"]), (["Foundation (2021)"], 1))
        with self.assertRaises(app.TagError):
            service.library("music")
        newest = service.library("movie", sort="added", limit="all")["movies"]
        self.assertEqual(sorted(newest, key=lambda m: -m["added"]), newest)
        movie_id = service.library("movie", limit="all")["movies"][-1]["id"]
        self.assertEqual([m["id"] for m in service.library("movie", limit=1, include=[movie_id])["extra"]], [movie_id])
        self.assertEqual(len(service.library()["movies"]), 254)  # with no media type: everything, as before
    def test_library_list_is_worked_out_again_only_after_a_change(self):
        self.movie()
        service = self.create_app(auto_fetch=False)
        service.scan(now=100)
        self.assertIs(service._library_rows(), service._library_rows())
        before = service._library_rows()
        movie = service.get(before[0]["item"]["id"])
        movie["status"] = "needs_match"
        with service.lock:
            service._save(movie)
        after = service.library("movie")
        self.assertEqual((after["stats"]["person"], after["movies"][0]["status"]), (1, "needs_match"))
        self.assertIsNot(service._library_rows(), before)
    def test_a_scan_that_finds_nothing_new_writes_nothing(self):
        # 1.13.2: a scan used to store every title again each minute (one disk commit each) and rebuild the list.
        self.movie()
        self.movie("Other (2001)")
        self.series()
        service = self.create_app(auto_fetch=False, tv_root=self.tv)
        service.scan(now=100)
        service.scan(now=200)  # settled: the status changes, so this one writes
        writes, revision, rows = service.db.total_changes, service.revision, service._library_rows()
        service.scan(now=300)
        self.assertEqual((service.db.total_changes - writes, service.revision), (0, revision))
        self.assertIs(service._library_rows(), rows)
        movie = service.get(rows[0]["item"]["id"])
        self.assertFalse(service._save(dict(movie)))  # the same title again: not written
        movie["status"] = "needs_match"
        service.wake.clear()
        self.assertTrue(service._save(movie))
        self.assertEqual(service.db.total_changes - writes, 1)
        self.assertTrue(service.wake.is_set())  # a real change wakes the worker
    def test_after_a_fill_only_that_title_is_looked_at_again(self):
        self.movie()
        show = self.series()
        service = self.create_app(auto_fetch=False, tv_root=self.tv)
        service.scan(now=100)
        show_id = next(m["id"] for m in service.library()["movies"] if m["media_type"] == "tv")
        movie_id = next(m["id"] for m in service.library()["movies"] if m["media_type"] == "movie")
        self.assertEqual(service.get(show_id)["missing_thumbs"], 1)
        (show/"Season 01"/"S01E01-thumb.jpg").write_bytes(jpeg(400, 225))
        (self.root/"Example (2020)"/"fanart.jpg").write_bytes(jpeg(1920, 1080))
        movie_before = service.get(movie_id)
        with mock.patch.object(app, "scan_movies", wraps=app.scan_movies) as movies:
            self.assertTrue(service.rescan_title(show_id, now=200))
        movies.assert_not_called()  # the movie library is not walked
        self.assertEqual(service.get(show_id)["missing_thumbs"], 0)
        self.assertEqual(service.get(movie_id), movie_before)  # other titles untouched until the next scan
        self.assertTrue(service.rescan_title(movie_id, now=200))
        self.assertTrue(service.get(movie_id)["has_fanart"])
        shutil.rmtree(show)
        self.assertFalse(service.rescan_title(show_id, now=300))  # folder gone: the regular scan deals with it
        self.assertFalse(service.rescan_title("0" * 24))
    def test_idle_worker_rests_and_new_work_wakes_it(self):
        self.movie()
        service = self.create_app(auto_fetch=False)
        service.scan(now=100)
        looks = []
        service.process_one = lambda: looks.append(time.time()) and False
        service.fill_one = service.warm_thumbnail = service.details_one = lambda *a, **k: False
        service.WORKER_IDLE = 30
        service.scan = lambda *a, **k: None
        service.start()
        self.addCleanup(service.close)
        time.sleep(1.5)
        self.assertEqual(len(looks), 1)  # it used to look every second
        movie = service.get(service.library()["movies"][0]["id"])
        movie["status"] = "queued"
        service._save(movie)
        deadline = time.time() + 5
        while len(looks) < 2 and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(len(looks), 2)  # a change is looked at at once
    def test_library_page_is_not_sent_again_when_unchanged(self):
        self.movie()
        service = self.create_app(auto_fetch=False)
        service.scan(now=100)
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), app.handler_for(service))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        def get(path, headers=None):
            client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=30)
            client.request("GET", path, headers=headers or {})
            response = client.getresponse()
            result = (response.status, response.getheader("ETag"), response.getheader("Cache-Control"), response.read())
            client.close()
            return result
        try:
            status, etag, cache, body = get("/api/library?media=movie&limit=100")
            self.assertEqual((status, cache, len(json.loads(body)["movies"])), (200, "no-store", 1))
            self.assertEqual(get("/api/library?media=movie&limit=100", {"If-None-Match": etag})[:1], (304,))
            self.assertEqual(get("/api/library?media=movie&limit=100", {"If-None-Match": '"other"'})[0], 200)
            self.assertEqual(get("/api/library?media=books")[0], 400)
            status, etag, cache, body = get("/api/library")
            self.assertEqual((status, etag, cache), (200, None, "no-store"))  # the old whole-library answer is unchanged
        finally:
            server.shutdown()
            server.server_close()
    def test_normalization_preserves_non_latin_titles(self):
        self.assertEqual(app.normalized("Amélie"),app.normalized("Amelie"))
        self.assertNotEqual(app.normalized("東京物語"),app.normalized("七人の侍"))
    def test_nfo_xml_and_trailing_url(self):
        path = self.base/"file.nfo"
        path.write_text('junk<movie><title>A &amp; B</title><uniqueid type="tmdb">42</uniqueid></movie>\nhttps://www.imdb.com/title/tt1234567/')
        self.assertEqual(app.read_nfo(path), {"title": "A & B", "tmdb_id":42, "imdb_id":"tt1234567", "source":"nfo"})
    def test_nfo_untyped_id_is_not_assumed_tmdb(self):
        path = self.base/"file.nfo"
        path.write_text('<movie><id>42</id></movie>')
        self.assertNotIn("tmdb_id", app.read_nfo(path))
    def test_nfo_tvdb(self):
        path = self.series()/"tvshow.nfo"
        self.assertEqual(app.read_nfo(path, "tv")["tvdb_id"], 366972)
    def test_folder_identity(self):
        identity = app.folder_identity("Dune.2021.2160p {tmdb-438631}")
        self.assertEqual((identity["title"], identity["year"], identity["tmdb_id"]), ("Dune", 2021, 438631))
    def test_numeric_titles_preserved_when_parsing_release_year(self):
        for folder, title, year in (("2001 A Space Odyssey (1968)", "2001 A Space Odyssey",1968), ("1917 (2019)","1917",2019), ("1917", "1917",None), ("2001.A.Space.Odyssey.1968.1080p", "2001 A Space Odyssey",1968), ("Blade Runner 2049 (2017)","Blade Runner 2049",2017), ("Blade Runner 2049","Blade Runner 2049",None)):
            identity = app.folder_identity(folder)
            self.assertEqual((identity["title"],identity["year"]),(title,year))
    def test_malformed_candidate_url_does_not_break_worker(self):
        image = candidate()
        image["url"] = "https://assets.fanart.tv:invalid/fanart/a.png"
        self.assertEqual(app.rank_candidates({"hdmovielogo":[image]}), [])
    def test_unexpected_provider_error_is_retryable(self):
        self.movie()
        service = self.create_app()
        movie = self.settled(service)
        self.services.failure = ValueError("malformed provider data")
        self.assertTrue(service.process_one())
        self.assertEqual(service.get(movie["id"])["status"], "error")

    def test_scan_nested_movies_ignores_symlinks_and_metadata(self):
        folder = self.movie()
        (self.root/"@eaDir").mkdir()
        (self.root/"@eaDir"/"oops.mkv").write_bytes(b"x")
        (self.root/"Linked").symlink_to(folder, target_is_directory=True)
        (folder/"Extras").mkdir()
        (folder/"Extras"/"extra.mkv").write_bytes(b"x")
        rows, errors = app.scan_movies(self.root)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["tmdb_id"], 550)
        self.assertEqual(errors, [])
    def test_root_movies_rejected_instead_of_shared_logo(self):
        (self.root/"Movie.mp4").write_bytes(b"x")
        rows, errors = app.scan_movies(self.root)
        self.assertEqual(rows, [])
        self.assertTrue(errors)
    def test_tv_is_series_not_episodes(self):
        self.series()
        (self.tv/"Season 02").mkdir()
        rows, errors = app.scan_tv(self.tv)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["media_type"], "tv")
        self.assertEqual(rows[0]["tvdb_id"], 366972)
        self.assertEqual(errors, [])
    def test_rank_language_hd_area_likes(self):
        results = app.rank_candidates({"hdmovielogo": [candidate("de", "de", 5000), candidate("neutral", "00", 3000), candidate("small", "en", 500, likes=100), candidate("large", "en", 1000)], "movielogo": [candidate("standard", "en", 2000)]})
        self.assertEqual([c["id"] for c in results], ["large", "small", "standard", "neutral", "de"])
        self.assertTrue(results[0]["recommended"])
        self.assertEqual(sum(c["recommended"] for c in results), 1)
    def test_tv_rank_uses_tv_logo_fields_only(self):
        rows = app.rank_candidates({"hdmovielogo":[candidate("wrong")], "hdtvlogo":[candidate("hd")], "clearlogo":[candidate("sd")]}, "tv")
        self.assertEqual([row["id"] for row in rows], ["hd", "sd"])
    def test_other_languages_never_auto_selected(self):
        rows = app.rank_candidates({"hdmovielogo":[candidate("foreign", "fr")]})
        self.assertFalse(rows[0]["recommended"])
    def test_unsafe_artwork_urls_rejected(self):
        image = candidate()
        image["url"] = "https://evil.example/a.png"
        self.assertEqual(app.rank_candidates({"hdmovielogo":[image]}), [])
    def test_png_structure_and_pixels(self):
        self.assertEqual(app.validate_png(png()), (2,1))
        for data in (b"not png", png()[:-4], png()+b"junk", png()[:45]+b"BAD"+png()[48:]):
            with self.assertRaises(app.TagError):
                app.validate_png(data)
    def test_install_missing_preserves_existing(self):
        folder = self.movie()
        (folder/"clearlogo.png").write_bytes(png(10))
        changed = app.install_logo(self.root, folder.name, self.data, "abc", png(20))
        self.assertFalse(changed)
        self.assertEqual((folder/"clearlogo.png").read_bytes(), png(10))
    def test_replace_saves_recoverable_backup(self):
        folder = self.movie()
        (folder/"clearlogo.png").write_bytes(png(10))
        app.install_logo(self.root, folder.name, self.data, "abc", png(20), replace=True)
        self.assertEqual((folder/"clearlogo.png").read_bytes(), png(20))
        backups = list((self.data/"backups"/"abc").glob("*.png"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), png(10))
    def test_failed_png_never_replaces_logo(self):
        folder = self.movie()
        (folder/"clearlogo.png").write_bytes(png(10))
        with self.assertRaises(app.TagError):
            app.install_logo(self.root, folder.name, self.data, "abc", b"damaged", replace=True)
        self.assertEqual((folder/"clearlogo.png").read_bytes(), png(10))
    def test_symlink_logo_and_folder_rejected(self):
        folder = self.movie()
        outside = self.base/"outside.png"
        outside.write_bytes(b"preserve me")
        (folder/"clearlogo.png").symlink_to(outside)
        with self.assertRaises(app.TagError):
            app.install_logo(self.root, folder.name, self.data, "abc", png(), replace=True)
        (self.root/"linked").symlink_to(self.base, target_is_directory=True)
        with self.assertRaises(app.TagError):
            app.install_logo(self.root, "linked", self.data, "abc", png())
        self.assertEqual(outside.read_bytes(), b"preserve me")
    def test_scan_settling_and_auto_download(self):
        folder = self.movie()
        service = self.create_app()
        service.scan(now=100)
        self.assertEqual(service.library()["movies"][0]["status"], "waiting")
        service.scan(now=159)
        self.assertFalse(service.process_one())
        service.scan(now=161)
        self.assertTrue(service.process_one())
        self.assertEqual(service.library()["counts"], {"total":1,"present":1,"missing":0})
        self.assertEqual((folder/"clearlogo.png").read_bytes(), png())
        self.assertEqual(self.services.calls, [(550,"movie")])
    def test_chosen_logo_is_added_after_a_scan_forgets_the_offered_ones(self):
        folder = self.series()  # no clearlogo.png yet
        service = self.create_app(auto_fetch=False, tv_root=self.tv)
        show = self.settled(service)
        self.assertEqual([c["id"] for c in service.candidates(show["id"])], ["1"])  # the picker opens
        (folder/"Season 01"/"S01E02.mkv").write_bytes(b"new-episode")  # an episode arrives meanwhile
        service.scan(now=200)
        self.assertEqual(service.get(show["id"])["candidates"], [])
        service.queue(show["id"], False, "1")  # Add clear logo
        self.assertEqual(service.get(show["id"])["status"], "queued")
        self.assertTrue(service.process_one())
        self.assertEqual((folder/"clearlogo.png").read_bytes(), png())
        with self.assertRaises(app.TagError) as gone:
            service.queue(show["id"], True, "999")
        self.assertEqual(gone.exception.status, 409)
    def test_existing_logo_not_automatically_replaced(self):
        folder = self.movie()
        (folder/"clearlogo.png").write_bytes(png(10))
        service = self.create_app()
        self.settled(service)
        self.assertFalse(service.process_one())
        self.assertEqual((folder/"clearlogo.png").read_bytes(), png(10))
    def test_nfo_arrives_later_clears_needs_match(self):
        folder = self.movie(nfo=False)
        service = self.create_app()
        movie = self.settled(service)
        service.process_one()
        self.assertEqual(service.get(movie["id"])["status"], "needs_match")
        (folder/"movie.nfo").write_text('<movie><uniqueid type="tmdb">55</uniqueid></movie>')
        service.scan(now=200)
        service.scan(now=261)
        service.process_one()
        self.assertEqual(self.services.calls[-1], (55,"movie"))
    def test_exact_matching_is_conservative_and_handles_sonarr_year(self):
        movie = {"title":"Foundation", "year":2021}
        right = {"title":"Foundation (2021)","year":2021,"tvdb_id":366972}
        self.assertEqual(app.select_match(movie,[right]), right)
        self.assertIsNone(app.select_match(movie,[right,right]))
        self.assertIsNone(app.select_match(movie,[{**right,"year":1999}]))
    def test_radarr_path_identity(self):
        self.movie(nfo=False)
        service = self.create_app()
        self.services.existing = [{"path":"/movies/Example (2020)","tmdbId":99}]
        movie = self.settled(service)
        self.assertEqual(service.resolve(service.get(movie["id"])), (99,"radarr"))
    def test_tv_lookup_and_media_specific_ids(self):
        self.movie()
        self.series(nfo=False)
        self.services.lookup = [{"title":"Foundation (2021)","year":2021,"tvdb_id":366972}]
        service = self.create_app(tv_root=self.tv)
        self.settled(service)
        self.assertEqual(service.library()["counts"]["total"], 2)
        while service.process_one():
            pass
        self.assertEqual(set(self.services.calls), {(550,"movie"),(366972,"tv")})
    def test_manual_override_survives_restart(self):
        self.movie(nfo=False)
        service = self.create_app()
        movie = self.settled(service)
        service.match(movie["id"], 123)
        service.close()
        self.application = None
        service = self.create_app()
        self.assertEqual(service.get(movie["id"])["override"], 123)
    def test_retry_no_art_and_network_delay(self):
        self.assertEqual(app.retry_delay(1, app.TagError("missing",404)),86400)
        self.assertEqual(app.retry_delay(1),60)
        self.assertEqual(app.retry_delay(2),120)
        self.assertEqual(app.retry_delay(1,app.TagError("busy",429,600)),600)
        self.movie()
        service = self.create_app()
        movie = self.settled(service)
        self.services.failure = app.TagError("No artwork yet.",404)
        service.process_one()
        failed = service.get(movie["id"])
        self.assertEqual(failed["status"],"no_logo")
        service.scan(now=failed["next_retry"]-1)
        self.assertFalse(service.process_one())
        service.scan(now=failed["next_retry"]+1)
        self.assertEqual(service.get(movie["id"])["status"],"queued")
    def test_auto_fetch_disabled_and_filtered_bulk_fetch(self):
        self.movie()
        self.series()
        service = self.create_app(tv_root=self.tv,auto_fetch=False)
        self.settled(service)
        self.assertFalse(service.process_one())
        self.assertEqual(service.fetch_missing("tv"),1)
        self.assertTrue(service.process_one())
        self.assertEqual(self.services.calls,[(366972,"tv")])
    def test_jpeg_dimensions(self):
        self.assertEqual(app.jpeg_dimensions(jpeg(3840, 2160)), (3840, 2160))
        for bad in (png(), b"not an image", jpeg()[:-2], jpeg()[:30]):
            with self.assertRaises(app.TagError):
                app.jpeg_dimensions(bad)
        self.assertEqual(app.jpeg_dimensions(jpeg(1280, 720)[:-2], complete=False), (1280, 720))

    def test_fanart_sources_parse_and_reject_unsafe_urls(self):
        found = app.fanart_tv_backgrounds({"moviebackground": [{"id": "1", "url": "https://assets.fanart.tv/fanart/x.jpg", "width": "1920", "height": "1080"},
                                                               {"id": "2", "url": "https://evil.example/fanart/x.jpg"}, {"id": "3", "url": "javascript:alert(1)"}],
                                           "movie4kbackground": [{"id": "4", "url": "https://assets.fanart.tv/fanart/y.jpg"}], "hdmovielogo": [{"id": "5", "url": "https://assets.fanart.tv/fanart/z.png"}]})
        self.assertEqual([c["id"] for c in found], ["fanarttv-4", "fanarttv-1"])
        self.assertEqual(found[0]["width"], 3840)
        self.assertEqual(found[1]["preview"], "https://assets.fanart.tv/preview/x.jpg")
        tv = app.fanart_tv_backgrounds({"showbackground": [{"id": "9", "url": "https://assets.fanart.tv/fanart/s.jpg"}], "moviebackground": [{"id": "1", "url": "https://assets.fanart.tv/fanart/x.jpg"}]}, "tv")
        self.assertEqual([c["id"] for c in tv], ["fanarttv-9"])
        tmdb = app.tmdb_backdrops({"backdrops": [{"file_path": "/good123.jpg", "width": 3840, "height": 2160, "vote_count": 4}, {"file_path": "/../../etc/passwd"}, {"file_path": "https://x/y.jpg"}]})
        self.assertEqual([c["url"] for c in tmdb], ["https://image.tmdb.org/t/p/original/good123.jpg"])
        ranked = app.sort_fanart(found + tmdb)
        self.assertEqual(ranked[-1]["id"], "fanarttv-1")
        self.assertIsNone(app.image_url("https://image.tmdb.org.evil.example/x.jpg"))

    def test_fanart_options_choose_and_replace_with_backup(self):
        folder = self.movie()
        (folder/"fanart.jpg").write_bytes(jpeg(1280, 720, b"old"))
        service = self.create_app(auto_fetch=False)
        service.scan(now=100)
        item = service.library()["movies"][0]
        self.assertTrue(item["has_fanart"])
        self.assertEqual(item["fanart_size"], [1280, 720])
        options = service.fanart_options(item["id"])
        self.assertEqual([c["width"] for c in options["candidates"]], [3840, 2560, 1920])
        self.assertEqual(options["sources"]["TMDB"]["count"], 1)
        self.assertIn(("TMDB", 550, "movie", 550, None, None), self.services.calls)
        with self.assertRaises(app.TagError):
            service.use_fanart(item["id"], "fanarttv-unknown")
        self.assertEqual(service.use_fanart(item["id"], options["candidates"][0]["id"]), {"width": 3840, "height": 2160})
        self.assertEqual(app.jpeg_dimensions((folder/"fanart.jpg").read_bytes()), (3840, 2160))
        backups = list((self.data/"backups"/item["id"]).glob("fanart-*.jpg"))
        self.assertEqual([b.read_bytes() for b in backups], [jpeg(1280, 720, b"old")])
        self.assertEqual(service.library()["movies"][0]["fanart_size"], [3840, 2160])
        self.assertEqual(list(folder.glob(".tag-*")), [])

    def test_missing_tmdb_key_still_lists_fanart_tv(self):
        self.movie()
        self.services.tmdb_error = app.TagError("Add a TMDB API key to include TMDB fanart.", 503)
        service = self.create_app(auto_fetch=False)
        service.scan(now=100)
        options = service.fanart_options(service.library()["movies"][0]["id"])
        self.assertEqual(len(options["candidates"]), 2)
        self.assertIn("TMDB API key", options["sources"]["TMDB"]["error"])

    def test_fanart_symlink_rejected(self):
        folder = self.movie()
        (self.base/"elsewhere.jpg").write_bytes(jpeg())
        (folder/"fanart.jpg").symlink_to(self.base/"elsewhere.jpg")
        with self.assertRaises(app.TagError):
            app.install_fanart(self.root, folder.name, self.data, "x"*24, jpeg())
        self.assertEqual((self.base/"elsewhere.jpg").read_bytes(), jpeg())

    def test_http_fanart_upload(self):
        folder = self.movie()
        service = self.create_app(auto_fetch=False)
        service.scan(now=100)
        movie_id = service.library()["movies"][0]["id"]
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), app.handler_for(service))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        def post(body, headers):
            client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=30)
            client.request("POST", "/api/movies/"+movie_id+"/fanart-upload", body=body, headers=headers)
            response = client.getresponse()
            payload = response.read()
            client.close()
            return response.status, payload
        try:
            self.assertEqual(post(jpeg(), {"Content-Type": "image/jpeg"})[0], 403)
            self.assertEqual(post(png(), {"Content-Type": "image/png", "X-Tag-Request": "1"})[0], 415)
            self.assertEqual(post(png(), {"Content-Type": "image/jpeg", "X-Tag-Request": "1"})[0], 415)
            self.assertFalse((folder/"fanart.jpg").exists())
            status, payload = post(jpeg(5120, 2880), {"Content-Type": "image/jpeg", "X-Tag-Request": "1"})
            self.assertEqual((status, json.loads(payload)["width"]), (200, 5120))
            self.assertEqual((folder/"fanart.jpg").read_bytes(), jpeg(5120, 2880))
            client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=30)
            client.request("GET", "/api/movies/"+movie_id+"/fanart")
            response = client.getresponse()
            self.assertEqual((response.status, response.getheader("Content-Type"), response.read()), (200, "image/jpeg", jpeg(5120, 2880)))
            client.close()
        finally:
            server.shutdown()
            server.server_close()

    @unittest.skipUnless(__import__("importlib").util.find_spec("PIL"), "Pillow not installed")
    def test_fanart_thumbnail_cached_and_rebuilt(self):
        from PIL import Image
        import io
        folder = self.movie()
        buffer = io.BytesIO(); Image.new("RGB", (3840, 2160), (200, 30, 30)).save(buffer, "JPEG"); (folder/"fanart.jpg").write_bytes(buffer.getvalue())
        service = self.create_app(auto_fetch=False)
        service.scan(now=100)
        movie = service.get(service.library()["movies"][0]["id"])
        thumb = service.fanart_thumb(movie)
        with Image.open(io.BytesIO(thumb)) as image:
            self.assertEqual(image.size, (360, 203))
        self.assertTrue(service.thumb_path(movie).exists())
        self.assertFalse(service.warm_thumbnail())
        buffer = io.BytesIO(); Image.new("RGB", (1920, 1080), (30, 30, 200)).save(buffer, "JPEG"); (folder/"fanart.jpg").write_bytes(buffer.getvalue())
        os.utime(folder/"fanart.jpg", ns=(1, 2))
        service.scan(now=200)
        self.assertTrue(service.warm_thumbnail())
        self.assertEqual(len(list((self.data/"thumbs").glob("*.jpg"))), 1)
        with self.assertRaises(app.TagError):
            app.make_thumbnail(b"not an image")

    def test_http_mutations_require_protection_and_same_origin(self):
        self.movie()
        service = self.create_app(auto_fetch=False)
        self.settled(service)
        server = http.server.ThreadingHTTPServer(("127.0.0.1",0),app.handler_for(service))
        thread = threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        def request(path,headers):
            client = http.client.HTTPConnection("127.0.0.1",server.server_port,timeout=3)
            client.request("POST",path,body="{}",headers=headers)
            response = client.getresponse()
            response.read()
            client.close()
            return response.status
        try:
            self.assertEqual(request("/api/scan",{}),403)
            self.assertEqual(request("/api/scan",{"X-Tag-Request":"1","Origin":"https://evil.example"}),403)
            self.assertEqual(request("/api/scan",{"X-Tag-Request":"1"}),200)
            self.assertEqual(request("/api/scan",{"X-Tag-Request":"1","Host":"evil.example"}),403)
            # Any address works (a NAS on the home network); a host name must be listed in TAG_ALLOWED_HOSTS.
            self.assertEqual(request("/api/scan",{"X-Tag-Request":"1","Host":"10.0.0.7:8787"}),200)
            self.assertEqual(request("/api/scan",{"X-Tag-Request":"1","Host":"[::1]:8787"}),200)
            self.assertEqual(request("/api/scan",{"X-Tag-Request":"1","Host":"tag.home.arpa"}),403)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
        with mock.patch.dict(os.environ, {"TAG_ALLOWED_HOSTS": "tag.home.arpa"}):
            server = http.server.ThreadingHTTPServer(("127.0.0.1",0),app.handler_for(service))
        thread = threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            self.assertEqual(request("/api/scan",{"X-Tag-Request":"1","Host":"tag.home.arpa"}),200)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_identify_without_radarr_or_sonarr(self):
        with mock.patch.dict(os.environ, {"RADARR_URL": "", "SONARR_URL": "", "RADARR_API_KEY_FILE": "", "SONARR_API_KEY_FILE": ""}):
            services = app.Services()
        services.key_files = {}
        services.key_overrides = {"tmdb": "fake-tmdb-key-123", "tvdb": "fake-tvdb-key-0123456789"}
        searches = []
        def tmdb(path, query=None):
            searches.append((path, dict(query or {})))
            if query.get("year") == 1999:
                return {"results": []}  # nothing for that year: Tag searches again without it
            return {"results": [{"id": 550, "title": "Fight Club", "release_date": "1999-10-15"}, {"id": 1, "title": "Fight Club 2"}]}
        def tvdb(path):
            searches.append((path, None))
            return [{"tvdb_id": "366972", "name": "Foundation", "year": "2021"}, {"id": "series-5", "name": "Foundation Stories", "year": "2010"}]
        services.tmdb, services.tvdb = tmdb, tvdb
        self.assertEqual(services.radarr_movies("movie"), [])
        found = services.matches({"title": "Fight Club", "year": 1999, "media_type": "movie"})
        self.assertEqual(app.select_match({"title": "Fight Club", "year": 1999}, found)["tmdb_id"], 550)
        self.assertEqual([q.get("year") for path, q in searches], [1999, None])
        # Two TMDB titles share a name and year: the clear favourite wins, a near tie still asks.
        film = app.search_results_tmdb({"results": [{"id": 329865, "title": "Arrival", "release_date": "2016-11-10", "popularity": 41.5},
                                                    {"id": 472349, "title": "Arrival", "release_date": "2016-03-01", "popularity": 0.6}]})
        self.assertEqual(app.select_match({"title": "Arrival", "year": 2016}, film)["tmdb_id"], 329865)
        film[1]["popularity"] = 20.0
        self.assertIsNone(app.select_match({"title": "Arrival", "year": 2016}, film))
        shows = services.matches({"title": "Foundation", "year": 2021, "media_type": "tv"})
        self.assertEqual([m["tvdb_id"] for m in shows], [366972, 5])
        self.assertIn("type=series", searches[-1][0])
        services.key_overrides = {}
        with self.assertRaises(app.TagError) as missing:
            services.matches({"title": "Up", "year": 2009, "media_type": "movie"})
        self.assertIn("TMDB API key", str(missing.exception))


    # ----- 1.4.0: date added, posters, seasons and episodes, NFOs, settings -----
    def tv_show(self):
        folder = self.series()
        (folder/"tvshow.nfo").write_text('<tvshow><title>Foundation</title><uniqueid type="tvdb">366972</uniqueid><uniqueid type="tmdb">93740</uniqueid></tvshow>')
        season = folder/"Season 01"
        (season/"S01E01.mkv").rename(season/"Foundation - S01E01 - Pilot.mkv")
        (season/"Foundation - S01E01 - Pilot.nfo").write_text("<episodedetails><title>The Emperor&apos;s Peace</title><season>1</season><episode>1</episode><aired>2021-09-24</aired></episodedetails>")
        (season/"Foundation - S01E01 - Pilot-thumb.jpg").write_bytes(jpeg(640, 360, b"thumb"))
        (season/"Foundation - S01E02 - Preparing to Live.mkv").write_bytes(b"episode-fixture")
        (folder/"Specials").mkdir()
        (folder/"season01-poster.jpg").write_bytes(jpeg(680, 1000, b"s1"))
        (folder/"season-specials-banner.jpg").write_bytes(jpeg(758, 140, b"sp"))
        (folder/"poster.jpg").write_bytes(jpeg(1000, 1500, b"poster"))
        return folder

    def test_date_added_and_title_pictures(self):
        old, new = self.movie("Old (1999)"), self.movie("New (2024)")
        os.utime(old/"movie.mkv", (1_000_000_000, 1_000_000_000))
        os.utime(new/"movie.mkv", (1_700_000_000, 1_700_000_000))
        (new/"poster.jpg").write_bytes(jpeg(1000, 1500))
        show = self.tv_show()
        os.utime(show/"Season 01"/"Foundation - S01E01 - Pilot.mkv", (1_600_000_000, 1_600_000_000))
        os.utime(show/"Season 01"/"Foundation - S01E02 - Preparing to Live.mkv", (1_750_000_000, 1_750_000_000))
        service = self.create_app(auto_fetch=False, tv_root=self.tv)
        service.scan(now=100)
        items = {m["folder"]: m for m in service.library()["movies"]}
        # Without Radarr/Sonarr: when the file arrived (change time), never its modified time, which the managers
        # set to the release or air date.
        for name in ("Old (1999)", "New (2024)", "Foundation (2021)"):
            self.assertGreater(items[name]["added"], 1_750_000_000 + 1)
            self.assertLessEqual(items[name]["added"], time.time() + 1)
        self.assertTrue(items["New (2024)"]["has_poster"])
        self.assertFalse(items["Old (1999)"]["has_poster"])
        self.assertFalse(items["Foundation (2021)"]["has_banner"])
        # Missing artwork: one Season 1 episode has no -thumb.jpg; Season 1 has its poster, empty Specials doesn't count.
        self.assertEqual((items["Foundation (2021)"]["missing_season_posters"], items["Foundation (2021)"]["missing_thumbs"]), (0, 1))
        (show/"Season 02").mkdir()
        (show/"Season 02"/"Foundation - S02E01 - Return.mkv").write_bytes(b"episode-2")
        (show/"Season 02"/"Foundation - S02E01 - Return-THUMB.jpg").write_bytes(jpeg(640, 360, b"t2"))
        service.scan(now=200)
        show_item = next(m for m in service.library()["movies"] if m["folder"] == "Foundation (2021)")
        self.assertEqual((show_item["missing_season_posters"], show_item["missing_thumbs"]), (1, 1))

    def test_date_added_from_radarr_and_sonarr(self):
        self.movie("Old (1999)"); self.movie("New (2024)"); self.movie("Unmanaged (2001)")
        show = self.tv_show()
        files = {7: [{"dateAdded": "2026-11-12T08:00:00Z"}, {"dateAdded": "2026-12-04T19:51:14.1234567Z"}]}
        self.services.episode_files = lambda series_id: (self.services.calls.append(("episodefile", series_id)), files[series_id])[1]
        movies = [{"path": "/movies/Old (1999)", "movieFile": {"dateAdded": "2026-11-18T08:32:00Z"}},
                  {"path": "/movies/New (2024)", "movieFile": {"dateAdded": "2026-12-03T23:41:00Z"}}]
        series = [{"id": 7, "path": "/tv/Foundation (2021)"}]
        self.services.radarr_movies = lambda media_type="movie": series if media_type == "tv" else movies
        service = self.create_app(auto_fetch=False, tv_root=self.tv)
        service.scan(now=100)
        items = {m["folder"]: m for m in service.library()["movies"]}
        self.assertEqual(items["Old (1999)"]["added"], 1794990720)        # Radarr import, not the release date
        self.assertEqual(items["New (2024)"]["added"], 1796341260)
        self.assertEqual(items["Foundation (2021)"]["added"], 1796413874)  # Sonarr: newest episode import
        self.assertGreater(items["Unmanaged (2001)"]["added"], 1_750_000_000)  # not in Radarr: file change time
        ordered = sorted(items.values(), key=lambda m: -m["added"])
        self.assertEqual([m["folder"] for m in ordered][:3], ["Unmanaged (2001)", "Foundation (2021)", "New (2024)"])
        # An upgrade (newer movie file) keeps the first import date; Sonarr is asked again only when a show changes.
        movies[0]["movieFile"]["dateAdded"] = "2026-12-05T01:00:00Z"
        service.scan(now=200)
        self.assertEqual(self.services.calls.count(("episodefile", 7)), 1)
        items = {m["folder"]: m for m in service.library()["movies"]}
        self.assertEqual(items["Old (1999)"]["added"], 1794990720)
        self.assertEqual(items["Foundation (2021)"]["added"], 1796413874)
        files[7].append({"dateAdded": "2026-12-05T07:01:19Z"})
        (show/"Season 01"/"Foundation - S01E03 - New.mkv").write_bytes(b"episode-3")
        service.scan(now=300)
        self.assertEqual(self.services.calls.count(("episodefile", 7)), 2)
        self.assertEqual({m["folder"]: m for m in service.library()["movies"]}["Foundation (2021)"]["added"], 1796454079)

    def test_poster_options_save_and_backup(self):
        folder = self.movie()
        (folder/"poster.jpg").write_bytes(jpeg(500, 750, b"old"))
        service = self.create_app(auto_fetch=False)
        service.scan(now=100)
        movie_id = service.library()["movies"][0]["id"]
        options = service.art_options(movie_id, "poster")
        # English first (TMDB 2000x3000, then fanart.tv 1000x1426), other languages after
        self.assertEqual([(c["source"], c["lang"]) for c in options["candidates"]], [("TMDB", "en"), ("fanart.tv", "en"), ("fanart.tv", "fr")])
        with self.assertRaises(app.TagError):
            service.art_options(movie_id, "banner")  # banners are for shows
        result = service.use_art(movie_id, "poster", options["candidates"][0]["id"])
        self.assertEqual((result["file"], result["width"]), ("poster.jpg", 3840))
        self.assertEqual([b.read_bytes() for b in (self.data/"backups"/movie_id).glob("poster-*.jpg")], [jpeg(500, 750, b"old")])
        self.assertTrue(service.library()["movies"][0]["has_poster"])
        self.assertEqual(service.read_art(service.get(movie_id), "poster"), (folder/"poster.jpg").read_bytes())

    def test_seasons_episodes_and_their_pictures(self):
        folder = self.tv_show()
        service = self.create_app(auto_fetch=False, tv_root=self.tv)
        service.scan(now=100)
        show_id = service.library()["movies"][0]["id"]
        seasons = service.seasons(show_id)["seasons"]
        self.assertEqual([(s["season"], s["label"], s["episodes"], s["has_poster"], s["has_banner"]) for s in seasons],
                         [(1, "Season 1", 2, True, False), (0, "Specials", 0, False, True)])
        episodes = service.episodes(show_id, 1)["episodes"]
        self.assertEqual([(e["episode"], e["title"], e["has_nfo"], e["has_thumb"]) for e in episodes],
                         [(1, "The Emperor's Peace", True, True), (2, "Preparing to Live", False, False)])
        # Season art: only that season's fanart.tv images, plus TMDB and TheTVDB
        options = service.art_options(show_id, "season-poster", season=1)
        self.assertEqual(sorted(c["id"] for c in options["candidates"]), ["fanarttv-31", "tmdb-posterAB12", "tvdb-8"])
        self.assertIn(("TMDB", 366972, "tv", 93740, 1, None), self.services.calls)
        service.use_art(show_id, "season-poster", "fanarttv-31", season=1)
        self.assertEqual(app.jpeg_dimensions((folder/"season01-poster.jpg").read_bytes()), (3840, 2160))
        self.assertTrue(list((self.data/"backups"/show_id).glob("season-poster-s1-*.jpg")))
        self.assertEqual(service.save_art(show_id, "season-poster", jpeg(680, 1000), season=2)["file"], "season02-poster.jpg")
        self.assertEqual(service.save_art(show_id, "season-banner", jpeg(758, 140), season=0)["file"], "season-specials-banner.jpg")
        # Episode thumbnail beside the video; the TheTVDB image of the matching episode
        path = episodes[1]["path"]
        options = service.art_options(show_id, "thumb", episode=path)
        self.assertEqual(sorted(c["id"] for c in options["candidates"]), ["tmdb-stillAB12", "tvdb-episode-701"])
        self.assertIn(("TMDB", 366972, "tv", 93740, 1, 2), self.services.calls)
        service.use_art(show_id, "thumb", "tmdb-stillAB12", episode=path)
        self.assertTrue((folder/"Season 01"/"Foundation - S01E02 - Preparing to Live-thumb.jpg").is_file())
        for bad in ("../Inception (2010)/movie.mkv", "/etc/passwd.mkv", "Season 01/missing.mkv", "Season 01/Foundation - S01E01 - Pilot.nfo"):
            with self.assertRaises(app.TagError):
                service.art_target(service.get(show_id), "thumb", episode=bad)
        with self.assertRaises(app.TagError):
            service.art_target(service.get(show_id), "season-poster", season="../1")

    def test_nfo_edit_keeps_other_content_and_creates_missing(self):
        folder = self.movie()
        (folder/"movie.nfo").write_text('<?xml version="1.0" encoding="utf-8" standalone="yes"?>\n<movie>\n  <title>Example</title>\n  <!-- by Radarr -->\n  <genre>Drama</genre>\n  <genre>Comedy</genre>\n  <actor><name>Someone</name><role>Lead</role></actor>\n  <uniqueid type="tmdb" default="true">550</uniqueid>\n  <fileinfo><streamdetails><video><codec>hevc</codec></video></streamdetails></fileinfo>\n</movie>\nhttps://www.themoviedb.org/movie/550\n')
        original = (folder/"movie.nfo").read_bytes()
        service = self.create_app(auto_fetch=False)
        service.scan(now=100)
        movie_id = service.library()["movies"][0]["id"]
        info = service.nfo(movie_id, "title")
        self.assertEqual((info["file"], info["exists"], info["fields"]["genre[]"], info["fields"]["uniqueid:tmdb"]), ("movie.nfo", True, ["Drama", "Comedy"], "550"))
        with self.assertRaises(app.TagError):
            service.save_nfo(movie_id, "title", {"fields": {"year": "nineteen"}})
        with self.assertRaises(app.TagError):
            service.save_nfo(movie_id, "title", {"fields": {"actor": "x"}})
        service.save_nfo(movie_id, "title", {"fields": {"title": "Fight Club", "genre[]": ["Thriller"], "plot": "Rules & more <rules>", "uniqueid:imdb": "tt0137523", "tagline": ""}})
        text = (folder/"movie.nfo").read_text()
        for kept in ("<name>Someone</name>", "<codec>hevc</codec>", "<!-- by Radarr -->", "https://www.themoviedb.org/movie/550", '<uniqueid type="tmdb" default="true">550</uniqueid>'):
            self.assertIn(kept, text)
        self.assertEqual(app.nfo_fields(text, "movie")["genre[]"], ["Thriller"])
        self.assertIn("Rules &amp; more &lt;rules&gt;", text)
        self.assertIn('<uniqueid type="imdb">tt0137523</uniqueid>', text)
        self.assertEqual([b.read_bytes() for b in (self.data/"backups"/movie_id).glob("nfo-title-*.nfo")], [original])
        # Raw XML must still be the right kind of NFO
        for bad in ("<tvshow><title>x</title></tvshow>", '<!DOCTYPE x [<!ENTITY a "b">]><movie/>', "<movie><title>x</movie>"):
            with self.assertRaises(app.TagError):
                service.save_nfo(movie_id, "title", {"xml": bad})
        service.save_nfo(movie_id, "title", {"xml": "<movie><title>Raw</title></movie>"})
        self.assertEqual((folder/"movie.nfo").read_text(), "<movie><title>Raw</title></movie>")

    def test_nfo_for_shows_seasons_and_episodes_and_online_fill(self):
        folder = self.tv_show()
        service = self.create_app(auto_fetch=False, tv_root=self.tv)
        service.scan(now=100)
        show_id = service.library()["movies"][0]["id"]
        episode = "Season 01/Foundation - S01E02 - Preparing to Live.mkv"
        missing = service.nfo(show_id, "episode", episode=episode)
        self.assertEqual((missing["exists"], missing["file"], missing["root"]), (False, "Foundation - S01E02 - Preparing to Live.nfo", "episodedetails"))
        service.save_nfo(show_id, "episode", {"fields": {"title": "Preparing to Live", "season": "1", "episode": "2", "aired": "2021-09-24"}}, episode=episode)
        created = (folder/"Season 01"/"Foundation - S01E02 - Preparing to Live.nfo").read_text()
        self.assertTrue(created.startswith('<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>\n<episodedetails>'))
        self.assertEqual(app.nfo_fields(created, "episodedetails")["title"], "Preparing to Live")
        service.save_nfo(show_id, "season", {"fields": {"title": "Season 1", "seasonnumber": "1"}}, season=1)
        self.assertIn("<seasonnumber>1</seasonnumber>", (folder/"Season 01"/"season.nfo").read_text())
        self.assertTrue(service.seasons(show_id)["seasons"][0]["has_nfo"])
        with self.assertRaises(app.TagError):
            service.nfo(show_id, "season", season=4)  # no folder for season 4
        filled = service.nfo_lookup(show_id, "title")["fields"]
        self.assertEqual((filled["title"], filled["plot"], filled["studio[]"], filled["uniqueid:imdb"], filled["mpaa"]), ("Foundation", "English overview.", ["Apple TV+"], "tt0804484", "TV-14"))
        filled = service.nfo_lookup(show_id, "episode", episode="Season 01/Foundation - S01E01 - Pilot.mkv")["fields"]
        self.assertEqual((filled["title"], filled["plot"], filled["episode"], filled["uniqueid:tvdb"]), ("The Emperor's Peace", "Hari Seldon.", "1", "700"))
        self.assertEqual(service.nfo_lookup(show_id, "season", season=1)["fields"]["premiered"], "2021-09-24")

    def test_movie_nfo_choice_and_tmdb_fill(self):
        folder = self.movie()
        (folder/"movie.mkv").rename(folder/"Example (2020).mkv")
        (folder/"Example (2020).nfo").write_text("<movie><title>Other</title></movie>")
        service = self.create_app(auto_fetch=False)
        service.scan(now=100)
        movie_id = service.library()["movies"][0]["id"]
        self.assertEqual(service.nfo(movie_id, "title")["files"], ["movie.nfo", "Example (2020).nfo"])
        self.assertEqual(service.nfo(movie_id, "title", file="Example (2020).nfo")["fields"]["title"], "Other")
        self.assertEqual(service.nfo(movie_id, "title", file="../escape.nfo")["file"], "movie.nfo")
        fields = service.nfo_lookup(movie_id, "title")["fields"]
        self.assertEqual((fields["title"], fields["director[]"], fields["credits[]"], fields["mpaa"], fields["year"]), ("Fight Club", ["David Fincher"], ["Jim Uhls"], "R", "1999"))

    def test_settings_folders_interval_and_keys(self):
        fake_key = "fake-tvdb-key-0123456789"
        self.movie()
        extra = self.base/"Kids Movies"
        (extra/"Up (2009)").mkdir(parents=True)
        (extra/"Up (2009)"/"up.mkv").write_bytes(b"x")
        service = self.create_app(auto_fetch=False, tv_root=self.tv)
        service.scan(now=100)
        original_ids = {m["id"] for m in service.library()["movies"]}
        self.assertEqual(service.folders()["path"], str(self.base))
        self.assertIn("Kids Movies", [f["name"] for f in service.folders()["folders"]])
        for bad in ([{"path": "/etc", "type": "movie"}], [{"path": str(self.root), "type": "movie"}, {"path": str(self.root/"Example (2020)"), "type": "tv"}],
                    [{"path": str(self.root), "type": "music"}], []):
            with self.assertRaises(app.TagError):
                service.save_settings({"libraries": bad})
        with self.assertRaises(app.TagError):
            service.save_settings({"scan_seconds": 5})
        with self.assertRaises(app.TagError):
            service.save_settings({"keys": {"tvdb": "has spaces in it"}})
        public = service.save_settings({"libraries": [{"path": str(self.root), "type": "movie"}, {"path": str(extra), "type": "movie"}], "scan_seconds": 900,
                                        "keys": {"tvdb": fake_key}})
        self.assertEqual((public["scan_seconds"], service.interval), (900, 900))
        self.assertEqual(public["keys"]["tvdb"], {"saved": True, "file": False})
        self.assertNotIn(fake_key, json.dumps(public))
        self.assertEqual(os.stat(self.data/"settings.json").st_mode & 0o777, 0o600)
        service.scan(now=200)
        movies = service.library()["movies"]
        self.assertEqual(sorted(m["folder"] for m in movies), ["Example (2020)", "Up (2009)"])
        self.assertTrue(original_ids <= {m["id"] for m in movies})  # the first library keeps its IDs
        # A restart reads the saved settings
        service.close()
        self.application = again = app.App(self.root, self.data, app.Services(), tv_root=self.tv, auto_fetch=False)
        self.assertEqual(again.services.tvdb_key, fake_key)
        self.assertEqual(len(again.libraries()), 2)
        again.save_settings({"keys": {"tvdb": None}, "libraries": [{"path": str(self.root), "type": "movie"}]})
        self.assertEqual(again.services.tvdb_key, "")
        again.scan(now=300)
        self.assertEqual([m["folder"] for m in again.library()["movies"]], ["Example (2020)"])

    def test_header_lights_per_library_type(self):
        self.movie()
        self.tv.mkdir(parents=True, exist_ok=True)
        service = self.create_app(auto_fetch=False, tv_root=self.tv)
        health = lambda: service.library()["monitor"]["health"]
        self.assertEqual({k: v["state"] for k, v in health().items()}, {"movie": "checking", "tv": "checking"})
        service.scan(now=100)
        self.assertEqual({k: v["state"] for k, v in health().items()}, {"movie": "ok", "tv": "ok"})
        # A watched folder that disappears turns only its own light red, and its titles stay listed.
        moved = self.base/"tv-away"
        self.tv.rename(moved)
        service.scan(now=200)
        self.assertEqual((health()["movie"]["state"], health()["tv"]["state"]), ("ok", "error"))
        self.assertIn(str(self.tv), health()["tv"]["message"])
        moved.rename(self.tv)
        service.scan(now=300)
        self.assertEqual(health()["tv"]["state"], "ok")
        # No folder set as TV Shows is red too.
        service.save_settings({"libraries": [{"path": str(self.root), "type": "movie"}]})
        service.scan(now=400)
        self.assertEqual((health()["movie"]["state"], health()["tv"]["state"]), ("ok", "error"))
        self.assertIn("Settings", health()["tv"]["message"])

    def test_fill_in_missing_items_without_replacing_anything(self):
        movie = self.movie(nfo=False)
        (movie/"poster.jpg").write_bytes(jpeg(1000, 1500, b"the owner's own poster"))
        show = self.series(nfo=False)
        self.services.existing = [{"path": "/movies/Example (2020)", "tmdbId": 550}, {"path": "/tv/Foundation (2021)", "tvdbId": 366972}]
        service = self.create_app(auto_fetch=True, tv_root=self.tv)
        service.scan(now=100)
        self.assertFalse(service.fill_one(now=120))  # still settling
        self.assertTrue(service.fill_one(now=1000))
        self.assertTrue(service.fill_one(now=1000))
        self.assertEqual((movie/"poster.jpg").read_bytes(), jpeg(1000, 1500, b"the owner's own poster"))  # never replaced
        self.assertTrue((movie/"fanart.jpg").is_file())
        nfo = (movie/"movie.nfo").read_text()
        self.assertIn("<title>Fight Club</title>", nfo)
        self.assertIn('<uniqueid type="tmdb" default="true">550</uniqueid>', nfo)
        for name in ("tvshow.nfo", "poster.jpg", "fanart.jpg", "banner.jpg", "season01-poster.jpg", "season01-banner.jpg",
                     "Season 01/S01E01.nfo", "Season 01/S01E01-thumb.jpg"):
            self.assertTrue((show/name).is_file(), name)
        self.assertIn("<title>The Emperor's Peace</title>", (show/"Season 01"/"S01E01.nfo").read_text().replace("&apos;", "'"))
        self.assertIn("<title>Foundation</title>", (show/"tvshow.nfo").read_text())
        service.scan(now=1100)
        items = {m["folder"]: m for m in service.library()["movies"]}
        self.assertTrue(all(not service.fill_needed(service.get(m["id"])) for m in items.values()))
        self.assertFalse(service.fill_one(now=99999))
        # A new episode is filled in at once (after settling); one TheTVDB doesn't know yet waits until tomorrow.
        (show/"Season 01"/"S01E02.mkv").write_bytes(b"e2")
        (show/"Season 01"/"S01E03.mkv").write_bytes(b"e3")
        service.scan(now=2000)
        self.assertTrue(service.fill_one(now=3000))
        self.assertTrue((show/"Season 01"/"S01E02.nfo").is_file())
        self.assertTrue((show/"Season 01"/"S01E03-thumb.jpg").is_file())
        self.assertFalse((show/"Season 01"/"S01E03.nfo").exists())
        current = service.get(items["Foundation (2021)"]["id"])
        self.assertIn("Not available yet: S01E03 NFO", current["fill_message"])
        self.assertGreater(current["fill_next"], time.time() + 23 * 3600)
        self.assertFalse(service.fill_one(now=3000))
        # Still unavailable: daily for a week, then weekly, then monthly. Fill in now checks at once but keeps the pace.
        show_id = items["Foundation (2021)"]["id"]
        for check in range(2, 13):
            service.fill_now("tv")
            self.assertTrue(service.fill_one(now=3000 + check))
            current = service.get(show_id)
            days = (current["fill_next"] - time.time()) / 86400
            expected = (1, "tomorrow") if check <= 7 else (7, "in a week") if check <= 11 else (30, "in a month")
            self.assertEqual((current["fill_misses"], round(days), current["fill_message"].endswith("Tag checks again " + expected[1] + ".")),
                             (check, expected[0], True))
        # A new episode starts over at daily.
        (show/"Season 01"/"S01E04.mkv").write_bytes(b"e4")
        service.scan(now=5000)
        self.assertEqual(service.get(show_id)["fill_misses"], 0)
        # Fill in now skips the wait; the switch in Settings turns it all off.
        self.assertEqual(service.fill_now("tv")["titles"], 1)
        service.save_settings({"auto_fill": False})
        self.assertFalse(service.public_settings()["auto_fill"])
        self.assertFalse(service.fill_one(now=4000))
        with self.assertRaises(app.TagError):
            service.save_settings({"auto_fill": "yes"})

    def test_http_settings_seasons_and_nfo_routes(self):
        self.tv_show()
        service = self.create_app(auto_fetch=False, tv_root=self.tv)
        service.save_settings({"keys": {"tmdb": "fake-tmdb-key-123"}})
        service.scan(now=100)
        show_id = service.library()["movies"][0]["id"]
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), app.handler_for(service))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        def call(method, path, body=None, headers=None):
            client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=30)
            client.request(method, path, body=json.dumps(body) if body is not None else None, headers={"X-Tag-Request": "1", **(headers or {})})
            response = client.getresponse()
            payload = response.read()
            client.close()
            return response.status, payload
        try:
            status, payload = call("GET", "/api/settings")
            self.assertEqual(status, 200)
            self.assertNotIn(b"fake-tmdb-key", payload)
            status, payload = call("GET", "/api/movies/" + show_id + "/seasons")
            self.assertEqual((status, json.loads(payload)["seasons"][0]["season"]), (200, 1))
            status, payload = call("GET", "/api/movies/" + show_id + "/art?kind=season-poster&season=1")
            self.assertEqual((status, payload), (200, jpeg(680, 1000, b"s1")))
            status, payload = call("GET", "/api/movies/" + show_id + "/episodes?season=1")
            path = json.loads(payload)["episodes"][0]["path"]
            status, payload = call("GET", "/api/movies/" + show_id + "/art?kind=thumb&episode=" + urllib.parse.quote(path))
            self.assertEqual((status, payload), (200, jpeg(640, 360, b"thumb")))
            status, payload = call("POST", "/api/movies/" + show_id + "/nfo", {"level": "title", "fields": {"plot": "x" * 9000}})
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(payload)["fields"]["plot"], "x" * 9000)
            status, _ = call("POST", "/api/movies/" + show_id + "/nfo", {"level": "title", "fields": {"plot": "x"}}, {"Origin": "https://evil.example"})
            self.assertEqual(status, 403)
            status, payload = call("POST", "/api/movies/" + show_id + "/art-upload?kind=season-poster&season=3", None, {"Content-Type": "image/jpeg"})
            self.assertEqual(status, 413)
        finally:
            server.shutdown()
            server.server_close()

    # ----- 1.7.0: occasional-user audit (drafts, stale saves, manual fill, scoped requests, recovery) -----
    def movie_app(self, **kwargs):
        service = self.create_app(auto_fetch=kwargs.pop("auto_fetch", False), **kwargs)
        service.scan(now=100)
        return service

    def test_nfo_stale_save_is_refused_and_keeps_the_newer_edit(self):
        self.movie()
        service = self.movie_app()
        movie_id = service.library()["movies"][0]["id"]
        first, second = service.nfo(movie_id, "title"), service.nfo(movie_id, "title")
        self.assertEqual(first["revision"], second["revision"])
        service.save_nfo(movie_id, "title", {"fields": {"title": "First editor title"}, "revision": first["revision"]})
        stale_xml = second["xml"].replace("</movie>", "<plot>Second editor plot</plot></movie>")
        with self.assertRaises(app.TagError) as caught:
            service.save_nfo(movie_id, "title", {"xml": stale_xml, "revision": second["revision"]})
        self.assertEqual((caught.exception.status, caught.exception.extra), (409, {"conflict": True}))
        self.assertIn("<title>First editor title</title>", (self.root/"Example (2020)"/"movie.nfo").read_text())
        # A new file: "none" refuses to replace one that appeared meanwhile.
        (self.root/"Example (2020)"/"movie.nfo").unlink()
        self.assertEqual(service.nfo(movie_id, "title")["revision"], "none")
        (self.root/"Example (2020)"/"movie.nfo").write_text("<movie><title>Made elsewhere</title></movie>")
        with self.assertRaises(app.TagError):
            service.save_nfo(movie_id, "title", {"fields": {"title": "Mine"}, "revision": "none"})
        self.assertIn("Made elsewhere", (self.root/"Example (2020)"/"movie.nfo").read_text())

    def test_nfo_one_draft_across_fields_and_xml(self):
        folder = self.movie()
        (folder/"movie.nfo").write_text('<?xml version="1.0"?>\n<!-- keep me -->\n<movie>\n  <title>Example</title>\n  <!-- inner note -->\n'
                                        '  <fileinfo><streamdetails><video><codec>h264</codec></video></streamdetails></fileinfo>\n'
                                        '  <uniqueid type="tmdb">550</uniqueid>\n</movie>\n')
        service = self.movie_app()
        movie_id = service.library()["movies"][0]["id"]
        nfo = service.nfo(movie_id, "title")
        # Fields -> XML: the edited title shows in the XML; unknown elements and comments stay.
        preview = service.nfo_preview(movie_id, "title", {"xml": nfo["xml"], "fields": {"title": "Draft title"}})
        self.assertIn("<title>Draft title</title>", preview["xml"])
        for kept in ("<!-- keep me -->", "<!-- inner note -->", "<codec>h264</codec>"):
            self.assertIn(kept, preview["xml"])
        # XML -> Fields: an XML edit shows in the fields.
        back = service.nfo_preview(movie_id, "title", {"xml": preview["xml"].replace("</movie>", "<plot>From XML</plot></movie>")})
        self.assertEqual((back["editable"], back["fields"]["title"], back["fields"]["plot"]), (True, "Draft title", "From XML"))
        # XML the form can't show: the text is kept and the reason given.
        broken = service.nfo_preview(movie_id, "title", {"xml": "<movie><title>Open</movie>"})
        self.assertEqual((broken["editable"], broken["xml"]), (False, "<movie><title>Open</movie>"))
        self.assertIn("not valid XML", broken["problem"])
        # Saving the one draft (XML plus a later field change) keeps both.
        service.save_nfo(movie_id, "title", {"xml": back["xml"], "fields": {"tagline": "Both kept"}, "revision": nfo["revision"]})
        text = (folder/"movie.nfo").read_text()
        for kept in ("<title>Draft title</title>", "<plot>From XML</plot>", "<tagline>Both kept</tagline>", "<!-- inner note -->", "<codec>h264</codec>"):
            self.assertIn(kept, text)

    def test_each_kind_of_artwork_can_be_switched_off(self):
        movie = self.movie(nfo=False)
        show = self.series(nfo=False)
        self.services.existing = [{"path": "/movies/Example (2020)", "tmdbId": 550}, {"path": "/tv/Foundation (2021)", "tvdbId": 366972}]
        service = self.create_app(auto_fetch=True, tv_root=self.tv)
        self.assertTrue(all(service.public_settings()["artwork"].values()))  # everything is on until switched off
        for bad in ({"cover": False}, {"banner": "no"}, ["banner"]):
            with self.assertRaises(app.TagError):
                service.save_settings({"artwork": bad})
        service.save_settings({"artwork": {"banner": False, "season-banner": False, "thumb": False, "logo": False}})
        service.save_settings({"artwork": {"fanart": False}})  # a later save keeps the earlier choices
        chosen = service.public_settings()["artwork"]
        self.assertEqual({kind for kind, on in chosen.items() if not on}, {"banner", "season-banner", "thumb", "logo", "fanart"})
        self.assertEqual(json.loads((self.data/"settings.json").read_text())["artwork"]["banner"], False)
        service.scan(now=100)
        service.scan(now=1000)
        items = {m["folder"]: m for m in service.library()["movies"]}
        self.assertEqual({m["status"] for m in items.values()}, {"missing"})  # no logo is queued
        self.assertFalse(service.process_one())
        self.assertEqual(service.fetch_missing(), 0)
        kinds = lambda folder: {entry["kind"] for entry in items[folder]["missing"]}
        self.assertEqual(kinds("Example (2020)"), {"nfo", "poster"})
        self.assertEqual(kinds("Foundation (2021)"), {"nfo", "poster", "season-poster", "episode-nfo"})
        asked = service.fill_now()
        self.assertEqual(asked["logos"], 0)
        self.assertNotIn("banner", asked["assets"])
        self.assertTrue(service.fill_one(now=1000))
        self.assertTrue(service.fill_one(now=1000))
        self.assertFalse(service.process_one())
        for name in ("tvshow.nfo", "poster.jpg", "season01-poster.jpg", "Season 01/S01E01.nfo"):
            self.assertTrue((show/name).is_file(), name)
        for name in ("fanart.jpg", "banner.jpg", "season01-banner.jpg", "Season 01/S01E01-thumb.jpg", "clearlogo.png"):
            self.assertFalse((show/name).exists(), name)
        self.assertTrue((movie/"poster.jpg").is_file())
        self.assertFalse((movie/"fanart.jpg").exists())
        self.assertFalse((movie/"clearlogo.png").exists())
        service.scan(now=1100)
        rows = service.library()["movies"]
        self.assertTrue(all(not row["missing"] for row in rows), [row["missing"] for row in rows])  # nothing is counted as missing
        self.assertFalse(service.fill_one(now=99999))
        # Switched on again: counted as missing and fetched like before.
        service.save_settings({"artwork": {"banner": True, "fanart": True, "logo": True}})
        later = time.time() + 3600  # the fill looked at the folders again at the real time; let them settle
        service.scan(now=later)
        items = {m["folder"]: m for m in service.library()["movies"]}
        self.assertEqual(kinds("Foundation (2021)"), {"logo", "fanart", "banner"})
        self.assertEqual(items["Foundation (2021)"]["status"], "queued")
        self.assertTrue(service.fill_one(now=later))
        self.assertTrue(service.fill_one(now=later))
        self.assertTrue((show/"banner.jpg").is_file())
        self.assertTrue((show/"fanart.jpg").is_file())
        self.assertFalse((show/"season01-banner.jpg").exists())  # still off
        self.assertFalse((show/"Season 01"/"S01E01-thumb.jpg").exists())

    def test_every_colour_has_a_dark_and_a_light_value(self):
        static = Path(app.__file__).parent/"static"
        style, theme = (static/"style.css").read_text(), (static/"theme.css").read_text()
        # Only the checkerboards behind logos and the picture viewer keep a fixed (dark) colour.
        fixed = re.sub(r"repeating-conic-gradient\([^)]*\)|\.lightbox\{[^}]*\}", "", style)
        self.assertEqual(re.findall(r"#[0-9a-fA-F]{3,8}\b", fixed), [])
        used = set(re.findall(r"var\((--c-[0-9a-f]{6,8})\)", style))
        self.assertGreater(len(used), 100)
        blocks = re.findall(r"\{((?:color-scheme:\w+;)?--c-[^{}]*)\}", theme)
        self.assertEqual(len(blocks), 4)  # dark, light for the device, light when chosen, the parts kept dark
        values = [dict(re.findall(r"(--c-[0-9a-f]{6,8}):(#[0-9a-f]{6,8});", block)) for block in blocks]
        for defined in values:
            self.assertEqual(used - set(defined), set())
        dark, device, chosen, kept = values
        self.assertTrue(all(value == "#" + name[4:] for name, value in dark.items()))  # dark is exactly as before
        self.assertEqual(device, chosen)
        self.assertEqual(kept, dark)
        self.assertNotEqual(chosen["--c-0b1116"], dark["--c-0b1116"])
        page = (static/"index.html").read_text()
        self.assertLess(page.index("/static/theme.js"), page.index("/static/theme.css"))
        self.assertLess(page.index("/static/theme.css"), page.index("/static/style.css"))
        self.assertIn("localStorage", (static/"theme.js").read_text())

    def test_switched_off_artwork_can_be_removed_and_put_back(self):
        movie = self.movie()
        show = self.series()
        (show/"Season 01"/"S01E02.mkv").write_bytes(b"e2")
        made = {}
        for path, size in ((movie/"poster.jpg", (1000, 1500)), (movie/"fanart.jpg", (1920, 1080)), (show/"poster.jpg", (1000, 1500)),
                           (show/"banner.jpg", (1000, 185)), (show/"season01-poster.jpg", (1000, 1500)), (show/"season01-banner.jpg", (1000, 185)),
                           (show/"season-specials-banner.jpg", (1000, 185)), (show/"Season 01"/"S01E01-thumb.jpg", (1280, 720)),
                           (show/"Season 01"/"S01E02-thumb.jpg", (1280, 720))):
            made[path] = jpeg(*size, path.name.encode())
            path.write_bytes(made[path])
        (show/"folder.jpg").write_bytes(b"not a name Tag uses")
        (show/"Season 01"/"S01E09-thumb.jpg").write_bytes(b"no such episode")
        PNG = png(10)
        (movie/"clearlogo.png").write_bytes(PNG)
        service = self.create_app(auto_fetch=False, tv_root=self.tv)
        service.scan(now=100)
        with self.assertRaises(app.TagError):  # nothing is switched off yet
            service.cleanup_start(["banner"], wait=True)
        self.assertEqual(service.kept_size(), {"files": 0, "bytes": 0})
        service.save_settings({"artwork": {"banner": False, "season-banner": False, "thumb": False, "logo": False}})
        with self.assertRaises(app.TagError):  # posters are still on
            service.cleanup_start(["banner", "poster"], wait=True)
        for bad in (None, [], ["cover"], "banner"):
            with self.assertRaises(app.TagError):
                service.cleanup_start(bad, wait=True)
        counts = service.cleanup_counts()
        self.assertEqual({kind: entry["files"] for kind, entry in counts.items()}, {"logo": 1, "banner": 1, "season-banner": 2, "thumb": 2})
        self.assertEqual(counts["banner"]["bytes"], len(made[show/"banner.jpg"]))
        # Only the kinds asked for go, although more are switched off.
        state = service.cleanup_start(["banner", "season-banner", "thumb"], wait=True)
        self.assertEqual((state["running"], state["removed"], state["failed"]), (False, 5, 0))
        self.assertEqual(state["by_kind"], {"banner": 1, "season-banner": 2, "thumb": 2})
        for name in ("banner.jpg", "season01-banner.jpg", "season-specials-banner.jpg", "Season 01/S01E01-thumb.jpg", "Season 01/S01E02-thumb.jpg"):
            self.assertFalse((show/name).exists(), name)
        # Everything else stays: other kinds, the logo not asked for, files with other names, videos and NFOs.
        for path in (movie/"poster.jpg", movie/"fanart.jpg", show/"poster.jpg", show/"season01-poster.jpg"):
            self.assertEqual(path.read_bytes(), made[path])
        self.assertEqual((movie/"clearlogo.png").read_bytes(), PNG)
        self.assertEqual((show/"folder.jpg").read_bytes(), b"not a name Tag uses")
        self.assertTrue((show/"Season 01"/"S01E09-thumb.jpg").is_file())
        self.assertTrue((show/"Season 01"/"S01E01.mkv").is_file() and (show/"tvshow.nfo").is_file() and (movie/"movie.nfo").is_file())
        self.assertEqual(sorted(p.name for p in show.rglob(".tag-*")), [])
        self.assertEqual(service.cleanup_counts()["banner"]["files"], 0)
        # Settings shows what the kept copies take up.
        kept = service.kept_size()
        self.assertEqual(kept, {"files": 5, "bytes": sum(len(made[show/name]) for name in ("banner.jpg", "season01-banner.jpg",
                         "season-specials-banner.jpg", "Season 01/S01E01-thumb.jpg", "Season 01/S01E02-thumb.jpg"))})
        self.assertEqual(service.public_settings()["kept"], kept)
        # Each removed file is an earlier version of its place and can be put back, byte for byte.
        service.scan(now=200)
        ids = {m["folder"]: m["id"] for m in service.library()["movies"]}
        show_id = ids["Foundation (2021)"]
        missing = {item["kind"] for entry in service.library()["movies"] for item in entry["missing"]}
        self.assertFalse(missing & {"banner", "thumb", "logo"})  # what was removed does not count as missing
        for kind, where, path in (("banner", {}, show/"banner.jpg"), ("season-banner", {"season": "1"}, show/"season01-banner.jpg"),
                                  ("season-banner", {"season": "0"}, show/"season-specials-banner.jpg"),
                                  ("thumb", {"episode": "Season 01/S01E02.mkv"}, show/"Season 01"/"S01E02-thumb.jpg")):
            kept = service.backups(show_id, kind, **where)
            self.assertEqual((kept["current"], len(kept["versions"])), (False, 1), kind)
            service.restore(show_id, kind, kept["versions"][0]["name"], **where)
            self.assertEqual(path.read_bytes(), made[path])
        # The logo, asked for on its own.
        state = service.cleanup_start(["logo"], wait=True)
        self.assertEqual((state["removed"], state["by_kind"]), (1, {"logo": 1}))
        self.assertFalse((movie/"clearlogo.png").exists())
        service.scan(now=300)
        self.assertEqual(service.get(ids["Example (2020)"])["status"], "missing")
        kept = service.backups(ids["Example (2020)"], "logo")
        self.assertEqual(len(kept["versions"]), 1)
        service.restore(ids["Example (2020)"], "logo", kept["versions"][0]["name"])
        self.assertEqual((movie/"clearlogo.png").read_bytes(), PNG)
        # A kind switched on again is no longer removable; a file that changes while it is copied stays.
        service.save_settings({"artwork": {"banner": True}})
        with self.assertRaises(app.TagError):
            service.cleanup_start(["banner"], wait=True)
        self.assertTrue((show/"banner.jpg").is_file())
        self.assertIsNone(app.remove_file(self.tv, "Foundation (2021)", "missing.jpg", self.data, show_id, "x-20260101T000000Z-00000000.jpg"))
        (show/"link.jpg").symlink_to(show/"poster.jpg")
        self.assertIsNone(app.remove_file(self.tv, "Foundation (2021)", "link.jpg", self.data, show_id, "y-20260101T000000Z-00000000.jpg"))
        self.assertTrue((show/"poster.jpg").is_file() and (show/"link.jpg").is_symlink())
        self.assertFalse(list((self.data/"backups"/show_id).glob("[xy]-*")))

    def test_kept_copies_can_be_deleted_for_good(self):
        movie = self.movie()
        show = self.series()
        (movie/"poster.jpg").write_bytes(jpeg(1000, 1500, b"movie"))
        (show/"banner.jpg").write_bytes(jpeg(1000, 185, b"show"))
        (movie/"clearlogo.png").write_bytes(png(10))
        service = self.create_app(auto_fetch=False, tv_root=self.tv)
        service.scan(now=100)
        service.save_settings({"artwork": {"poster": False, "banner": False, "logo": False}})
        service.cleanup_start(["poster", "banner", "logo"], wait=True)
        ids = {m["folder"]: m["id"] for m in service.library()["movies"]}
        backups = self.data/"backups"
        (backups/"stray.txt").write_text("not a kept copy")
        outside = self.data/"outside.jpg"
        outside.write_bytes(b"outside")
        (backups/ids["Example (2020)"]/"link.jpg").symlink_to(outside)
        before = service.kept_size()
        self.assertEqual(before["files"], 4)  # 3 copies and the stray file
        media = {p: p.read_bytes() for root in (self.root, self.tv) for p in root.rglob("*") if p.is_file()}
        database = {p: p.read_bytes() for p in self.data.iterdir() if p.is_file() and p.name == "settings.json"}
        for bad in (None, False, "yes", 1):
            with self.assertRaises(app.TagError):
                service.kept_delete(bad)
        self.assertEqual(service.kept_size(), before)
        service.cleanup_state["running"] = True
        with self.assertRaises(app.TagError):
            service.kept_delete(True)
        service.cleanup_state["running"] = False
        done = service.kept_delete(True)
        self.assertEqual((done["deleted"], done["failed"]), (3, 0))
        self.assertEqual(done["bytes"], before["bytes"] - len("not a kept copy"))
        self.assertEqual(done["kept"], {"files": 1, "bytes": len("not a kept copy")})
        # Only the copies went: the media folders, settings, the stray file and what a link points at are as before.
        self.assertEqual({p: p.read_bytes() for root in (self.root, self.tv) for p in root.rglob("*") if p.is_file()}, media)
        self.assertEqual({p: p.read_bytes() for p in database}, database)
        self.assertEqual(outside.read_bytes(), b"outside")
        self.assertTrue((backups/"stray.txt").is_file() and (backups/ids["Example (2020)"]/"link.jpg").is_symlink())
        self.assertFalse((backups/ids["Foundation (2021)"]).exists())  # an emptied title folder is removed
        self.assertEqual(service.backups(ids["Foundation (2021)"], "banner")["versions"], [])
        self.assertEqual(service.backups(ids["Example (2020)"], "logo")["versions"], [])
        self.assertEqual(service.kept_delete(True)["deleted"], 0)
        # New copies are kept again afterwards.
        (show/"banner.jpg").write_bytes(jpeg(1000, 185, b"again"))
        service.cleanup_start(["banner"], wait=True)
        self.assertEqual(len(service.backups(ids["Foundation (2021)"], "banner")["versions"]), 1)

    def test_artwork_removed_by_another_program_is_noticed_at_the_next_scan(self):
        # The Tag skill (or anyone) removes pictures straight from the folders: Tag needs no telling, the next scan sees it.
        movie = self.movie()
        show = self.series()
        for path, size in ((movie/"poster.jpg", (1000, 1500)), (movie/"fanart.jpg", (1920, 1080)), (show/"poster.jpg", (1000, 1500)),
                           (show/"fanart.jpg", (1920, 1080)), (show/"banner.jpg", (1000, 185)), (show/"season01-poster.jpg", (1000, 1500)),
                           (show/"Season 01"/"S01E01-thumb.jpg", (1280, 720))):
            path.write_bytes(jpeg(*size))
        (show/"Season 01"/"S01E01.nfo").write_text("<episodedetails><title>One</title><season>1</season><episode>1</episode></episodedetails>")
        for folder in (movie, show):
            (folder/"clearlogo.png").write_bytes(png(10))
        self.services.existing = [{"path": "/movies/Example (2020)", "tmdbId": 550}, {"path": "/tv/Foundation (2021)", "tvdbId": 366972}]
        service = self.create_app(auto_fetch=True, tv_root=self.tv)
        service.save_settings({"artwork": {"poster": False, "season-poster": False}})
        service.scan(now=100)
        service.scan(now=1000)
        rows = {m["folder"]: m for m in service.library()["movies"]}
        self.assertTrue(all(row["has_poster"] and not row["missing"] for row in rows.values()), [row["missing"] for row in rows.values()])
        stored = {folder: service.get(row["id"])["fingerprint"] for folder, row in rows.items()}
        for path in (movie/"poster.jpg", show/"poster.jpg", show/"season01-poster.jpg"):
            path.unlink()
        service.scan(now=2000)
        rows = {m["folder"]: m for m in service.library()["movies"]}
        for folder, row in rows.items():
            self.assertFalse(row["has_poster"], folder)       # the list shows the poster is gone
            self.assertEqual(row["missing"], [], folder)      # switched off, so it is not missing
            self.assertEqual(service.get(row["id"])["fingerprint"], stored[folder])  # and the title does not count as changed
        self.assertEqual(service.get(rows["Foundation (2021)"]["id"])["missing_season_posters"], 1)
        self.assertFalse(service.fill_one(now=5000))          # nothing is fetched again
        self.assertFalse(service.process_one())
        self.assertFalse((movie/"poster.jpg").exists() or (show/"poster.jpg").exists() or (show/"season01-poster.jpg").exists())
        # A logo removed the same way, with logos switched off: the row says so and nothing is queued.
        service.save_settings({"artwork": {"logo": False}})
        (movie/"clearlogo.png").unlink()
        service.scan(now=6000)
        row = {m["folder"]: m for m in service.library()["movies"]}["Example (2020)"]
        self.assertEqual((row["has_logo"], row["status"], row["missing"]), (False, "missing", []))
        self.assertFalse(service.process_one())
        # With a kind still switched ON in the app, a removed file counts as missing and Tag gets it again.
        (show/"banner.jpg").unlink()
        service.scan(now=7000)
        row = {m["folder"]: m for m in service.library()["movies"]}["Foundation (2021)"]
        self.assertEqual([item["kind"] for item in row["missing"]], ["banner"])
        self.assertTrue(service.fill_one(now=8000))
        self.assertTrue((show/"banner.jpg").is_file())

    def test_manual_fill_works_with_automatic_filling_off(self):
        movie = self.movie()
        other = self.movie("Other (2021)")
        service = self.movie_app(auto_fetch=True)
        service.save_settings({"auto_fill": False})
        service.scan(now=300)  # settled
        ids = {m["folder"]: m["id"] for m in service.library()["movies"]}
        self.assertFalse(service.fill_one(now=500))  # automatic filling is off
        result = service.fill_now("movie", [ids["Example (2020)"]], "results")
        self.assertEqual((result["titles"], result["logos"]), (1, 1))
        self.assertEqual(result["assets"], {"logo": 1, "poster": 1, "fanart": 1})
        self.assertTrue(service.fill_one(now=500))
        self.assertTrue((movie/"poster.jpg").is_file() and (movie/"fanart.jpg").is_file())
        self.assertFalse((other/"poster.jpg").exists())  # not asked for
        self.assertFalse(service.fill_one(now=500))
        while service.process_one():
            pass
        self.assertTrue((movie/"clearlogo.png").is_file())
        service.scan(now=600)
        activity = service.library()["activity"][0]
        self.assertEqual((activity["scope"], activity["done"], activity["counts"]["filled"], [t["id"] for t in activity["titles"]]),
                         ("results", True, 1, [ids["Example (2020)"]]))
        # A title missing only its logo counts as one title with one logo queued.
        (other/"poster.jpg").write_bytes(jpeg(1000, 1500)); (other/"fanart.jpg").write_bytes(jpeg())
        service.scan(now=700)
        result = service.fill_now("movie", [ids["Other (2021)"]])
        self.assertEqual((result["titles"], result["logos"], result["assets"]), (1, 1, {"logo": 1}))

    def test_fill_outcomes_distinguish_match_unavailable_and_failure(self):
        self.movie(nfo=False)
        self.movie("Night Train (2022)")
        service = self.movie_app()
        service.scan(now=300)  # settled
        ids = {m["folder"]: m["id"] for m in service.library()["movies"]}
        service.fill_now("movie")
        self.services.failure = app.TagError("Could not reach the artwork service. Tag will retry later.", 502)
        original = self.services.fanart_payload
        self.services.fanart_payload = lambda *args: (_ for _ in ()).throw(app.TagError("Could not reach the artwork service.", 502))
        self.services.tmdb_images = lambda *args, **kwargs: (_ for _ in ()).throw(app.TagError("No artwork was found for this title.", 404))
        while service.fill_one(now=500) or service.process_one():
            pass
        states = {t["id"]: t["state"] for t in service.library()["activity"][0]["titles"]}
        self.assertEqual(states[ids["Example (2020)"]], "match")      # no NFO ID, no lookup match
        self.assertEqual(states[ids["Night Train (2022)"]], "failed")  # provider outage
        self.services.fanart_payload = original

    def test_provider_outage_is_not_already_the_largest(self):
        self.movie()
        service = self.movie_app()
        movie_id = service.library()["movies"][0]["id"]
        self.services.fanart_payload = lambda *args: (_ for _ in ()).throw(app.TagError("Could not reach the artwork service.", 502))
        self.services.tmdb_error = app.TagError("Could not reach the artwork service.", 502)
        options = service.art_options(movie_id, "fanart")
        self.assertEqual((options["candidates"], options["complete"], options["failed"]), ([], False, True))
        self.services.tmdb_error = None
        options = service.art_options(movie_id, "fanart")  # outages are never cached
        self.assertEqual((options["complete"], options["failed"], options["sources"]["TMDB"]["state"]), (False, False, "ok"))

    def test_artwork_options_follow_the_current_match(self):
        folder = self.movie()
        service = self.movie_app()
        movie_id = service.library()["movies"][0]["id"]
        self.services.fanart_payload = lambda identity, *args: {"movieposter": [{"id": str(identity), "url": "https://assets.fanart.tv/fanart/p" + str(identity) + ".jpg", "lang": "en"}]}
        self.services.tmdb_images = lambda *args, **kwargs: {}
        first = service.art_options(movie_id, "poster")
        self.assertEqual(first["candidates"][0]["url"], "https://assets.fanart.tv/fanart/p550.jpg")
        service.save_nfo(movie_id, "title", {"fields": {"uniqueid:tmdb": "777"}})
        service.scan(now=200)
        self.assertEqual(service.art_options(movie_id, "poster")["candidates"][0]["url"], "https://assets.fanart.tv/fanart/p777.jpg")
        # A choice made from the old options is checked against the current match before saving.
        with self.assertRaises(app.TagError) as caught:
            service.use_art(movie_id, "poster", "550", identity=first["identity"])
        self.assertEqual(caught.exception.status, 409)
        self.assertFalse((folder/"poster.jpg").exists())

    def test_automatic_fills_never_replace_a_file_made_meanwhile(self):
        folder = self.movie(nfo=False)
        self.services.existing = [{"path": "/movies/Example (2020)", "tmdbId": 550}]
        service = self.movie_app()
        movie_id = service.library()["movies"][0]["id"]
        owner = jpeg(981, 552, b"owner picture")
        real_link = os.link
        def racing_link(src, dst, *args, **kwargs):
            if dst == "fanart.jpg":
                (folder/"fanart.jpg").write_bytes(owner)
            if dst == "movie.nfo":
                (folder/"movie.nfo").write_text("<movie><title>Owner NFO</title></movie>")
            return real_link(src, dst, *args, **kwargs)
        with mock.patch.object(app.os, "link", side_effect=racing_link):
            self.assertEqual(service.auto_art(movie_id, "fanart"), "exists")
            self.assertEqual(service.auto_nfo(movie_id, "title"), "exists")
        self.assertEqual((folder/"fanart.jpg").read_bytes(), owner)
        self.assertIn("Owner NFO", (folder/"movie.nfo").read_text())
        self.assertFalse(any(p.name.startswith(".tag-") for p in folder.iterdir()))
        self.assertFalse((self.data/"backups"/movie_id).exists())  # nothing was replaced, so nothing was backed up

    def test_sonarr_retries_an_inconclusive_answer(self):
        show = self.series()
        files, calls = [], []
        self.services.radarr_movies = lambda media_type="movie": [{"path": "/tv/" + show.name, "id": 4}] if media_type == "tv" else []
        self.services.episode_files = lambda series_id: (calls.append(series_id), list(files))[1]
        service = self.create_app(auto_fetch=False, tv_root=self.tv)
        service.scan(now=800)
        service.scan(now=830)   # too soon: waits a minute first
        self.assertEqual(len(calls), 1)
        files.append({"dateAdded": "2020-04-05T11:30:00Z"})
        service.scan(now=900)
        self.assertEqual(len(calls), 2)
        self.assertEqual(service.library()["movies"][0]["added"], app.iso_time("2020-04-05T11:30:00Z"))
        service.scan(now=99999)
        self.assertEqual(len(calls), 2)  # settled until the show changes
        # Backoff doubles and stays bounded.
        record = service.get(service.library()["movies"][0]["id"])
        record.update(arrival_fingerprint=None)
        service._save(record)
        files.clear()
        for step in range(12):
            service.scan(now=200000 + step * 10 ** 5)
        self.assertLessEqual(service.get(record["id"])["arrival_retry_at"] - (200000 + 11 * 10 ** 5), app.App.ARRIVAL_RETRY_MAX)

    def test_check_keys_tests_the_draft_without_saving_it(self):
        self.movie()
        service = app.App(self.root, self.data, app.Services(), tv_root=False, auto_fetch=False)
        self.application = service
        service.save_settings({"keys": {"tmdb": "saved-tmdb-key-1"}})
        seen = []
        with mock.patch.object(app.Services, "fanart_payload", lambda self, *a: seen.append(("fanart", self.key("fanart")))), \
             mock.patch.object(app.Services, "tmdb", lambda self, *a: seen.append(("tmdb", self.key("tmdb")))), \
             mock.patch.object(app.Services, "tvdb", lambda self, *a: seen.append(("tvdb", self.key("tvdb")))):
            result = service.check_keys({"tmdb": "draft-tmdb-key-2", "fanart": "draft-fanart-key"})
        self.assertIn(("tmdb", "draft-tmdb-key-2"), seen)
        self.assertEqual((result["tmdb"]["checked"], result["tmdb"]["ok"], result["tvdb"]["message"]), ("draft", True, "No key"))
        self.assertNotIn("draft", (self.data/"settings.json").read_text())
        self.assertEqual(service.services.key("tmdb"), "saved-tmdb-key-1")
        with self.assertRaises(app.TagError):
            service.check_keys({"tmdb": "bad key with spaces"})

    def test_earlier_versions_can_be_restored(self):
        folder = self.movie()
        (folder/"poster.jpg").write_bytes(jpeg(1000, 1500, b"first poster"))
        service = self.movie_app()
        movie_id = service.library()["movies"][0]["id"]
        service.save_art(movie_id, "poster", jpeg(2000, 3000, b"second poster"))
        versions = service.backups(movie_id, "poster")["versions"]
        self.assertEqual((len(versions), versions[0]["size"]), (1, [1000, 1500]))
        self.assertEqual(service.read_backup(movie_id, "poster", versions[0]["name"]), jpeg(1000, 1500, b"first poster"))
        service.restore(movie_id, "poster", versions[0]["name"])
        self.assertEqual((folder/"poster.jpg").read_bytes(), jpeg(1000, 1500, b"first poster"))
        after = service.backups(movie_id, "poster")["versions"]
        self.assertEqual(len(after), 2)  # the replaced version is kept in turn
        self.assertTrue(any(service.read_backup(movie_id, "poster", v["name"]) == jpeg(2000, 3000, b"second poster") for v in after))
        # Logos and NFOs too; names outside this asset's backups are refused.
        (folder/"clearlogo.png").write_bytes(png(10))
        service.scan(now=200)
        app.install_logo(self.root, "Example (2020)", self.data, movie_id, png(200), replace=True)
        logo = service.backups(movie_id, "logo")["versions"]
        service.restore(movie_id, "logo", logo[0]["name"])
        self.assertEqual((folder/"clearlogo.png").read_bytes(), png(10))
        service.save_nfo(movie_id, "title", {"fields": {"title": "Renamed"}})
        nfo = service.backups(movie_id, "nfo", level="title")["versions"]
        service.restore(movie_id, "nfo", nfo[0]["name"], level="title")
        self.assertIn("<title>Example</title>", (folder/"movie.nfo").read_text())
        for bad in ("../../settings.json", logo[0]["name"], "poster-20260101T000000Z-zzzzzzzz.jpg"):
            with self.assertRaises(app.TagError):
                service.restore(movie_id, "poster", bad)

    def test_rescan_reports_each_library(self):
        self.movie()
        self.series()
        service = self.create_app(auto_fetch=False, tv_root=self.tv)
        custom = self.base/"My Films"
        custom.mkdir()
        service.save_settings({"libraries": [{"path": str(custom), "type": "movie"}, {"path": str(self.tv), "type": "tv"}]})
        custom.rename(self.base/"My Films offline")
        service.scan(now=100)
        results = {r["type"]: r for r in service.scan_results}
        self.assertEqual((results["movie"]["ok"], results["tv"]["ok"]), (False, True))
        self.assertIn("My Films", results["movie"]["message"])
        library = service.library()
        movie_library = next(l for l in library["monitor"]["libraries"] if l["type"] == "movie")
        self.assertEqual((movie_library["available"], library["monitor"]["configured"]), (False, True))
        self.assertEqual(library["monitor"]["health"]["movie"]["state"], "error")

    # ----- 1.8.0 TV intros -----
    def test_intro_database_answers_are_checked(self):
        self.assertEqual(app.parse_theintrodb({"intro": [{"start_ms": None, "end_ms": 52000}]}), (0.0, 52.0))
        self.assertEqual(app.parse_theintrodb({"intro": [{"start_ms": 314499, "end_ms": 331119}]}), (314.5, 331.12))
        self.assertIsNone(app.parse_theintrodb({"intro": [{"start_ms": 0, "end_ms": None}]}))  # open end: not an intro
        self.assertIsNone(app.parse_theintrodb({"intro": [{"start_ms": 0, "end_ms": 1000}]}))  # too short
        self.assertIsNone(app.parse_theintrodb({"error": "no submissions"}))
        self.assertEqual(app.parse_introdb({"intro": {"start_ms": 314500, "end_ms": 331000}, "no_intro": False}), ((314.5, 331.0), False))
        self.assertEqual(app.parse_introdb({"intro": None, "no_intro": True}), (None, True))
        self.assertEqual(app.parse_introdb({"intro": {"start_ms": 0, "end_ms": 900000}}), (None, False))  # 15 minutes: not an intro
        self.assertEqual(app.parse_introdb("nonsense"), (None, False))

    def test_intro_lookup_tries_theintrodb_then_introdb(self):
        services = app.Services()
        services.intro_pause = lambda host, seconds: None
        asked = []
        def answer(theintrodb, introdb):
            def fake_json(url, headers=None, allowed=None, data=None):
                asked.append(url)
                self.assertEqual(len(allowed), 1)
                payload = theintrodb if "theintrodb" in url else introdb
                if payload is None:
                    raise app.TagError("No artwork was found for this title.", 404)
                if isinstance(payload, app.TagError):
                    raise payload
                return payload
            services.json = fake_json
        answer(None, {"intro": {"start_ms": 1000, "end_ms": 61000}, "no_intro": False, "outro": {"start_ms": 2500000, "end_ms": 2600000}})
        self.assertEqual(services.intro_lookup(81189, "tt0903747", 1, 2),
                         {"intro": {"start": 1.0, "end": 61.0, "source": "IntroDB"}, "intro_none": None, "credits": {"start": 2500.0, "source": "IntroDB"}})
        self.assertIn("tvdb_id=81189&season=1&episode=2", asked[0])
        self.assertIn("imdb_id=tt0903747&season=1&episode=2", asked[1])
        asked.clear()
        answer({"intro": [{"start_ms": 0, "end_ms": 45000}], "credits": [{"start_ms": 2851380, "end_ms": None}]}, {})
        found = services.intro_lookup(81189, "tt0903747", 1, 3)
        self.assertEqual((found["intro"]["source"], found["credits"]), ("TheIntroDB", {"start": 2851.38, "source": "TheIntroDB"}))
        self.assertEqual(len(asked), 1)  # TheIntroDB knew both: IntroDB not asked
        answer({"intro": [{"start_ms": 0, "end_ms": 45000}]}, {"intro": None, "no_intro": False, "outro": {"start_ms": 3000000}})
        self.assertEqual(services.intro_lookup(81189, "tt0903747", 1, 4)["credits"]["source"], "IntroDB")  # credits filled in
        answer(None, {"intro": None, "no_intro": True})
        self.assertEqual(services.intro_lookup(81189, "tt0903747", 1, 1), {"intro": None, "intro_none": "IntroDB", "credits": None})
        answer(app.TagError("busy", 429, 120), None)
        with self.assertRaises(app.TagError):
            services.intro_lookup(81189, None, 1, 1)
        self.assertEqual(services.intro_lookup(None, "not-an-id", 1, 1), {"intro": None, "intro_none": None, "credits": None})
        self.assertEqual(app.sane_credits(2500, 2700), 2500.0)
        self.assertIsNone(app.sane_credits(600, 2700))   # too early
        self.assertIsNone(app.sane_credits(2699, 2700))  # at the very end
        self.assertIsNone(app.sane_credits(2500, None))

    @staticmethod
    def prints(seed, length=4800):
        import random
        generator = random.Random(seed)
        return [generator.getrandbits(32) for _ in range(length)]

    @staticmethod
    def blur(values, seed):
        """The same sound fingerprinted again: one or two bits differ here and there."""
        import random
        generator = random.Random(seed)
        return [v ^ (1 << generator.randrange(32)) if generator.random() < 0.3 else v for v in values]

    def season_prints(self, theme_at=(400, 250, 900, 30), theme_items=450):
        theme = self.prints("theme", theme_items)  # ~56 s
        episodes = []
        for index, at in enumerate(theme_at):
            values = self.prints("episode %d" % index)
            values[at:at + theme_items] = self.blur(theme, index)
            episodes.append(values)
        return episodes

    def test_listening_finds_the_shared_theme(self):
        e1, e2, e3, e4 = self.season_prints()
        found = app.intro_from_prints(e1, [e2, e3])
        self.assertIsNotNone(found)
        self.assertAlmostEqual(found[0], 400 * app.PRINT_STEP, delta=1.5)
        self.assertAlmostEqual(found[1], 850 * app.PRINT_STEP, delta=1.5)
        found = app.intro_from_prints(e4, [e3, e2, e1])
        self.assertAlmostEqual(found[0], 30 * app.PRINT_STEP, delta=1.5)
        # Different episodes with no shared sound: nothing.
        self.assertIsNone(app.intro_from_prints(self.prints("a"), [self.prints("b"), self.prints("c")]))
        # Silence (one value over and over) is not an intro.
        quiet = [7] * 4800
        self.assertIsNone(app.intro_from_prints(quiet, [list(quiet), list(quiet)]))

    def test_listening_ignores_a_recap_only_the_previous_episode_shares(self):
        e1, e2, e3 = (self.prints("plain %d" % i) for i in range(3))
        theme = self.prints("theme", 400)
        for values, at in ((e1, 1200), (e2, 1600), (e3, 1300)):
            values[at:at + 400] = theme
        e2[100:600] = self.blur(e1[2000:2500], 9)  # "Previously on": 62 s of episode 1, longer than the theme
        found = app.intro_from_prints(e2, [e1, e3])
        self.assertAlmostEqual(found[0], 1600 * app.PRINT_STEP, delta=1.5)

    def intro_show(self, episodes=4):
        show = self.tv/"Breaking Bad (2008)"
        season = show/"Season 01"
        season.mkdir(parents=True)
        (show/"tvshow.nfo").write_text('<tvshow><title>Breaking Bad</title><uniqueid type="tvdb">81189</uniqueid><uniqueid type="imdb">tt0903747</uniqueid></tvshow>')
        for number in range(1, episodes + 1):
            (season/("Breaking Bad - S01E%02d.mkv" % number)).write_bytes(b"episode %d" % number)
        return season

    def tail_prints(self):
        """Ends of six episodes: E1-E4 close with the same music running to the end; E5 and E6 don't."""
        music = self.prints("closing music", 700)  # ~87 s
        tails = {}
        for index in range(1, 7):
            values = self.prints("tail %d" % index)
            if index <= 4:
                values[-700 - 40 * index:len(values) - 40 * index] = self.blur(music, index)  # ends 5-20 s before the end
            tails["S01E%02d" % index] = values
        return tails

    def test_intros_and_credits_are_listened_for_first_then_looked_up_and_never_replace_a_file(self):
        season = self.intro_show(6)
        (season/"Breaking Bad - S01E04.edl").write_text("10 20 0\n")  # someone else's
        lookups = []
        def lookup(tvdb, imdb, number_s, number_e, want_intro=True, want_credits=True):
            lookups.append((number_e, want_intro, want_credits))
            return {2: {"intro": None, "intro_none": None, "credits": {"start": 2620.0, "source": "TheIntroDB"}},  # inside E2's closing music
                    3: {"intro": None, "intro_none": None, "credits": {"start": 2400.0, "source": "TheIntroDB"}},  # before it: another release
                    5: {"intro": {"start": 0.0, "end": 52.5, "source": "TheIntroDB"}, "intro_none": None, "credits": {"start": 2500.0, "source": "TheIntroDB"}},
                    6: {"intro": None, "intro_none": "IntroDB", "credits": {"start": 90.0, "source": "IntroDB"}}}.get(number_e)
        self.services.intro_lookup = lookup
        heads = dict(zip(("S01E01", "S01E02", "S01E03", "S01E04"), self.season_prints()))
        heads["S01E05"], heads["S01E06"] = self.prints("lone 5"), self.prints("lone 6")
        tails = self.tail_prints()
        code = lambda path: app.re.search(r"S01E\d\d", path.name).group()
        service = self.create_app(auto_fetch=False, tv_root=self.tv)
        service.scan(now=100)
        service.scan(now=161)
        with mock.patch.object(app, "listening_available", return_value=True), \
             mock.patch.object(app, "credits_listening_available", return_value=True), \
             mock.patch.object(app, "video_duration", return_value=2700.0) as durations, \
             mock.patch.object(app, "tail_print", side_effect=lambda path, duration, *a, **k: (tails[code(path)], duration - 600)) as ends, \
             mock.patch.object(app, "episode_print", side_effect=lambda path, *a, **k: heads[code(path)]) as starts:
            self.assertEqual(service.intro_pass(now=1000), 1)
        # Listened credits are checked against the databases (where the credits roll inside the music); intros only where listening found nothing.
        self.assertEqual(lookups, [(1, False, True), (2, False, True), (3, False, True), (5, True, True), (6, True, True)])
        self.assertEqual((starts.call_count, ends.call_count), (6, 6))  # each start and end listened to once, then kept
        self.assertEqual(durations.call_count, 6)
        for number, at in ((1, 400), (2, 250), (3, 900)):
            lines = (season/("Breaking Bad - S01E%02d.edl" % number)).read_text().splitlines()
            self.assertEqual(len(lines), 2, lines)
            start, end, action = lines[0].split()
            self.assertAlmostEqual(float(start), at * app.PRINT_STEP, delta=1.5)
            credits, video_end, action2 = lines[1].split()
            expected = 2620.0 if number == 2 else 2100 + (4800 - 700 - 40 * number) * app.PRINT_STEP
            self.assertAlmostEqual(float(credits), expected, delta=1.5)
            self.assertEqual((video_end, action, action2), ("2700.00", "3", "3"))
        self.assertEqual((season/"Breaking Bad - S01E04.edl").read_text(), "10 20 0\n")  # never replaced
        self.assertEqual((season/"Breaking Bad - S01E05.edl").read_text(), "0.00\t52.50\t3\n2500.00\t2700.00\t3\n")
        self.assertFalse((season/"Breaking Bad - S01E06.edl").exists())  # no intro; its database credits (1:30) don't fit
        counts = service.intro_counts()
        self.assertEqual((counts["marked"], counts["databases"], counts["listening"], counts["none"]), (4, 1, 3, 1))
        self.assertEqual((counts["credits_marked"], counts["credits_databases"], counts["credits_listening"], counts["credits_none"]), (4, 1, 3, 1))
        show_id = service.library()["movies"][0]["id"]
        rows = {e["episode"]: (e["intro"], e["credits"]) for e in service.episodes(show_id, 1)["episodes"]}
        self.assertEqual(rows[5], ("0:00–0:52", "41:40"))
        self.assertEqual(rows[6], (None, None))
        # Nothing is due again soon; a deleted .edl of a marked episode is left deleted.
        (season/"Breaking Bad - S01E05.edl").unlink()
        self.assertEqual(service.intro_pass(now=2000), 0)
        # A replaced video is looked at again; a week later the episode with nothing found is too.
        (season/"Breaking Bad - S01E05.mkv").write_bytes(b"a better copy")
        lookups.clear()
        with mock.patch.object(app, "listening_available", return_value=False), mock.patch.object(app, "credits_listening_available", return_value=False):
            self.assertEqual(service.intro_pass(now=3000), 1)
            self.assertEqual(lookups, [(5, True, True)])
            self.assertEqual((season/"Breaking Bad - S01E05.edl").read_text(), "0.00\t52.50\t3\n")  # no ffprobe: no length, no credits
            lookups.clear()
            service.intro_pass(now=1000 + app.INTRO_RECHECK + 1)
        self.assertIn((6, False, True), lookups)  # "no intro" waits a month; credits a week

    def test_credits_are_added_to_a_18_intro_file_but_not_to_someone_elses(self):
        season = self.intro_show(2)
        service = self.create_app(auto_fetch=False, tv_root=self.tv)
        service.scan(now=100)
        service.scan(now=161)
        mine, theirs = season/"Breaking Bad - S01E01.mkv", season/"Breaking Bad - S01E02.mkv"
        for video, text in ((mine, "0.00\t52.50\t3\n"), (theirs, "1.00\t50.00\t3\n")):
            video.with_suffix(".edl").write_text(text)
            service.intro_put(video, {"version": service.video_version(video), "state": "marked", "source": "listening", "start": 0.0, "end": 52.5})
        self.services.intro_lookup = lambda *a, **k: {"intro": None, "intro_none": None, "credits": {"start": 2600.0, "source": "TheIntroDB"}}
        with mock.patch.object(app, "listening_available", return_value=False), \
             mock.patch.object(app, "credits_listening_available", return_value=True), \
             mock.patch.object(app, "video_duration", return_value=2700.0):
            self.assertEqual(service.intro_pass(now=1000), 1)
        self.assertEqual(mine.with_suffix(".edl").read_text(), "0.00\t52.50\t3\n2600.00\t2700.00\t3\n")
        self.assertEqual(theirs.with_suffix(".edl").read_text(), "1.00\t50.00\t3\n")  # changed by someone: left alone
        self.assertEqual(service.intro_pass(now=1001), 0)

    def test_intros_can_be_turned_off_and_wait_when_databases_are_busy(self):
        season = self.intro_show()
        calls = []
        def busy(*args, **kwargs):
            calls.append(args)
            raise app.TagError("busy", 429, 0)
        self.services.intro_lookup = busy
        quiet = mock.patch.object(app, "listening_available", return_value=False)
        quiet.start()
        self.addCleanup(quiet.stop)
        service = self.create_app(auto_fetch=False, tv_root=self.tv)
        service.scan(now=100)
        service.scan(now=161)
        self.assertTrue(service.public_settings()["intros"])
        service.save_settings({"intros": False})
        self.assertFalse(service.public_settings()["intros"])
        self.assertEqual(service.intro_pass(now=1000), 0)
        self.assertEqual(calls, [])
        with self.assertRaises(app.TagError):
            service.save_settings({"intros": "yes"})
        service.save_settings({"intros": True})
        service.intro_pass(now=1000)
        self.assertEqual(len(calls), 1)  # stopped at the first "slow down"
        self.assertEqual(service.intro_counts()["marked"], 0)
        self.assertEqual(list(season.glob("*.edl")), [])
        # No fpcalc: episodes the databases don't know wait for them, and nothing is listened to.
        self.services.intro_lookup = lambda *a, **k: None
        with mock.patch.object(app, "listening_available", return_value=False), mock.patch.object(app, "episode_print") as listened:
            service.intro_pass(now=1000)
        listened.assert_not_called()
        self.assertEqual(service.intro_counts()["none"], 4)

    def test_intro_order_is_alphabetical_with_an_optional_first_list(self):
        for name in ("Zoo (2015)", "Alpha (2020)", "Middle (2018)", "Beta (2019)"):
            season = self.tv/name/"Season 01"
            season.mkdir(parents=True)
            (season/"S01E01.mkv").write_bytes(name.encode())
        service = self.create_app(auto_fetch=False, tv_root=self.tv)
        service.scan(now=100)
        service.scan(now=161)
        names = lambda: [show["folder"] for show, *_ in service.intro_seasons(1000)]
        self.assertEqual(names(), ["Alpha (2020)", "Beta (2019)", "Middle (2018)", "Zoo (2015)"])
        service.settings["intro_first"] = ["zoo (2015)", "Middle (2018)", "Not here"]
        self.assertEqual(names(), ["Zoo (2015)", "Middle (2018)", "Alpha (2020)", "Beta (2019)"])

    # ----- 1.10.0: completing existing NFOs -----
    def tmdb_answers(self):
        def person(name, role, **extra):
            return {"name": name, "character": role, "profile_path": "/face1.jpg", **extra}
        season = {"credits": {"cast": [person("Jared Harris", "Hari Seldon")]}, "episodes": [
            {"id": 9001, "episode_number": 1, "name": "The Emperor's Peace", "air_date": "2021-09-24", "overview": "TMDB plot.", "runtime": 69, "vote_average": 7.64, "vote_count": 90,
             "crew": [{"name": "Rupert Sanders", "job": "Director", "department": "Directing"}, {"name": "Josh Friedman", "job": "Writer", "department": "Writing"}],
             "guest_stars": [person("Guest One", "Pilot"), person("Jared Harris", "again")]},
            {"id": 9002, "episode_number": 2, "name": "Something Else Entirely", "air_date": "2021-10-30", "overview": "Wrong episode.", "runtime": 50, "vote_average": 9, "vote_count": 90, "crew": [], "guest_stars": []}]}
        answers = {
            "/movie/550": {**self.services.tmdb_details(550), "status": "Released", "vote_average": 8.43, "vote_count": 30000, "belongs_to_collection": {"id": 5, "name": "Club & Co Collection"},
                           "videos": {"results": [{"site": "YouTube", "type": "Trailer", "official": True, "key": "abcDEF12345"}]},
                           "credits": {"crew": self.services.tmdb_details(550)["credits"]["crew"], "cast": [person("Edward Norton", "Narrator"), person("Brad Pitt", "Tyler <Durden>")]}},
            "/tv/93740": {"id": 93740, "name": "Foundation", "original_name": "Foundation", "first_air_date": "2021-09-24", "overview": "x", "status": "Returning Series", "networks": [{"name": "Apple TV+"}],
                          "genres": [{"name": "Drama"}], "vote_average": 7.7, "vote_count": 900, "external_ids": {"imdb_id": "tt0804484"}, "content_ratings": {"results": [{"iso_3166_1": "US", "rating": "TV-14"}]},
                          "aggregate_credits": {"cast": [{"name": "Jared Harris", "roles": [{"character": "Hari Seldon"}], "profile_path": None}]}},
            "/tv/93740/season/1": season}
        calls = []
        def complete(path, extra):
            calls.append(path)
            if isinstance(answers.get(path), Exception):
                raise answers[path]
            if path not in answers:
                raise app.TagError("none", 404)
            return json.loads(json.dumps(answers[path]))
        self.services.tmdb_key, self.services.tmdb_complete = "fake", complete
        self.services.tmdb_id = lambda identity, media_type="movie", tmdb_hint=None: 93740 if media_type == "tv" else 550
        return answers, calls

    def imdb_services(self, lines=b"tt0000001\t5.7\t2000\ntt7023382\t8.3\t9100\ntt1111111\t9.9\t2\n"):
        """Real Services with made-up answers."""
        services, asked = app.Services(), []
        services.key_overrides = {"tmdb": "fake", "tvdb": "fake"}
        services.imdb_path = self.base/"imdb.sqlite3"
        answers = {"file": gzip.compress(b"tconst\taverageRating\tnumVotes\n" + lines)}
        def request(url, headers=None, limit=0, allowed=None, data=None):
            asked.append(url)
            if isinstance(answers["file"], Exception):
                raise answers["file"]
            return answers["file"]
        services.request = request
        return services, answers, asked

    def test_imdb_ratings_file_is_kept_for_a_day_and_survives_a_bad_download(self):
        services, answers, asked = self.imdb_services()
        self.assertTrue(services.imdb_ready())
        self.assertTrue(services.imdb_ready())
        self.assertEqual(asked, [app.Services.IMDB_URL])
        self.assertEqual(services.imdb_rating("tt7023382"), [{"name": "imdb", "value": 8.3, "votes": 9100}])
        for unknown in ("tt1111111", "tt9999999", "", None, "7023382"):  # too few votes, not listed, no ID
            self.assertEqual(services.imdb_rating(unknown), [])
        for bad in (b"not gzip", answers["file"][:40], gzip.compress(b"<html>"), app.TagError("down", 502)):
            answers["file"], services.imdb_failed = bad, 0.0
            os.utime(services.imdb_path, (1, 1))
            self.assertTrue(services.imdb_ready())  # the old copy stays in use
            self.assertEqual(services.imdb_rating("tt7023382")[0]["value"], 8.3)
            self.assertEqual(os.listdir(self.base).count("imdb.sqlite3.new"), 0)
        count = len(asked)
        services.imdb_ready()
        self.assertEqual(len(asked), count)  # not asked again at once after a failure
        services.imdb_path.unlink()
        self.assertFalse(services.imdb_ready())

    def test_imdb_episode_id_from_tmdb_then_thetvdb(self):
        services, _, _ = self.imdb_services()
        services.tmdb = lambda path, query=None: {"imdb_id": "tt0667945"} if path == "/tv/5/season/1/episode/2/external_ids" else {"imdb_id": None}
        services.tvdb_season = lambda show, season: {"episodes": [{"id": 70, "number": 1, "name": "Steven Sees a Ghost", "aired": "2018-10-12"}]}
        services.tvdb = lambda path: {"remoteIds": [{"sourceName": "Official Website", "id": "x"}, {"sourceName": "IMDB", "id": "tt7023382"}]}
        self.assertEqual(services.imdb_episode(5, 9, {"episode_number": 2, "season_number": 1}, (1, 2), "x", ""), "tt0667945")
        self.assertEqual(services.imdb_episode(5, 9, None, (1, 1), "Steven Sees a Ghost", "2018-10-12"), "tt7023382")
        self.assertEqual(services.imdb_episode(5, 9, None, (1, 1), "Another Name", "2020-01-01"), "")
        def down(path, query=None):
            raise app.TagError("down", 502)
        services.tmdb = down
        with self.assertRaises(app.TagError):  # an outage is tried again, not taken for "unknown"
            services.imdb_episode(5, 9, {"episode_number": 2}, (1, 2), "x", "")

    def test_episode_ratings_come_from_imdb_first(self):
        answers, _ = self.tmdb_answers()
        season = self.series(nfo=False)/"Season 01"
        (season.parent/"tvshow.nfo").write_text("<tvshow><title>Foundation</title><uniqueid type='tvdb'>366972</uniqueid></tvshow>")
        nfo = season/"S01E01.nfo"
        (season/"S01E01.mkv").write_bytes(b"e")
        original = "<episodedetails><title>The Emperor's Peace</title><season>1</season><episode>1</episode></episodedetails>"
        nfo.write_text(original)
        service = self.create_app(auto_fetch=True, tv_root=self.tv)
        self.services.imdb_ready = lambda: False
        service.scan(now=100)
        self.assertTrue(service.details_one(now=1000))
        self.assertNotIn("<rating>", nfo.read_text())  # IMDb out of reach the first time: everything but the rating
        self.assertIn("<director>", nfo.read_text())
        # A library Tag 1.10 already went through: the unrated episode is looked at at once after the update.
        service.db.execute("PRAGMA user_version=0"); service.db.commit()
        service.close(); self.application = None
        service = self.create_app(auto_fetch=True, tv_root=self.tv)
        self.services.imdb_ready = lambda: True
        self.services.imdb_episode = lambda *arguments: "tt7023382"
        self.services.imdb_rating = lambda identity: [{"name": "imdb", "value": 8.3, "votes": 9100}]
        service.scan(now=1100)
        self.assertTrue(service.details_one(now=1200))
        root = app.nfo_document(nfo.read_text(), "episodedetails")[1].find("episodedetails")
        self.assertEqual((root.findtext("rating"), [r.get("name") for r in root.findall("ratings/rating")]), ("8.3", ["imdb", "themoviedb"]))

    def test_tmdb_ratings_tag_added_are_switched_to_imdb_once(self):
        self.tmdb_answers()
        show = self.series(nfo=False); season = show/"Season 01"
        (show/"tvshow.nfo").write_text("<tvshow><title>Foundation</title><uniqueid type='tvdb'>366972</uniqueid></tvshow>")
        nfo = season/"S01E01.nfo"
        (season/"S01E01.mkv").write_bytes(b"e")
        nfo.write_text("<episodedetails><title>The Emperor's Peace</title><season>1</season><episode>1</episode><!-- mine --></episodedetails>")
        service = self.create_app(auto_fetch=True, tv_root=self.tv)
        service.scan(now=100)
        service.details_one(now=1000)
        with_tmdb, show_nfo = nfo.read_text(), (show/"tvshow.nfo").read_text()
        self.assertIn('name="themoviedb"', with_tmdb)
        def upgraded(now):
            nonlocal service
            service.db.execute("PRAGMA user_version=1"); service.db.commit()
            service.close(); self.application = None
            service = self.create_app(auto_fetch=True, tv_root=self.tv)
            service.scan(now=now); service.details_one(now=now + 100)
        self.services.imdb_rating = lambda identity: []
        upgraded(2000)
        self.assertEqual(nfo.read_text(), with_tmdb)  # IMDb has none: TMDB's stays
        self.services.imdb_episode = lambda *arguments: "tt7023382"
        self.services.imdb_rating = lambda identity: [{"name": "imdb", "value": 8.3, "votes": 9100}]
        service.scan(now=2500); service.details_one(now=99999999)
        self.assertEqual(nfo.read_text(), with_tmdb)  # looked at once, not for ever
        upgraded(3000)
        root = app.nfo_document(nfo.read_text(), "episodedetails")[1].find("episodedetails")
        self.assertEqual((root.findtext("rating"), [(r.get("name"), r.get("default"), r.findtext("value"), r.findtext("votes")) for r in root.findall("ratings/rating")]),
                         ("8.3", [("imdb", "true", "8.3", "9100"), ("themoviedb", None, "7.6", "90")]))
        self.assertIn("<!-- mine -->", nfo.read_text())
        self.assertEqual((show/"tvshow.nfo").read_text(), show_nfo)
        self.assertTrue(any(f.read_text() == with_tmdb for f in (self.data/"backups").glob("*/nfo-*.nfo")))
        imdb = [{"name": "imdb", "value": 8.3, "votes": 9100}]
        for other in (with_tmdb.replace("<rating>7.6", "<rating>9.9"), with_tmdb.replace("themoviedb", "trakt"), nfo.read_text(), "<episodedetails><title>X</title><rating>7.6</rating></episodedetails>"):
            self.assertIsNone(app.replace_tmdb_rating(other, "episodedetails", imdb))  # someone else's rating

    def test_episode_titles_worded_differently_match_on_the_same_number_and_day(self):
        episode = [{"episode_number": 1, "name": "Poguelandia", "air_date": "2023-02-23"}, {"episode_number": 2, "name": "The Bells", "air_date": "2023-02-23"}]
        self.assertEqual(app.match_episode(episode, (3, 1), "Welcome to Poguelandia", "2023-02-23"), episode[0])
        self.assertIsNone(app.match_episode(episode, (3, 2), "Welcome to Poguelandia", "2023-02-23"))
        self.assertIsNone(app.match_episode(episode, (3, 1), "Welcome to Poguelandia", "2023-03-02"))

    def test_details_are_added_to_a_movie_nfo_and_nothing_in_it_changes(self):
        answers, calls = self.tmdb_answers()
        movie = self.movie(nfo=False)
        before = ('<?xml version="1.0" encoding="UTF-8"?>\n<movie>\n<title>My own title</title><!-- mine --><plot><![CDATA[Mine & only <mine>]]></plot><genre>Cult</genre><tagline />'
                  '<uniqueid type="tmdb" default="true">550</uniqueid><uniqueid type="imdb"/><rating>0</rating><fileinfo><streamdetails><video><width>3840</width></video></streamdetails></fileinfo></movie>\nhttps://example.com/kept\n')
        (movie/"movie.nfo").write_text(before)
        (movie/"Scene.nfo").write_text("General\nDuration : 1 h\n")
        (movie/"poster.jpg").write_bytes(jpeg()); (movie/"fanart.jpg").write_bytes(jpeg()); (movie/"clearlogo.png").write_bytes(png())
        self.services.existing = [{"path": "/movies/Example (2020)", "tmdbId": 550, "ratings": {"imdb": {"value": 8.8, "votes": 2400000}, "tmdb": {"value": 8.438, "votes": 30000}, "rottenTomatoes": {"value": 81}}}]
        service = self.create_app(auto_fetch=True)
        service.scan(now=100)
        self.assertFalse(service.details_one(now=110))  # still settling
        self.assertTrue(service.details_one(now=1000))
        text = (movie/"movie.nfo").read_text()
        root = app.nfo_document(text, "movie")[1].find("movie")
        self.assertEqual((root.findtext("title"), root.findtext("plot"), [g.text for g in root.findall("genre")]), ("My own title", "Mine & only <mine>", ["Cult"]))
        self.assertIn("<!-- mine -->", text); self.assertIn("https://example.com/kept", text); self.assertIn("<width>3840</width>", text)
        self.assertEqual([(a.findtext("name"), a.findtext("role")) for a in root.findall("actor")], [("Edward Norton", "Narrator"), ("Brad Pitt", "Tyler <Durden>")])
        self.assertEqual([r.text for r in root.findall("rating")], ["8.8"])  # IMDb, which Cove reads
        self.assertEqual([(r.get("name"), r.get("default"), r.findtext("value")) for r in root.findall("ratings/rating")],
                         [("imdb", "true", "8.8"), ("themoviedb", None, "8.4"), ("tomatometerallcritics", None, "81")])
        self.assertEqual((root.findtext("tagline"), root.findtext("runtime"), root.findtext("mpaa"), root.findtext("set/name"), root.findtext("director")), ("Mischief.", "139", "R", "Club & Co Collection", "David Fincher"))
        self.assertEqual([(u.get("type"), u.text) for u in root.findall("uniqueid")], [("tmdb", "550"), ("imdb", "tt0137523")])
        self.assertEqual((movie/"Scene.nfo").read_text(), "General\nDuration : 1 h\n")
        item = service.library()["movies"][0]["id"]
        versions = service.backups(item, "nfo")["versions"]
        self.assertEqual(service.read_backup(item, "nfo", versions[0]["name"]).decode(), before)
        # Nothing left to add: later passes change nothing and don't ask again.
        stamp, asked = app.file_version(movie/"movie.nfo"), len(calls)
        service.scan(now=1100); service.details_one(now=2000); service.scan(now=2100); service.details_one(now=99999999)
        self.assertEqual((app.file_version(movie/"movie.nfo"), len(calls)), (stamp, asked))
        # One detail taken out by hand stays out; a file another program wrote anew is completed again.
        (movie/"movie.nfo").write_text(app.update_nfo(text, "movie", {"tagline": ""}))
        service.scan(now=3000); service.details_one(now=4000)
        self.assertNotIn("Mischief.", (movie/"movie.nfo").read_text())
        (movie/"movie.nfo").write_text(before)
        service.scan(now=5000); service.details_one(now=6000)
        self.assertIn("Brad Pitt", (movie/"movie.nfo").read_text())
        # An earlier version restored on purpose stays.
        service.restore(item, "nfo", versions[0]["name"])
        service.scan(now=7000); service.details_one(now=8000)
        self.assertEqual((movie/"movie.nfo").read_text(), before)

    def test_details_for_shows_and_only_confirmed_episodes(self):
        answers, calls = self.tmdb_answers()
        show = self.series(nfo=False)
        (show/"tvshow.nfo").write_text("<tvshow><title>Foundation</title><plot>Mine</plot><uniqueid type='tvdb'>366972</uniqueid></tvshow>")
        season = show/"Season 01"
        for episode, title, aired in ((1, "The Emperors Peace", "2021-09-24"), (2, "Preparing to Live", "2021-09-25")):
            (season/("S01E%02d.mkv" % episode)).write_bytes(b"e")
            (season/("S01E%02d.nfo" % episode)).write_text("<episodedetails><title>%s</title><season>1</season><episode>%d</episode><aired>%s</aired></episodedetails>" % (title, episode, aired))
        (season/"S01E03.mkv").write_bytes(b"e")
        double = "<episodedetails><title>A</title><episode>3</episode></episodedetails><episodedetails><title>B</title><episode>4</episode></episodedetails>"
        (season/"S01E03.nfo").write_text(double)
        self.services.existing = [{"path": "/tv/Foundation (2021)", "tvdbId": 366972, "ratings": {"value": 7.6, "votes": 200000}}]
        service = self.create_app(auto_fetch=True, tv_root=self.tv)
        service.scan(now=100)
        unconfirmed = (season/"S01E02.nfo").read_text()
        self.assertTrue(service.details_one(now=1000))
        root = app.nfo_document((show/"tvshow.nfo").read_text(), "tvshow")[1].find("tvshow")
        self.assertEqual((root.findtext("plot"), root.findtext("rating"), root.findtext("status"), root.findtext("mpaa"), root.findtext("actor/role")), ("Mine", "7.6", "Continuing", "TV-14", "Hari Seldon"))
        self.assertEqual(root.find("ratings/rating").get("name"), "imdb")
        root = app.nfo_document((season/"S01E01.nfo").read_text(), "episodedetails")[1].find("episodedetails")
        self.assertEqual((root.findtext("title"), root.findtext("plot"), root.findtext("runtime"), root.findtext("director"), root.findtext("credits"), root.findtext("rating")),
                         ("The Emperors Peace", "TMDB plot.", "69", "Rupert Sanders", "Josh Friedman", "7.6"))
        self.assertEqual([a.findtext("name") for a in root.findall("actor")], ["Jared Harris", "Guest One"])
        self.assertEqual((season/"S01E02.nfo").read_text(), unconfirmed)  # TMDB's episode 2 is another episode
        self.assertEqual((season/"S01E03.nfo").read_text(), double)
        asked = len(calls)
        service.scan(now=1100); service.details_one(now=2000)
        self.assertEqual(len(calls), asked)  # looked for again in a week, not at once
        service.details_one(now=1000 + 8 * 86400)
        self.assertGreater(len(calls), asked)

    def test_details_wait_for_an_outage_respect_settings_and_leave_odd_files(self):
        answers, calls = self.tmdb_answers()
        good, answers["/movie/550"] = answers["/movie/550"], app.TagError("down", 502)
        movie = self.movie(nfo=False)
        original = "<movie><title>X</title><uniqueid type='tmdb'>550</uniqueid></movie>"
        (movie/"movie.nfo").write_text(original)
        service = self.create_app(auto_fetch=True)
        service.scan(now=100)
        service.save_settings({"details": False})
        self.assertFalse(service.details_one(now=1000))
        with self.assertRaises(app.TagError):
            service.save_settings({"details": "yes"})
        service.save_settings({"details": True, "auto_fill": False})
        self.assertFalse(service.details_one(now=1000))
        service.save_settings({"auto_fill": True})
        self.assertTrue(service.details_one(now=1000))
        self.assertEqual((movie/"movie.nfo").read_text(), original)
        self.assertFalse(service.details_one(now=1001))  # waits before trying again
        answers["/movie/550"] = good
        self.assertTrue(service.details_one(now=2000))
        self.assertIn("<value>8.4</value>", (movie/"movie.nfo").read_text())  # no Radarr: TMDB's rating
        self.assertEqual(service.public_settings()["details_counts"]["files"], 1)
        self.assertIsNone(app.nfo_missing('<?xml version="1.0" encoding="windows-1252"?><movie><title>X</title></movie>', "movie"))
        self.assertEqual(app.manager_rating({"imdb": {"value": 0, "votes": 0}, "rottenTomatoes": {"value": 90}}), [])
        self.assertEqual(app.tmdb_rating({"vote_average": 10, "vote_count": 1}), [])

    def trailer_services(self, **answers):
        """Real Services; answers: TMDB paths, "tvdb", "radarr" and "gone" (videos YouTube no longer plays)."""
        services, asked = app.Services(), []
        services.key_overrides = {"tmdb": "fake", "tvdb": "fake"}
        def give(name, default):
            asked.append(name)
            if isinstance(answers.get(name), Exception):
                raise answers[name]
            return answers.get(name, default)
        services.tmdb = lambda path, query=None: give(path + ("?" + query["include_video_language"] if query else ""), {"results": []})
        services.tvdb_series = lambda identity: {"trailers": give("tvdb", [])}
        services.radarr_movies = lambda media_type="movie": give("radarr", [])
        def request(url, headers=None, limit=0, allowed=None, data=None):
            for video, status in answers.get("gone", {}).items():
                if video in url:
                    raise app.TagError("no", status)
            return b"{}"
        services.request = request
        return services, asked

    def test_trailer_sources_in_order_and_only_videos_that_play(self):
        def videos(*items):
            return {"results": [{"site": site, "type": kind, "official": official, "key": key} for key, kind, official, site in items]}
        link = lambda key: "plugin://plugin.video.youtube/play/?video_id=" + key
        a, b, c, d = ("AAAAAAAAAAA", "BBBBBBBBBBB", "CCCCCCCCCCC", "DDDDDDDDDDD")
        # TMDB's official trailer first, and nothing else is asked then.
        services, asked = self.trailer_services()
        data = {"videos": videos((a, "Trailer", False, "YouTube"), (b, "Trailer", True, "YouTube"), (c, "Trailer", True, "Vimeo"))}
        self.assertEqual((services.trailer("movie", 550, data), asked), (link(b), []))
        # Private or removed videos are passed over; an outage at YouTube is not the video's fault.
        services, _ = self.trailer_services(gone={b: 503})
        self.assertEqual(services.trailer("movie", 550, data), link(a))
        services, _ = self.trailer_services(gone={b: 502})
        self.assertEqual(services.trailer("movie", 550, data), link(b))
        # Movies: Radarr's, then the original language, then a teaser.
        teaser = {"original_language": "ko", "videos": videos((d, "Teaser", True, "YouTube"), (c, "Clip", True, "YouTube"))}
        answers = {"radarr": [{"tmdbId": 550, "youTubeTrailerId": a}, {"tmdbId": 1, "youTubeTrailerId": c}], "/movie/550/videos?ko": videos((b, "Trailer", True, "YouTube"))}
        self.assertEqual(self.trailer_services(**answers)[0].trailer("movie", 550, teaser), link(a))
        self.assertEqual(self.trailer_services(**answers, gone={a: 404})[0].trailer("movie", 550, teaser), link(b))
        self.assertEqual(self.trailer_services()[0].trailer("movie", 550, teaser), link(d))
        self.assertEqual(self.trailer_services()[0].trailer("movie", 550, {"videos": videos((c, "Clip", True, "YouTube"))}), "")
        # Shows: the first season's, TheTVDB's English one, then later seasons'. Specials are never asked.
        show = {"original_language": "en", "seasons": [{"season_number": n} for n in (0, 3, 1, 2)], "videos": videos((d, "Teaser", True, "YouTube"))}
        answers = {"/tv/5/season/1/videos": videos((a, "Trailer", True, "YouTube")), "/tv/5/season/2/videos": videos((c, "Trailer", True, "YouTube")),
                   "tvdb": [{"language": "ita", "url": "https://www.youtube.com/watch?v=" + d}, {"language": "eng", "url": "https://example.com/" + d}, {"language": "eng", "url": "https://www.youtube.com/watch?v=" + b}]}
        self.assertEqual(self.trailer_services(**answers)[0].trailer("tv", 5, show, 9), link(a))
        self.assertEqual(self.trailer_services(**answers, gone={a: 503})[0].trailer("tv", 5, show, 9), link(b))
        services, asked = self.trailer_services(**{**answers, "/tv/5/season/1/videos": app.TagError("down", 502), "tvdb": app.TagError("down", 502)})
        self.assertEqual(services.trailer("tv", 5, show, 9), link(c))  # a source that is down doesn't hold up the others
        self.assertEqual(asked, ["/tv/5/season/1/videos", "tvdb", "/tv/5/season/2/videos"])

    def test_a_new_download_gets_its_trailer_even_when_it_appears_later(self):
        answers, calls = self.tmdb_answers()
        trailer, answers["/movie/550"]["videos"] = answers["/movie/550"]["videos"], {"results": []}
        movie = self.movie(nfo=False)
        (movie/"movie.nfo").write_text("<movie><title>X</title><uniqueid type='tmdb'>550</uniqueid><trailer>plugin://plugin.video.youtube/play/?video_id=</trailer></movie>")
        service = self.create_app(auto_fetch=True)
        service.scan(now=100)
        service.details_one(now=1000)
        self.assertIn("video_id=</trailer>", (movie/"movie.nfo").read_text())
        answers["/movie/550"]["videos"] = trailer
        service.details_one(now=2000)
        self.assertEqual(len(calls), 1)  # in a week, not at once
        service.details_one(now=1000 + 8 * 86400)
        root = app.nfo_document((movie/"movie.nfo").read_text(), "movie")[1].find("movie")
        self.assertEqual([t.text for t in root.findall("trailer")], ["plugin://plugin.video.youtube/play/?video_id=abcDEF12345"])
        asked = self.services.trailers_asked
        service.details_one(now=1000 + 30 * 86400)
        self.assertEqual(self.services.trailers_asked, asked)

    def test_update_to_1_12_looks_again_for_trailers_at_once(self):
        answers, calls = self.tmdb_answers()
        show = self.series(nfo=False)
        (show/"tvshow.nfo").write_text("<tvshow><title>Foundation</title><uniqueid type='tvdb'>366972</uniqueid></tvshow>")
        service = self.create_app(auto_fetch=True, tv_root=self.tv)
        service.scan(now=100); service.details_one(now=1000)
        self.assertNotIn("<trailer>", (show/"tvshow.nfo").read_text())
        answers["/tv/93740"]["videos"] = {"results": [{"site": "YouTube", "type": "Trailer", "key": "abcDEF12345"}]}
        service.db.execute("PRAGMA user_version=2"); service.db.commit()
        service.close(); self.application = None
        service = self.create_app(auto_fetch=True, tv_root=self.tv)
        service.scan(now=2000); service.details_one(now=2100)
        self.assertIn("video_id=abcDEF12345</trailer>", (show/"tvshow.nfo").read_text())

    def test_episode_matching(self):
        episodes = [{"episode_number": n, "name": name, "air_date": date} for n, name, date in ((1, "Pilot", "2020-01-01"), (2, "Second", "2020-01-01"), (3, "Episode 3", "2020-01-08"))]
        match = lambda n, title, aired: (app.match_episode(episodes, (1, n), title, aired) or {}).get("episode_number")
        self.assertEqual(match(1, "Pilot", None), 1)
        self.assertEqual(match(1, "Second", "2020-01-01"), 2)  # numbered differently: the title decides
        self.assertIsNone(match(2, "Unknown", "2020-01-01"))  # two episodes that day
        self.assertEqual(match(9, "Episode 9", "2020-01-08"), 3)  # the only one that day
        self.assertIsNone(match(4, "Episode 4", "2020-02-01"))

    def test_edl_reader(self):
        path = self.base/"x.edl"
        path.write_text("5 9 0\n61.5\t120.25\t3\n")
        self.assertEqual(app.read_edl_intro(path), (61.5, 120.25))
        path.write_text("garbage\n")
        self.assertIsNone(app.read_edl_intro(path))
        self.assertIsNone(app.read_edl_intro(self.base/"missing.edl"))

if __name__ == "__main__":
    unittest.main(verbosity=2)
