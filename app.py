#!/usr/bin/env python3
"""Tag: a small, private movie-logo service for Synology. Python 3.11+."""
from __future__ import annotations

import calendar
import contextlib
import difflib
import gzip
import io
import hashlib
import html
import http.server
import ipaddress
import json
import logging
import mimetypes
import os
from pathlib import Path
import re
import shutil
import signal
import sqlite3
import stat
import struct
import subprocess
import tempfile
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET
import zlib

VERSION = "1.16.0"
VIDEO_EXTENSIONS = {".mkv", ".mp4", ".m4v", ".avi", ".mov", ".wmv", ".mpg", ".mpeg", ".ts", ".m2ts", ".iso"}
MAX_IMAGE_BYTES = 20 * 1024 * 1024
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
MAX_FANART_BYTES = 40 * 1024 * 1024
MAX_NFO_BYTES = 2 * 1024 * 1024
FANART_NAME = "fanart.jpg"
FANART_HOSTS = {"assets.fanart.tv", "image.tmdb.org", "artworks.thetvdb.com"}
THUMB_SIZE = (360, 203)
KEY_NAMES = ("fanart", "tmdb", "tvdb")
# Every picture Tag can change. level: title (movie or show folder), season (files in the show folder,
# Kodi/Sonarr names), episode (<video>-thumb.jpg beside the episode). Sources list the provider image kinds.
ART_KINDS = {
    "poster": {"label": "Poster", "level": "title", "file": "poster.jpg", "thumb": (240, 360), "default": (1000, 1426),
               "fanart": {"movie": ("movieposter",), "tv": ("tvposter",)}, "tmdb": "posters", "tvdb": (2,)},
    "fanart": {"label": "Fanart", "level": "title", "file": FANART_NAME, "thumb": THUMB_SIZE, "default": (1920, 1080),
               "fanart": {"movie": ("movie4kbackground", "moviebackground"), "tv": ("show4kbackground", "showbackground")}, "tmdb": "backdrops", "tvdb": (3,)},
    "banner": {"label": "Banner", "level": "title", "file": "banner.jpg", "thumb": (379, 70), "default": (1000, 185), "tv_only": True,
               "fanart": {"tv": ("tvbanner",)}, "tmdb": None, "tvdb": (1,)},
    "season-poster": {"label": "Season poster", "level": "season", "suffix": "poster", "thumb": (240, 360), "default": (1000, 1426),
                      "fanart": {"tv": ("seasonposter",)}, "tmdb": "posters", "tvdb": (7,)},
    "season-banner": {"label": "Season banner", "level": "season", "suffix": "banner", "thumb": (379, 70), "default": (1000, 185),
                      "fanart": {"tv": ("seasonbanner",)}, "tmdb": None, "tvdb": (6,)},
    "thumb": {"label": "Episode thumbnail", "level": "episode", "thumb": (320, 180), "default": (0, 0),
              "fanart": {}, "tmdb": "stills", "tvdb": ()},
}
TMDB_PREVIEW = {"posters": "w342", "backdrops": "w780", "stills": "w300"}
# Kodi NFO fields Tag edits. Everything else in an NFO (actors, file info, ratings…) is kept as it is.
NFO_FIELDS = {
    "movie": ["title", "originaltitle", "sorttitle", "year", "premiered", "tagline", "plot", "runtime", "mpaa",
              "genre[]", "studio[]", "country[]", "director[]", "credits[]", "tag[]", "uniqueid:tmdb", "uniqueid:imdb"],
    "tvshow": ["title", "originaltitle", "sorttitle", "year", "premiered", "plot", "mpaa", "status",
               "genre[]", "studio[]", "tag[]", "uniqueid:tvdb", "uniqueid:tmdb", "uniqueid:imdb"],
    "season": ["title", "seasonnumber", "premiered", "plot"],
    "episodedetails": ["title", "season", "episode", "aired", "plot", "runtime", "director[]", "credits[]",
                       "uniqueid:tvdb", "uniqueid:tmdb", "uniqueid:imdb"],
}
NFO_CHECKS = {"year": r"(?:19|20)\d{2}", "premiered": r"\d{4}-\d{2}-\d{2}", "aired": r"\d{4}-\d{2}-\d{2}", "runtime": r"\d{1,4}",
              "season": r"\d{1,4}", "episode": r"\d{1,5}", "seasonnumber": r"\d{1,4}", "uniqueid:tmdb": r"\d{1,10}",
              "uniqueid:tvdb": r"\d{1,10}", "uniqueid:imdb": r"tt\d{5,12}"}
LOG = logging.getLogger("tag")


class TagError(Exception):
    def __init__(self, message, status=400, retry_after=None, extra=None):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after
        self.extra = extra or {}


def normalized(value):
    value = re.sub(r"\s*[\[(](?:19|20)\d{2}[\])]\s*$", "", str(value))
    value = unicodedata.normalize("NFKD", value).casefold()
    value = "".join(character for character in value if not unicodedata.combining(character))
    return " ".join("".join(character if character.isalnum() else " " for character in value).split())


def folder_identity(name):
    result = {"title": name, "year": None, "tmdb_id": None, "imdb_id": None, "source": "folder"}
    imdb = re.search(r"(?i)\b(tt\d{5,12})\b", name)
    tmdb = re.search(r"(?i)(?:tmdb|themoviedb)[- =_:]*(\d+)", name)
    if imdb:
        result["imdb_id"] = imdb.group(1).lower()
    if tmdb:
        result["tmdb_id"] = int(tmdb.group(1))
    cleaned = re.sub(r"(?i)[\[{](?:imdb|tmdb|tvdb|themoviedb)[^\]}]*[\]}]", "", name)
    # A title may itself begin with a year (1917, 2001: A Space Odyssey).
    # Prefer an explicit release-year suffix, then the last plausible loose year.
    current_year = time.gmtime().tm_year
    explicit = [m for m in re.finditer(r"[\[(]((?:19|20)\d{2})[\])]", cleaned)
                if int(m.group(1)) <= current_year + 1 and cleaned[:m.start()].strip(" ._-([{ ")]
    loose = [m for m in re.finditer(r"(?<![A-Za-z0-9])((?:19|20)\d{2})(?![A-Za-z0-9])", cleaned)
             if int(m.group(1)) <= current_year + 1 and cleaned[:m.start()].strip(" ._-([{ ")]
    year = explicit[-1] if explicit else loose[-1] if loose else None
    if year:
        result["year"] = int(year.group(1))
        cleaned = cleaned[:year.start()]
    cleaned = re.sub(r"[._]+", " ", cleaned).strip(" -([{")
    result["title"] = cleaned or name
    return result


def read_nfo(path, media_type="movie"):
    if path.is_symlink() or path.stat().st_size > 2 * 1024 * 1024:
        return {}
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    result = {}
    root_tag = "tvshow" if media_type == "tv" else "movie"
    match = re.search(r"<" + root_tag + r"(?:\s[^>]*)?>.*?</" + root_tag + r"\s*>", text, re.S | re.I)
    if match and not re.search(r"<!DOCTYPE|<!ENTITY", text, re.I):
        try:
            root = ET.fromstring(match.group())
            for tag in ("title", "originaltitle"):
                title = root.findtext(tag)
                if title and not result.get("title"):
                    result["title"] = title.strip()
            year = root.findtext("year") or root.findtext("premiered", "")[:4]
            if year and re.fullmatch(r"(?:19|20)\d{2}", year.strip()):
                result["year"] = int(year.strip())
            for el in root.findall("uniqueid"):
                value = (el.text or "").strip()
                kind = el.attrib.get("type", "").lower()
                if kind == "tvdb" and value.isdigit() and int(value) > 0:
                    result["tvdb_id"] = int(value)
                if kind in {"tmdb", "themoviedb"} and value.isdigit() and int(value) > 0:
                    result["tmdb_id"] = int(value)
                if kind == "imdb" and re.fullmatch(r"tt\d{5,12}", value):
                    result["imdb_id"] = value
            for tag in ("tvdbid", "tvdb"):
                value = (root.findtext(tag) or "").strip()
                if value.isdigit() and int(value) > 0:
                    result.setdefault("tvdb_id", int(value))
            for tag in ("tmdbid", "tmdb"):
                value = (root.findtext(tag) or "").strip()
                if value.isdigit() and int(value) > 0:
                    result.setdefault("tmdb_id", int(value))
            for tag in ("imdbid", "imdb", "id"):
                value = (root.findtext(tag) or "").strip()
                if re.fullmatch(r"tt\d{5,12}", value):
                    result.setdefault("imdb_id", value)
        except ET.ParseError:
            pass
    imdb = re.search(r"imdb\.com/title/(tt\d{5,12})", text, re.I)
    tmdb = re.search(r"themoviedb\.org/movie/(\d+)", text, re.I)
    if imdb:
        result.setdefault("imdb_id", imdb.group(1).lower())
    if tmdb:
        result.setdefault("tmdb_id", int(tmdb.group(1)))
    tvdb = re.search(r"thetvdb\.com/(?:\?tab=series&|\?)(?:[^\s]*?&)?id=(\d+)|thetvdb\.com/\?id=(\d+)|thetvdb\.com/dereferrer/series/(\d+)", text, re.I)
    if tvdb:
        result.setdefault("tvdb_id", int(next(group for group in tvdb.groups() if group)))
    if result.get("tvdb_id") or result.get("tmdb_id") or result.get("imdb_id"):
        result["source"] = "nfo"
    return result


CONTROL_CHARACTERS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def nfo_document(text, tag):
    """(text before, wrapper element holding every <tag> element, text after). Comments are kept."""
    if re.search(r"<!DOCTYPE|<!ENTITY", text, re.I):
        raise TagError("NFO files with DOCTYPE or ENTITY declarations can't be edited here.", 400)
    start = re.search(r"<" + tag + r"(?=[\s>/])", text)
    ends = list(re.finditer(r"</" + tag + r"\s*>", text))
    if not start or not ends or ends[-1].end() <= start.start():
        raise TagError("The NFO has no <" + tag + "> element.", 400)
    region = text[start.start():ends[-1].end()]
    try:
        parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
        parser.feed("<tag-nfo>" + region + "</tag-nfo>")
        wrapper = parser.close()
    except ET.ParseError as exc:
        raise TagError("The NFO is not valid XML (" + str(exc) + ").", 400)
    if wrapper.find(tag) is None:
        raise TagError("The NFO has no <" + tag + "> element.", 400)
    return text[:start.start()], wrapper, text[ends[-1].end():]


def nfo_fields(text, tag):
    element = nfo_document(text, tag)[1].find(tag)
    fields = {}
    for name in NFO_FIELDS[tag]:
        if name.endswith("[]"):
            fields[name] = [item.text.strip() for item in element.findall(name[:-2]) if item.text and item.text.strip()]
        elif name.startswith("uniqueid:"):
            match = next((u for u in element.findall("uniqueid") if (u.get("type") or "").lower() == name[9:] and (u.text or "").strip()), None)
            fields[name] = match.text.strip() if match is not None else ""
        else:
            fields[name] = (element.findtext(name) or "").strip()
    return fields


def update_nfo(text, tag, fields):
    """Change only the given fields of the first <tag> element; keep everything else in the file."""
    if text is None or not text.strip():
        text = '<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>\n<' + tag + '>\n</' + tag + '>\n'
    before, wrapper, after = nfo_document(text, tag)
    element = wrapper.find(tag)
    def clean(value, limit):
        if value is None:
            return ""
        if not isinstance(value, (str, int)) or isinstance(value, bool):
            raise TagError("Field values must be text.")
        value = CONTROL_CHARACTERS.sub("", str(value)).strip()
        if len(value) > limit:
            raise TagError("A field is too long.")
        return value
    for name, value in fields.items():
        if name not in NFO_FIELDS[tag]:
            raise TagError("Unknown NFO field: " + str(name))
        if name.endswith("[]"):
            values = value if isinstance(value, list) else str(value or "").split(",")
            values = [clean(v, 300) for v in values][:100]
            values = [v for v in dict.fromkeys(values) if v]
            old = element.findall(name[:-2])
            position = list(element).index(old[0]) if old else len(element)
            for item in old:
                element.remove(item)
            for offset, item in enumerate(values):
                new = ET.Element(name[:-2])
                new.text = item
                element.insert(position + offset, new)
            continue
        value = clean(value, 20000 if name == "plot" else 500)
        if value and name in NFO_CHECKS and not re.fullmatch(NFO_CHECKS[name], value):
            raise TagError({"year": "Year must be four digits.", "premiered": "Dates are written 2024-05-31.", "aired": "Dates are written 2024-05-31.",
                            "uniqueid:imdb": "IMDb IDs look like tt0137523."}.get(name, name.replace("uniqueid:", "").upper() + " must be a number."))
        if name.startswith("uniqueid:"):
            kind = name[9:]
            matches = [u for u in element.findall("uniqueid") if (u.get("type") or "").lower() == kind]
            if value and matches:
                matches[0].text = value
                matches = matches[1:]
            elif value:
                new = ET.Element("uniqueid", {"type": kind})
                if not any(u.get("default") == "true" for u in element.findall("uniqueid")) and kind == ("tmdb" if tag == "movie" else "tvdb"):
                    new.set("default", "true")
                new.text = value
                existing = element.findall("uniqueid")
                element.insert(list(element).index(existing[-1]) + 1 if existing else len(element), new)
            for item in matches:
                element.remove(item)
            continue
        matches = element.findall(name)
        if value and matches:
            matches[0].text = value
            matches = matches[1:]
        elif value:
            new = ET.Element(name)
            new.text = value
            element.insert(min(len(element), NFO_FIELDS[tag].index(name)), new)
        for item in matches:
            element.remove(item)
    ET.indent(element, "  ")
    inner = (wrapper.text or "") + "".join(ET.tostring(child, encoding="unicode") for child in wrapper)
    return before + inner + (after if after.strip() else "\n")


# 1.10.0: what Tag adds to an NFO that lacks it. Only ever added: a value that is already there is never changed.
NFO_COMPLETE = {
    "movie": ["originaltitle", "year", "premiered", "tagline", "plot", "runtime", "mpaa", "genre[]", "studio[]", "country[]", "director[]",
              "credits[]", "uniqueid:tmdb", "uniqueid:imdb", "rating", "actor", "set", "status", "trailer"],
    "tvshow": ["originaltitle", "year", "premiered", "plot", "mpaa", "status", "genre[]", "studio[]", "uniqueid:tvdb", "uniqueid:tmdb",
               "uniqueid:imdb", "rating", "actor", "enddate", "trailer"],
    "episodedetails": ["aired", "plot", "runtime", "director[]", "credits[]", "uniqueid:tmdb", "rating", "actor"],
}
# Many titles never have these, so on their own they are no reason to keep asking TMDB.
# A trailer isn't among them (1.12.0): a new title's often appears later, so Tag keeps looking.
NFO_OPTIONAL = {"set", "tagline", "enddate", "originaltitle", "country[]"}
MIN_VOTES = 5  # a TMDB score from fewer votes says too little


def positive(value):
    try:
        return float(value) > 0
    except (TypeError, ValueError):
        return False


def trailer_link(value):
    """The link, or "" for one that names no video ("…?video_id=" with nothing after it)."""
    value = str(value or "").strip()
    return "" if re.search(r"(?:[?&](?:video_id|v)=|youtu\.be/|/embed/)$", value) else value


def nfo_has_rating(element):
    return positive(element.findtext("rating")) or any(positive(r.findtext("value")) for r in element.findall("ratings/rating"))


def nfo_missing(text, tag):
    """The NFO_COMPLETE names this NFO lacks. None: not a file Tag completes (another encoding, or several episodes in one)."""
    declared = re.search(r"<\?xml[^>]*encoding=[\"']([^\"']+)", text[:300])
    if "\ufffd" in text or (declared and declared.group(1).lower().replace("-", "") not in {"utf8", "usascii", "ascii"}):
        return None
    wrapper = nfo_document(text, tag)[1]
    if len(wrapper.findall(tag)) != 1:
        return None
    element, fields, missing = wrapper.find(tag), nfo_fields(text, tag), []
    for name in NFO_COMPLETE[tag]:
        if name in fields:
            there = bool(fields[name])
        elif name == "rating":
            there = nfo_has_rating(element)
        elif name == "actor":
            there = any((a.findtext("name") or "").strip() for a in element.findall("actor"))
        elif name == "set":
            there = any("".join(x.itertext()).strip() for x in element.findall("set"))
        elif name == "trailer":
            there = any(trailer_link(x.text) for x in element.findall("trailer"))
        else:
            there = bool((element.findtext(name) or "").strip())
        if not there:
            missing.append(name)
    return missing


def nfo_contents(text, tag):
    """Everything an NFO says, element by element, whatever its spacing. Empty elements and zero ratings say nothing."""
    result = []
    for child in nfo_document(text, tag)[1].find(tag):
        if isinstance(child.tag, str):
            if not "".join(child.itertext()).strip() and (child.tag in {"uniqueid", "set"} or not any(x.attrib for x in child.iter())):
                continue
            if child.tag == "trailer" and not trailer_link(child.text):
                continue
            if child.tag in {"rating", "ratings"} and not positive(child.text) and not any(positive(r.findtext("value")) for r in child.findall("rating")):
                continue
        copy = ET.fromstring(ET.tostring(child, encoding="unicode").strip()) if isinstance(child.tag, str) else None
        result.append(ET.canonicalize(ET.tostring(copy, encoding="unicode"), strip_text=True) if copy is not None else "<!--" + (child.text or "") + "-->")
    return result


def complete_nfo(text, tag, details, skip=()):
    """(new text, names added): details' values for whatever the NFO lacks. Nothing that is there is changed, and that
    is checked on the result before it is returned."""
    missing = [name for name in nfo_missing(text, tag) or [] if name not in skip and details.get(name) not in (None, "", [])]
    result, added = text, []
    for name in missing:
        if name in NFO_FIELDS[tag]:
            try:  # a provider value Tag's checks would refuse is left out, not fatal
                result = update_nfo(result, tag, {name: details[name]})
                added.append(name)
            except TagError:
                pass
    before, wrapper, after = nfo_document(result, tag)
    element = wrapper.find(tag)
    def clean(value):
        return CONTROL_CHARACTERS.sub("", str(value)).strip()[:500]
    def add(parent, name, value, /, **attributes):
        new = ET.SubElement(parent, name, {k: str(v) for k, v in attributes.items()})
        if value is not None:
            new.text = clean(value)
        return new
    for name in missing:
        if name in NFO_FIELDS[tag]:
            continue
        for old in element.findall(name) + (element.findall("ratings") if name == "rating" else []):  # empty ones only: name is missing
            element.remove(old)
        if name == "rating":
            add(element, "rating", details["rating"][0]["value"])  # players that know one rating read this: the first choice
            ratings = add(element, "ratings", None)
            for index, item in enumerate(details["rating"]):
                entry = add(ratings, "rating", None, name=item["name"], max=item.get("max", 10), **({"default": "true"} if not index else {}))
                add(entry, "value", item["value"])
                if item.get("votes"):
                    add(entry, "votes", item["votes"])
        elif name == "actor":
            for index, person in enumerate(details["actor"]):
                entry = add(element, "actor", None)
                add(entry, "name", person["name"])
                if person.get("role"):
                    add(entry, "role", person["role"])
                add(entry, "order", index)
                if person.get("thumb"):
                    add(entry, "thumb", person["thumb"])
        elif name == "set":
            entry = add(element, "set", None, **({"tmdbcolid": details["set"]["id"]} if details["set"].get("id") else {}))
            add(entry, "name", details["set"]["name"])
        else:
            add(element, name, details[name])
        added.append(name)
    if not added:
        return text, []
    ET.indent(element, "  ")
    result = before + (wrapper.text or "") + "".join(ET.tostring(child, encoding="unicode") for child in wrapper) + (after if after.strip() else "\n")
    remaining = iter(nfo_contents(result, tag))
    if not all(item in remaining for item in nfo_contents(text, tag)) or set(added) & set(nfo_missing(result, tag)):
        raise TagError("The NFO could not be completed without changing it.", 409)
    return result, added


def replace_tmdb_rating(text, tag, imdb):
    """The NFO with IMDb's rating first and TMDB's second, or None unless its only rating is TMDB's, just as Tag writes it."""
    before, wrapper, after = nfo_document(text, tag)
    element = wrapper.find(tag)
    plain, groups = element.findall("rating"), element.findall("ratings")
    entries = [item for group in groups for item in group]
    if not imdb or nfo_missing(text, tag) is None or len(plain) != 1 or len(groups) != 1 or len(entries) != 1:
        return None
    entry, value = entries[0], (plain[0].text or "").strip()
    if entry.tag != "rating" or entry.get("name") != "themoviedb" or not positive(value) or (entry.findtext("value") or "").strip() != value:
        return None
    votes = number(entry.findtext("votes"))
    element.remove(plain[0])
    element.remove(groups[0])
    bare = before + (wrapper.text or "") + "".join(ET.tostring(child, encoding="unicode") for child in wrapper) + after
    tmdb = {"name": "themoviedb", "value": value, **({"votes": votes} if votes else {})}
    result, added = complete_nfo(bare, tag, {"rating": list(imdb) + [tmdb]})
    others = lambda source: [item for item in nfo_contents(source, tag) if not re.match(r"<ratings?[\s>]", item)]
    return result if added == ["rating"] and others(result) == others(text) else None


def tmdb_people(cast, limit):
    """Actors in billing order, once each: [{"name", "role", "thumb"}]."""
    result, seen = [], set()
    for person in cast or []:
        if not isinstance(person, dict) or not person.get("name") or person["name"] in seen:
            continue
        seen.add(person["name"])
        role = person.get("character") or next((r.get("character") for r in person.get("roles") or [] if r.get("character")), "")
        path = str(person.get("profile_path") or "")
        result.append({"name": person["name"], "role": role, "thumb": "https://image.tmdb.org/t/p/original" + path if re.fullmatch(r"/[A-Za-z0-9_-]+\.\w{3,4}", path) else ""})
        if len(result) >= limit:
            break
    return result


def tmdb_rating(data):
    if not positive(data.get("vote_average")) or number(data.get("vote_count")) < MIN_VOTES:
        return []
    return [{"name": "themoviedb", "value": round(float(data["vote_average"]), 1), "votes": number(data.get("vote_count"))}]


def youtube_id(value):
    return str(value) if re.fullmatch(r"[A-Za-z0-9_-]{11}", str(value or "")) else ""


def tmdb_videos(videos, kind="Trailer"):
    """YouTube IDs of TMDB's videos of one kind, official ones first."""
    found = [v for v in (videos or {}).get("results") or [] if isinstance(v, dict) and v.get("site") == "YouTube" and v.get("type") == kind and youtube_id(v.get("key"))]
    return [v["key"] for v in sorted(found, key=lambda v: not v.get("official"))]


def tvdb_trailers(items):
    """YouTube IDs of TheTVDB's English trailers."""
    links = [re.fullmatch(r"https?://(?:www\.)?(?:youtube\.com/watch\?v=|youtu\.be/)([A-Za-z0-9_-]{11})(?:[&?].*)?", str(i.get("url") or ""))
             for i in items or [] if isinstance(i, dict) and i.get("language") in {"eng", None, ""}]
    return [link[1] for link in links if link]


def crew_names(crew, test, limit=10):
    return list(dict.fromkeys(str(c["name"]) for c in crew or [] if isinstance(c, dict) and c.get("name") and test(c)))[:limit]


def manager_rating(ratings):
    """Radarr's ratings ({"imdb": {"value", "votes"}, …}) or Sonarr's (one {"value", "votes"}, which is IMDb's), IMDb first."""
    ratings = ratings if isinstance(ratings, dict) else {}
    if "value" in ratings:
        ratings = {"imdb": ratings}
    result = []
    for key, name, most in (("imdb", "imdb", 10), ("tmdb", "themoviedb", 10), ("rottenTomatoes", "tomatometerallcritics", 100)):
        item = ratings.get(key)
        if not isinstance(item, dict) or not positive(item.get("value")) or float(item["value"]) > most or (key == "tmdb" and number(item.get("votes")) < MIN_VOTES):
            continue
        value = round(float(item["value"]), 1)
        result.append({"name": name, "value": int(value) if most == 100 else value, "votes": number(item.get("votes")), "max": most})
    return result if result and result[0]["name"] != "tomatometerallcritics" else []


def match_episode(episodes, numbers, title, aired):
    """TMDB's record of one episode, only when its title or date confirms it: TMDB and TheTVDB number some shows differently."""
    episodes = [e for e in episodes or [] if isinstance(e, dict)]
    generic = lambda value: not value or bool(re.fullmatch(r"(?:episode|part|chapter|tba|tbd)? ?\d*", value))
    wanted = normalized(title or "")
    same = next((e for e in episodes if number(e.get("episode_number"), -1) == numbers[1]), None)
    if same:
        name = normalized(same.get("name") or "")
        if wanted and (name == wanted or (not generic(wanted) and difflib.SequenceMatcher(None, name, wanted).ratio() >= 0.8)):
            return same
        # Same number, same day and much the same words: "Welcome to Poguelandia" and "Poguelandia".
        if wanted and aired and same.get("air_date") == aired and not generic(wanted) and difflib.SequenceMatcher(None, name, wanted).ratio() >= 0.6:
            return same
    titled = [e for e in episodes if not generic(wanted) and normalized(e.get("name") or "") == wanted]
    if len(titled) == 1:
        return titled[0]
    dated = [e for e in episodes if aired and e.get("air_date") == aired]
    return dated[0] if len(dated) == 1 and not titled else None


def nfo_summary(path):
    """title/season/episode/aired from an episode NFO, quickly (lists of seasons)."""
    if path.is_symlink() or not path.is_file():
        return {}
    with path.open("rb") as handle:
        text = handle.read(262144).decode("utf-8-sig", errors="replace")
    result = {}
    for tag in ("title", "season", "episode", "aired"):
        match = re.search(r"<" + tag + r">\s*([^<]{1,500}?)\s*</" + tag + r"\s*>", text)
        if match:
            value = html.unescape(match.group(1)).strip()
            if tag in {"season", "episode"}:
                if value.isdigit():
                    result[tag] = int(value)
            elif value:
                result[tag] = value
    return result


def safe_directory(root, folder):
    root, folder = Path(root).absolute(), Path(folder).absolute()
    try:
        relative = folder.relative_to(root)
    except ValueError:
        raise TagError("Title folder is outside the library.")
    current = root
    if current.is_symlink() or not current.is_dir():
        raise TagError("Movie library is unavailable.", 503)
    for part in relative.parts:
        current = current / part
        if current.is_symlink() or not current.is_dir():
            raise TagError("Title folder is unavailable or is a symbolic link.", 409)
    return folder


def stat_version(info):
    return str(info.st_mtime_ns) + "-" + str(info.st_size) if info is not None and stat.S_ISREG(info.st_mode) else None


def file_version(path):
    try:
        info = path.lstat()
    except OSError:
        return None
    return stat_version(info)


def changed_since_opened(name):
    return TagError(name + " changed after you opened it, so it was not saved. Your edits are still here.", 409, extra={"conflict": True})


def fanart_state(folder, media_type="movie"):
    """has_/…_version for the title-level pictures (fanart, poster, and banner for shows)."""
    state = {}
    for kind in ("fanart", "poster") + (("banner",) if media_type == "tv" else ()):
        version = file_version(folder / ART_KINDS[kind]["file"])
        state["has_" + kind], state[kind + "_version"] = version is not None, version or "0"
    return state


def season_number(name):
    """Season number from a season folder name (Season 1, Season 01, S01, Specials); None for other folders."""
    if re.fullmatch(r"(?i)specials?|season[ ._-]*0+", name):
        return 0
    match = re.fullmatch(r"(?i)(?:season|series|staffel|saison)[ ._-]*(\d{1,4})|s(\d{1,3})", name)
    return int(match.group(1) or match.group(2)) if match else None


def episode_numbers(name):
    match = re.search(r"(?i)\bS(\d{1,3})[ ._-]?E(\d{1,4})", name) or re.search(r"(?i)\b(\d{1,2})x(\d{2,3})\b", name)
    return (int(match.group(1)), int(match.group(2))) if match else (None, None)


def norm_lang(value):
    value = str(value or "").strip().lower()
    return "" if value in {"", "00", "null", "none", "zxx", "xx"} else {"eng": "en"}.get(value, value)


def art_images_fanart_tv(payload, kinds, default=(0, 0), season=None):
    """fanart.tv images of the given kinds; season limits season art to that season number."""
    results, seen = [], set()
    for kind in kinds:
        for image in payload.get(kind, []) or []:
            if not isinstance(image, dict):
                continue
            if season is not None and str(image.get("season", "")) != str(season):
                continue
            url = image_url(image.get("url"), {"assets.fanart.tv"})
            image_id = str(image.get("id", ""))
            if not url or not image_id or image_id in seen or not urllib.parse.urlsplit(url).path.startswith("/fanart/"):
                continue
            seen.add(image_id)
            width, height = number(image.get("width")), number(image.get("height"))
            if not width:
                width, height = (3840, 2160) if "4k" in kind else default
            results.append({"id": "fanarttv-" + image_id, "source": "fanart.tv", "url": url, "preview": url.replace("/fanart/", "/preview/", 1),
                            "width": width, "height": height, "likes": number(image.get("likes")), "lang": norm_lang(image.get("lang"))})
    return results


def art_images_tmdb(payload, key):
    results, seen = [], set()
    for image in payload.get(key, []) or []:
        if not isinstance(image, dict):
            continue
        path = str(image.get("file_path", ""))
        if not re.fullmatch(r"/[A-Za-z0-9_-]{4,80}\.(?:jpg|jpeg|png)", path) or path in seen:
            continue
        seen.add(path)
        results.append({"id": "tmdb-" + path[1:].rsplit(".", 1)[0], "source": "TMDB", "url": "https://image.tmdb.org/t/p/original" + path,
                        "preview": "https://image.tmdb.org/t/p/" + TMDB_PREVIEW.get(key, "w500") + path, "width": number(image.get("width")),
                        "height": number(image.get("height")), "likes": number(image.get("vote_count")), "lang": norm_lang(image.get("iso_639_1"))})
    return results


def art_images_tvdb(artworks, types):
    results, seen = [], set()
    for image in artworks or []:
        if not isinstance(image, dict) or number(image.get("type")) not in types:
            continue
        url = image_url(image.get("image"), {"artworks.thetvdb.com"})
        image_id = str(image.get("id", ""))
        if not url or not image_id or image_id in seen:
            continue
        seen.add(image_id)
        preview = image_url(image.get("thumbnail"), {"artworks.thetvdb.com"}) or url
        results.append({"id": "tvdb-" + image_id, "source": "TheTVDB", "url": url, "preview": preview, "width": number(image.get("width")),
                        "height": number(image.get("height")), "likes": 0, "lang": norm_lang(image.get("language"))})
    return results


def sort_art(candidates, kind):
    if kind == "fanart":
        return sort_fanart(candidates)
    # Posters and banners carry text: English first, then text-free, then other languages; largest first within each.
    rank = lambda lang: 0 if lang == "en" else 1 if lang == "" else 2
    return sorted(candidates, key=lambda c: (rank(c["lang"]), -c["width"] * c["height"], -c["likes"], c["id"]))


def jpeg_dimensions(data, complete=True):
    """Width and height from a JPEG's frame header. complete=True also requires the end marker."""
    if not data.startswith(b"\xff\xd8\xff"):
        raise TagError("The image is not a JPEG.", 415)
    offset, size = 2, None
    while offset + 4 <= len(data):
        if data[offset] != 0xFF:
            raise TagError("The JPEG is damaged.", 415)
        marker = data[offset + 1]
        if marker == 0xFF:
            offset += 1
            continue
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            offset += 2
            continue
        if marker == 0xD9:
            break
        length = struct.unpack(">H", data[offset + 2:offset + 4])[0]
        if length < 2 or offset + 2 + length > len(data):
            raise TagError("The JPEG is incomplete.", 415)
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            if length < 7:
                raise TagError("The JPEG has an invalid frame header.", 415)
            height, width = struct.unpack(">HH", data[offset + 5:offset + 9])
            size = (width, height)
            break
        offset += 2 + length
    if not size or not 0 < size[0] <= 16384 or not 0 < size[1] <= 16384:
        raise TagError("The JPEG has no usable picture size.", 415)
    if complete and b"\xff\xd9" not in data[-4096:]:
        raise TagError("The JPEG is incomplete.", 415)
    return size


def image_url(url, hosts=FANART_HOSTS):
    try:
        parsed = urllib.parse.urlsplit(str(url))
        port = parsed.port
    except (ValueError, TypeError):
        return None
    if parsed.scheme not in {"http", "https"} or parsed.hostname not in hosts or parsed.username or parsed.password or port not in (None, 443, 80):
        return None
    return urllib.parse.urlunsplit(("https", parsed.hostname, parsed.path, parsed.query, ""))


def fanart_tv_backgrounds(payload, media_type="movie"):
    return art_images_fanart_tv(payload, ART_KINDS["fanart"]["fanart"]["tv" if media_type == "tv" else "movie"], (0, 0))


def tmdb_backdrops(payload):
    return art_images_tmdb(payload, "backdrops")


def sort_fanart(candidates):
    # Highest resolution first; language-free (true fanart) before artwork with text, then popularity.
    return sorted(candidates, key=lambda c: (-c["width"] * c["height"], 0 if c["lang"] in {"", "00", "none", "null"} else 1, -c["likes"], c["id"]))


def item_id(prefix, relative):
    return hashlib.sha256((prefix + relative).encode()).hexdigest()[:24]


def iso_time(value):
    """Radarr/Sonarr timestamps (UTC, e.g. 2026-12-04T07:36:52Z) as epoch seconds; 0 if missing or invalid."""
    try:
        return calendar.timegm(time.strptime(str(value)[:19], "%Y-%m-%dT%H:%M:%S")) if value else 0
    except ValueError:
        return 0


def managed_entry(movie, items):
    """The Radarr/Sonarr record whose path is this title's folder, or None."""
    folder = movie["folder"].replace("\\", "/").rstrip("/")
    paths = [item for item in items if str(item.get("path", "")).replace("\\", "/").rstrip("/").endswith("/" + folder)]
    if not paths:
        paths = [item for item in items if Path(str(item.get("path", ""))).name == Path(folder).name]
    return paths[0] if len(paths) == 1 else None


def scan_movies(root, prefix="movie/", only=None):
    """prefix makes the stable title ID: "movie/" for the original library (IDs kept since 1.0), else the library path.
    only (1.13.2): the folder of one title, relative to root; just that folder is looked at."""
    root = Path(root).absolute()
    safe_directory(root, root)
    movies, errors = [], []
    def visit(folder, depth=0):
        if depth > 30:
            errors.append("A folder exceeded the scan depth limit.")
            return
        try:
            entries = sorted(folder.iterdir(), key=lambda p: p.name.casefold())
            files = [p for p in entries if not p.is_symlink() and p.is_file() and not p.name.startswith((".", "@"))]
            videos = [p for p in files if p.suffix.lower() in VIDEO_EXTENSIONS]
            nfos = sorted([p for p in files if p.suffix.lower() == ".nfo" and p.name.lower() != "tvshow.nfo"], key=lambda p: (p.name.lower() != "movie.nfo", p.name.casefold()))
            if videos or nfos:
                if folder == root:
                    errors.append("Movie files in the library root need individual folders to use clearlogo.png.")
                else:
                    identity = folder_identity(folder.name)
                    for nfo in nfos:
                        info = read_nfo(nfo)
                        identity.update(info)
                        if info.get("tmdb_id") or info.get("imdb_id"):
                            break
                    stats = {p: p.stat() for p in videos + nfos}
                    signature = [(p.name, stats[p].st_size, stats[p].st_mtime_ns) for p in videos + nfos]
                    logo = folder / "clearlogo.png"
                    logo_stat = logo.stat() if logo.is_file() and not logo.is_symlink() else None
                    relative = str(folder.relative_to(root))
                    # Date added: when the main (largest) video file arrived; the NFO if there is no video.
                    # The change time, not the modified time: Radarr and Sonarr set the modified time to the release date.
                    # Radarr's own import date replaces this when Radarr is connected (App.manager_arrivals).
                    main = max(videos or nfos, key=lambda p: stats[p].st_size)
                    movies.append({**identity, "media_type": "movie", "id": item_id(prefix, relative), "folder": relative, "root": str(root),
                                   "fingerprint": hashlib.sha256(json.dumps(signature).encode()).hexdigest(), "added": int(stats[main].st_ctime),
                                   "has_logo": logo_stat is not None, "logo_version": str(logo_stat.st_mtime_ns) if logo_stat else "0", **fanart_state(folder),
                                   "has_nfo": bool(nfos)})
                    return
            for entry in entries:
                if not entry.name.startswith((".", "@")) and not entry.is_symlink() and entry.is_dir():
                    visit(entry, depth + 1)
        except (OSError, TagError) as exc:
            errors.append("Unable to read folder: " + str(folder.relative_to(root)))
    if only is None:
        visit(root)
    else:
        visit(safe_directory(root, root / only), len(Path(only).parts))
    return movies, errors


def scan_tv(root, prefix="tv/", only=None):
    """only (1.13.2): the folder name of one show; just that show is looked at."""
    root = Path(root).absolute()
    safe_directory(root, root)
    shows, errors = [], []
    for folder in ([root / only] if only is not None else sorted(root.iterdir(), key=lambda p: p.name.casefold())):
        if folder.name.startswith((".", "@")) or folder.is_symlink() or not folder.is_dir():
            continue
        if re.fullmatch(r"(?i)(?:season[ ._-]*\d+|s\d{1,2}|specials)", folder.name):
            continue
        try:
            identity = folder_identity(folder.name)
            identity["source"] = "folder"
            tvdb = re.search(r"(?i)tvdb[- =_:]*(\d+)", folder.name)
            identity["tvdb_id"] = int(tvdb.group(1)) if tvdb else None
            nfo = folder / "tvshow.nfo"
            if nfo.is_file() and not nfo.is_symlink():
                identity.update(read_nfo(nfo, "tv"))
            signature = []
            # A series is one item. Episodes only contribute to settling its folder.
            def fingerprint(directory, depth=0):
                if depth > 8:
                    return
                entries = sorted(directory.iterdir(), key=lambda p: p.name)
                names = {entry.name.lower() for entry in entries}
                for item in entries:
                    if item.name.startswith((".", "@")) or item.is_symlink():
                        continue
                    if item.is_dir():
                        fingerprint(item, depth+1)
                    elif item.is_file() and (item.suffix.lower() in VIDEO_EXTENSIONS or item.name.lower() == "tvshow.nfo"):
                        details = item.stat()
                        signature.append((str(item.relative_to(folder)), details.st_size, details.st_mtime_ns))
                        if item.suffix.lower() in VIDEO_EXTENSIONS:
                            newest[0] = max(newest[0], int(details.st_ctime))  # change time; Sonarr sets mtime to the air date
                            if directory != folder and season_number(directory.name) is not None:
                                seasons.add(season_number(directory.name))
                            if (item.stem + "-thumb.jpg").lower() not in names:
                                missing_thumbs[0] += 1
                            if (item.stem + ".nfo").lower() not in names:
                                missing_nfos[0] += 1
            newest = [0]  # Date added for a show: when its latest episode arrived.
            seasons, missing_thumbs, missing_nfos = set(), [0], [0]  # for "Missing artwork": season posters and episode pictures
            fingerprint(folder)
            season_posters = set()
            for entry in folder.iterdir():
                match = re.fullmatch(r"(?i)season(?:(\d{1,4})|-(specials))-poster\.jpg", entry.name)
                if match and entry.is_file() and not entry.is_symlink():
                    season_posters.add(0 if match.group(2) else int(match.group(1)))
            logo = folder / "clearlogo.png"
            logo_stat = logo.stat() if logo.is_file() and not logo.is_symlink() else None
            relative = str(folder.relative_to(root))
            shows.append({**identity, "media_type": "tv", "id": item_id(prefix, relative), "folder": relative, "root": str(root),
                          "fingerprint": hashlib.sha256(json.dumps(signature).encode()).hexdigest(), "added": newest[0] or int(folder.stat().st_ctime),
                          "has_logo": logo_stat is not None, "logo_version": str(logo_stat.st_mtime_ns) if logo_stat else "0", **fanart_state(folder, "tv"),
                          "missing_season_posters": len(seasons - season_posters), "missing_thumbs": missing_thumbs[0],
                          "has_nfo": nfo.is_file() and not nfo.is_symlink(), "missing_episode_nfos": missing_nfos[0]})
        except OSError:
            errors.append("Unable to read TV show folder: " + folder.name)
    return shows, errors


ART_SETTINGS = ("logo", "poster", "fanart", "banner", "season-poster", "season-banner", "thumb")  # Settings › Artwork (1.14.0)


def missing_items(movie, off=()):
    """What a title lacks: [{"kind", "count", "label"}]. The page, the counts and Fill missing items all use this list.
    off (1.14.0): the kinds of artwork switched off in Settings; they are never counted as missing."""
    tv = movie.get("media_type") == "tv"
    result = []
    def add(kind, count, one, many):
        count = int(count or 0)
        if count and kind not in off:
            result.append({"kind": kind, "count": count, "label": one if count == 1 else str(count) + " " + many})
    add("nfo", not movie.get("has_nfo"), "metadata (NFO)", "")
    add("logo", not movie.get("has_logo"), "clear logo", "")
    add("poster", not movie.get("has_poster"), "poster", "")
    add("fanart", not movie.get("has_fanart"), "background (fanart)", "")
    if tv:
        add("banner", not movie.get("has_banner"), "banner", "")
        add("season-poster", movie.get("missing_season_posters"), "1 season poster", "season posters")
        add("thumb", movie.get("missing_thumbs"), "1 episode picture", "episode pictures")
        add("episode-nfo", movie.get("missing_episode_nfos"), "1 episode NFO", "episode NFOs")
    return result


def fill_state(movie):
    """Where one title of a Fill missing items request stands: working, match, failed, unavailable or filled."""
    if not movie.get("active", True):
        return "removed"
    status = movie.get("status")
    if movie.get("fill_requested") or movie.get("filling") or status in {"queued", "fetching", "waiting"}:
        return "working"
    if status == "needs_match" or movie.get("fill_outcome") == "needs_match":
        return "match"
    if status == "error" or movie.get("fill_outcome") == "failed":
        return "failed"
    if status == "no_logo" or movie.get("fill_outcome") == "unavailable":
        return "unavailable"
    return "filled"


def title_key(value):
    """A–Z order like the page's: case and accents ignored, numbers by value ("Rocky 2" before "Rocky 10")."""
    value = unicodedata.normalize("NFKD", str(value or "")).casefold()
    value = " ".join("".join(c if c.isalnum() else " " for c in value if not unicodedata.combining(c)).split())
    return [int(part) if index % 2 else part for index, part in enumerate(re.split(r"(\d+)", value))]


def number(value, fallback=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


def rank_candidates(payload, media_type="movie"):
    candidates = []
    seen = set()
    for kind in (("hdtvlogo", "clearlogo") if media_type == "tv" else ("hdmovielogo", "movielogo")):
        for image in payload.get(kind, []) or []:
            if not isinstance(image, dict):
                continue
            url = image.get("url", "")
            try:
                parsed = urllib.parse.urlsplit(url)
                port = parsed.port
            except (ValueError, TypeError):
                continue
            if parsed.scheme not in {"http", "https"} or parsed.hostname != "assets.fanart.tv" or parsed.username or parsed.password:
                continue
            if port not in (None, 443, 80) or not parsed.path.startswith("/fanart/"):
                continue
            image_id = str(image.get("id", ""))
            if not image_id or image_id in seen:
                continue
            seen.add(image_id)
            candidates.append({"id": image_id, "url": urllib.parse.urlunsplit(("https", "assets.fanart.tv", parsed.path, parsed.query, "")),
                               "lang": str(image.get("lang", "")), "width": number(image.get("width")),
                               "height": number(image.get("height")), "likes": number(image.get("likes")), "kind": kind})
    def score(item):
        lang = item["lang"].lower()
        return (0 if lang == "en" else 1 if lang in {"00", "", "none"} else 2,
                0 if item["kind"] in {"hdmovielogo", "hdtvlogo"} else 1,
                -item["width"] * item["height"], -item["likes"], item["id"])
    candidates.sort(key=score)
    recommended = next((c["id"] for c in candidates if c["lang"].lower() in {"en", "00", "", "none"}), None)
    for item in candidates:
        item["recommended"] = item["id"] == recommended
    return candidates


def validate_png(data):
    if len(data) > MAX_IMAGE_BYTES or not data.startswith(PNG_SIGNATURE):
        raise TagError("Downloaded artwork is not a valid PNG.", 502)
    offset, chunks, compressed, header = 8, [], bytearray(), None
    ended = False
    while offset + 12 <= len(data):
        length = struct.unpack(">I", data[offset:offset + 4])[0]
        kind = data[offset + 4:offset + 8]
        end = offset + 12 + length
        if end > len(data):
            raise TagError("Downloaded PNG is incomplete.", 502)
        value = data[offset + 8:offset + 8 + length]
        crc = struct.unpack(">I", data[offset + 8 + length:end])[0]
        if zlib.crc32(kind + value) & 0xffffffff != crc:
            raise TagError("Downloaded PNG failed its integrity check.", 502)
        if not chunks and kind != b"IHDR":
            raise TagError("Downloaded PNG has no header.", 502)
        if kind == b"IHDR":
            if header is not None or length != 13:
                raise TagError("Downloaded PNG has an invalid header.", 502)
            header = struct.unpack(">IIBBBBB", value)
        elif kind == b"IDAT":
            compressed.extend(value)
        elif kind == b"IEND":
            if length or end != len(data):
                raise TagError("Downloaded PNG has an invalid ending.", 502)
            ended = True
            break
        chunks.append(kind)
        offset = end
    if not ended or not header or not compressed:
        raise TagError("Downloaded PNG is incomplete.", 502)
    width, height, depth, color, compression, filtering, interlace = header
    legal_depths = {0: {1, 2, 4, 8, 16}, 2: {8, 16}, 3: {1, 2, 4, 8}, 4: {8, 16}, 6: {8, 16}}
    if not 0 < width <= 8192 or not 0 < height <= 8192 or width * height > 32_000_000 or depth not in legal_depths.get(color, set()) or compression or filtering or interlace not in {0, 1}:
        raise TagError("Downloaded PNG has unsupported dimensions or encoding.", 502)
    if color == 3 and b"PLTE" not in chunks:
        raise TagError("Downloaded PNG has no palette.", 502)
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color]
    passes = [(0, 0, 1, 1)] if interlace == 0 else [(0,0,8,8),(4,0,8,8),(0,4,4,8),(2,0,4,4),(0,2,2,4),(1,0,2,2),(0,1,1,2)]
    rows = []
    for x, y, dx, dy in passes:
        w, h = max(0, (width-x+dx-1)//dx), max(0, (height-y+dy-1)//dy)
        if w and h:
            rows.extend([1 + (w * channels * depth + 7)//8] * h)
    expected = sum(rows)
    try:
        inflater = zlib.decompressobj()
        raw = inflater.decompress(bytes(compressed), expected + 1)
        if not inflater.eof or inflater.unused_data or len(raw) != expected:
            raise ValueError()
        cursor = 0
        for row_length in rows:
            if raw[cursor] > 4:
                raise ValueError()
            cursor += row_length
    except (zlib.error, ValueError):
        raise TagError("Downloaded PNG pixel data is damaged.", 502)
    return width, height


class RestrictedRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, allowed):
        self.allowed = allowed
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urllib.parse.urlsplit(newurl)
        if parsed.scheme != "https" or parsed.hostname not in self.allowed or parsed.port not in (None, 443) or parsed.username or parsed.password:
            raise TagError("Artwork service returned an unsafe redirect.", 502)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def read_secret(path):
    if not path:
        return ""
    try:
        return Path(path).read_text().strip()
    except OSError:
        return ""


class Services:
    def __init__(self):
        # Keys typed in Settings win; otherwise the private key files. Read on every use, so no restart is needed.
        self.key_files = {"fanart": os.environ.get("FANART_API_KEY_FILE"), "tmdb": os.environ.get("TMDB_API_KEY_FILE"), "tvdb": os.environ.get("TVDB_API_KEY_FILE")}
        self.key_overrides = {}
        self.cache, self.cache_lock = {}, threading.Lock()
        self.tvdb_token = (0.0, "")
        self.radarr_key = read_secret(os.environ.get("RADARR_API_KEY_FILE"))
        # Radarr and Sonarr are optional helpers for identifying folders; without them Tag searches TMDB and TheTVDB.
        self.radarr_url = os.environ.get("RADARR_URL", "").rstrip("/")
        self.radarr_cache = {}
        self.sonarr_key = read_secret(os.environ.get("SONARR_API_KEY_FILE"))
        self.sonarr_url = os.environ.get("SONARR_URL", "").rstrip("/")
        self.lock = threading.RLock()
        self.stop_event = None

    def key(self, name):
        return self.key_overrides.get(name) or read_secret(self.key_files.get(name))

    fanart_key = property(lambda self: self.key("fanart"))
    tmdb_key = property(lambda self: self.key("tmdb"))
    tvdb_key = property(lambda self: self.key("tvdb"))

    def cached(self, name, fetch, ttl=3600):
        """Provider answers are reused for an hour; failures are never kept."""
        with self.cache_lock:
            hit = self.cache.get(name)
            if hit and time.time() - hit[0] < ttl:
                return hit[1]
        value = fetch()
        with self.cache_lock:
            if len(self.cache) > 400:
                self.cache.clear()
            self.cache[name] = (time.time(), value)
        return value

    def forget(self):
        with self.cache_lock:
            self.cache.clear()
        self.tvdb_token = (0.0, "")

    def request(self, url, headers=None, limit=MAX_IMAGE_BYTES, allowed=None, data=None):
        if self.stop_event and self.stop_event.is_set():
            raise TagError("Tag is stopping. The request will resume later.", 503)
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme not in {"https", "http"} or parsed.username or parsed.password:
            raise TagError("Service URL is invalid.", 503)
        if allowed and (parsed.scheme != "https" or parsed.hostname not in allowed or parsed.port not in (None, 443)):
            raise TagError("Artwork URL is not permitted.", 502)
        opener = urllib.request.build_opener(RestrictedRedirect(allowed or {parsed.hostname}))
        request = urllib.request.Request(url, data=data, headers={"User-Agent": "Tag/" + VERSION, **(headers or {})})
        try:
            with opener.open(request, timeout=20) as response:
                if number(response.headers.get("Content-Length")) > limit:
                    raise TagError("Service response is too large.", 502)
                deadline, body = time.monotonic() + 40, bytearray()
                while len(body) <= limit:
                    if self.stop_event and self.stop_event.is_set():
                        raise TagError("Tag is stopping. The request will resume later.", 503)
                    if time.monotonic() > deadline:
                        raise TagError("Service response timed out.", 504)
                    block = response.read(min(65536, limit + 1 - len(body)))
                    if not block:
                        break
                    body.extend(block)
                if len(body) > limit:
                    raise TagError("Service response is too large.", 502)
                return bytes(body)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise TagError("No artwork was found for this title.", 404)
            if exc.code in (401, 403):
                raise TagError("The service rejected its API key. Check the key in Settings.", 503)
            if exc.code == 429:
                raise TagError("The service is busy. Tag will retry later.", 429, max(60, number(exc.headers.get("Retry-After"), 300)))
            raise TagError("The artwork service returned an error.", 502)
        except (urllib.error.URLError, TimeoutError, OSError):
            raise TagError("Could not reach the artwork service. Tag will retry later.", 502)

    def json(self, url, headers=None, allowed=None, data=None):
        try:
            return json.loads(self.request(url, headers, 8 * 1024 * 1024, allowed, data))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise TagError("The service returned invalid data.", 502)

    def intro_pause(self, host, seconds):
        """Keeps requests to one intro database at least `seconds` apart (IntroDB allows about 30 a short while)."""
        with self.lock:
            if not hasattr(self, "intro_last"):
                self.intro_last = {}
            wait = self.intro_last.get(host, 0) + seconds - time.monotonic()
            self.intro_last[host] = time.monotonic() + max(0, wait)
        if wait > 0:
            time.sleep(wait)

    def intro_lookup(self, tvdb_id, imdb_id, season, episode, want_intro=True, want_credits=True):
        """What the public intro databases know about an episode: {"intro": {"start", "end", "source"} | None,
        "intro_none": source | None (a database says it has no intro), "credits": {"start", "source"} | None}.
        TheIntroDB (TheTVDB id) first; IntroDB (IMDb id) only for what TheIntroDB didn't know."""
        result = {"intro": None, "intro_none": None, "credits": None}
        def missing():
            return (want_intro and not result["intro"]) or (want_credits and not result["credits"])
        if tvdb_id:
            host = INTRO_HOSTS["theintrodb"]
            self.intro_pause(host, 0.3)
            query = urllib.parse.urlencode({"tvdb_id": int(tvdb_id), "season": int(season), "episode": int(episode)})
            try:
                payload = self.json("https://" + host + "/v4/media?" + query, {"Accept": "application/json"}, {host})
            except TagError as exc:
                if exc.status != 404:  # 404 = nobody has sent times for this episode
                    raise
                payload = None
            found = parse_theintrodb(payload)
            if found:
                result["intro"] = {"start": found[0], "end": found[1], "source": "TheIntroDB"}
            start = parse_credits(payload, "credits")
            if start is not None:
                result["credits"] = {"start": start, "source": "TheIntroDB"}
        if missing() and imdb_id and re.fullmatch(r"tt\d{5,12}", str(imdb_id)):
            host = INTRO_HOSTS["introdb"]
            self.intro_pause(host, 0.6)
            query = urllib.parse.urlencode({"imdb_id": imdb_id, "season": int(season), "episode": int(episode)})
            try:
                payload = self.json("https://" + host + "/segments?" + query, {"Accept": "application/json"}, {host})
            except TagError as exc:
                if exc.status != 404:
                    raise
                payload = None
            found, none = parse_introdb(payload)
            if found and not result["intro"]:
                result["intro"] = {"start": found[0], "end": found[1], "source": "IntroDB"}
            elif none and not result["intro"]:
                result["intro_none"] = "IntroDB"
            start = parse_credits(payload, "outro")
            if start is not None and not result["credits"]:
                result["credits"] = {"start": start, "source": "IntroDB"}
        return result

    def fanart_payload(self, identity, media_type="movie"):
        key = self.fanart_key
        if not key:
            raise TagError("Add a fanart.tv API key in Settings.", 503)
        endpoint = "tv" if media_type == "tv" else "movies"
        def fetch():
            with self.lock:
                data = self.json("https://webservice.fanart.tv/v3.2/" + endpoint + "/" + urllib.parse.quote(str(identity)), {"api-key": key}, {"webservice.fanart.tv"})
            if not isinstance(data, dict):
                raise TagError("fanart.tv returned invalid data.", 502)
            return data
        return self.cached(("fanart", endpoint, str(identity)), fetch, 600)

    def artwork(self, identity, media_type="movie"):
        return rank_candidates(self.fanart_payload(identity, media_type), media_type)

    def download(self, url):
        data = self.request(url, allowed={"assets.fanart.tv"})
        validate_png(data)
        return data

    def fanart_tv(self, identity, media_type="movie"):
        return fanart_tv_backgrounds(self.fanart_payload(identity, media_type), media_type)

    def tmdb(self, path, query=None):
        query = dict(query or {})
        headers = {"Accept": "application/json"}
        # A v4 read access token is a JWT; a v3 API key goes in the query string.
        if self.tmdb_key.startswith("eyJ"):
            headers["Authorization"] = "Bearer " + self.tmdb_key
        else:
            query["api_key"] = self.tmdb_key
        url = "https://api.themoviedb.org/3" + path + ("?" + urllib.parse.urlencode(query) if query else "")
        data = self.json(url, headers, {"api.themoviedb.org"})
        if not isinstance(data, dict):
            raise TagError("TMDB returned invalid data.", 502)
        return data

    def tmdb_id(self, identity, media_type="movie", tmdb_hint=None):
        """identity is Tag's resolved ID: TVDB for shows, TMDB number or IMDb tt-ID for movies."""
        if not self.tmdb_key:
            raise TagError("Add a TMDB API key in Settings.", 503)
        kind = "tv" if media_type == "tv" else "movie"
        tmdb_id = number(tmdb_hint) or (number(identity) if kind == "movie" else 0)
        if not tmdb_id:
            source = "tvdb_id" if kind == "tv" else "imdb_id"
            found = self.cached(("tmdb-find", kind, str(identity)), lambda: self.tmdb("/find/" + urllib.parse.quote(str(identity)), {"external_source": source}).get(kind + "_results") or [])
            tmdb_id = number(found[0].get("id")) if found and isinstance(found[0], dict) else 0
            if not tmdb_id:
                raise TagError("TMDB has no entry for this title.", 404)
        return tmdb_id

    def tmdb_images(self, identity, media_type="movie", tmdb_hint=None, season=None, episode=None):
        kind = "tv" if media_type == "tv" else "movie"
        path = "/" + kind + "/" + str(self.tmdb_id(identity, media_type, tmdb_hint))
        if season is not None:
            path += "/season/" + str(int(season)) + ("/episode/" + str(int(episode)) if episode is not None else "")
        return self.cached(("tmdb", path), lambda: self.tmdb(path + "/images"))

    def tmdb_details(self, identity, tmdb_hint=None):
        path = "/movie/" + str(self.tmdb_id(identity, "movie", tmdb_hint))
        return self.cached(("tmdb", path, "details"), lambda: self.tmdb(path, {"append_to_response": "credits,release_dates"}))

    # 1.10.0: details for completing NFOs. Not cached: these answers are large and each is used once.
    def tmdb_complete(self, path, extra):
        return self.tmdb(path, {"append_to_response": extra})

    def youtube_plays(self, video):
        """False when YouTube says the video is gone or private. An outage says nothing about the video: True."""
        url = "https://www.youtube.com/oembed?" + urllib.parse.urlencode({"format": "json", "url": "https://www.youtube.com/watch?v=" + video})
        try:
            self.request(url, limit=1024 * 1024, allowed={"www.youtube.com"})
        except TagError as exc:
            if self.stop_event and self.stop_event.is_set():
                raise
            return exc.status not in {404, 503}  # 503: refused, which is how YouTube answers for a private video
        return True

    def trailer(self, kind, tmdb_id, data, tvdb_id=None):
        """1.12.0: the link to a title's trailer, or "". The first video that plays, from: TMDB's trailers; for a show, its first
        season's, TheTVDB's and then the later seasons'; for a movie, Radarr's; trailers in the original language; teasers."""
        path = "/" + kind + "/" + str(int(tmdb_id))
        def season(numbers):
            for n in numbers:
                yield from tmdb_videos(self.tmdb(path + "/season/" + str(n) + "/videos"))
        def radarr():
            managed = next((m for m in self.radarr_movies("movie") if number(m.get("tmdbId")) == int(tmdb_id)), {})
            return [v for v in [youtube_id(managed.get("youTubeTrailerId"))] if v]
        def original():
            language = str(data.get("original_language") or "")
            return tmdb_videos(self.tmdb(path + "/videos", {"include_video_language": language})) if re.fullmatch(r"[a-z]{2}", language) and language != "en" else []
        sources = [lambda: tmdb_videos(data.get("videos"))]
        if kind == "tv":
            seasons = sorted(n for n in (number(s.get("season_number")) for s in data.get("seasons") or [] if isinstance(s, dict)) if n > 0)[:30]
            sources += [lambda: season(seasons[:1]), lambda: tvdb_trailers(self.tvdb_series(tvdb_id).get("trailers")) if tvdb_id and self.tvdb_key else [],
                        lambda: season(seasons[1:])]
        else:
            sources.append(radarr)
        sources += [original, lambda: tmdb_videos(data.get("videos"), "Teaser")]
        tried = set()
        for source in sources:
            try:
                for video in source():
                    if video not in tried and self.youtube_plays(video):
                        return "plugin://plugin.video.youtube/play/?video_id=" + video
                    tried.add(video)
            except TagError:  # one source being down doesn't hold up the others or the rest of the NFO
                if self.stop_event and self.stop_event.is_set():
                    raise
        return ""

    def tmdb_fanart(self, identity, media_type="movie", tmdb_hint=None):
        return tmdb_backdrops(self.tmdb_images(identity, media_type, tmdb_hint))

    # 1.11.0: IMDb's episode ratings. Radarr and Sonarr don't have them; IMDb publishes every rating (from 5 votes up) in one
    # file a day, for personal use. Tag keeps it as a small database in the data folder: 1.6 million rows are too many for memory.
    IMDB_URL = "https://datasets.imdbws.com/title.ratings.tsv.gz"
    imdb_path, imdb_failed = None, 0.0

    def imdb_refresh(self):
        """Download IMDb's ratings file and put it in place whole, or leave the copy that is there."""
        data = self.request(self.IMDB_URL, limit=40 * 1024 * 1024, allowed={"datasets.imdbws.com"})
        def rows():
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as file:
                for count, line in enumerate(file):
                    if count > 20_000_000 or (self.stop_event and self.stop_event.is_set()):
                        raise TagError("IMDb's ratings file could not be read.", 502)
                    match = re.fullmatch(rb"tt(\d{5,12})\t(\d{1,2}(?:\.\d)?)\t(\d{1,10})\s*", line)
                    if match:
                        yield int(match[1]), float(match[2]), int(match[3])
        new = self.imdb_path.with_name(self.imdb_path.name + ".new")
        new.unlink(missing_ok=True)
        try:
            with contextlib.closing(sqlite3.connect(new)) as db:
                db.execute("PRAGMA journal_mode=OFF")
                db.execute("PRAGMA synchronous=OFF")
                db.execute("CREATE TABLE ratings (id INTEGER PRIMARY KEY, value REAL NOT NULL, votes INTEGER NOT NULL)")
                db.executemany("INSERT OR REPLACE INTO ratings VALUES(?,?,?)", rows())
                db.commit()
                if not db.execute("SELECT 1 FROM ratings LIMIT 1").fetchone():
                    raise TagError("IMDb's ratings file was empty.", 502)
            os.replace(new, self.imdb_path)
        except (OSError, EOFError, zlib.error, sqlite3.Error):
            raise TagError("IMDb's ratings file could not be read.", 502)
        finally:
            with contextlib.suppress(OSError):
                new.unlink(missing_ok=True)

    def imdb_ready(self):
        """True when there is a ratings copy to use. Refreshed when a day old; after a failure the old copy is used for an hour."""
        if not self.imdb_path:
            return False
        try:
            age = time.time() - self.imdb_path.stat().st_mtime
        except OSError:
            age = None
        if (age is None or age > 24 * 3600) and time.time() - self.imdb_failed > 3600:
            try:
                self.imdb_refresh()
                return True
            except TagError as exc:
                if self.stop_event and self.stop_event.is_set():
                    raise
                self.imdb_failed = time.time()
                LOG.info("IMDb's ratings could not be refreshed: %s", exc)
        return age is not None

    def imdb_rating(self, imdb_id):
        match = re.fullmatch(r"tt(\d{5,12})", str(imdb_id or ""))
        if not match or not self.imdb_path or not self.imdb_path.is_file():
            return []
        try:
            with contextlib.closing(sqlite3.connect("file:" + urllib.parse.quote(str(self.imdb_path)) + "?mode=ro", uri=True, timeout=10)) as db:
                row = db.execute("SELECT value, votes FROM ratings WHERE id=?", (int(match[1]),)).fetchone()
        except sqlite3.Error:
            return []
        return [{"name": "imdb", "value": row[0], "votes": row[1]}] if row and 0 < row[0] <= 10 and row[1] >= MIN_VOTES else []

    def imdb_episode(self, tmdb_id, tvdb_id, found, at, title, aired):
        """An episode's IMDb ID: from TMDB's record of it, else from TheTVDB's, which numbers shows the way the files do."""
        def ask(fetch):
            try:
                return fetch()
            except TagError as exc:
                # Not known there, or no (valid) key: the other service may know. Anything else is tried again later.
                if exc.status in {404, 422, 503} and not (self.stop_event and self.stop_event.is_set()):
                    return None
                raise
        valid = lambda value: str(value) if re.fullmatch(r"tt\d{5,12}", str(value or "")) else ""
        if found:
            season = number(found.get("season_number"), at[0])
            ids = ask(lambda: self.tmdb("/tv/%d/season/%d/episode/%d/external_ids" % (int(tmdb_id), season, number(found.get("episode_number"), at[1]))))
            if valid((ids or {}).get("imdb_id")):
                return valid(ids["imdb_id"])
        if not self.tvdb_key or not number(tvdb_id):
            return ""
        season = ask(lambda: self.tvdb_season(number(tvdb_id), at[0])) or {}
        listed = [{"id": e.get("id"), "episode_number": e.get("number"), "name": e.get("name"), "air_date": e.get("aired")} for e in season.get("episodes") or [] if isinstance(e, dict)]
        same = match_episode(listed, at, title, aired)
        if not same:
            return ""
        record = ask(lambda: self.tvdb("/episodes/" + str(int(same["id"])) + "/extended")) or {}
        return next((valid(r.get("id")) for r in record.get("remoteIds") or [] if isinstance(r, dict) and r.get("sourceName") == "IMDB" and valid(r.get("id"))), "")

    def tvdb(self, path):
        """TheTVDB v4: log in with the API key, keep the token, and log in again once if it has expired."""
        key = self.tvdb_key
        if not key:
            raise TagError("Add a TheTVDB API key in Settings.", 503)
        for attempt in (0, 1):
            made, token = self.tvdb_token
            if not token or time.time() - made > 20 * 24 * 3600 or attempt:
                login = self.json("https://api4.thetvdb.com/v4/login", {"Content-Type": "application/json", "Accept": "application/json"},
                                  {"api4.thetvdb.com"}, json.dumps({"apikey": key}).encode())
                token = str(((login or {}).get("data") or {}).get("token") or "")
                if not token:
                    raise TagError("TheTVDB did not accept the API key.", 503)
                self.tvdb_token = (time.time(), token)
            try:
                data = self.json("https://api4.thetvdb.com/v4" + path, {"Authorization": "Bearer " + token, "Accept": "application/json"}, {"api4.thetvdb.com"})
            except TagError as exc:
                if exc.status == 503 and not attempt:
                    continue
                raise
            if not isinstance(data, dict) or not isinstance(data.get("data"), (dict, list)):
                raise TagError("TheTVDB returned invalid data.", 502)
            return data["data"]

    def tvdb_cached(self, path):
        return self.cached(("tvdb", path), lambda: self.tvdb(path))

    def tvdb_series_artworks(self, tvdb_id):
        return self.tvdb_cached("/series/" + str(int(tvdb_id)) + "/artworks").get("artworks") or []

    def tvdb_series(self, tvdb_id):
        return self.tvdb_cached("/series/" + str(int(tvdb_id)) + "/extended?short=true")

    def tvdb_season(self, tvdb_id, season):
        """The aired-order season with that number: its artwork and episodes."""
        seasons = self.tvdb_series(tvdb_id).get("seasons") or []
        found = [s for s in seasons if isinstance(s, dict) and number(s.get("number"), -1) == int(season) and ((s.get("type") or {}).get("type") or "official") == "official"]
        if not found:
            raise TagError("TheTVDB has no season " + str(season) + " for this show.", 404)
        return self.tvdb_cached("/seasons/" + str(int(found[0]["id"])) + "/extended")

    def tvdb_translation(self, record, identity):
        """English name and overview; {} when TheTVDB has no English text."""
        try:
            data = self.tvdb_cached("/" + record + "/" + str(int(identity)) + "/translations/eng")
        except TagError as exc:
            if exc.status == 404:
                return {}
            raise
        return data if isinstance(data, dict) else {}

    def download_fanart(self, url):
        if not image_url(url):
            raise TagError("Artwork URL is not permitted.", 400)
        return as_jpeg(self.request(url, limit=MAX_FANART_BYTES, allowed=FANART_HOSTS))

    def connection(self, media_type):
        return (self.sonarr_url, self.sonarr_key, "series", "tvdbId", "tvdb_id") if media_type == "tv" else (self.radarr_url, self.radarr_key, "movie", "tmdbId", "tmdb_id")

    def radarr_movies(self, media_type="movie"):
        base, key, resource, _, _ = self.connection(media_type)
        if not key or not base:
            return []
        with self.lock:
            cached = self.radarr_cache.get(media_type, (0, []))
            if time.time() - cached[0] > 300:
                data = self.json(base + "/api/v3/" + resource, {"X-Api-Key": key})
                if not isinstance(data, list):
                    raise TagError("The media manager returned invalid library data.", 502)
                cached = self.radarr_cache[media_type] = (time.time(), data)
            return [item for item in cached[1] if isinstance(item, dict)]

    def episode_files(self, series_id):
        """Sonarr's episode files for one series (each has dateAdded, when Sonarr imported it)."""
        base, key = self.sonarr_url, self.sonarr_key
        if not key or not base:
            return []
        data = self.json(base + "/api/v3/episodefile?seriesId=" + str(int(series_id)), {"X-Api-Key": key})
        if not isinstance(data, list):
            raise TagError("The media manager returned invalid library data.", 502)
        return [item for item in data if isinstance(item, dict)]

    def provider_matches(self, movie):
        """Without Radarr/Sonarr: search TMDB (movies) or TheTVDB (shows) for the folder's title and year."""
        tv = movie.get("media_type") == "tv"
        title, year = str(movie["title"]), movie.get("year")
        if tv:
            if not self.tvdb_key:
                raise TagError("Add a TheTVDB API key in Settings so Tag can identify shows.", 503)
            def search(with_year):
                query = {"query": title, "type": "series", **({"year": year} if with_year and year else {})}
                return search_results_tvdb(self.tvdb("/search?" + urllib.parse.urlencode(query)))[:20]
        else:
            if not self.tmdb_key:
                raise TagError("Add a TMDB API key in Settings so Tag can identify movies.", 503)
            def search(with_year):
                query = {"query": title, **({"year": year} if with_year and year else {})}
                return search_results_tmdb(self.tmdb("/search/movie", query))[:20]
        found = self.cached(("search", tv, title, year), lambda: search(True))
        if not found and year:
            found = self.cached(("search", tv, title, None), lambda: search(False))
        return found

    def matches(self, movie):
        base, key, resource, id_field, public_id = self.connection(movie.get("media_type", "movie"))
        if not key or not base:
            return self.provider_matches(movie)
        query = str(movie["title"]) + (" " + str(movie["year"]) if movie.get("year") else "")
        data = self.json(base + "/api/v3/" + resource + "/lookup?" + urllib.parse.urlencode({"term": query}), {"X-Api-Key": key})
        if not isinstance(data, list):
            raise TagError("The media manager returned invalid search results.", 502)
        results, seen = [], set()
        for item in data[:50]:
            if not isinstance(item, dict):
                continue
            identity = number(item.get(id_field))
            if identity > 0 and identity not in seen:
                seen.add(identity)
                results.append({public_id: identity, "title": str(item.get("title", "")), "year": number(item.get("year")) or None})
        return results


def search_results_tmdb(payload):
    results = []
    for item in (payload or {}).get("results") or []:
        if isinstance(item, dict) and number(item.get("id")) > 0:
            results.append({"tmdb_id": number(item["id"]), "title": str(item.get("title") or item.get("name") or ""),
                            "year": number(str(item.get("release_date") or "")[:4]) or None,
                            "popularity": float(item.get("popularity") or 0) if isinstance(item.get("popularity"), (int, float)) else 0.0})
    return results


def search_results_tvdb(items):
    results, seen = [], set()
    for item in items or []:
        if not isinstance(item, dict):
            continue
        identity = number(item.get("tvdb_id") or str(item.get("id") or "").replace("series-", ""))
        if identity > 0 and identity not in seen:
            seen.add(identity)
            results.append({"tvdb_id": identity, "title": str(item.get("name") or ""), "year": number(item.get("year")) or None})
    return results


def select_match(movie, results):
    exact = [item for item in results if normalized(item["title"]) == normalized(movie["title"]) and (not movie.get("year") or item.get("year") == movie["year"])]
    if len(exact) == 1:
        return exact[0]
    # TMDB can list several titles with the same name and year (a film and an obscure short, say).
    # Take the clear favourite only when it is far more popular than the next; near ties still ask.
    ranked = sorted(exact, key=lambda item: item.get("popularity") or 0, reverse=True)
    if len(ranked) > 1 and (ranked[0].get("popularity") or 0) >= 5 * max(ranked[1].get("popularity") or 0, 0.5):
        return ranked[0]
    return None


def retry_delay(attempts, error=None):
    if error and error.status == 404:
        return 24 * 60 * 60
    return max(min(60 * 2 ** min(max(attempts - 1, 0), 10), 6 * 60 * 60), (error.retry_after or 0) if error else 0)


def open_movie_directory(root, folder):
    directory = safe_directory(root, folder)
    descriptor = os.open(Path(root), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for component in directory.relative_to(Path(root).absolute()).parts:
            child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


def install_logo(root, folder, data_dir, movie_id, data, replace=False):
    validate_png(data)
    directory = safe_directory(root, Path(root) / folder)
    # Operate relative to an open directory descriptor; reject symbolic links.
    directory_fd = open_movie_directory(root, directory)
    temporary = ".tag-clearlogo-" + uuid.uuid4().hex + ".tmp"
    try:
        try:
            old_stat = os.stat("clearlogo.png", dir_fd=directory_fd, follow_symlinks=False)
        except FileNotFoundError:
            old_stat = None
        if old_stat and not stat.S_ISREG(old_stat.st_mode):
            raise TagError("Existing clearlogo.png is not a regular file.", 409)
        if old_stat and not replace:
            return False
        if old_stat and old_stat.st_size > MAX_IMAGE_BYTES:
            raise TagError("Existing logo is too large to safely back up.", 409)
        if old_stat:
            backup_dir = Path(data_dir) / "backups" / movie_id
            backup_dir.mkdir(parents=True, exist_ok=True)
            backup = backup_dir / (time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-" + uuid.uuid4().hex + ".png")
            old_fd = os.open("clearlogo.png", os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory_fd)
            with os.fdopen(old_fd, "rb") as source, backup.open("xb") as target:
                while True:
                    block = source.read(65536)
                    if not block:
                        break
                    target.write(block)
                target.flush()
                os.fsync(target.fileno())
        temp_fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644, dir_fd=directory_fd)
        with os.fdopen(temp_fd, "wb") as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        safe_directory(root, directory)
        live_stat, opened_stat = directory.stat(), os.fstat(directory_fd)
        if (live_stat.st_ino, live_stat.st_dev) != (opened_stat.st_ino, opened_stat.st_dev):
            raise TagError("The folder moved while downloading. Please try again.", 409)
        if replace:
            # Refuse races where another process changed the logo since backup.
            try:
                now_stat = os.stat("clearlogo.png", dir_fd=directory_fd, follow_symlinks=False)
            except FileNotFoundError:
                now_stat = None
            if (old_stat is None) != (now_stat is None) or (old_stat and (old_stat.st_ino, old_stat.st_mtime_ns, old_stat.st_size) != (now_stat.st_ino, now_stat.st_mtime_ns, now_stat.st_size)):
                raise TagError("The logo changed while downloading. Please try again.", 409)
            os.replace(temporary, "clearlogo.png", src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
        else:
            try:
                os.link(temporary, "clearlogo.png", src_dir_fd=directory_fd, dst_dir_fd=directory_fd, follow_symlinks=False)
            except FileExistsError:
                return False
        os.fsync(directory_fd)
        return True
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary, dir_fd=directory_fd)
        os.close(directory_fd)


def install_file(root, folder, name, data_dir, movie_id, data, backup_label, expected=None, create_only=False):
    """Write folder/name atomically. Explicit saves replace any existing file and keep the old one in
    data/backups/<id>/; expected (a file version, or "none" for no file) refuses the write if the file changed
    since the editor read it. create_only (automatic filling) never replaces: False if the file appeared meanwhile."""
    if not re.fullmatch(r"[^/\\\x00]{1,240}", name) or name.startswith((".", "@")):
        raise TagError("Invalid file name.", 400)
    directory = safe_directory(root, Path(root) / folder)
    directory_fd = open_movie_directory(root, directory)
    temporary = ".tag-" + uuid.uuid4().hex + ".tmp"
    def current():
        try:
            return os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
        except FileNotFoundError:
            return None
    try:
        old_stat = current()
        if old_stat and not stat.S_ISREG(old_stat.st_mode):
            raise TagError("The existing " + name + " is not a regular file.", 409)
        if create_only and old_stat:
            return False
        if expected is not None and (stat_version(old_stat) or "none") != expected:
            raise changed_since_opened(name)
        if old_stat:
            backup_dir = Path(data_dir) / "backups" / movie_id
            backup_dir.mkdir(parents=True, exist_ok=True)
            label = re.sub(r"[^A-Za-z0-9_-]+", "-", backup_label)[:60]
            backup = backup_dir / (label + "-" + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-" + uuid.uuid4().hex[:8] + Path(name).suffix.lower())
            old_fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory_fd)
            with os.fdopen(old_fd, "rb") as source, backup.open("xb") as target:
                while True:
                    block = source.read(1024 * 1024)
                    if not block:
                        break
                    target.write(block)
                target.flush()
                os.fsync(target.fileno())
        temp_fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644, dir_fd=directory_fd)
        with os.fdopen(temp_fd, "wb") as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        safe_directory(root, directory)
        live_stat, opened_stat = directory.stat(), os.fstat(directory_fd)
        if (live_stat.st_ino, live_stat.st_dev) != (opened_stat.st_ino, opened_stat.st_dev):
            raise TagError("The folder moved while saving. Please try again.", 409)
        if create_only:
            try:  # a hard link never replaces: another program's file that appeared meanwhile wins
                os.link(temporary, name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd, follow_symlinks=False)
            except FileExistsError:
                return False
        else:
            now_stat = current()
            if expected is not None and (stat_version(now_stat) or "none") != expected:
                raise changed_since_opened(name)
            if (old_stat is None) != (now_stat is None) or (old_stat is not None and (now_stat.st_ino, now_stat.st_mtime_ns, now_stat.st_size) != (old_stat.st_ino, old_stat.st_mtime_ns, old_stat.st_size)):
                raise TagError(name + " changed while saving. Please try again.", 409)
            os.replace(temporary, name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
        os.fsync(directory_fd)
        return True
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary, dir_fd=directory_fd)
        os.close(directory_fd)


def remove_file(root, folder, name, data_dir, movie_id, backup_name):
    """Take one file out of a title folder (1.15.0, Settings › Artwork › Remove). A copy goes to data/backups/<id>/ first,
    under the name Earlier versions looks for, so it can be put back. Returns the bytes removed, or None when there was
    no regular file. The file is only removed if it is still the one that was copied."""
    if not re.fullmatch(r"[^/\\\x00]{1,240}", name) or name.startswith((".", "@")) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,120}", backup_name):
        raise TagError("Invalid file name.", 400)
    directory = safe_directory(root, Path(root) / folder)
    directory_fd = open_movie_directory(root, directory)
    backup = None
    try:
        try:
            old_fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory_fd)
        except (FileNotFoundError, OSError):
            return None
        with os.fdopen(old_fd, "rb") as source:
            opened = os.fstat(source.fileno())
            if not stat.S_ISREG(opened.st_mode):
                return None
            backup_dir = Path(data_dir) / "backups" / movie_id
            backup_dir.mkdir(parents=True, exist_ok=True)
            backup = backup_dir / backup_name
            copied = 0
            with backup.open("xb") as target:
                while True:
                    block = source.read(1024 * 1024)
                    if not block:
                        break
                    target.write(block)
                    copied += len(block)
                target.flush()
                os.fsync(target.fileno())
        now = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
        live, held = directory.stat(), os.fstat(directory_fd)
        if (copied != opened.st_size or (now.st_ino, now.st_mtime_ns, now.st_size) != (opened.st_ino, opened.st_mtime_ns, opened.st_size)
                or (live.st_ino, live.st_dev) != (held.st_ino, held.st_dev)):
            raise TagError(name + " changed while it was being removed.", 409)
        os.unlink(name, dir_fd=directory_fd)
        os.fsync(directory_fd)
        backup = None
        return copied
    finally:
        if backup is not None:  # nothing was removed: the copy is not an earlier version
            with contextlib.suppress(OSError):
                backup.unlink()
        os.close(directory_fd)


def install_jpeg(root, folder, name, data_dir, movie_id, data, backup_label, create_only=False):
    """(width, height) of the saved picture; None when create_only found a file already there."""
    size = jpeg_dimensions(data)
    if len(data) > MAX_FANART_BYTES:
        raise TagError("The image is larger than 40 MB.", 413)
    return size if install_file(root, folder, name, data_dir, movie_id, data, backup_label, create_only=create_only) else None


def install_fanart(root, folder, data_dir, movie_id, data):
    """Write fanart.jpg into the title folder, replacing any existing one. The old file is kept in data/backups."""
    return install_jpeg(root, folder, FANART_NAME, data_dir, movie_id, data, "fanart")


def as_jpeg(data):
    """Downloads are saved as JPEG: JPEGs as they are, other pictures (PNG, WebP) converted with Pillow."""
    if data.startswith(b"\xff\xd8\xff"):
        jpeg_dimensions(data)
        return data
    try:
        from PIL import Image
    except ImportError:
        raise TagError("The image is not a JPEG.", 415)
    try:
        with Image.open(io.BytesIO(data)) as image:
            image = image.convert("RGB")
            output = io.BytesIO()
            image.save(output, "JPEG", quality=93)
    except (OSError, ValueError, Image.DecompressionBombError):
        raise TagError("The image could not be read.", 415)
    data = output.getvalue()
    jpeg_dimensions(data)
    return data


def make_thumbnail(data, box=THUMB_SIZE):
    """A small JPEG of a picture for the lists. Needs Pillow (installed in the container)."""
    try:
        from PIL import Image
    except ImportError:
        raise TagError("Thumbnails need Pillow, which is not installed.", 503)
    try:
        with Image.open(io.BytesIO(data)) as image:
            image.draft("RGB", (box[0] * 2, box[1] * 2))  # decode JPEGs at reduced size: fast, little memory
            image = image.convert("RGB")
            image.thumbnail(box)
            output = io.BytesIO()
            image.save(output, "JPEG", quality=82, optimize=True)
            return output.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError):
        raise TagError("This picture could not be read.", 415)


# ----- Intros (1.8.0): <video>.edl beside each TV episode marks its intro for skipping -----
# Kodi-style .edl files: "start end 3" (seconds) is a stretch a player may offer to skip. Times come first from
# listening: the stretch of sound a season's episodes share near their start is the theme (needs fpcalc, Chromaprint).
# When listening can't tell, two public, community-run intro databases are asked (their times may come from another
# release of the episode: Slow Horses S1E4-6 were 7 s off on one library's files).
INTRO_HOSTS = {"theintrodb": "api.theintrodb.org", "introdb": "api.introdb.app"}
INTRO_LISTEN_SECONDS = 600            # how much of each episode's start is listened to
INTRO_SHORTEST, INTRO_LONGEST = 8, 200
PRINT_STEP = 4096 / 3 / 11025         # seconds per Chromaprint item (4096-sample frames, 2/3 overlap, 11025 Hz)
PRINT_BITS = 6                        # items differing in at most this many of 32 bits are the same sound
PRINT_GAP = 3.5                       # seconds of different sound allowed inside one shared stretch
INTRO_RECHECK = 7 * 24 * 3600         # an episode with no intro found is looked up again a week later
INTRO_NONE_RECHECK = 30 * 24 * 3600   # a database said it has no intro
CREDITS_LISTEN_SECONDS = 600          # 1.9.0: how much of each episode's end is listened to for its credits
CREDITS_SHORTEST, CREDITS_LONGEST = 10, 420
CREDITS_END_SLACK = 45                # the shared closing music must run to within this many seconds of the end


def popcount(value):
    return bin(value).count("1")


def sane_intro(start, end):
    """(start, end) seconds if they look like an intro, else None."""
    try:
        start, end = max(0.0, float(start or 0)), float(end)
    except (TypeError, ValueError):
        return None
    if not 3 <= end - start <= 300 or end > 1800:
        return None
    return round(start, 2), round(end, 2)


def parse_theintrodb(payload):
    """TheIntroDB /v4/media: {"intro": [{"start_ms": n|null, "end_ms": n|null}], ...}."""
    intros = payload.get("intro") if isinstance(payload, dict) else None
    for item in intros if isinstance(intros, list) else []:
        if isinstance(item, dict) and isinstance(item.get("end_ms"), (int, float)) and not isinstance(item.get("end_ms"), bool):
            start = item.get("start_ms") if isinstance(item.get("start_ms"), (int, float)) else 0
            found = sane_intro(start / 1000, item["end_ms"] / 1000)
            if found:
                return found
    return None


def parse_introdb(payload):
    """IntroDB /segments: {"intro": {"start_ms", "end_ms"} | null, "no_intro": bool, ...}. (found, says_none)."""
    if not isinstance(payload, dict):
        return None, False
    intro = payload.get("intro")
    if isinstance(intro, dict) and isinstance(intro.get("end_ms"), (int, float)) and not isinstance(intro.get("end_ms"), bool):
        start = intro.get("start_ms") if isinstance(intro.get("start_ms"), (int, float)) else 0
        found = sane_intro(start / 1000, intro["end_ms"] / 1000)
        if found:
            return found, False
    return None, payload.get("no_intro") is True


def parse_credits(payload, key):
    """Credits start (seconds) from TheIntroDB ("credits": [{"start_ms", "end_ms"}]) or IntroDB ("outro": {...})."""
    value = payload.get(key) if isinstance(payload, dict) else None
    items = value if isinstance(value, list) else [value]
    for item in items:
        start = item.get("start_ms") if isinstance(item, dict) else None
        if isinstance(start, (int, float)) and not isinstance(start, bool) and start > 0:
            return round(start / 1000, 2)
    return None


def read_edl_marks(path):
    """(intro, credits start) from an .edl file: the intro is an early (before 10 min), short (<= 240 s) action-3
    stretch, the credits the last action-3 stretch after it."""
    intro, credits = None, None
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 65536:
            return None, None
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            parts = line.split()
            if len(parts) < 3 or parts[2] != "3":
                continue
            start, end = float(parts[0]), float(parts[1])
            if intro is None and start < 600 and 0 < end - start <= 240:
                intro = (start, end)
            elif end > start:
                credits = start
    except (OSError, ValueError):
        return None, None
    return intro, credits


def read_edl_intro(path):
    """The first skippable stretch (action 3) in an .edl file, or None."""
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 65536:
            return None
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            parts = line.split()
            if len(parts) >= 3 and parts[2] == "3":
                found = sane_intro(parts[0], parts[1])
                if found:
                    return found
    except (OSError, ValueError):
        return None
    return None


def clock(seconds):
    seconds = int(round(seconds))
    return "%d:%02d" % divmod(seconds, 60)


def shared_stretches(a, b, shortest=INTRO_SHORTEST, longest=INTRO_LONGEST):
    """Stretches of sound two fingerprints share, as [(a_start, a_end, b_start)] in items, longest first.
    Exact matches suggest how the two line up; each line-up is then walked item by item."""
    positions = {}
    for j, value in enumerate(b):
        positions.setdefault(value, []).append(j)
    shifts = {}
    for i, value in enumerate(a):
        found = positions.get(value)
        if found and len(found) <= 20:  # values repeated everywhere (silence) say nothing about the line-up
            for j in found:
                shifts[i - j] = shifts.get(i - j, 0) + 1
    gap = int(PRINT_GAP / PRINT_STEP)
    result = []
    for _, shift in sorted((count, shift) for shift, count in shifts.items() if count >= 5)[-6:]:
        runs, start, last, good = [], None, None, 0
        for i in range(max(0, shift), min(len(a), len(b) + shift)):
            if popcount(a[i] ^ b[i - shift]) <= PRINT_BITS:
                if start is not None and i - last > gap:
                    runs.append((start, last + 1, good))
                    start, good = None, 0
                if start is None:
                    start = i
                last, good = i, good + 1
        if start is not None:
            runs.append((start, last + 1, good))
        for s, e, good in runs:
            if (shortest <= (e - s) * PRINT_STEP <= longest and good >= (e - s) * 0.5
                    and len(set(a[s:e])) >= (e - s) * 0.3):
                result.append((s, e, s - shift))
    return sorted(set(result), key=lambda r: r[0] - r[1])


def agreed_stretch(target, partners, shortest, longest, accept=None):
    """(start, end) in items of the stretch an episode shares with other episodes of its season, or None.
    With two or more partners, two must agree: a "previously on" recap matches only the episode before.
    accept(start, end) can rule stretches out (credits must reach the end of the video)."""
    candidates = []  # (partner index, start, end) in items
    for index, other in enumerate(partners):
        for s, e, _ in shared_stretches(target, other, shortest, longest)[:4]:
            if accept is None or accept(s, e):
                candidates.append((index, s, e))
    need = 2 if len(partners) >= 2 else 1
    best = None
    for _, s, e in candidates:
        support = {}
        for other_index, s2, e2 in candidates:
            overlap = min(e, e2) - max(s, s2)
            if overlap >= 0.5 * min(e - s, e2 - s2):
                if other_index not in support or (e2 - s2) > (support[other_index][1] - support[other_index][0]):
                    support[other_index] = (s2, e2)
        if len(support) >= need:
            starts = sorted(v[0] for v in support.values())
            ends = sorted(v[1] for v in support.values())
            choice = (len(support), e - s, starts[len(starts) // 2], ends[len(ends) // 2])
            best = max(best, choice) if best else choice
    return (best[2], best[3]) if best else None


def intro_from_prints(target, partners):
    """(start, end) seconds of an episode's intro: the stretch near its start it shares with its season."""
    found = agreed_stretch(target, partners, INTRO_SHORTEST, INTRO_LONGEST)
    if not found:
        return None
    start, end = found[0] * PRINT_STEP, found[1] * PRINT_STEP
    return sane_intro(0 if start < 1.5 else start, end)


def credits_from_prints(target, partners):
    """(start, end) seconds into the fingerprinted tail of the closing music an episode shares with its season,
    which must run to within CREDITS_END_SLACK of the end. None when unsure (the player keeps its guess)."""
    total = len(target)
    reach = int(CREDITS_END_SLACK / PRINT_STEP)
    found = agreed_stretch(target, partners, CREDITS_SHORTEST, CREDITS_LONGEST, accept=lambda s, e: total - e <= reach)
    return (round(found[0] * PRINT_STEP, 2), round(found[1] * PRINT_STEP, 2)) if found else None


def sane_credits(start, duration):
    """Credits start (seconds) if it fits the video: in its last 15 minutes and its second half."""
    try:
        start, duration = float(start), float(duration)
    except (TypeError, ValueError):
        return None
    if duration <= 0 or not (max(duration * 0.5, duration - 900) <= start <= duration - 5):
        return None
    return round(start, 2)


def listening_available():
    return shutil.which("fpcalc") is not None


def credits_listening_available():
    return all(shutil.which(tool) for tool in ("fpcalc", "ffmpeg", "ffprobe"))


def low_priority(command):
    if shutil.which("ionice"):
        command = ["ionice", "-c", "3", "-t"] + command
    if shutil.which("nice"):
        command = ["nice", "-n", "19"] + command
    return command


def run_quietly(command, output, stop_event=None, timeout=1800):
    """Run a helper at the lowest priority, writing to `output`; stops it when Tag stops. Returns its exit code."""
    process = subprocess.Popen(low_priority(command), stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + timeout
    while True:
        try:
            return process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            if (stop_event and stop_event.is_set()) or time.monotonic() > deadline:
                process.kill()
                process.wait()
                raise TagError("Listening was stopped.", 503)


def parse_fingerprint(text):
    match = re.search(r"(?m)^FINGERPRINT=([0-9,\-]+)\s*$", text)
    if not match:
        return None
    values = [int(v) & 0xFFFFFFFF for v in match.group(1).split(",") if v]
    return values if len(values) >= int(30 / PRINT_STEP) else None


def episode_print(path, scratch, stop_event=None, timeout=1800):
    """Chromaprint fingerprint (list of 32-bit ints) of the first INTRO_LISTEN_SECONDS of a video, at the lowest
    CPU and disk priority. None when the file has no readable audio."""
    with tempfile.TemporaryFile(dir=scratch) as output:
        code = run_quietly(["fpcalc", "-raw", "-length", str(INTRO_LISTEN_SECONDS), str(path)], output, stop_event, timeout)
        output.seek(0)
        text = output.read(4 * 1024 * 1024).decode("ascii", errors="replace")
    return parse_fingerprint(text)  # a printed fingerprint is complete even if decoding ended with an error


def video_duration(path, scratch, stop_event=None):
    """A video's length in seconds (ffprobe), or None."""
    with tempfile.TemporaryFile(dir=scratch) as output:
        code = run_quietly(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)], output, stop_event, 300)
        output.seek(0)
        text = output.read(4096).decode("ascii", errors="replace").strip()
    try:
        value = float(text)
    except ValueError:
        return None
    return round(value, 2) if code == 0 and value > 0 else None


def tail_print(path, duration, scratch, stop_event=None, timeout=1800):
    """Fingerprint of a video's last CREDITS_LISTEN_SECONDS (ffmpeg seeks there and writes the audio, fpcalc
    listens). Returns (fingerprint, seconds where the tail starts) or (None, start)."""
    start = max(0.0, duration - CREDITS_LISTEN_SECONDS)
    handle, wav = tempfile.mkstemp(suffix=".wav", dir=scratch)
    os.close(handle)
    try:
        with open(os.devnull, "wb") as sink:
            code = run_quietly(["ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", "%.2f" % start, "-i", str(path), "-map", "0:a:0", "-vn",
                                "-ac", "1", "-ar", "11025", "-t", str(CREDITS_LISTEN_SECONDS), "-f", "wav", wav], sink, stop_event, timeout)
        if code != 0 or os.path.getsize(wav) < 100000:
            return None, start
        with tempfile.TemporaryFile(dir=scratch) as output:
            code = run_quietly(["fpcalc", "-raw", "-length", str(CREDITS_LISTEN_SECONDS), wav], output, stop_event, timeout)
            output.seek(0)
            text = output.read(4 * 1024 * 1024).decode("ascii", errors="replace")
        return parse_fingerprint(text), start  # fpcalc exits 3 on a WAV's "end of file" after a full fingerprint
    finally:
        with contextlib.suppress(OSError):
            os.unlink(wav)


def edl_text(state):
    """The .edl Tag writes for an episode: its intro, then its credits (to the end of the video), as action 3."""
    lines = []
    if state.get("state") == "marked":
        lines.append("%.2f\t%.2f\t3\n" % (state["start"], state["end"]))
    credits = state.get("credits") or {}
    if credits.get("state") == "marked" and state.get("duration"):
        lines.append("%.2f\t%.2f\t3\n" % (credits["start"], state["duration"]))
    return "".join(lines)


class App:
    def __init__(self, root=None, data_dir=None, services=None, interval=None, settle=None, tv_root=None, auto_fetch=None, media_base=None):
        self.root = Path(root or os.environ.get("TAG_MOVIES_DIR", "/Media/Movies")).absolute()
        self.tv_root = Path(tv_root or os.environ.get("TAG_TV_DIR", "/Media/TV Shows")).absolute() if tv_root is not False else None
        # Settings › Folders may only choose folders below this one (the media share mounted in the container).
        self.media_base = Path(media_base or os.environ.get("TAG_MEDIA_BASE") or self.root.parent).absolute()
        self.auto_fetch = (os.environ.get("TAG_AUTO_FETCH", "true").lower() in {"true", "1", "yes"}) if auto_fetch is None else auto_fetch
        self.data_dir = Path(data_dir or os.environ.get("TAG_DATA_DIR", "/data")).absolute()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.data_dir / "tag.sqlite3", check_same_thread=False)
        self.revision, self._rows_cache = 0, None
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("CREATE TABLE IF NOT EXISTS movies (id TEXT PRIMARY KEY, data TEXT NOT NULL)")
        # 1.7.0: each Fill missing items request, so its outcome can be looked at again later.
        self.db.execute("CREATE TABLE IF NOT EXISTS batches (id TEXT PRIMARY KEY, created REAL NOT NULL, data TEXT NOT NULL)")
        # 1.8.0: what Tag knows about each TV episode's intro (keyed by the video's full path).
        self.db.execute("CREATE TABLE IF NOT EXISTS intros (path TEXT PRIMARY KEY, data TEXT NOT NULL)")
        # 1.10.0: what Tag added to each existing NFO (keyed by its full path) and when to look for the rest again.
        self.db.execute("CREATE TABLE IF NOT EXISTS details (path TEXT PRIMARY KEY, data TEXT NOT NULL)")
        if self.db.execute("PRAGMA user_version").fetchone()[0] < 1:
            # 1.11.0 can rate episodes TMDB couldn't: those are looked at again now instead of in a week.
            unrated = {path: json.loads(data) for path, data in self.db.execute("SELECT path, data FROM details").fetchall()}
            unrated = {path: data for path, data in unrated.items() if "rating" in data.get("missing", [])}
            for path, data in unrated.items():
                self.db.execute("UPDATE details SET data=? WHERE path=?", (json.dumps({**data, "next": 0, "tries": 0}), path))
            for identity, data in self.db.execute("SELECT id, data FROM movies").fetchall():
                title = json.loads(data)
                if title.get("media_type") == "tv" and any("/" + str(title.get("folder")) + "/" in path for path in unrated):
                    self.db.execute("UPDATE movies SET data=? WHERE id=?", (json.dumps({**title, "details_next": 0}), identity))
            self.db.execute("PRAGMA user_version=1")
        if self.db.execute("PRAGMA user_version").fetchone()[0] < 2:
            # 1.11.1: once, the TMDB ratings 1.10.0 added to episodes make way for IMDb's. Nobody else's ratings are touched.
            rated = {path: json.loads(data) for path, data in self.db.execute("SELECT path, data FROM details").fetchall()}
            rated = {path: data for path, data in rated.items() if "rating" in data.get("added", []) and not data.get("kept")}
            for identity, data in self.db.execute("SELECT id, data FROM movies").fetchall():
                title = json.loads(data)
                if title.get("media_type") != "tv":
                    continue
                episodes = [path for path in rated if "/" + str(title.get("folder")) + "/" in path and not path.endswith("/tvshow.nfo")]
                for path in episodes:
                    self.db.execute("UPDATE details SET data=? WHERE path=?", (json.dumps({**rated[path], "switch": True}), path))
                if episodes:
                    self.db.execute("UPDATE movies SET data=? WHERE id=?", (json.dumps({**title, "details_next": 0}), identity))
            self.db.execute("PRAGMA user_version=2")
        if self.db.execute("PRAGMA user_version").fetchone()[0] < 3:
            # 1.12.0 knows more places for trailers: titles without one are looked at again now.
            without = {path: json.loads(data) for path, data in self.db.execute("SELECT path, data FROM details").fetchall()}
            without = {path: data for path, data in without.items() if "trailer" in data.get("missing", [])}
            for path, data in without.items():
                self.db.execute("UPDATE details SET data=? WHERE path=?", (json.dumps({**data, "next": 0, "tries": 0}), path))
            for identity, data in self.db.execute("SELECT id, data FROM movies").fetchall():
                title = json.loads(data)
                # Every movie: an NFO whose link names no video counted as complete until now. Only one small file each is read.
                if title.get("media_type") != "tv" or any("/" + str(title.get("folder")) + "/" in path for path in without):
                    self.db.execute("UPDATE movies SET data=? WHERE id=?", (json.dumps({**title, "details_next": 0}), identity))
            self.db.execute("PRAGMA user_version=3")
        self.db.commit()
        self.lock = threading.RLock()
        self.scan_lock = threading.Lock()
        self.services = services or Services()
        self.services.imdb_path = self.data_dir / "imdb-ratings.sqlite3"
        self.default_interval = max(10, number(interval if interval is not None else os.environ.get("TAG_SCAN_SECONDS", os.environ.get("TAG_SCAN_INTERVAL")), 60))
        self.settle = max(60, number(settle if settle is not None else os.environ.get("TAG_SETTLE_SECONDS"), 60))
        self.stop_event, self.wake, self.rescan = threading.Event(), threading.Event(), threading.Event()
        self.intro_wake = threading.Event()
        self.intro_activity = ""
        if isinstance(self.services, Services):
            self.services.stop_event = self.stop_event
        self.last_scan, self.scan_error = None, None
        self.library_errors = {}  # watched folder -> problem from its last scan (None = fine)
        self.scan_results = []
        self.threads = []
        self.cleanup_state = {}
        self.fanart_sizes = {}
        self.art_cache = {}
        self.thumb_lock = threading.Lock()
        (self.data_dir / "thumbs").mkdir(exist_ok=True)
        self.settings = self.load_settings()
        self.apply_settings()
        with self.lock:
            for movie in self._all():
                if movie.get("status") == "fetching":
                    movie.update(status="queued", message="Resuming interrupted download.")
                    self._save(movie)
                if movie.get("filling"):
                    movie.update(filling=False)
                    self._save(movie)

    # ----- Settings: folders to watch, scan frequency, provider keys (kept in data/settings.json, mode 600) -----
    def load_settings(self):
        path = self.data_dir / "settings.json"
        try:
            settings = json.loads(path.read_text())
            return settings if isinstance(settings, dict) else {}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            LOG.error("settings.json could not be read; using the defaults")
            return {}

    @property
    def automatic(self):
        """Settings › Fill in missing items automatically (on unless turned off): logos, pictures and NFOs."""
        return self.auto_fetch and self.settings.get("auto_fill", True) is not False

    @property
    def art_off(self):
        """Settings › Artwork (1.14.0): the kinds of artwork Tag leaves alone. It never gets them by itself or with Fill
        missing items and never counts them as missing. Choosing one by hand still works; existing files stay."""
        chosen = self.settings.get("artwork")
        return frozenset(kind for kind in ART_SETTINGS if isinstance(chosen, dict) and chosen.get(kind) is False)

    @property
    def intros_on(self):
        """Settings › TV intros (on unless turned off): mark each episode's intro in an .edl file beside it."""
        return self.settings.get("intros", True) is not False

    @property
    def details_on(self):
        """Settings › Complete existing NFOs (on unless turned off): add what an NFO lacks, changing nothing in it."""
        return self.settings.get("details", True) is not False

    def apply_settings(self):
        self.interval = max(10, number(self.settings.get("scan_seconds"), self.default_interval))
        keys = self.settings.get("keys") if isinstance(self.settings.get("keys"), dict) else {}
        if hasattr(self.services, "key_overrides"):
            self.services.key_overrides = {name: str(keys[name]) for name in KEY_NAMES if keys.get(name)}
            self.services.forget()
        self.art_cache.clear()

    def libraries(self):
        """[(path, media_type, id prefix)]. The original two folders keep their 1.0 title IDs."""
        configured = self.settings.get("libraries")
        if not isinstance(configured, list) or not configured:
            configured = [{"path": str(self.root), "type": "movie"}] + ([{"path": str(self.tv_root), "type": "tv"}] if self.tv_root else [])
        result = []
        for entry in configured:
            path, media_type = Path(str(entry.get("path"))).absolute(), entry.get("type")
            legacy = (media_type == "movie" and path == self.root) or (media_type == "tv" and path == self.tv_root)
            result.append((path, media_type, (media_type + "/") if legacy else (media_type + ":" + str(path) + "/")))
        return result

    def public_settings(self):
        keys = self.settings.get("keys") if isinstance(self.settings.get("keys"), dict) else {}
        files = getattr(self.services, "key_files", {})
        return {"libraries": [{"path": str(path), "type": media_type, "available": path.is_dir() and not path.is_symlink()} for path, media_type, _ in self.libraries()],
                "scan_seconds": self.interval, "media_base": str(self.media_base), "auto_fill": self.settings.get("auto_fill", True) is not False,
                "artwork": {kind: kind not in self.art_off for kind in ART_SETTINGS}, "kept": self.kept_size(),
                "details": self.details_on, "details_counts": self.details_counts(),
                "intros": self.intros_on, "intro_counts": self.intro_counts(), "listening": listening_available(), "listening_end": credits_listening_available(),
                "keys": {name: {"saved": bool(keys.get(name)), "file": bool(read_secret(files.get(name)))} for name in KEY_NAMES}}

    def save_settings(self, body):
        settings = json.loads(json.dumps(self.settings))
        if "libraries" in body:
            libraries = body["libraries"]
            if not isinstance(libraries, list) or not 1 <= len(libraries) <= 20:
                raise TagError("Choose between 1 and 20 folders to watch.")
            cleaned = []
            for entry in libraries:
                if not isinstance(entry, dict) or entry.get("type") not in {"movie", "tv"} or not isinstance(entry.get("path"), str):
                    raise TagError("Each folder needs a path and Movies or TV Shows.")
                path = Path(entry["path"]).absolute()
                if ".." in Path(entry["path"]).parts or path == self.media_base:
                    raise TagError("Choose a folder inside " + str(self.media_base) + ".")
                try:
                    safe_directory(self.media_base, path)
                except TagError:
                    raise TagError(str(path) + " is not a folder Tag can use.")
                if any(path == other or path in other.parents or other in path.parents for other, _ in cleaned):
                    raise TagError("Folders can't be inside one another: " + str(path))
                cleaned.append((path, entry["type"]))
            settings["libraries"] = [{"path": str(path), "type": media_type} for path, media_type in cleaned]
        if "scan_seconds" in body:
            seconds = body["scan_seconds"]
            if isinstance(seconds, bool) or not isinstance(seconds, int) or not 60 <= seconds <= 86400:
                raise TagError("Scan every 1 minute to 24 hours.")
            settings["scan_seconds"] = seconds
        if "auto_fill" in body:
            if not isinstance(body["auto_fill"], bool):
                raise TagError("Choose on or off for automatic filling.")
            settings["auto_fill"] = body["auto_fill"]
        if "artwork" in body:
            chosen = body["artwork"]
            if not isinstance(chosen, dict) or any(kind not in ART_SETTINGS or not isinstance(value, bool) for kind, value in chosen.items()):
                raise TagError("Choose on or off for each kind of artwork.")
            settings["artwork"] = {**(settings.get("artwork") if isinstance(settings.get("artwork"), dict) else {}), **chosen}
        if "details" in body:
            if not isinstance(body["details"], bool):
                raise TagError("Choose on or off for completing NFOs.")
            settings["details"] = body["details"]
        if "intros" in body:
            if not isinstance(body["intros"], bool):
                raise TagError("Choose on or off for TV intros.")
            settings["intros"] = body["intros"]
        if "keys" in body:
            if not isinstance(body["keys"], dict):
                raise TagError("Keys must be an object.")
            keys = dict(settings.get("keys") or {})
            for name, value in body["keys"].items():
                if name not in KEY_NAMES:
                    raise TagError("Unknown key: " + str(name))
                if value is None or value == "":
                    keys.pop(name, None)
                elif not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9._~+/=-]{8,1200}", value.strip()):
                    raise TagError("That " + {"fanart": "fanart.tv", "tmdb": "TMDB", "tvdb": "TheTVDB"}[name] + " key doesn't look right.")
                else:
                    keys[name] = value.strip()
            settings["keys"] = keys
        path = self.data_dir / "settings.json"
        temporary = self.data_dir / (".settings-" + uuid.uuid4().hex + ".tmp")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as handle:
            json.dump(settings, handle, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        with self.lock:
            self.settings = settings
            self.apply_settings()
            self.revision += 1  # what counts as missing may have changed: the list is worked out again
            if "logo" in self.art_off:  # logos Tag was about to get by itself are no longer wanted
                for movie in self._all():
                    if not movie.get("has_logo") and (movie.get("status") in {"no_logo", "error"} or
                            (movie.get("status") == "queued" and not (movie.get("job") or {}).get("candidate_id"))):
                        movie.update(status="missing", message="", job={})
                        self._save(movie)
        self.rescan.set()
        self.intro_wake.set()
        return self.public_settings()

    def check_keys(self, drafts=None):
        """Try each provider once. drafts ({name: key typed in Settings, or None for a key marked for removal})
        are tried instead of the saved keys without saving anything: a separate Services with no shared cache."""
        drafts = drafts or {}
        if not isinstance(drafts, dict) or any(name not in KEY_NAMES for name in drafts):
            raise TagError("Unknown key.")
        services = self.services
        if isinstance(self.services, Services):
            services = Services()
            services.key_files = dict(self.services.key_files)
            services.key_overrides = dict(self.services.key_overrides)
            services.stop_event = self.stop_event
        for name, value in drafts.items():
            if value is None or value == "":
                services.key_overrides.pop(name, None)
            elif not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9._~+/=-]{8,1200}", value.strip()):
                raise TagError("That " + {"fanart": "fanart.tv", "tmdb": "TMDB", "tvdb": "TheTVDB"}[name] + " key doesn't look right.")
            else:
                services.key_overrides[name] = value.strip()
        tests = {"fanart": lambda: services.fanart_payload(27205, "movie"), "tmdb": lambda: services.tmdb("/configuration"),
                 "tvdb": lambda: services.tvdb("/series/355567")}
        result = {}
        for name, test in tests.items():
            checked = "draft" if drafts.get(name) else "saved"
            if not services.key(name):
                result[name] = {"ok": False, "message": "No key", "checked": checked}
                continue
            try:
                test()
                result[name] = {"ok": True, "message": "Working", "checked": checked}
            except TagError as exc:
                result[name] = {"ok": False, "message": str(exc), "checked": checked}
        return result

    def folders(self, path=None):
        """Folders below the media share, for choosing what to watch."""
        current = Path(path).absolute() if path else self.media_base
        if ".." in Path(str(path or "")).parts or (current != self.media_base and self.media_base not in current.parents):
            raise TagError("Choose a folder inside " + str(self.media_base) + ".")
        safe_directory(self.media_base, current)
        entries = []
        for entry in sorted(current.iterdir(), key=lambda p: p.name.casefold()):
            if entry.name.startswith((".", "@", "#")) or entry.is_symlink() or not entry.is_dir():
                continue
            entries.append({"name": entry.name, "path": str(entry)})
            if len(entries) >= 500:
                break
        return {"path": str(current), "parent": str(current.parent) if current != self.media_base else None, "folders": entries}

    # ----- Library -----
    def _all(self):
        return [json.loads(row[0]) for row in self.db.execute("SELECT data FROM movies")]

    def _save(self, movie):
        """Store a title. 1.13.2: a title that is exactly as stored is not written again (no disk commit, the list is not
        worked out again), so a scan that finds nothing new writes nothing. A real change wakes the worker."""
        data = json.dumps(movie)
        with self.lock:
            row = self.db.execute("SELECT data FROM movies WHERE id=?", (movie["id"],)).fetchone()
            if row and row[0] == data:
                return False
            self.revision += 1  # the library list is worked out again (_library_rows)
            self.db.execute("INSERT INTO movies(id,data) VALUES(?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data", (movie["id"], data))
            self.db.commit()
        self.wake.set()
        return True

    def get(self, movie_id):
        with self.lock:
            row = self.db.execute("SELECT data FROM movies WHERE id=?", (movie_id,)).fetchone()
        if not row:
            raise TagError("Movie not found.", 404)
        movie = json.loads(row[0])
        if not movie.get("active", True):
            raise TagError("Movie is no longer in the library.", 404)
        return movie

    def _merge_scanned(self, entry, movie, now):
        """Bring the stored title (None for a new one) in line with what a scan found in its folder, and store it.
        _save writes it only if something changed (1.13.2). Call with self.lock held."""
        changed = movie is None or movie.get("fingerprint") != entry["fingerprint"]
        if movie is None:
            movie = {"id": entry["id"], "attempts": 0, "next_retry": 0, "match_source": None}
        movie.update(entry, active=True)
        movie["added"] = movie.get("manager_added") or entry["added"]
        if changed:
            movie.update(stable_since=now, attempts=0, next_retry=0, candidates=[], candidates_at=0, fanart_options=None, fanart_options_at=0,
                         fill_next=0, fill_attempts=0, fill_misses=0)
            if not movie.get("override"):
                movie["movie_id"] = (entry.get("tvdb_id") if entry["media_type"] == "tv" else entry.get("tmdb_id") or entry.get("imdb_id"))
                movie["match_source"] = entry.get("source") if movie["movie_id"] else None
            if movie.get("status") != "fetching":
                movie.update(status="present" if entry["has_logo"] else "waiting", message="" if entry["has_logo"] else "Waiting for the folder to settle.")
        if movie.get("status") not in {"queued", "fetching"}:
            if entry["has_logo"]:
                movie.update(status="present", message="")
            elif now - movie.get("stable_since", now) < self.settle:
                movie.update(status="waiting", message="Waiting for the folder to settle.")
            elif movie.get("status") != "needs_match" and now >= movie.get("next_retry", 0):
                wanted = self.automatic and "logo" not in self.art_off
                movie.update(status="queued" if wanted else "missing", message="Queued for a logo." if wanted else "", job={"replace": False})
        self._save(movie)

    def rescan_title(self, movie_id, now=None):
        """1.13.2: look again at one title's folder only (after Tag filled something in), instead of the whole library.
        Its counts of what is missing are brought up to date; the next regular scan does the rest."""
        now = time.time() if now is None else now
        with self.scan_lock:  # a full scan merging an older look at this folder afterwards would undo this one
            try:
                movie = self.get(movie_id)
                root = self.media_root(movie)
                prefix = next((p for r, _, p in self.libraries() if str(r) == str(root)), None)
                if prefix is None:
                    return False
                tv = movie.get("media_type") == "tv"
                items, failures = (scan_tv if tv else scan_movies)(root, prefix, only=movie["folder"])
            except (OSError, TagError):
                return False
            entry = next((e for e in items if e["id"] == movie_id), None)
            if failures or entry is None:
                return False
            with self.lock:
                try:
                    stored = self.get(movie_id)
                except TagError:
                    return False
                self._merge_scanned(entry, stored, now)
        return True

    def scan(self, now=None):
        if not self.scan_lock.acquire(blocking=False):
            return
        try:
            now = time.time() if now is None else now
            found, errors, scanned_roots, root_errors = [], [], set(), {}
            libraries = self.libraries()
            for root, media_type, prefix in libraries:
                try:
                    if not root.is_dir():
                        raise TagError(str(root) + " is missing.")
                    items, failures = (scan_tv if media_type == "tv" else scan_movies)(root, prefix)
                    found.extend(items)
                    errors.extend(failures)
                    root_errors[str(root)] = "; ".join(failures) or None
                    if not failures:
                        scanned_roots.add(str(root))
                except (OSError, TagError):
                    message = str(root) + " is unavailable. Check its volume and permissions."
                    errors.append(message)
                    root_errors[str(root)] = message
            self.library_errors = root_errors
            self.scan_results = [{"path": str(root), "type": media_type, "ok": not root_errors.get(str(root)), "message": root_errors.get(str(root)) or ""}
                                 for root, media_type, _ in libraries]
            watched = {str(root) for root, _, _ in libraries}
            with self.lock:
                stored = {m["id"]: m for m in self._all()}
                seen = set()
                for entry in found:
                    seen.add(entry["id"])
                    self._merge_scanned(entry, stored.get(entry["id"]), now)
                # Preserve records for absent titles; a failed subtree scan must not hide them.
                # Titles from a folder that is no longer watched are hidden (their history stays).
                for movie in stored.values():
                    if movie["id"] in seen or not movie.get("active", True):
                        continue
                    root = self.item_root(movie)
                    if str(root) not in watched or str(root) in scanned_roots:
                        movie["active"] = False
                        self._save(movie)
                self.last_scan = now
                self.scan_error = "; ".join(errors) if errors else None
            self.manager_arrivals(now)
            self.wake.set()
        except (OSError, TagError) as exc:
            self.scan_error = str(exc) if isinstance(exc, TagError) else "The media library is unavailable. Check the volume and its permissions."
            self.last_scan = now
        finally:
            self.scan_lock.release()

    ARRIVAL_RETRY_MAX = 6 * 3600

    def manager_arrivals(self, now=None):
        """Date added from Radarr/Sonarr when connected: when Radarr imported the movie file (the first import is kept,
        so an upgrade does not move it), and when Sonarr imported a show's newest episode. Files' own dates can't say:
        both managers set the modified time to the release or air date. Sonarr is asked only about shows that changed."""
        now = time.time() if now is None else now
        with self.lock:
            items = [dict(m) for m in self._all() if m.get("active", True)]
        for media_type in ("movie", "tv"):
            group = [m for m in items if m.get("media_type", "movie") == media_type]
            try:
                managed = self.services.radarr_movies(media_type) if group else []
            except TagError:
                continue
            if not managed:
                continue
            for movie in group:
                entry = managed_entry(movie, managed)
                if not entry:
                    continue
                if media_type == "movie":
                    when = iso_time((entry.get("movieFile") or {}).get("dateAdded"))
                    if not when:
                        continue
                    when = min(when, movie.get("manager_added") or when)
                else:
                    if movie.get("arrival_fingerprint") == movie["fingerprint"] or not number(entry.get("id")):
                        continue
                    if movie.get("arrival_retry_fingerprint") == movie["fingerprint"] and now < movie.get("arrival_retry_at", 0):
                        continue  # an inconclusive answer for this folder state: wait before asking again
                    try:
                        files = self.services.episode_files(number(entry["id"]))
                    except TagError:
                        break  # Sonarr is unreachable; try again next scan
                    when = max([iso_time(f.get("dateAdded")) for f in files] + [0])
                    if not when:
                        # Sonarr has no import date yet (no episode files listed, or not imported): inconclusive, not done.
                        # Ask again after 1, 2, 4 … minutes, at most every 6 hours, until it answers.
                        with self.lock:
                            try:
                                current = self.get(movie["id"])
                            except TagError:
                                continue
                            if current["fingerprint"] != movie["fingerprint"]:
                                continue
                            attempts = (current.get("arrival_attempts", 0) + 1) if current.get("arrival_retry_fingerprint") == movie["fingerprint"] else 1
                            current.update(arrival_attempts=attempts, arrival_retry_fingerprint=movie["fingerprint"],
                                           arrival_retry_at=now + min(60 * 2 ** (attempts - 1), self.ARRIVAL_RETRY_MAX))
                            self._save(current)
                        continue
                with self.lock:
                    try:
                        current = self.get(movie["id"])
                    except TagError:
                        continue
                    if current["fingerprint"] != movie["fingerprint"]:
                        continue
                    if when:
                        current.update(manager_added=when, added=when)
                    current.update(arrival_fingerprint=movie["fingerprint"], arrival_attempts=0, arrival_retry_at=0)
                    self._save(current)

    LIBRARY_FIELDS = ("id", "media_type", "title", "year", "folder", "has_logo", "logo_version", "status", "message", "match_source", "movie_id",
                      "has_fanart", "fanart_version", "has_poster", "poster_version", "has_banner", "banner_version", "added",
                      "missing_season_posters", "missing_thumbs", "has_nfo", "missing_episode_nfos",
                      "filling", "fill_message", "fill_checked", "fill_requested", "fill_outcome")
    LIBRARY_PAGE = 100  # 1.13.0: the list shows this many titles at first, then this many more at a time

    def _library_rows(self):
        """Every listed title with what the list needs worked out once: its row, whether it needs attention or a person,
        and its sort and search keys. Rebuilt only when a title changes (self.revision), so the page the browser asks
        for every few seconds costs no database read and no JSON decoding of the whole library."""
        with self.lock:
            cached = self._rows_cache
            if cached and cached[0] == self.revision:
                return cached[1]
            revision, movies = self.revision, [m for m in self._all() if m.get("active", True)]
            off = self.art_off
        rows = []
        for movie in movies:
            item = {key: movie.get(key) for key in self.LIBRARY_FIELDS}
            item["has_fanart"] = bool(item.get("has_fanart"))
            item["missing"] = missing = missing_items(movie, off)
            item["working"] = working = fill_state(movie) == "working" and bool(missing)
            person = movie.get("status") in {"needs_match", "error"} or (bool(missing) and movie.get("fill_outcome") in {"needs_match", "failed"})
            rows.append({"item": item, "movie": movie, "media": movie.get("media_type", "movie"), "person": person,
                         "attention": bool(missing) or person, "fillable": bool(missing) and not working,
                         "text": f"{movie.get('title') or ''} {movie.get('year') or ''} {movie.get('folder') or ''}".lower(),
                         "key": (title_key(movie.get("title")), movie.get("year") or 0, movie.get("folder") or ""),
                         "added": number(movie.get("added"))})
        rows.sort(key=lambda row: row["key"])
        with self.lock:
            if self.revision == revision:
                self._rows_cache = (revision, rows)
        return rows

    def _row_out(self, row):
        item = dict(row["item"])
        item["fanart_size"] = self.fanart_size(row["movie"]) if item["has_fanart"] else None
        return item

    def library(self, media=None, q="", filter="all", sort="title", offset=0, limit=None, include=None):
        """The library list. With no media type: every title (as before 1.13.0). With one: only the titles of that page
        (search, filter and sort done here), counted, so a big library is never sent or drawn whole."""
        rows = self._library_rows()
        present = sum(bool(row["item"]["has_logo"]) for row in rows)
        result = {"counts": {"total": len(rows), "present": present, "missing": len(rows)-present}}
        if media is None:
            result["movies"] = [self._row_out(row) for row in rows]
        else:
            if media not in {"movie", "tv"}:
                raise TagError("Unknown media type.")
            group = [row for row in rows if row["media"] == media]
            query = str(q or "").strip().lower()
            filter = filter if filter in {"attention", "person"} else "all"
            visible = [row for row in group if (filter == "all" or row[filter]) and (not query or query in row["text"])]
            if sort == "added":
                visible.sort(key=lambda row: -row["added"])  # stable: titles with the same date stay A–Z
            offset = max(0, number(offset))
            limit = None if limit == "all" else max(1, number(limit, self.LIBRARY_PAGE))
            page = visible[offset:offset + limit] if limit is not None else visible[offset:]
            def fill(selection):
                assets = {}
                for row in selection:
                    for entry in row["item"]["missing"]:
                        assets[entry["kind"]] = assets.get(entry["kind"], 0) + entry["count"]
                return {"titles": len(selection), "assets": assets}
            attention = [row for row in group if row["attention"]]
            stats = {"all": len(group), "attention": len(attention), "person": sum(row["person"] for row in group),
                     "working": sum(row["item"]["working"] for row in group),
                     "missing_items": sum(entry["count"] for row in attention for entry in row["item"]["missing"]),
                     "fill": fill([row for row in group if row["fillable"]])}
            if len(visible) != len(group):
                shown = [row for row in visible if row["fillable"]]
                stats["results"] = {**fill(shown), "ids": [row["item"]["id"] for row in shown]}
            wanted = {str(i) for i in (include or []) if i}
            result.update(movies=[self._row_out(row) for row in page], media=media, offset=offset, total=len(visible), stats=stats,
                          view={"q": str(q or "").strip(), "filter": filter, "sort": "added" if sort == "added" else "title"},
                          extra=[self._row_out(row) for row in rows if row["item"]["id"] in wanted])
        libraries = self.libraries()
        health = self.library_health(libraries)
        configured = isinstance(self.settings.get("libraries"), list) and bool(self.settings.get("libraries"))
        result.update({"monitor": {"enabled": not self.stop_event.is_set(), "last_scan": self.last_scan, "interval_seconds": self.interval,
                            "root": " · ".join(str(path) for path, _, _ in libraries), "roots": {"movie": str(self.root), "tv": str(self.tv_root) if self.tv_root else None},
                            "libraries": [{"path": str(path), "type": media_type, "available": path.is_dir() and not path.is_symlink(),
                                           "scanned": str(path) in self.library_errors, "error": self.library_errors.get(str(path)) or ""}
                                          for path, media_type, _ in libraries],
                            "error": self.scan_error, "health": health, "configured": configured},
                "automatic": self.automatic, "activity": self.activity(),
                "busy": any(row["item"]["status"] in {"queued", "fetching"} for row in rows), "version": VERSION})
        return result

    def activity(self, limit=5):
        """The latest Fill missing items requests and where each of their titles stands now."""
        with self.lock:
            rows = self.db.execute("SELECT data FROM batches ORDER BY created DESC LIMIT ?", (limit,)).fetchall()
            batches = [json.loads(row[0]) for row in rows]
            items = {}
            for batch in batches:
                for movie_id in batch["ids"]:
                    if movie_id not in items:
                        row = self.db.execute("SELECT data FROM movies WHERE id=?", (movie_id,)).fetchone()
                        items[movie_id] = json.loads(row[0]) if row else {"active": False}
        result = []
        for batch in batches:
            titles = []
            for movie_id in batch["ids"]:
                movie = items[movie_id]
                state = fill_state(movie)
                if state == "removed":
                    continue
                titles.append({"id": movie_id, "title": movie.get("title"), "state": state,
                               "message": movie.get("message") if state in {"match", "failed"} and movie.get("message") else movie.get("fill_message") or ""})
            counts = {state: sum(t["state"] == state for t in titles) for state in ("working", "filled", "match", "unavailable", "failed")}
            result.append({**{k: batch[k] for k in ("id", "created", "media_type", "scope", "assets")}, "titles": titles, "counts": counts,
                           "done": not counts["working"]})
        return result

    def library_health(self, libraries):
        """Green/red light per library type for the header buttons."""
        names = {"movie": "Movies", "tv": "TV Shows"}
        result = {}
        for media_type, name in names.items():
            roots = [str(path) for path, kind, _ in libraries if kind == media_type]
            if not roots:
                result[media_type] = {"state": "error", "message": f"No folder is set as {name}. Add one in Settings."}
            elif self.stop_event.is_set():
                result[media_type] = {"state": "error", "message": "Folder monitoring is paused."}
            elif any(root not in self.library_errors for root in roots):
                result[media_type] = {"state": "checking", "message": f"Checking your {name.lower()} folders…"}
            else:
                problems = [self.library_errors[root] for root in roots if self.library_errors[root]]
                result[media_type] = ({"state": "error", "message": " ".join(problems)} if problems else
                                      {"state": "ok", "message": f"Watching {' · '.join(roots)}"})
        return result

    def item_root(self, movie):
        return Path(movie.get("root") or (self.tv_root if movie.get("media_type") == "tv" else self.root))

    def media_root(self, movie):
        root = self.item_root(movie)
        if not any(root == path for path, _, _ in self.libraries()):
            raise TagError("This title's folder is no longer watched. Check Settings.", 409)
        return root

    def fanart_size(self, movie):
        key = (movie["id"], movie.get("fanart_version"))
        if key not in self.fanart_sizes:
            size = None
            try:
                root = self.media_root(self.get(movie["id"]) if "root" not in movie else movie)
                path = safe_directory(root, root / movie["folder"]) / FANART_NAME
                if path.is_file() and not path.is_symlink():
                    with path.open("rb") as handle:
                        size = list(jpeg_dimensions(handle.read(2 * 1024 * 1024), complete=False))
            except (OSError, TagError, struct.error):
                size = None
            self.fanart_sizes[key] = size
        return self.fanart_sizes[key]

    # ----- Pictures: title, season and episode artwork -----
    def show_dir(self, movie):
        root = self.media_root(movie)
        return root, safe_directory(root, root / movie["folder"])

    def episode_file(self, movie, episode):
        """The episode video named by its path inside the show folder (as the episode list gives it)."""
        root, show = self.show_dir(movie)
        relative = Path(str(episode or ""))
        if not episode or relative.is_absolute() or any(part in {"", ".", ".."} or part.startswith((".", "@")) for part in relative.parts) or relative.suffix.lower() not in VIDEO_EXTENSIONS:
            raise TagError("Choose an episode from the list.", 400)
        safe_directory(root, (show / relative).parent)
        path = show / relative
        if path.is_symlink() or not path.is_file():
            raise TagError("That episode file is not in the show folder any more.", 404)
        return root, show, path

    def season_art_name(self, show, season, suffix):
        """seasonNN-poster.jpg / season-specials-banner.jpg in the show folder (Kodi and Sonarr names); an existing file keeps its name."""
        for entry in show.iterdir():
            match = re.fullmatch(r"(?i)season(?:(\d{1,4})|-(specials))-(poster|banner)\.jpg", entry.name)
            if match and match.group(3).lower() == suffix and (0 if match.group(2) else int(match.group(1))) == season:
                if not entry.is_symlink():
                    return entry.name
        return "season-specials-" + suffix + ".jpg" if season == 0 else "season%02d-%s.jpg" % (season, suffix)

    def art_target(self, movie, kind, season=None, episode=None):
        """(library root, folder relative to it, file name) for one picture."""
        spec = ART_KINDS.get(kind)
        tv = movie.get("media_type") == "tv"
        if not spec or (spec.get("tv_only") or spec["level"] != "title") and not tv:
            raise TagError("Unknown picture.", 400)
        if spec["level"] == "title":
            return self.media_root(movie), movie["folder"], spec["file"]
        if spec["level"] == "season":
            if isinstance(season, bool) or not str(season).isdigit() or int(season) > 9999:
                raise TagError("Choose a season.", 400)
            root, show = self.show_dir(movie)
            return root, movie["folder"], self.season_art_name(show, int(season), spec["suffix"])
        root, show, path = self.episode_file(movie, episode)
        return root, str(path.parent.relative_to(root)), path.stem + "-thumb.jpg"

    def art_label(self, kind, season=None, episode=None):
        if ART_KINDS[kind]["level"] == "season":
            return kind + "-s" + str(season)
        if ART_KINDS[kind]["level"] == "episode":
            return "thumb-" + hashlib.sha256(str(episode).encode()).hexdigest()[:10]
        return kind

    def read_art(self, movie, kind, season=None, episode=None):
        root, folder, name = self.art_target(movie, kind, season, episode)
        directory_fd = open_movie_directory(root, safe_directory(root, root / folder))
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory_fd)
            with os.fdopen(fd, "rb") as source:
                if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                    raise TagError("The picture is unavailable.", 404)
                data = source.read(MAX_FANART_BYTES + 1)
            if len(data) > MAX_FANART_BYTES:
                raise TagError("The picture is too large to preview.", 413)
            return data
        except FileNotFoundError:
            raise TagError("There is no " + name + " yet.", 404)
        finally:
            os.close(directory_fd)

    def read_fanart(self, movie):
        return self.read_art(movie, "fanart")

    def art_version(self, movie, kind, season=None, episode=None):
        root, folder, name = self.art_target(movie, kind, season, episode)
        return file_version(root / folder / name)

    def art_size(self, movie, kind, season=None, episode=None):
        try:
            data = self.read_art(movie, kind, season, episode)
            return list(jpeg_dimensions(data[:4 * 1024 * 1024], complete=False))
        except (TagError, OSError, struct.error):
            return None

    def thumb_path(self, movie, kind="fanart", season=None, episode=None, version=None):
        if kind == "fanart":
            version = re.sub(r"[^0-9-]", "", str(movie.get("fanart_version") or "0"))[:48]
            return self.data_dir / "thumbs" / (movie["id"] + "-" + version + ".jpg")
        key = hashlib.sha256(self.art_label(kind, season, episode).encode()).hexdigest()[:10]
        return self.data_dir / "thumbs" / (movie["id"] + "-" + key + "-" + re.sub(r"[^0-9-]", "", str(version or "0"))[:48] + ".jpg")

    def art_thumb(self, movie, kind="fanart", season=None, episode=None):
        """Cached small JPEG of a picture; rebuilt when the file changes."""
        if kind == "fanart":
            if not movie.get("has_fanart"):
                raise TagError("This title has no fanart.jpg.", 404)
            path = self.thumb_path(movie)
            stale = lambda old: re.fullmatch(re.escape(movie["id"]) + r"-\d+-\d+\.jpg", old.name)
        else:
            version = self.art_version(movie, kind, season, episode)
            if not version:
                raise TagError("There is no picture yet.", 404)
            path = self.thumb_path(movie, kind, season, episode, version)
            prefix = path.name.rsplit("-", 2)[0] + "-"
            stale = lambda old: old.name.startswith(prefix)
        with contextlib.suppress(FileNotFoundError):
            return path.read_bytes()
        with self.thumb_lock:  # one decode at a time keeps memory low on small servers
            with contextlib.suppress(FileNotFoundError):
                return path.read_bytes()
            data = make_thumbnail(self.read_art(movie, kind, season, episode), ART_KINDS[kind]["thumb"])
            temporary = path.with_name("." + path.name + "." + uuid.uuid4().hex + ".tmp")
            temporary.write_bytes(data)
            os.replace(temporary, path)
            for old in path.parent.glob(movie["id"] + "-*.jpg"):  # earlier versions are only a cache
                if old != path and stale(old):
                    with contextlib.suppress(OSError):
                        old.unlink()
            return data

    def fanart_thumb(self, movie):
        return self.art_thumb(movie, "fanart")

    def warm_thumbnail(self):
        """Make one missing list thumbnail (fanart or poster) in the background; True if one was made."""
        with self.lock:
            movies = [m for m in self._all() if m.get("active", True)]
        for movie in movies:
            for kind in ("fanart", "poster"):
                if not movie.get("has_" + kind):
                    continue
                path = self.thumb_path(movie) if kind == "fanart" else self.thumb_path(movie, kind, version=movie.get("poster_version"))
                if path.exists():
                    continue
                try:
                    self.art_thumb(movie, kind)
                except (TagError, OSError):
                    continue
                return True
        return False

    def episode_number(self, movie, episode):
        """(season, episode) from the episode's NFO, else from its file name."""
        root, show, path = self.episode_file(movie, episode)
        nfo = path.with_suffix(".nfo")
        with contextlib.suppress(OSError, TagError):
            info = nfo_summary(nfo)
            if info.get("season") is not None and info.get("episode") is not None:
                return info["season"], info["episode"]
        numbers = episode_numbers(path.name)
        if numbers[0] is None:
            raise TagError("Tag can't tell which episode this is. Add its season and episode number in Info.", 404)
        return numbers

    def art_options(self, movie_id, kind, season=None, episode=None, refresh=False):
        movie = self.get(movie_id)
        self.art_target(movie, kind, season, episode)  # validates the request
        spec, media_type = ART_KINDS[kind], movie.get("media_type", "movie")
        # Options belong to the title's current match: a corrected NFO ID or a new match asks the providers again.
        identity, source = self.resolve(movie)
        hint = None if movie.get("override") else movie.get("tmdb_id")
        cache_key = (movie_id, kind, str(season), str(episode), movie.get("override"), str(identity), str(hint))
        cached = self.art_cache.get(cache_key)
        if not refresh and cached and time.time() - cached[0] < 3600:
            return cached[1]
        level, lookups = spec["level"], []
        if level == "episode":
            numbers = self.episode_number(movie, episode)
            def tvdb_episode():
                episodes = self.services.tvdb_season(identity, numbers[0]).get("episodes") or []
                match = [e for e in episodes if isinstance(e, dict) and number(e.get("number"), -1) == numbers[1]]
                url = image_url(match[0].get("image"), {"artworks.thetvdb.com"}) if match else None
                return [{"id": "tvdb-episode-" + str(number(match[0].get("id"))), "source": "TheTVDB", "url": url, "preview": url, "width": 0, "height": 0, "likes": 0, "lang": ""}] if url else []
            lookups = [("TMDB", lambda: art_images_tmdb(self.services.tmdb_images(identity, media_type, hint, numbers[0], numbers[1]), "stills")),
                       ("TheTVDB", tvdb_episode)]
        else:
            season_arg = int(season) if level == "season" else None
            if spec["fanart"].get(media_type):
                lookups.append(("fanart.tv", lambda: art_images_fanart_tv(self.services.fanart_payload(identity, media_type), spec["fanart"][media_type], spec["default"], season_arg)))
            if spec["tmdb"]:
                lookups.append(("TMDB", lambda: art_images_tmdb(self.services.tmdb_images(identity, media_type, hint, season_arg), spec["tmdb"])))
            if media_type == "tv" and spec["tvdb"]:
                if level == "season":
                    lookups.append(("TheTVDB", lambda: art_images_tvdb(self.services.tvdb_season(identity, season_arg).get("artwork"), spec["tvdb"])))
                else:
                    lookups.append(("TheTVDB", lambda: art_images_tvdb(self.services.tvdb_series_artworks(identity), spec["tvdb"])))
        candidates, sources, transient = [], {}, False
        for name, lookup in lookups:
            try:
                found = lookup()
                candidates.extend(found)
                sources[name] = {"count": len(found), "state": "ok"}
            except TagError as exc:
                transient = transient or exc.status != 404  # never keep a missing key or outage
                sources[name] = {"count": 0, "error": "" if exc.status == 404 else str(exc), "state": "none" if exc.status == 404 else "failed"}
        failed = [name for name, info in sources.items() if info["state"] == "failed"]
        # complete: every provider answered, so "nothing larger" really means the best available is in place.
        result = {"candidates": sort_art(candidates, kind), "sources": sources, "complete": not failed,
                  "failed": bool(sources) and len(failed) == len(sources), "identity": str(identity)}
        with self.lock:
            current = self.get(movie_id)
            if current.get("override") == movie.get("override") and (current.get("movie_id"), current.get("match_source")) != (identity, source):
                current.update(movie_id=identity, match_source=source)
                self._save(current)
        if not transient:
            if len(self.art_cache) > 500:
                self.art_cache.clear()
            self.art_cache[cache_key] = (time.time(), result)
        return result

    def save_art(self, movie_id, kind, data, season=None, episode=None, create_only=False):
        with self.lock:
            movie = self.get(movie_id)
            root, folder, name = self.art_target(movie, kind, season, episode)
            size = install_jpeg(root, folder, name, self.data_dir, movie["id"], data, self.art_label(kind, season, episode), create_only)
            if size is None:
                return None
            if ART_KINDS[kind]["level"] == "title":
                movie.update(fanart_state(safe_directory(root, root / movie["folder"]), movie.get("media_type", "movie")))
                self._save(movie)
        return {"width": size[0], "height": size[1], "file": name}

    def use_art(self, movie_id, kind, candidate_id, season=None, episode=None, identity=None):
        options = self.art_options(movie_id, kind, season, episode)
        if identity is not None and str(identity) != options["identity"]:
            raise TagError("This title's match changed after these pictures were found. Look at the new choices and pick again.", 409)
        choice = next((c for c in options["candidates"] if c["id"] == str(candidate_id)), None)
        if not choice:
            raise TagError("That picture is no longer offered for this title. Choose again.", 409)
        return self.save_art(movie_id, kind, self.services.download_fanart(choice["url"]), season, episode)

    def fanart_options(self, movie_id, refresh=False):
        return self.art_options(movie_id, "fanart", refresh=refresh)

    def save_fanart(self, movie_id, data):
        result = self.save_art(movie_id, "fanart", data)
        return {"width": result["width"], "height": result["height"]}

    def use_fanart(self, movie_id, candidate_id):
        result = self.use_art(movie_id, "fanart", candidate_id)
        return {"width": result["width"], "height": result["height"]}

    # ----- Earlier versions (1.7.0): every replaced picture, logo and NFO is kept in data/backups/<title id>/ -----
    def backup_target(self, movie, kind, season=None, episode=None, level=None):
        """(file name pattern of this asset's backups, (root, folder, name) of the live file, label for new backups)."""
        if kind == "logo":
            root = self.media_root(movie)
            return re.compile(r"(\d{8}T\d{6}Z)-[0-9a-f]{32}\.png"), (root, movie["folder"], "clearlogo.png"), None
        if kind == "nfo":
            level = level or "title"
            root, folder, name, _, _ = self.nfo_target(movie, level, season, episode)
            label = self.nfo_label(level, season, episode)
            return re.compile(re.escape(label) + r"-(\d{8}T\d{6}Z)-[0-9a-f]{8}\.nfo"), (root, folder, name), label
        root, folder, name = self.art_target(movie, kind, season, episode)
        label = re.sub(r"[^A-Za-z0-9_-]+", "-", self.art_label(kind, season, episode))[:60]
        return re.compile(re.escape(label) + r"-(\d{8}T\d{6}Z)-[0-9a-f]{8}\.jpg"), (root, folder, name), label

    def backups(self, movie_id, kind, season=None, episode=None, level=None):
        movie = self.get(movie_id)
        pattern, (root, folder, name), _ = self.backup_target(movie, kind, season, episode, level)
        directory = self.data_dir / "backups" / movie["id"]
        result = []
        if directory.is_dir() and not directory.is_symlink():
            for entry in directory.iterdir():
                match = pattern.fullmatch(entry.name)
                if not match or entry.is_symlink() or not entry.is_file():
                    continue
                stamp = calendar.timegm(time.strptime(match.group(1), "%Y%m%dT%H%M%SZ"))
                info = {"name": entry.name, "saved": stamp, "bytes": entry.stat().st_size}
                if entry.suffix == ".jpg":
                    with contextlib.suppress(OSError, TagError, struct.error):
                        with entry.open("rb") as handle:
                            info["size"] = list(jpeg_dimensions(handle.read(2 * 1024 * 1024), complete=False))
                result.append(info)
        result.sort(key=lambda item: (-item["saved"], item["name"]))
        return {"file": name, "current": file_version(Path(root) / folder / name) is not None, "versions": result[:100]}

    def backup_path(self, movie, kind, name, season=None, episode=None, level=None):
        pattern = self.backup_target(movie, kind, season, episode, level)[0]
        if not isinstance(name, str) or not pattern.fullmatch(name):
            raise TagError("Choose an earlier version from the list.", 400)
        path = self.data_dir / "backups" / movie["id"] / name
        if path.is_symlink() or not path.is_file():
            raise TagError("That earlier version is no longer kept.", 404)
        return path

    def read_backup(self, movie_id, kind, name, season=None, episode=None, level=None):
        path = self.backup_path(self.get(movie_id), kind, name, season, episode, level)
        if path.stat().st_size > MAX_FANART_BYTES:
            raise TagError("That earlier version is too large to show.", 413)
        return path.read_bytes()

    def restore(self, movie_id, kind, name, season=None, episode=None, level=None):
        """Put an earlier version back. The version it replaces is kept as a backup in turn."""
        with self.lock:
            movie = self.get(movie_id)
            path = self.backup_path(movie, kind, name, season, episode, level)
            _, (root, folder, target), label = self.backup_target(movie, kind, season, episode, level)
            data = path.read_bytes()
            if kind == "logo":
                install_logo(root, folder, self.data_dir, movie["id"], data, replace=True)
                logo = safe_directory(root, Path(root) / folder) / "clearlogo.png"
                movie.update(has_logo=True, logo_version=str(logo.stat().st_mtime_ns), status="present", message="")
            elif kind == "nfo":
                text = data.decode("utf-8-sig", errors="replace")
                nfo_document(text, self.nfo_target(movie, level or "title", season, episode)[3])
                install_file(root, folder, target, self.data_dir, movie["id"], data, label)
                # An earlier version chosen on purpose stays as it is: details added before are not added again.
                path = Path(root) / folder / target
                self.details_put(path, {**self.details_get(path), "kept": True})
            else:
                install_jpeg(root, folder, target, self.data_dir, movie["id"], data, label)
                if ART_KINDS[kind]["level"] == "title":
                    movie.update(fanart_state(safe_directory(root, Path(root) / movie["folder"]), movie.get("media_type", "movie")))
            self._save(movie)
        self.rescan.set()
        return {"ok": True, "file": target}

    # ----- Remove switched-off artwork (1.15.0): Settings › Artwork › Remove what is switched off -----
    def cleanup_files(self, movie, kinds):
        """(kind, root, folder, name, backup name) for each file of the given kinds a title has. Only the names Tag itself
        uses: clearlogo.png, poster.jpg, fanart.jpg, banner.jpg, seasonNN-poster/banner.jpg and <video>-thumb.jpg."""
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        named = lambda label: re.sub(r"[^A-Za-z0-9_-]+", "-", label)[:60] + "-" + stamp + "-" + uuid.uuid4().hex[:8] + ".jpg"
        root, show = self.show_dir(movie)
        tv = movie.get("media_type") == "tv"
        if "logo" in kinds and file_version(show / "clearlogo.png"):
            yield "logo", root, movie["folder"], "clearlogo.png", stamp + "-" + uuid.uuid4().hex + ".png"
        for kind in ("poster", "fanart") + (("banner",) if tv else ()):
            if kind in kinds and file_version(show / ART_KINDS[kind]["file"]):
                yield kind, root, movie["folder"], ART_KINDS[kind]["file"], named(kind)
        if not tv:
            return
        if "season-poster" in kinds or "season-banner" in kinds:
            for entry in sorted(show.iterdir(), key=lambda p: p.name.casefold()):
                match = re.fullmatch(r"(?i)season(?:(\d{1,4})|-(specials))-(poster|banner)\.jpg", entry.name)
                kind = "season-" + match.group(3).lower() if match else None
                if kind in kinds and file_version(entry):
                    yield kind, root, movie["folder"], entry.name, named(self.art_label(kind, 0 if match.group(2) else int(match.group(1))))
        if "thumb" in kinds:
            folders = self.season_dirs(show)
            numbers = set(folders) | {episode_numbers(p.name)[0] for p in show.iterdir()
                                      if p.suffix.lower() in VIDEO_EXTENSIONS and episode_numbers(p.name)[0] is not None}
            for season in sorted(numbers, key=lambda n: (n == 0, n)):
                for video in self.season_videos(show, folders, season):
                    picture = video.with_name(video.stem + "-thumb.jpg")
                    if file_version(picture):
                        yield ("thumb", root, str(video.parent.relative_to(root)), picture.name,
                               named(self.art_label("thumb", episode=str(video.relative_to(show)))))

    def kept_size(self):
        """How much the kept copies take up: every earlier version in data/backups (replaced and removed files)."""
        files = size = 0
        for folder, _, names in os.walk(self.data_dir / "backups"):
            for name in names:
                with contextlib.suppress(OSError):
                    info = os.lstat(os.path.join(folder, name))
                    if stat.S_ISREG(info.st_mode):
                        files, size = files + 1, size + info.st_size
        return {"files": files, "bytes": size}

    def kept_delete(self, confirm=False):
        """Delete every kept copy for good (1.16.0, Settings › Artwork › Delete kept copies). Only regular files in
        data/backups/<title id>/; nothing in the media folders. After this no earlier version can be put back."""
        if confirm is not True:
            raise TagError("Confirm that the kept copies should be deleted.")
        if self.cleanup_state.get("running"):
            raise TagError("Tag is removing artwork. Try again when it has finished.", 409)
        base = self.data_dir / "backups"
        deleted = size = failed = 0
        if base.is_dir() and not base.is_symlink():
            for folder in sorted(base.iterdir()):
                if folder.is_symlink() or not folder.is_dir():
                    continue
                for entry in sorted(folder.iterdir()):
                    try:
                        info = entry.lstat()
                        if not stat.S_ISREG(info.st_mode):
                            continue
                        entry.unlink()
                        deleted, size = deleted + 1, size + info.st_size
                    except OSError:
                        failed += 1
                with contextlib.suppress(OSError):
                    folder.rmdir()  # only when empty
        LOG.info("Deleted %d kept copies (%d bytes)", deleted, size)
        return {"deleted": deleted, "bytes": size, "failed": failed, "kept": self.kept_size()}

    def cleanup_counts(self):
        """What Remove would take: {kind: {"files", "bytes"}} for each kind that is switched off."""
        off = self.art_off
        counts = {kind: {"files": 0, "bytes": 0} for kind in ART_SETTINGS if kind in off}
        with self.lock:
            movies = [m for m in self._all() if m.get("active", True)]
        for movie in movies:
            with contextlib.suppress(OSError, TagError):
                for kind, root, folder, name, _ in self.cleanup_files(movie, off):
                    counts[kind]["files"] += 1
                    with contextlib.suppress(OSError):
                        counts[kind]["bytes"] += (Path(root) / folder / name).lstat().st_size
        return counts

    def cleanup_run(self, kinds):
        """Remove every file of the given switched-off kinds, title by title. A kind switched on again meanwhile is left."""
        state = self.cleanup_state
        with self.lock:
            movies = [m for m in self._all() if m.get("active", True)]
        state.update(titles=len(movies))
        try:
            for movie in movies:
                wanted = set(kinds) & self.art_off
                if self.stop_event.is_set() or not wanted:
                    break
                try:
                    files = list(self.cleanup_files(movie, wanted))
                except (OSError, TagError):
                    state["failed"] += 1
                    files = []
                for kind, root, folder, name, backup_name in files:
                    if self.stop_event.is_set() or kind not in self.art_off:
                        continue
                    try:
                        size = remove_file(root, folder, name, self.data_dir, movie["id"], backup_name)
                    except (OSError, TagError):
                        state["failed"] += 1
                        continue
                    if size is not None:
                        state["removed"] += 1
                        state["bytes"] += size
                        state["by_kind"][kind] = state["by_kind"].get(kind, 0) + 1
                state["done"] += 1
        finally:
            state.update(running=False, finished=time.time())
            LOG.info("Removed %d switched-off artwork file(s)", state["removed"])
            self.rescan.set()
        return state

    def cleanup_start(self, kinds, wait=False):
        if not isinstance(kinds, list) or not kinds or any(kind not in ART_SETTINGS for kind in kinds):
            raise TagError("Choose which kinds of artwork to remove.")
        if set(kinds) - self.art_off:
            raise TagError("Only artwork that is switched off in Settings can be removed. Save your settings first.", 409)
        with self.lock:
            if self.cleanup_state.get("running"):
                raise TagError("Tag is already removing artwork.", 409)
            self.cleanup_state = {"running": True, "kinds": sorted(set(kinds)), "started": time.time(), "finished": None,
                                  "titles": 0, "done": 0, "removed": 0, "bytes": 0, "failed": 0, "by_kind": {}}
        if wait:
            return self.cleanup_run(kinds)
        thread = threading.Thread(target=self.cleanup_run, args=(kinds,), name="tag-cleanup", daemon=True)
        thread.start()
        self.threads = [t for t in self.threads if t.is_alive()] + [thread]
        return self.cleanup_state

    # ----- Seasons and episodes -----
    def season_dirs(self, show):
        """{season number: [season folders]} plus videos directly in the show folder grouped by their SxxEyy."""
        folders = {}
        for entry in sorted(show.iterdir(), key=lambda p: p.name.casefold()):
            if entry.name.startswith((".", "@")) or entry.is_symlink() or not entry.is_dir():
                continue
            number_ = season_number(entry.name)
            if number_ is not None:
                folders.setdefault(number_, []).append(entry)
        return folders

    def season_videos(self, show, folders, season):
        videos = []
        for folder in folders.get(season, []):
            videos += [p for p in folder.iterdir() if p.suffix.lower() in VIDEO_EXTENSIONS and p.is_file() and not p.is_symlink() and not p.name.startswith((".", "@"))]
        videos += [p for p in show.iterdir() if p.suffix.lower() in VIDEO_EXTENSIONS and p.is_file() and not p.is_symlink() and episode_numbers(p.name)[0] == season]
        return sorted(videos, key=lambda p: (episode_numbers(p.name)[1] or 0, p.name.casefold()))

    def seasons(self, movie_id):
        movie = self.get(movie_id)
        if movie.get("media_type") != "tv":
            raise TagError("Only TV shows have seasons.", 400)
        root, show = self.show_dir(movie)
        folders = self.season_dirs(show)
        numbers = set(folders)
        numbers |= {episode_numbers(p.name)[0] for p in show.iterdir() if p.suffix.lower() in VIDEO_EXTENSIONS and episode_numbers(p.name)[0] is not None}
        for entry in show.iterdir():
            match = re.fullmatch(r"(?i)season(?:(\d{1,4})|-(specials))-(?:poster|banner)\.jpg", entry.name)
            if match:
                numbers.add(0 if match.group(2) else int(match.group(1)))
        result = []
        for season in sorted(numbers, key=lambda n: (n == 0, n)):
            videos = self.season_videos(show, folders, season)
            item = {"season": season, "label": "Specials" if season == 0 else "Season " + str(season),
                    "folder": str(folders[season][0].relative_to(show)) if season in folders else None,
                    "episodes": len(videos),
                    "missing_thumbs": sum(not file_version(v.with_name(v.stem + "-thumb.jpg")) for v in videos),
                    "missing_nfos": sum(not file_version(v.with_suffix(".nfo")) for v in videos),
                    "has_nfo": bool(season in folders and file_version(folders[season][0] / "season.nfo"))}
            for kind in ("season-poster", "season-banner"):
                version = file_version(show / self.season_art_name(show, season, ART_KINDS[kind]["suffix"]))
                item["has_" + kind.split("-")[1]], item[kind.split("-")[1] + "_version"] = version is not None, version or "0"
            result.append(item)
        return {"title": movie["title"], "seasons": result}

    def episodes(self, movie_id, season):
        movie = self.get(movie_id)
        if movie.get("media_type") != "tv" or isinstance(season, bool) or not str(season).isdigit():
            raise TagError("Choose a season.", 400)
        season = int(season)
        root, show = self.show_dir(movie)
        result = []
        for video in self.season_videos(show, self.season_dirs(show), season):
            info = {}
            with contextlib.suppress(OSError, TagError):
                info = nfo_summary(video.with_suffix(".nfo"))
            numbers = episode_numbers(video.name)
            fallback = re.sub(r"(?i)^.*?\bS\d{1,3}[ ._-]?E\d{1,4}(?:-?E\d{1,4})*[ ._-]*(?:-[ ._]*)?", "", video.stem)
            fallback = re.sub(r"(?i)[ ._]+(?:WEB[- ]?DL|WEBRip|Blu-?ray|HDTV|SDTV|DVD|Remux|Raw-HD|Bluray)\b.*$|[ ._]+(?:480|576|720|1080|2160)p\b.*$", "", fallback).strip(" -._") or video.stem
            thumb = file_version(video.with_name(video.stem + "-thumb.jpg"))
            intro, credits = read_edl_marks(video.with_suffix(".edl"))
            result.append({"intro": (clock(intro[0]) + "–" + clock(intro[1])) if intro else None, "credits": clock(credits) if credits is not None else None, "path": str(video.relative_to(show)), "file": video.name, "title": info.get("title") or fallback,
                           "season": info.get("season", numbers[0]), "episode": info.get("episode", numbers[1]), "aired": info.get("aired"),
                           "has_nfo": bool(file_version(video.with_suffix(".nfo"))), "has_thumb": thumb is not None, "thumb_version": thumb or "0"})
        return {"title": movie["title"], "season": season, "label": "Specials" if season == 0 else "Season " + str(season), "episodes": result}

    # ----- NFO files -----
    def nfo_target(self, movie, level, season=None, episode=None, file=None):
        """(root, folder relative to root, chosen file name, root element, existing NFO names to choose from)."""
        tv = movie.get("media_type") == "tv"
        root, show = self.show_dir(movie)
        if level == "title":
            if tv:
                return root, movie["folder"], "tvshow.nfo", "tvshow", ["tvshow.nfo"]
            videos = sorted((p for p in show.iterdir() if p.suffix.lower() in VIDEO_EXTENSIONS and p.is_file() and not p.is_symlink()), key=lambda p: -p.stat().st_size)
            names = ["movie.nfo"] + [p.stem + ".nfo" for p in videos]
            existing = [name for name in dict.fromkeys(names) if file_version(show / name)]
            choice = file if file in existing else (existing[0] if existing else "movie.nfo")
            return root, movie["folder"], choice, "movie", existing or ["movie.nfo"]
        if not tv:
            raise TagError("Only TV shows have seasons and episodes.", 400)
        if level == "season":
            if isinstance(season, bool) or not str(season).isdigit():
                raise TagError("Choose a season.", 400)
            folders = self.season_dirs(show).get(int(season))
            if not folders:
                raise TagError("This season has no folder, so it can't have a season.nfo.", 409)
            return root, str(folders[0].relative_to(root)), "season.nfo", "season", ["season.nfo"]
        if level == "episode":
            root, show, path = self.episode_file(movie, episode)
            return root, str(path.parent.relative_to(root)), path.stem + ".nfo", "episodedetails", [path.stem + ".nfo"]
        raise TagError("Unknown NFO.", 400)

    def read_nfo_file(self, root, folder, name):
        directory_fd = open_movie_directory(root, safe_directory(root, root / folder))
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory_fd)
            with os.fdopen(fd, "rb") as source:
                if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                    raise TagError(name + " is not a regular file.", 409)
                data = source.read(MAX_NFO_BYTES + 1)
            if len(data) > MAX_NFO_BYTES:
                raise TagError(name + " is too large to edit.", 413)
            return data.decode("utf-8-sig", errors="replace")
        except FileNotFoundError:
            return None
        finally:
            os.close(directory_fd)

    def nfo(self, movie_id, level, season=None, episode=None, file=None):
        movie = self.get(movie_id)
        root, folder, name, tag, files = self.nfo_target(movie, level, season, episode, file)
        text = self.read_nfo_file(root, folder, name)
        fields, editable = {}, True
        if text is not None:
            try:
                fields = nfo_fields(text, tag)
            except TagError:
                editable = False  # damaged or unusual: only the XML editor
        lookup = ("TheTVDB" if movie.get("media_type") == "tv" else "TMDB")
        # revision: the version of the file this editor read. Saving with it refuses to overwrite a newer change.
        revision = file_version(root / folder / name) or "none"
        return {"file": name, "files": files, "exists": text is not None, "root": tag, "fields": fields, "field_names": NFO_FIELDS[tag],
                "xml": text if text is not None else "", "editable": editable, "lookup": lookup, "title": movie["title"], "revision": revision}

    @staticmethod
    def nfo_label(level, season=None, episode=None):
        return "nfo-" + ("episode-" + hashlib.sha256(str(episode).encode()).hexdigest()[:10] if level == "episode" else level + (str(season) if level == "season" else ""))

    def nfo_text(self, tag, body, base=None):
        """The NFO text a save or preview produces: the editor's XML (or the file), with changed fields applied."""
        if "xml" in body:
            if not isinstance(body["xml"], str):
                raise TagError("The NFO text must be a string.")
            base = body["xml"]
        if body.get("fields") is not None:
            if not isinstance(body["fields"], dict):
                raise TagError("Nothing to save.")
            return update_nfo(base, tag, body["fields"])
        if "xml" not in body:
            raise TagError("Nothing to save.")
        nfo_document(base, tag)  # validates
        return base

    def nfo_preview(self, movie_id, level, body, season=None, episode=None, file=None):
        """One draft, two views: the XML for a Fields draft, or the fields for an XML draft. Nothing is written.
        XML that the form can't show (damaged, unusual) comes back with editable False and the reason."""
        movie = self.get(movie_id)
        root, folder, name, tag, _ = self.nfo_target(movie, level, season, episode, file)
        text = self.nfo_text(tag, body, self.read_nfo_file(root, folder, name)) if body.get("fields") is not None else body.get("xml")
        if not isinstance(text, str):
            raise TagError("The NFO text must be a string.")
        try:
            return {"xml": text, "fields": nfo_fields(text, tag), "editable": True, "problem": ""}
        except TagError as exc:
            return {"xml": text, "fields": {}, "editable": False, "problem": str(exc)}

    def save_nfo(self, movie_id, level, body, season=None, episode=None, file=None):
        movie = self.get(movie_id)
        root, folder, name, tag, _ = self.nfo_target(movie, level, season, episode, file)
        revision = body.get("revision")
        if revision is not None and not isinstance(revision, str):
            raise TagError("Invalid revision.")
        text = self.nfo_text(tag, body, self.read_nfo_file(root, folder, name) if "xml" not in body else None)
        data = text.encode("utf-8")
        if len(data) > MAX_NFO_BYTES:
            raise TagError("The NFO is larger than 2 MB.", 413)
        with self.lock:
            install_file(root, folder, name, self.data_dir, movie["id"], data, self.nfo_label(level, season, episode), expected=revision)
        if level == "title":
            self.rescan.set()  # the title's IDs may have changed
        return {"ok": True, "file": name, **{k: v for k, v in self.nfo(movie_id, level, season, episode, name).items() if k in {"fields", "xml", "exists", "revision"}}}

    def nfo_lookup(self, movie_id, level, season=None, episode=None):
        """Field values from TMDB (movies) or TheTVDB (shows, seasons, episodes) to fill the NFO form."""
        movie = self.get(movie_id)
        identity, _ = self.resolve(movie)
        services = self.services
        if movie.get("media_type") != "tv":
            data = services.tmdb_details(identity, None if movie.get("override") else movie.get("tmdb_id"))
            crew = (data.get("credits") or {}).get("crew") or []
            certification = ""
            for country in (data.get("release_dates") or {}).get("results") or []:
                if country.get("iso_3166_1") == "US":
                    certification = next((r.get("certification") for r in country.get("release_dates") or [] if r.get("certification")), "")
            names = lambda items: [str(i.get("name")) for i in items or [] if isinstance(i, dict) and i.get("name")]
            return {"source": "TMDB", "fields": {
                "title": data.get("title"), "originaltitle": data.get("original_title"), "year": str(data.get("release_date") or "")[:4],
                "premiered": data.get("release_date"), "tagline": data.get("tagline"), "plot": data.get("overview"),
                "runtime": str(data.get("runtime") or ""), "mpaa": certification, "genre[]": names(data.get("genres")),
                "studio[]": names(data.get("production_companies"))[:3], "country[]": names(data.get("production_countries")),
                "director[]": list(dict.fromkeys(c.get("name") for c in crew if c.get("job") == "Director" and c.get("name"))),
                "credits[]": list(dict.fromkeys(c.get("name") for c in crew if c.get("department") == "Writing" and c.get("name")))[:4],
                "uniqueid:tmdb": str(data.get("id") or ""), "uniqueid:imdb": data.get("imdb_id") or ""}}
        if level == "title":
            data = services.tvdb_series(identity)
            text = services.tvdb_translation("series", identity)
            remote = {str(r.get("sourceName")): str(r.get("id")) for r in data.get("remoteIds") or [] if isinstance(r, dict)}
            network = (data.get("originalNetwork") or {}).get("name") or (data.get("latestNetwork") or {}).get("name")
            rating = next((r.get("name") for r in data.get("contentRatings") or [] if isinstance(r, dict) and r.get("country") == "usa"), "")
            return {"source": "TheTVDB", "fields": {
                "title": text.get("name") or data.get("name"), "year": str(data.get("year") or ""), "premiered": data.get("firstAired"),
                "plot": text.get("overview") or data.get("overview"), "status": (data.get("status") or {}).get("name"), "mpaa": rating,
                "studio[]": [network] if network else [], "genre[]": [g.get("name") for g in data.get("genres") or [] if isinstance(g, dict) and g.get("name")],
                "uniqueid:tvdb": str(identity), "uniqueid:imdb": remote.get("IMDB", ""), "uniqueid:tmdb": remote.get("TheMovieDB.com", "")}}
        if level == "season":
            if isinstance(season, bool) or not str(season).isdigit():
                raise TagError("Choose a season.", 400)
            data = services.tvdb_season(identity, int(season))
            text = services.tvdb_translation("seasons", data.get("id"))
            aired = sorted(e.get("aired") for e in data.get("episodes") or [] if isinstance(e, dict) and e.get("aired"))
            return {"source": "TheTVDB", "fields": {"title": text.get("name") or ("Specials" if int(season) == 0 else "Season " + str(int(season))),
                                                     "seasonnumber": str(int(season)), "premiered": aired[0] if aired else "", "plot": text.get("overview") or ""}}
        numbers = self.episode_number(movie, episode)
        episodes = services.tvdb_season(identity, numbers[0]).get("episodes") or []
        match = next((e for e in episodes if isinstance(e, dict) and number(e.get("number"), -1) == numbers[1]), None)
        if not match:
            raise TagError("TheTVDB has no S%02dE%02d for this show." % numbers, 404)
        text = services.tvdb_translation("episodes", match.get("id"))
        return {"source": "TheTVDB", "fields": {"title": text.get("name") or match.get("name"), "season": str(numbers[0]), "episode": str(numbers[1]),
                                                 "aired": match.get("aired"), "plot": text.get("overview") or match.get("overview"),
                                                 "runtime": str(match.get("runtime") or ""), "uniqueid:tvdb": str(match.get("id") or "")}}

    def resolve(self, movie):
        if movie.get("override"):
            return movie["override"], "manual"
        media_type = movie.get("media_type", "movie")
        identifier = movie.get("tvdb_id") if media_type == "tv" else movie.get("tmdb_id") or movie.get("imdb_id")
        if identifier:
            return identifier, movie.get("source", "nfo")
        if movie.get("movie_id"):
            return movie["movie_id"], movie.get("match_source", "radarr")
        items = self.services.radarr_movies(media_type)
        id_field, public_id = ("tvdbId", "tvdb_id") if media_type == "tv" else ("tmdbId", "tmdb_id")
        match_source = "sonarr" if media_type == "tv" else "radarr"
        managed = managed_entry(movie, items)
        if managed and number(managed.get(id_field)):
            return number(managed[id_field]), match_source
        match = select_match(movie, self.services.matches(movie))
        if match:
            return match[public_id], match_source
        raise TagError("Choose the matching title or enter its " + ("TVDB" if media_type == "tv" else "TMDB") + " ID.", 422)

    def candidates(self, movie_id, refresh=False):
        movie = self.get(movie_id)
        if not refresh and movie.get("candidates") and time.time() - movie.get("candidates_at", 0) < 3600:
            return movie["candidates"]
        identity, source = self.resolve(movie)
        candidates = self.services.artwork(identity, movie.get("media_type", "movie"))
        with self.lock:
            current = self.get(movie_id)
            if current["fingerprint"] != movie["fingerprint"] or current.get("override") != movie.get("override"):
                raise TagError("The title changed. Please try again.", 409)
            current.update(movie_id=identity, match_source=source, candidates=candidates, candidates_at=time.time())
            self._save(current)
        return candidates

    def queue(self, movie_id, replace=False, candidate_id=None):
        if candidate_id is not None:
            candidate_id = str(candidate_id)
            offered = lambda candidates: any(c["id"] == candidate_id for c in candidates)
            # A scan forgets the logos it offered whenever the folder changes (an episode arriving, an NFO Tag completed),
            # often while the picker is open, so ask fanart.tv again before calling the choice stale.
            if not offered(self.get(movie_id).get("candidates") or []) and not offered(self.candidates(movie_id, refresh=True)):
                raise TagError("That clear logo is no longer offered for this title. Choose again.", 409)
        with self.lock:
            movie = self.get(movie_id)
            if movie.get("status") == "fetching":
                raise TagError("This title is already being fetched.", 409)
            if movie.get("has_logo") and not replace:
                raise TagError("This title already has a logo. Use Replace to change it.", 409)
            movie.update(status="queued", message="Queued for a logo.", job={"replace": bool(replace), "candidate_id": candidate_id}, next_retry=0)
            self._save(movie)
        self.wake.set()

    def match(self, movie_id, tmdb_id):
        if isinstance(tmdb_id, bool) or not str(tmdb_id).isdigit() or not 0 < int(tmdb_id) <= 2_147_483_647:
            raise TagError("Enter a valid numeric metadata ID.")
        with self.lock:
            movie = self.get(movie_id)
            if movie.get("status") == "fetching":
                raise TagError("Wait for the current download before changing the match.", 409)
            movie.update(override=int(tmdb_id), movie_id=int(tmdb_id), match_source="manual", candidates=[], candidates_at=0, fanart_options=None, fanart_options_at=0, attempts=0, next_retry=0)
            if not movie.get("has_logo") and "logo" in self.art_off:
                movie.update(status="missing", message="")
            elif not movie.get("has_logo"):
                movie.update(status="queued", message="Movie matched. Queued for a logo.", job={"replace": False})
            else:
                movie.update(status="present", message="Movie match saved. Use Replace to change its logo.")
            self._save(movie)
        self.wake.set()

    def process_one(self):
        with self.lock:
            jobs = [m for m in self._all() if m.get("active", True) and m.get("status") == "queued"]
            if not jobs:
                return False
            movie = jobs[0]
            movie.update(status="fetching", message="Finding the best logo…")
            self._save(movie)
        try:
            candidates = self.candidates(movie["id"])
            job = movie.get("job", {})
            choice = next((c for c in candidates if c["id"] == job.get("candidate_id")), None) if job.get("candidate_id") else next((c for c in candidates if c["recommended"]), None)
            if not choice:
                raise TagError("No English or language-free logo is available. You can choose another language manually." if candidates else "No clear logo is available on fanart.tv yet.", 404)
            data = self.services.download(choice["url"])
            with self.lock:
                current = self.get(movie["id"])
                if current["fingerprint"] != movie["fingerprint"] or current.get("override") != movie.get("override"):
                    current.update(status="waiting", message="The folder changed. Waiting for it to settle.")
                    self._save(current)
                    return True
                media_root = self.media_root(current)
                install_logo(media_root, current["folder"], self.data_dir, current["id"], data, job.get("replace", False))
                logo = safe_directory(media_root, media_root / current["folder"]) / "clearlogo.png"
                current.update(status="present", message="", has_logo=True, logo_version=str(logo.stat().st_mtime_ns), attempts=0, next_retry=0, job={})
                self._save(current)
        except Exception as exc:
            if not isinstance(exc, (TagError, OSError)):
                LOG.error("Download failed with %s", type(exc).__name__)
            error = exc if isinstance(exc, TagError) else TagError("Could not complete the download. Check service connectivity, folder permissions, and available space.", 503)
            with self.lock:
                current = self.get(movie["id"])
                attempts = current.get("attempts", 0) + 1
                current.update(status="needs_match" if error.status == 422 else "no_logo" if error.status == 404 else "error",
                               message=str(error), attempts=attempts, next_retry=time.time()+retry_delay(attempts, error))
                self._save(current)
        return True

    def fetch_missing(self, media_type=None):
        count = 0
        if "logo" in self.art_off:
            return count
        for movie in self.library()["movies"]:
            if (media_type is None or movie["media_type"] == media_type) and not movie["has_logo"] and movie["status"] not in {"fetching", "queued", "needs_match", "waiting"}:
                self.queue(movie["id"])
                count += 1
        return count

    # ----- Filling in missing items (1.5.0): Tag collects every NFO and picture a media player needs -----
    # Only files that don't exist are created; nothing is ever replaced, so the owner's own edits are safe.
    # Unavailable items back off (1.5.1): daily for a week, then weekly for about a month, then monthly.
    # A changed folder (a new episode) or Fill in missing items checks again at once.
    FILL_RETRY = 24 * 3600

    @staticmethod
    def fill_backoff(misses):
        """(seconds until the next look, words for the row) after `misses` passes in a row that found items unavailable."""
        if misses <= 7:
            return 24 * 3600, "tomorrow"
        if misses <= 11:
            return 7 * 24 * 3600, "in a week"
        return 30 * 24 * 3600, "in a month"

    def fill_needed(self, movie):
        return any(item["kind"] != "logo" for item in missing_items(movie, self.art_off))

    def auto_art(self, movie_id, kind, season=None, episode=None):
        """Save the best available picture if the file is still missing. True = saved, False = none available, "exists"."""
        movie = self.get(movie_id)
        root, folder, name = self.art_target(movie, kind, season, episode)
        if file_version(root / folder / name):
            return "exists"
        options = self.art_options(movie_id, kind, season, episode)
        if not options["candidates"]:
            problems = [source["error"] for source in options["sources"].values() if source.get("error")]
            if problems and len(problems) == len(options["sources"]):
                raise TagError(problems[0], 503)
            return False
        data = self.services.download_fanart(options["candidates"][0]["url"])
        # Create-only at the write itself: a file another program made while Tag downloaded is kept.
        return True if self.save_art(movie_id, kind, data, season, episode, create_only=True) else "exists"

    def auto_nfo(self, movie_id, level, season=None, episode=None):
        """Write an NFO from TMDB/TheTVDB if there is none yet."""
        movie = self.get(movie_id)
        root, folder, name, tag, files = self.nfo_target(movie, level, season, episode)
        if any(file_version(root / folder / existing) for existing in files):
            return "exists"
        fields = {key: (value if isinstance(value, list) else str(value)) for key, value in self.nfo_lookup(movie_id, level, season, episode)["fields"].items()
                  if value not in (None, "", []) and key in NFO_FIELDS[tag]}
        if not fields.get("title"):
            return False
        for key in list(fields):  # a provider value Tag's checks would refuse is left out, not fatal
            try:
                update_nfo(None, tag, {key: fields[key]})
            except TagError:
                fields.pop(key)
        data = update_nfo(None, tag, fields).encode("utf-8")
        with self.lock:
            if any(file_version(root / folder / existing) for existing in files):
                return "exists"
            if not install_file(root, folder, name, self.data_dir, movie["id"], data, "nfo-auto", create_only=True):
                return "exists"
            # The new file has the basics: cast, ratings and the rest are added next.
            self.db.execute("DELETE FROM details WHERE path=?", (str(root / folder / name),))
            current = self.get(movie["id"])
            current["details_next"] = 0
            self._save(current)
        return True

    def fill(self, movie):
        """Fill in everything missing for one title. Returns (filled, unavailable, problems)."""
        movie_id, tv = movie["id"], movie.get("media_type") == "tv"
        filled, unavailable, problems = [], [], []
        def attempt(label, action, optional=False):
            if self.stop_event.is_set():
                return
            try:
                result = action()
                if result == "exists":
                    return
                if result:
                    filled.append(label)
                elif not optional:
                    unavailable.append(label)
            except TagError as exc:
                if exc.status == 422:
                    raise
                if exc.status == 404:
                    if not optional:
                        unavailable.append(label)
                else:
                    problems.append(str(exc))
            except OSError:
                problems.append("Tag couldn't write in the folder. Check its permissions.")
        root, show = self.show_dir(movie)
        attempt("NFO", lambda: self.auto_nfo(movie_id, "title"))
        off = self.art_off
        for kind in ("poster", "fanart") + (("banner",) if tv else ()):
            if kind not in off and not file_version(show / ART_KINDS[kind]["file"]):
                attempt(ART_KINDS[kind]["label"].lower(), lambda kind=kind: self.auto_art(movie_id, kind))
        if tv:
            folders = self.season_dirs(show)
            numbers = set(folders) | {episode_numbers(p.name)[0] for p in show.iterdir()
                                      if p.suffix.lower() in VIDEO_EXTENSIONS and episode_numbers(p.name)[0] is not None}
            for season in sorted(numbers, key=lambda n: (n == 0, n)):
                videos = self.season_videos(show, folders, season)
                if not videos:
                    continue
                label = "Specials" if season == 0 else "Season %d" % season
                if "season-poster" not in off and not file_version(show / self.season_art_name(show, season, "poster")):
                    attempt(label + " poster", lambda season=season: self.auto_art(movie_id, "season-poster", season))
                if "season-banner" not in off and not file_version(show / self.season_art_name(show, season, "banner")):
                    attempt(label + " banner", lambda season=season: self.auto_art(movie_id, "season-banner", season), optional=True)
                for video in videos:
                    episode = str(video.relative_to(show))
                    numbers_ = episode_numbers(video.name)
                    name = "S%02dE%02d" % numbers_ if numbers_[0] is not None and numbers_[1] is not None else video.stem
                    if not file_version(video.with_suffix(".nfo")):
                        attempt(name + " NFO", lambda episode=episode: self.auto_nfo(movie_id, "episode", episode=episode))
                    if "thumb" not in off and not file_version(video.with_name(video.stem + "-thumb.jpg")):
                        attempt(name + " picture", lambda episode=episode: self.auto_art(movie_id, "thumb", episode=episode))
        return filled, unavailable, problems

    def fill_one(self, now=None):
        """The worker's second job: fill in one title that is missing something and is due.
        With automatic filling off, only titles someone asked for (Fill missing items) are filled."""
        now = time.time() if now is None else now
        automatic = self.automatic
        with self.lock:
            due = [m for m in self._all() if m.get("active", True) and (automatic or m.get("fill_requested"))
                   and now - m.get("stable_since", 0) >= self.settle and m.get("fill_next", 0) <= now and self.fill_needed(m)]
            for m in self._all():  # asked for, but nothing is missing any more: the request is done
                if m.get("fill_requested") and not self.fill_needed(m):
                    m.update(fill_requested=False, fill_outcome="filled")
                    self._save(m)
            if not due:
                return False
            # Requests first, then new arrivals.
            movie = min(due, key=lambda m: (not m.get("fill_requested"), m.get("fill_next", 0) > 0, -(m.get("added") or 0)))
            movie.update(filling=True)
            self._save(movie)
        filled, unavailable, problems, wait = [], [], [], self.FILL_RETRY
        misses = movie.get("fill_misses", 0)  # unchanged when a pass fails for another reason
        outcome = "filled"
        try:
            filled, unavailable, problems = self.fill(movie)
            if problems:
                wait = retry_delay(movie.get("fill_attempts", 0) + 1)
                message, outcome = "Couldn't get everything: " + problems[0], "failed"
            elif unavailable:
                misses = 1 if filled else misses + 1
                wait, when = self.fill_backoff(misses)
                message = ("Not available yet: " + ", ".join(unavailable[:4]) + (" and %d more" % (len(unavailable) - 4) if len(unavailable) > 4 else "") +
                           ". Tag checks again " + when + ".")
                outcome = "unavailable"
            else:
                misses, message = 0, ""
        except TagError as exc:
            message = str(exc) if exc.status == 422 else "Couldn't get everything: " + str(exc)
            outcome = "needs_match" if exc.status == 422 else "failed"
            if exc.status != 422:
                wait = retry_delay(movie.get("fill_attempts", 0) + 1)
        except OSError:
            message, outcome = "Tag couldn't read the folder. Check its permissions.", "failed"
            wait = retry_delay(movie.get("fill_attempts", 0) + 1)
        with self.lock:
            with contextlib.suppress(TagError):
                current = self.get(movie["id"])
                failed = bool(problems) or (message and not unavailable and not filled)
                current.update(filling=False, fill_checked=now, fill_next=time.time() + wait, fill_message=message, fill_misses=misses,
                               fill_requested=False, fill_outcome=outcome, fill_filled=filled[:50], fill_unavailable=unavailable[:50],
                               fill_attempts=(current.get("fill_attempts", 0) + 1) if failed and wait < self.FILL_RETRY else 0)
                with contextlib.suppress(OSError, TagError):
                    root = self.media_root(current)
                    current.update(fanart_state(safe_directory(root, root / current["folder"]), current.get("media_type", "movie")))
                self._save(current)
        if filled:
            LOG.info("Filled in %d item(s) for one title", len(filled))
            if not self.rescan_title(movie["id"]):  # recount what's missing in that folder only (1.13.2)
                self.rescan.set()
        return True

    def fill_now(self, media_type=None, ids=None, scope="all"):
        """Fill in missing items now (and fetch missing logos) for the given titles, or every title of the type.
        Works with automatic filling off: the titles are marked as asked for. Returns what was asked for, per title
        and per item, and records the request so its outcome can be looked at later (activity)."""
        if ids is not None:
            if not isinstance(ids, list) or len(ids) > 10000 or not all(isinstance(i, str) and re.fullmatch(r"[a-f0-9]{24}", i) for i in ids):
                raise TagError("Choose titles from the list.")
            ids = set(ids)
        affected, logos, waiting_match, busy, assets = [], 0, 0, 0, {}
        with self.lock:
            for movie in self._all():
                if not movie.get("active", True) or (media_type is not None and movie.get("media_type", "movie") != media_type):
                    continue
                if ids is not None and movie["id"] not in ids:
                    continue
                missing = missing_items(movie, self.art_off)
                if not missing:
                    continue
                took = False
                if self.fill_needed(movie):
                    movie.update(fill_next=0, fill_attempts=0, fill_requested=True, fill_outcome=None)
                    self._save(movie)
                    took = True
                    for item in missing:
                        if item["kind"] != "logo":
                            assets[item["kind"]] = assets.get(item["kind"], 0) + item["count"]
                if not movie.get("has_logo") and "logo" not in self.art_off:
                    if movie.get("status") == "needs_match":
                        waiting_match += 1
                        took = True
                    elif movie.get("status") in {"fetching", "queued", "waiting"}:
                        busy += 1
                        took = True
                    else:
                        self.queue(movie["id"])
                        logos += 1
                        assets["logo"] = assets.get("logo", 0) + 1
                        took = True
                if took:
                    affected.append(movie["id"])
            batch = None
            if affected:
                batch = {"id": uuid.uuid4().hex[:16], "created": time.time(), "media_type": media_type, "scope": scope if scope in {"all", "results", "title"} else "all",
                         "ids": affected, "assets": assets}
                self.db.execute("INSERT INTO batches(id,created,data) VALUES(?,?,?)", (batch["id"], batch["created"], json.dumps(batch)))
                self.db.execute("DELETE FROM batches WHERE id NOT IN (SELECT id FROM batches ORDER BY created DESC LIMIT 20)")
                self.db.commit()
        self.wake.set()
        return {"titles": len(affected), "logos": logos, "assets": assets, "waiting_for_match": waiting_match, "already_working": busy,
                "batch": batch["id"] if batch else None}

    # ----- Complete existing NFOs (1.10.0): add cast, ratings and other details a file lacks; never change what it has -----
    DETAILS_RECHECK = 7 * 24 * 3600

    def details_get(self, path):
        with self.lock:
            row = self.db.execute("SELECT data FROM details WHERE path=?", (str(path),)).fetchone()
        return json.loads(row[0]) if row else {}

    def details_put(self, path, data):
        with self.lock:
            self.db.execute("INSERT INTO details(path,data) VALUES(?,?) ON CONFLICT(path) DO UPDATE SET data=excluded.data", (str(path), json.dumps(data)))
            self.db.commit()

    def details_counts(self):
        with self.lock:
            rows = [json.loads(row[0]) for row in self.db.execute("SELECT data FROM details")]
            waiting = sum(1 for m in self._all() if m.get("active", True) and m.get("has_nfo") and not m.get("details_checked"))
        return {"files": sum(bool(row.get("added")) for row in rows), "titles_waiting": waiting}

    def details_open(self, root, folder, name, tag, now):
        """(text, file version, names to look for) of an NFO that lacks something and is due; None otherwise."""
        path = Path(root) / folder / name
        version = file_version(path)
        if not version:
            return None
        state = self.details_get(path)
        try:
            text = self.read_nfo_file(Path(root), folder, name)
            missing = nfo_missing(text, tag) if text is not None else None
        except TagError:
            return None  # a media report or damaged XML: left alone
        added = state.get("added", [])
        if missing and len(added) > 1 and set(added) <= set(missing) and not state.get("kept"):
            state = {}  # another program wrote the file anew: it gets its details again
            self.details_put(path, state)
        # Something Tag added once and someone took out again stays out.
        wanted = [n for n in missing or [] if n not in state.get("added", [])]
        if not set(wanted) - NFO_OPTIONAL and state:
            return None
        if not wanted or state.get("next", 0) > now:
            return None
        return text, version, wanted

    def details_write(self, movie, root, folder, name, tag, opened, details, label, now):
        """Add details to one opened NFO (its old version is kept in Earlier versions). True when the file was written."""
        text, version, wanted = opened
        path = Path(root) / folder / name
        state = self.details_get(path)
        result, added = complete_nfo(text, tag, details, skip=state.get("added", []))
        if added:
            data = result.encode("utf-8")
            if len(data) > MAX_NFO_BYTES:
                return False
            with self.lock:
                install_file(root, folder, name, self.data_dir, movie["id"], data, label, expected=version)
        tries = state.get("tries", 0) + 1
        left = [n for n in wanted if n not in added]
        self.details_put(path, {**state, "added": state.get("added", []) + added, "missing": left, "tries": tries,
                                "next": now + (self.DETAILS_RECHECK if tries < 5 else 30 * 24 * 3600)})
        return bool(added)

    def switch_rating(self, movie, root, folder, name, imdb_id, label):
        """Once per episode: IMDb's rating in place of the TMDB one Tag added. True when the file was written."""
        path = Path(root) / folder / name
        version = file_version(path)
        imdb, result = self.services.imdb_rating(imdb_id), None
        if version and imdb:
            try:
                text = self.read_nfo_file(Path(root), folder, name)
                result = replace_tmdb_rating(text, "episodedetails", imdb) if text is not None else None
            except TagError:
                pass  # no longer a file Tag can edit: left as it is
        if result:
            with self.lock:
                install_file(root, folder, name, self.data_dir, movie["id"], result.encode("utf-8"), label, expected=version)
        state = self.details_get(path)
        state.pop("switch", None)
        self.details_put(path, state)
        return bool(result)

    def movie_details(self, tmdb_id, trailer=True):
        data = self.services.tmdb_complete("/movie/" + str(int(tmdb_id)), "credits,release_dates,videos")
        crew, cast = (data.get("credits") or {}).get("crew"), (data.get("credits") or {}).get("cast")
        names = lambda items: [str(i["name"]) for i in items or [] if isinstance(i, dict) and i.get("name")]
        certification = next((r["certification"] for c in (data.get("release_dates") or {}).get("results") or [] if c.get("iso_3166_1") == "US"
                              for r in c.get("release_dates") or [] if r.get("certification")), "")
        managed = next((m for m in self.services.radarr_movies("movie") if number(m.get("tmdbId")) == int(tmdb_id)), {})
        collection = data.get("belongs_to_collection") or {}
        return {"originaltitle": data.get("original_title"), "year": str(data.get("release_date") or "")[:4], "premiered": data.get("release_date"),
                "tagline": data.get("tagline"), "plot": data.get("overview"), "runtime": str(data.get("runtime") or ""), "mpaa": certification,
                "genre[]": names(data.get("genres")), "studio[]": names(data.get("production_companies"))[:3], "country[]": names(data.get("production_countries")),
                "director[]": crew_names(crew, lambda c: c.get("job") == "Director"), "credits[]": crew_names(crew, lambda c: c.get("department") == "Writing", 6),
                "uniqueid:tmdb": str(data.get("id") or ""), "uniqueid:imdb": data.get("imdb_id") or "",
                "rating": manager_rating(managed.get("ratings")) or tmdb_rating(data), "actor": tmdb_people(cast, 30),
                "set": {"name": collection["name"], "id": collection.get("id")} if collection.get("name") else None,
                "status": data.get("status"), "trailer": self.services.trailer("movie", tmdb_id, data) if trailer else ""}

    def show_details(self, tmdb_id, tvdb_id, trailer=True):
        data = self.services.tmdb_complete("/tv/" + str(int(tmdb_id)), "aggregate_credits,content_ratings,external_ids,videos")
        names = lambda items: [str(i["name"]) for i in items or [] if isinstance(i, dict) and i.get("name")]
        managed = next((m for m in self.services.radarr_movies("tv") if number(m.get("tvdbId")) == number(tvdb_id, -1)), {})
        ended = data.get("status") in {"Ended", "Canceled"}
        return {"originaltitle": data.get("original_name"), "year": str(data.get("first_air_date") or "")[:4], "premiered": data.get("first_air_date"), "plot": data.get("overview"),
                "mpaa": next((r.get("rating") for r in (data.get("content_ratings") or {}).get("results") or [] if r.get("iso_3166_1") == "US" and r.get("rating")), ""),
                "status": {"Returning Series": "Continuing", "Canceled": "Ended"}.get(data.get("status"), data.get("status")), "enddate": data.get("last_air_date") if ended else "",
                "genre[]": names(data.get("genres")), "studio[]": names(data.get("networks"))[:1],
                "uniqueid:tvdb": str(tvdb_id or ""), "uniqueid:tmdb": str(data.get("id") or ""), "uniqueid:imdb": (data.get("external_ids") or {}).get("imdb_id") or "",
                "rating": manager_rating(managed.get("ratings")) or tmdb_rating(data), "actor": tmdb_people((data.get("aggregate_credits") or {}).get("cast"), 30),
                "trailer": self.services.trailer("tv", tmdb_id, data, tvdb_id) if trailer else ""}

    @staticmethod
    def episode_details(data, regulars):
        crew = data.get("crew")
        return {"aired": data.get("air_date"), "plot": data.get("overview"), "runtime": str(data.get("runtime") or ""),
                "director[]": crew_names(crew, lambda c: c.get("job") == "Director"), "credits[]": crew_names(crew, lambda c: c.get("department") == "Writing", 6),
                "uniqueid:tmdb": str(data.get("id") or ""), "rating": tmdb_rating(data), "actor": tmdb_people(list(regulars or []) + list(data.get("guest_stars") or []), 30)}

    def details_title(self, movie, now):
        """Complete one title's NFOs. Returns the number of files written."""
        identity, _ = self.resolve(movie)
        root, show = self.show_dir(movie)
        movie_id, tv, written = movie["id"], movie.get("media_type") == "tv", 0
        if not tv:
            loaded = None
            for name in self.nfo_target(movie, "title")[4]:
                opened = self.details_open(root, movie["folder"], name, "movie", now)
                if not opened:
                    continue
                own = nfo_fields(opened[0], "movie")
                if movie.get("override") and own["uniqueid:tmdb"] and own["uniqueid:tmdb"] != str(identity):
                    continue  # the file is about another title than the one chosen in Tag
                tmdb_id = number(own["uniqueid:tmdb"]) or self.services.tmdb_id(identity, "movie", None if movie.get("override") else movie.get("tmdb_id"))
                trailer = "trailer" in opened[2]
                if loaded is None or loaded[0] != tmdb_id or (trailer and not loaded[2]):
                    loaded = (tmdb_id, self.movie_details(tmdb_id, trailer), trailer)
                written += self.details_write(movie, root, movie["folder"], name, "movie", opened, loaded[1], self.nfo_label("title"), now)
            return written
        text = self.read_nfo_file(root, movie["folder"], "tvshow.nfo")
        try:
            own = nfo_fields(text, "tvshow") if text else {}
        except TagError:
            own = {}
        if own.get("uniqueid:tvdb") and own["uniqueid:tvdb"] != str(identity):
            return 0
        tmdb_id = number(own.get("uniqueid:tmdb")) or self.services.tmdb_id(identity, "tv")
        opened = self.details_open(root, movie["folder"], "tvshow.nfo", "tvshow", now)
        if opened:
            written += self.details_write(movie, root, movie["folder"], "tvshow.nfo", "tvshow", opened, self.show_details(tmdb_id, identity, "trailer" in opened[2]), self.nfo_label("title"), now)
        folders = self.season_dirs(show)
        numbers = set(folders) | {episode_numbers(p.name)[0] for p in show.iterdir()
                                  if p.suffix.lower() in VIDEO_EXTENSIONS and episode_numbers(p.name)[0] is not None}
        for season in sorted(numbers, key=lambda n: (n == 0, n)):
            data = None
            for video in self.season_videos(show, folders, season):
                if self.stop_event.is_set():
                    return written
                folder, name = str(video.parent.relative_to(root)), video.stem + ".nfo"
                opened = self.details_open(root, folder, name, "episodedetails", now)
                switch = bool(self.details_get(root / folder / name).get("switch")) and self.services.imdb_ready()
                if not opened and not switch:
                    continue
                try:
                    own = nfo_fields(opened[0] if opened else self.read_nfo_file(root, folder, name) or "", "episodedetails")
                except TagError:
                    continue
                at = (number(own["season"], -1), number(own["episode"], -1))
                if at[0] != season or at[1] < 0:
                    at = episode_numbers(video.name)
                if at[0] != season:
                    continue
                if data is None:
                    try:
                        data = self.services.tmdb_complete("/tv/" + str(int(tmdb_id)) + "/season/" + str(int(season)), "credits")
                    except TagError as exc:
                        if exc.status != 404:
                            raise
                        data = {}
                found = match_episode(data.get("episodes"), at, own["title"], own["aired"])
                label = self.nfo_label("episode", episode=str(video.relative_to(show)))
                if switch:
                    try:
                        written += self.switch_rating(movie, root, folder, name, self.services.imdb_episode(tmdb_id, identity, found, at, own["title"], own["aired"]), label)
                    except TagError as exc:
                        if exc.status != 409:
                            raise
                    opened = self.details_open(root, folder, name, "episodedetails", now)  # the file may be a new one now
                    if not opened:
                        continue
                details = self.episode_details(found, (data.get("credits") or {}).get("cast")) if found else {}
                if "rating" in opened[2]:  # IMDb's first, as for movies and shows; TMDB's when IMDb has none
                    if self.services.imdb_ready():
                        imdb_id = self.services.imdb_episode(tmdb_id, identity, found, at, own["title"], own["aired"])
                        details["rating"] = self.services.imdb_rating(imdb_id) + (details.get("rating") or [])
                    elif not self.details_get(root / folder / name).get("tries"):
                        details["rating"] = []  # IMDb can't be reached: TMDB's is used only if that is still so next time
                try:
                    written += self.details_write(movie, root, folder, name, "episodedetails", opened, details, label, now)
                except TagError as exc:
                    if exc.status != 409:  # the file changed meanwhile: looked at again next time
                        raise
        return written

    def details_one(self, now=None):
        """The worker's last job: complete the NFOs of one title that is due."""
        now = time.time() if now is None else now
        if not self.automatic or not self.details_on or not getattr(self.services, "tmdb_key", ""):
            return False
        with self.lock:
            due = [m for m in self._all() if m.get("active", True) and m.get("has_nfo") and now - m.get("stable_since", 0) >= self.settle
                   and m.get("details_retry", 0) <= now and (m.get("details_seen") != m["fingerprint"] or m.get("details_next", 0) <= now)]
        if not due:
            return False
        movie = min(due, key=lambda m: (bool(m.get("details_checked")), -(m.get("added") or 0)))
        written, problem, wait = 0, "", 0
        try:
            written = self.details_title(movie, now)
        except TagError as exc:
            # No match or not at TMDB: nothing to add until something changes. Anything else is tried again soon.
            if exc.status not in {404, 422}:
                problem, wait = str(exc), retry_delay(movie.get("details_attempts", 0) + 1, exc)
        except OSError:
            problem, wait = "Tag couldn't read or write in the folder.", retry_delay(movie.get("details_attempts", 0) + 1)
        if self.stop_event.is_set():
            return False
        with self.lock:
            with contextlib.suppress(TagError):
                current = self.get(movie["id"])
                if problem:
                    current.update(details_retry=now + wait, details_attempts=current.get("details_attempts", 0) + 1)
                else:
                    current.update(details_seen=movie["fingerprint"], details_next=now + self.DETAILS_RECHECK + 60, details_checked=now, details_retry=0, details_attempts=0)
                self._save(current)
        if written:
            LOG.info("Completed %d NFO(s) for one title", written)
        elif problem:
            LOG.info("Completing NFOs will be tried again later")
        return True

    # ----- TV intros (1.8.0): one .edl per episode, from the intro databases or by listening -----
    def intro_get(self, path):
        with self.lock:
            row = self.db.execute("SELECT data FROM intros WHERE path=?", (str(path),)).fetchone()
        return json.loads(row[0]) if row else None

    def intro_put(self, path, data):
        with self.lock:
            self.db.execute("INSERT INTO intros(path,data) VALUES(?,?) ON CONFLICT(path) DO UPDATE SET data=excluded.data", (str(path), json.dumps(data)))
            self.db.commit()

    def intro_counts(self):
        counts = {"marked": 0, "databases": 0, "listening": 0, "none": 0, "waiting": 0,
                  "credits_marked": 0, "credits_databases": 0, "credits_listening": 0, "credits_none": 0}
        with self.lock:
            rows = self.db.execute("SELECT data FROM intros").fetchall()
        for (raw,) in rows:
            data = json.loads(raw)
            state = data.get("state")
            if state == "marked":
                counts["marked"] += 1
                counts["listening" if data.get("source") == "listening" else "databases"] += 1
            elif state == "none":
                counts["none"] += 1
            else:
                counts["waiting"] += 1
            credits = data.get("credits") or {}
            if credits.get("state") == "marked":
                counts["credits_marked"] += 1
                counts["credits_listening" if credits.get("source") == "listening" else "credits_databases"] += 1
            elif credits.get("state") == "none":
                counts["credits_none"] += 1
        counts["activity"] = self.intro_activity
        return counts

    @staticmethod
    def video_version(video):
        info = video.stat()
        return [info.st_size, info.st_mtime_ns]

    @staticmethod
    def edl_is_ours(path, state):
        """True when the .edl beside an episode is exactly what Tag wrote (1.8 wrote only the intro line)."""
        try:
            if path.is_symlink() or path.stat().st_size > 65536:
                return False
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False
        if not state:
            return False
        if state.get("written") is not None:
            return text == state["written"]
        return state.get("state") == "marked" and text == "%.2f\t%.2f\t3\n" % (state["start"], state["end"])

    def intro_work(self, video, now):
        """What an episode still needs: {"intro": bool, "credits": bool}, or None when nothing is due."""
        state = self.intro_get(video)
        try:
            version = self.video_version(video)
        except OSError:
            return None
        edl = video.with_suffix(".edl")
        exists = file_version(edl) is not None
        fresh = not state or state.get("version") != version
        if exists and (fresh or not self.edl_is_ours(edl, state)):
            return None  # someone else's .edl (or one for an older copy of the video): never replaced
        if fresh:
            return {"intro": True, "credits": True}
        if not exists and (state.get("state") == "marked" or (state.get("credits") or {}).get("state") == "marked"):
            return None  # Tag's .edl was deleted: someone removed it on purpose
        credits = state.get("credits") or {}
        need = {"intro": state.get("state") != "marked" and state.get("next", 0) <= now,
                "credits": credits.get("state") != "marked" and credits.get("next", 0) <= now}
        return need if any(need.values()) else None

    def intro_due(self, video, now):
        return self.intro_work(video, now) is not None

    def write_edl(self, show, video, state):
        """Create the episode's .edl, or rewrite Tag's own one with what is now known. Returns the text written."""
        text = edl_text(state)
        if not text:
            return state.get("written")
        root = self.media_root(show)
        folder = str(video.parent.relative_to(root))
        path = video.with_suffix(".edl")
        version = file_version(path)
        if version is None:
            if install_file(root, folder, path.name, self.data_dir, show["id"], text.encode(), "intro", create_only=True):
                return text
            return None
        if self.edl_is_ours(path, state) and path.read_text(encoding="utf-8", errors="replace") != text:
            install_file(root, folder, path.name, self.data_dir, show["id"], text.encode(), "intro", expected=version)
            return text
        return state.get("written")

    def intro_print(self, video, tail=False, duration=None):
        """An episode's fingerprint (its start, or with tail its end), kept in data/intro-prints until the video
        changes. Tail prints remember where they start: (values, offset)."""
        folder = self.data_dir / "intro-prints"
        folder.mkdir(exist_ok=True)
        version = self.video_version(video)
        key = hashlib.sha1((str(video) + "|" + str(version) + ("|tail" if tail else "")).encode()).hexdigest()
        cached = folder / (key + ".u32")
        if cached.is_file():
            raw = cached.read_bytes()
            if tail:
                if len(raw) < 8:
                    return None, 0.0
                offset = struct.unpack("<d", raw[:8])[0]
                body = raw[8:]
                return (list(struct.unpack("<%dI" % (len(body) // 4), body)) if body else None), offset
            return list(struct.unpack("<%dI" % (len(raw) // 4), raw)) if raw else None
        if tail:
            values, offset = tail_print(video, duration, self.data_dir, self.stop_event)
            data = struct.pack("<d", offset) + (struct.pack("<%dI" % len(values), *values) if values else b"")
        else:
            values = episode_print(video, self.data_dir, self.stop_event)
            data = struct.pack("<%dI" % len(values), *values) if values else b""
        temporary = folder / (key + "." + uuid.uuid4().hex + ".tmp")
        temporary.write_bytes(data)
        os.replace(temporary, cached)
        return (values, offset) if tail else values

    def intro_season(self, show, season, videos, work, now):
        """Find the intro and the credits of each due episode of one season: by listening first (it measures this
        very file), then from the intro databases (their times can come from a different release of the episode).
        work: {video: {"intro": bool, "credits": bool}}. Returns False when Tag is stopping or a database asked
        it to slow down, so the pass ends and resumes later."""
        tvdb, imdb = show.get("tvdb_id"), show.get("imdb_id")
        can_listen = season != 0 and len(videos) >= 2 and listening_available()
        can_listen_end = can_listen and credits_listening_available()
        order = {video: index for index, video in enumerate(videos)}
        title = show.get("title", "a show") + " season " + str(season)
        def partners_of(video):
            index = order[video]
            return sorted((v for v in videos if v != video), key=lambda v: (abs(order[v] - index), order[v]))[:3]
        durations = {}
        def duration_of(video):
            if video not in durations:
                saved = self.intro_get(video) or {}
                durations[video] = saved.get("duration") if saved.get("version") == self.video_version(video) else None
                if not durations[video] and credits_listening_available():
                    durations[video] = video_duration(video, self.data_dir, self.stop_event)
            return durations[video]
        for video, need in work.items():
            if self.stop_event.is_set() or not self.intros_on:
                return False
            old = self.intro_get(video) or {}
            try:
                version = self.video_version(video)
            except OSError:
                continue
            if old.get("version") != version:
                old = {}
            info = {}
            with contextlib.suppress(OSError, TagError):
                info = nfo_summary(video.with_suffix(".nfo"))
            numbers = episode_numbers(video.name)
            state = {**old, "version": version, "season": info.get("season", numbers[0]), "episode": info.get("episode", numbers[1]), "checked": now}
            state.setdefault("credits", {})
            music = None
            try:
                if need.get("credits"):
                    state["duration"] = duration_of(video)
                if need.get("intro") and can_listen:
                    self.intro_activity = "Listening to the start of " + title + "."
                    target = self.intro_print(video)
                    prints = [p for p in (self.intro_print(v) for v in partners_of(video)) if p] if target else []
                    found = intro_from_prints(target, prints) if target and prints else None
                    if found:
                        state.update(state="marked", source="listening", start=found[0], end=found[1])
                        state.pop("next", None)
                        need = {**need, "intro": False}
                if need.get("credits") and can_listen_end and state.get("duration"):
                    self.intro_activity = "Listening to the end of " + title + "."
                    target, offset = self.intro_print(video, tail=True, duration=state["duration"])
                    prints = []
                    if target:
                        for other in partners_of(video):
                            values, _ = self.intro_print(other, tail=True, duration=duration_of(other)) if duration_of(other) else (None, 0)
                            if values:
                                prints.append(values)
                    found = credits_from_prints(target, prints) if target and prints else None
                    start = sane_credits(offset + found[0], state["duration"]) if found else None
                    if start is not None:
                        state["credits"] = {"state": "marked", "source": "listening", "start": start}
                        need = {**need, "credits": False}
                        music = (start, offset + found[1])  # the closing music may start over the last scene
            except TagError:
                return False  # Tag is stopping
            except OSError as exc:
                LOG.warning("Couldn't listen to an episode: %s", exc)
            # One database lookup for what listening didn't find, and for where the credits roll inside the closing
            # music (the music may start over the last scene; a database time inside it, in this file, is the roll).
            want_intro, want_credits = bool(need.get("intro")), bool(need.get("credits") or music)
            if (want_intro or want_credits) and state["season"] is not None and state["episode"] is not None and (tvdb or imdb):
                self.intro_activity = "Looking up " + title + "."
                try:
                    found = self.services.intro_lookup(tvdb, imdb, state["season"], state["episode"], want_intro=want_intro, want_credits=want_credits)
                except TagError as exc:
                    if exc.status == 429:
                        self.intro_activity = "The intro databases asked Tag to slow down; it carries on later."
                        self.stop_event.wait(300 if exc.retry_after is None else exc.retry_after)
                        return False
                    found = None
                    state.update(message=str(exc))
                found = found or {}
                if want_intro:
                    if found.get("intro"):
                        state.update(state="marked", source=found["intro"]["source"], start=found["intro"]["start"], end=found["intro"]["end"])
                        state.pop("next", None)
                        need = {**need, "intro": False}
                    elif found.get("intro_none"):
                        state.update(state="none", source=found["intro_none"], next=now + INTRO_NONE_RECHECK)
                        need = {**need, "intro": False}
                rolls = found.get("credits")
                if music and rolls and music[0] < rolls["start"] < music[1] - 5:
                    state["credits"] = {"state": "marked", "source": "listening", "start": round(rolls["start"], 2), "refined": rolls["source"]}
                elif need.get("credits") and rolls:
                    start = sane_credits(rolls["start"], state.get("duration"))
                    if start is not None:
                        state["credits"] = {"state": "marked", "source": rolls["source"], "start": start}
                        need = {**need, "credits": False}
            if need.get("intro"):
                state.update(state="none", source=None, next=now + INTRO_RECHECK)
            if need.get("credits"):
                state["credits"] = {"state": "none", "source": None, "next": now + INTRO_RECHECK}
            with contextlib.suppress(OSError, TagError):
                state["written"] = self.write_edl(show, video, state)
            self.intro_put(video, state)
        return True

    def intro_seasons(self, now):
        """[(show, season, videos, due)] for every watched TV season with an episode due, shows in alphabetical order.
        settings.json "intro_first" (a list of show folder names, no Settings control) puts those shows first, in that order."""
        work = []
        with self.lock:
            shows = [m for m in self._all() if m.get("active", True) and m.get("media_type") == "tv" and now - m.get("stable_since", 0) >= self.settle]
        first = self.settings.get("intro_first") if isinstance(self.settings.get("intro_first"), list) else []
        first = [str(name).casefold() for name in first]
        def position(show):
            names = {str(show.get("folder", "")).casefold(), str(show.get("title", "")).casefold()}
            ranks = [first.index(name) for name in names if name in first]
            return (min(ranks) if ranks else len(first), str(show.get("title") or show.get("folder") or "").casefold())
        for show in sorted(shows, key=position):
            try:
                _, folder = self.show_dir(show)
                folders = self.season_dirs(folder)
                numbers = set(folders) | {episode_numbers(p.name)[0] for p in folder.iterdir()
                                          if p.suffix.lower() in VIDEO_EXTENSIONS and episode_numbers(p.name)[0] is not None}
                for season in sorted(numbers):
                    videos = self.season_videos(folder, folders, season)
                    due = {v: need for v, need in ((v, self.intro_work(v, now)) for v in videos) if need}
                    if due:
                        work.append((show, season, videos, due))
            except (OSError, TagError):
                continue
        return work

    def intro_pass(self, now=None):
        """One look through every TV season. Returns how many seasons had work."""
        now = time.time() if now is None else now
        work = self.intro_seasons(now) if self.intros_on else []
        for show, season, videos, due in work:
            if self.stop_event.is_set() or not self.intros_on:
                break
            if not self.intro_season(show, season, videos, due, now):
                break
        self.intro_activity = ""
        return len(work)

    WORKER_IDLE = 60  # 1.13.2: was a look every second, which decoded the whole library five times a second

    def start(self):
        def scanner():
            while not self.stop_event.is_set():
                self.scan()
                self.rescan.wait(self.interval)  # Settings changes wake it at once
                self.rescan.clear()
        def worker():
            while not self.stop_event.is_set():
                self.wake.clear()  # cleared before looking, so work that arrives while it looks wakes the wait below at once
                try:
                    if self.process_one():
                        self.stop_event.wait(0.5)
                        continue
                    if self.fill_one():
                        self.stop_event.wait(0.5)
                        continue
                    if self.warm_thumbnail():
                        self.stop_event.wait(0.2)
                        continue
                    if self.details_one():
                        self.stop_event.wait(0.5)
                        continue
                except Exception:
                    LOG.exception("Unexpected worker error")
                # 1.13.2: nothing to do, so rest. Every change to a title, every scan and every request wakes it;
                # waits that only run out (retries, a folder settling) are looked at within WORKER_IDLE seconds.
                self.wake.wait(self.WORKER_IDLE)
        def intros():
            self.stop_event.wait(30)  # let the first scan finish
            while not self.stop_event.is_set():
                try:
                    self.intro_pass()
                except Exception:
                    LOG.exception("Unexpected intro error")
                self.intro_wake.wait(3600)  # new episodes arrive with the scan; Settings changes wake it
                self.intro_wake.clear()
        for name, target in (("tag-scanner", scanner), ("tag-worker", worker), ("tag-intros", intros)):
            thread = threading.Thread(target=target, name=name, daemon=True)
            thread.start()
            self.threads.append(thread)

    def close(self):
        self.stop_event.set()
        self.wake.set()
        self.rescan.set()
        self.intro_wake.set()
        for thread in self.threads:
            thread.join(timeout=65)
        with self.lock:
            self.db.close()


def handler_for(app, static_dir=None):
    static_dir = Path(static_dir or Path(__file__).parent / "static")
    # Addresses (192.168.x.x, ::1…) and localhost always work. Host names must be listed in TAG_ALLOWED_HOSTS,
    # which keeps web pages elsewhere from reaching Tag through DNS rebinding.
    allowed_hosts = {host.strip().lower() for host in os.environ.get("TAG_ALLOWED_HOSTS", "").split(",") if host.strip()} | {"localhost"}
    def host_allowed(host):
        host = (host or "").lower()
        if host in allowed_hosts:
            return True
        with contextlib.suppress(ValueError):
            ipaddress.ip_address(host)
            return True
        return False
    class Handler(http.server.BaseHTTPRequestHandler):
        server_version = "Tag/" + VERSION
        def log_message(self, fmt, *args):
            # Never log paths, query strings, request headers, keys, or movie names.
            LOG.info("HTTP %s", getattr(self, "response_status", "request"))
        def check_request(self, mutate=False):
            host = urllib.parse.urlsplit("//" + self.headers.get("Host", "")).hostname
            if not host or not host_allowed(host):
                raise TagError("This hostname is not allowed.", 403)
            if mutate:
                if self.headers.get("X-Tag-Request") != "1":
                    raise TagError("Missing request protection header.", 403)
                origin = self.headers.get("Origin")
                if origin:
                    parsed = urllib.parse.urlsplit(origin)
                    if parsed.scheme not in {"http", "https"} or parsed.netloc.lower() != self.headers.get("Host", "").lower():
                        raise TagError("Cross-origin requests are not allowed.", 403)
        def respond(self, status_code, body, content_type="application/json; charset=utf-8", cache=False, revalidate=False):
            if not isinstance(body, bytes):
                body = json.dumps(body).encode()
            etag = None
            if revalidate and status_code == 200:
                # 1.13.0: the library page the browser asks for every few seconds is sent again only when it changed.
                etag = '"' + hashlib.sha256(body).hexdigest()[:32] + '"'
                if etag in [tag.strip() for tag in self.headers.get("If-None-Match", "").split(",")]:
                    status_code, body = 304, b""
            self.response_status = status_code
            self.send_response(status_code)
            if status_code != 304:
                self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            if etag:
                self.send_header("ETag", etag)
            # Fanart URLs carry the file version, so the browser may keep them.
            self.send_header("Cache-Control", "private, max-age=86400" if cache else "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' https://assets.fanart.tv https://image.tmdb.org https://artworks.thetvdb.com data: blob:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
            self.end_headers()
            if self.command != "HEAD":
                with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                    self.wfile.write(body)
        def query(self):
            return {key: values[0] for key, values in urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).items()}
        def read_body(self, limit):
            if self.headers.get("Transfer-Encoding"):
                raise TagError("Chunked requests are not supported.")
            size = number(self.headers.get("Content-Length"), 0)
            if size < 0 or size > limit:
                raise TagError("Request is too large.", 413)
            data = bytearray()
            while len(data) < size:
                block = self.rfile.read(min(1024 * 1024, size - len(data)))
                if not block:
                    raise TagError("The upload was interrupted.")
                data.extend(block)
            return bytes(data)
        def read_json(self, limit=8192):
            try:
                body = json.loads(self.read_body(limit) or b"{}")
            except (ValueError, UnicodeDecodeError):
                raise TagError("Request JSON is invalid.")
            if not isinstance(body, dict):
                raise TagError("Request must be a JSON object.")
            return body
        def dispatch(self, mutate=False):
            self.check_request(mutate)
            path = urllib.parse.urlsplit(self.path).path
            q = self.query()
            match = re.fullmatch(r"/api/movies/([a-f0-9]{24})/(logo|candidates|matches|fetch|match|fanart|fanart-thumb|fanart-options|fanart-upload|art|art-thumb|art-options|art-upload|seasons|episodes|nfo|nfo-lookup|nfo-preview|backups|backup|restore)", path)
            where = lambda source: (source.get("season"), source.get("episode"))
            if mutate and match and match[2] in {"fanart-upload", "art-upload"}:
                if self.headers.get("Content-Type", "").split(";")[0].strip().lower() != "image/jpeg":
                    raise TagError("Upload a JPEG image.", 415)
                if number(self.headers.get("Content-Length"), -1) > MAX_FANART_BYTES:
                    raise TagError("The image must be smaller than 40 MB.", 413)
                data = self.read_body(MAX_FANART_BYTES)
                if not data:
                    raise TagError("The image must be smaller than 40 MB.", 413)
                if match[2] == "fanart-upload":
                    return self.respond(200, {"ok": True, **app.save_fanart(match[1], data)})
                return self.respond(200, {"ok": True, **app.save_art(match[1], q.get("kind", ""), data, *where(q))})
            if mutate:
                if path == "/api/settings":
                    return self.respond(200, app.save_settings(self.read_json(65536)))
                if match and match[2] in {"nfo", "nfo-preview"}:
                    body = self.read_json(MAX_NFO_BYTES + 65536)
                    action = app.save_nfo if match[2] == "nfo" else app.nfo_preview
                    return self.respond(200, action(match[1], body.get("level", "title"), body, body.get("season"), body.get("episode"), body.get("file")))
                body = self.read_json(65536)
                if path == "/api/kept/delete":
                    return self.respond(200, app.kept_delete(body.get("confirm")))
                if path == "/api/cleanup":
                    return self.respond(202, {"job": app.cleanup_start(body.get("kinds"))})
                if path == "/api/settings/check":
                    return self.respond(200, {"keys": app.check_keys(body.get("keys"))})
                if path == "/api/scan":
                    app.scan()
                    return self.respond(200, {"ok": True, "libraries": app.scan_results})
                if path == "/api/fetch-missing":
                    media_type = body.get("media_type")
                    if media_type not in {None, "movie", "tv"}:
                        raise TagError("Unknown media type.")
                    return self.respond(202, {"queued": app.fetch_missing(media_type)})
                if path == "/api/fill-missing":
                    media_type = body.get("media_type")
                    if media_type not in {None, "movie", "tv"}:
                        raise TagError("Unknown media type.")
                    return self.respond(202, app.fill_now(media_type, body.get("ids"), body.get("scope", "all")))
                if match and match[2] == "restore":
                    return self.respond(200, app.restore(match[1], str(body.get("kind", "")), body.get("name"), *where(body), body.get("level")))
                if match and match[2] == "fetch":
                    if not isinstance(body.get("replace", False), bool):
                        raise TagError("Replace must be true or false.")
                    app.queue(match[1], body.get("replace", False), body.get("candidate_id"))
                    return self.respond(202, {"ok": True})
                if match and match[2] == "fanart":
                    return self.respond(200, {"ok": True, **app.use_fanart(match[1], body.get("candidate_id", ""))})
                if match and match[2] == "art":
                    return self.respond(200, {"ok": True, **app.use_art(match[1], str(body.get("kind", "")), body.get("candidate_id", ""), *where(body), body.get("identity"))})
                if match and match[2] == "match":
                    movie = app.get(match[1])
                    app.match(match[1], body.get("tvdb_id" if movie.get("media_type") == "tv" else "tmdb_id", ""))
                    return self.respond(202, {"ok": True})
                raise TagError("Route not found.", 404)
            if path == "/healthz":
                return self.respond(200, {"ok": True, "version": VERSION})
            if path == "/api/library":
                if "media" not in q:
                    return self.respond(200, app.library())
                include = [i for i in q.get("include", "").split(",") if re.fullmatch(r"[a-f0-9]{24}", i)][:20]
                return self.respond(200, app.library(q["media"], q.get("q", ""), q.get("filter", "all"), q.get("sort", "title"),
                                                     q.get("offset", 0), q.get("limit"), include), revalidate=True)
            if path == "/api/settings":
                return self.respond(200, app.public_settings())
            if path == "/api/cleanup":
                return self.respond(200, {"job": app.cleanup_state, "kept": app.kept_size(), **({} if q.get("counts") == "0" else {"kinds": app.cleanup_counts()})})
            if path == "/api/folders":
                return self.respond(200, app.folders(q.get("path")))
            if match:
                movie = app.get(match[1])
                if match[2] == "candidates":
                    return self.respond(200, {"candidates": app.candidates(match[1]), "title": movie["title"]})
                if match[2] == "matches":
                    return self.respond(200, {"matches": app.services.matches(movie)})
                if match[2] == "fanart-options":
                    return self.respond(200, {**app.fanart_options(match[1], q.get("refresh") == "1"), "title": movie["title"], "current": app.fanart_size(movie) if movie.get("has_fanart") else None})
                if match[2] == "fanart":
                    return self.respond(200, app.read_fanart(movie), "image/jpeg", cache=True)
                if match[2] == "fanart-thumb":
                    return self.respond(200, app.fanart_thumb(movie), "image/jpeg", cache=True)
                if match[2] == "art":
                    return self.respond(200, app.read_art(movie, q.get("kind", ""), *where(q)), "image/jpeg", cache=True)
                if match[2] == "art-thumb":
                    return self.respond(200, app.art_thumb(movie, q.get("kind", ""), *where(q)), "image/jpeg", cache=True)
                if match[2] == "art-options":
                    kind = q.get("kind", "")
                    result = app.art_options(match[1], kind, *where(q), refresh=q.get("refresh") == "1")
                    return self.respond(200, {**result, "title": movie["title"], "current": app.art_size(movie, kind, *where(q)), "file": app.art_target(movie, kind, *where(q))[2]})
                if match[2] == "seasons":
                    return self.respond(200, app.seasons(match[1]))
                if match[2] == "episodes":
                    return self.respond(200, app.episodes(match[1], q.get("season", "")))
                if match[2] == "nfo":
                    return self.respond(200, app.nfo(match[1], q.get("level", "title"), *where(q), q.get("file")))
                if match[2] == "backups":
                    return self.respond(200, app.backups(match[1], q.get("kind", ""), *where(q), q.get("level")))
                if match[2] == "backup":
                    kind = q.get("kind", "")
                    data = app.read_backup(match[1], kind, q.get("name"), *where(q), q.get("level"))
                    content_type = "image/png" if kind == "logo" else "text/plain; charset=utf-8" if kind == "nfo" else "image/jpeg"
                    return self.respond(200, data, content_type, cache=True)
                if match[2] == "nfo-lookup":
                    return self.respond(200, app.nfo_lookup(match[1], q.get("level", "title"), *where(q)))
                if match[2] == "logo":
                    media_root = app.media_root(movie)
                    directory = safe_directory(media_root, media_root / movie["folder"])
                    directory_fd = open_movie_directory(media_root, directory)
                    try:
                        fd = os.open("clearlogo.png", os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory_fd)
                        with os.fdopen(fd, "rb") as source:
                            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                                raise TagError("Logo is unavailable.", 404)
                            data = source.read(MAX_IMAGE_BYTES+1)
                        if len(data) > MAX_IMAGE_BYTES:
                            raise TagError("Logo is too large to preview.", 413)
                    finally:
                        os.close(directory_fd)
                    return self.respond(200, data, "image/png", cache="v" in q)  # the list's URL carries the logo's version
            relative = "index.html" if path == "/" else path.removeprefix("/static/") if path.startswith("/static/") else path.lstrip("/")
            if not re.fullmatch(r"[a-zA-Z0-9_./-]+", relative) or ".." in relative.split("/") or Path(relative).suffix not in {".html", ".js", ".css", ".svg", ".png", ".ico", ".webmanifest"}:
                raise TagError("Route not found.", 404)
            target = static_dir / relative
            if target.is_symlink() or not target.is_file() or not target.resolve().is_relative_to(static_dir.resolve()):
                raise TagError("Route not found.", 404)
            return self.respond(200, target.read_bytes(), mimetypes.guess_type(target)[0] or "application/octet-stream")
        def do_GET(self):
            try:
                self.dispatch()
            except TagError as exc:
                self.respond(exc.status, {"error": str(exc), **exc.extra})
            except (OSError, ValueError):
                self.respond(404, {"error": "The requested file is unavailable."})
        def do_HEAD(self):
            self.do_GET()
        def do_POST(self):
            try:
                self.dispatch(True)
            except TagError as exc:
                self.respond(exc.status, {"error": str(exc), **exc.extra})
            except (OSError, ValueError):
                self.respond(503, {"error": "The operation could not be completed."})
    return Handler


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    app = App()
    server = http.server.ThreadingHTTPServer((os.environ.get("TAG_HOST", "0.0.0.0"), number(os.environ.get("TAG_PORT"), 8787)), handler_for(app))
    server.daemon_threads = True
    def shutdown(signum, frame):
        app.stop_event.set()
        threading.Thread(target=server.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    app.start()
    LOG.info("Tag %s is listening on port %s", VERSION, server.server_port)
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        server.server_close()
        app.close()


if __name__ == "__main__":
    main()
