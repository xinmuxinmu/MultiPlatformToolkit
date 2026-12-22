"""Anonymous public-share metadata, independent of native sessions and playback.

Only a fixed official share-page GET is made. Inline bootstrap data is parsed as
strict JSON; scripts are never evaluated. A public duration is metadata, not
evidence of playback permission, listening progress, or task completion.
"""
from __future__ import annotations

from html.parser import HTMLParser
import json
import math
import re

import httpx

from . import qishui

ENDPOINT = "https://music.douyin.com/qishui/share/track"
MAX_HTML_BYTES = 2 * 1024 * 1024
MAX_JSON_DEPTH = 64
MAX_JSON_NODES = 50000
USER_AGENT = "MultiPlatformToolkit-PublicMetadata/1.0 (anonymous HTTP reader)"
_HEAD = re.compile(
    r"\A[\s\ufeff]*(?:(?:var|let|const)\s+)?(?:window\.)?"
    r"_ROUTER_DATA\s*=(?!=|>)\s*")
_IDENTIFIER = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_UNSAFE_NAME = re.compile(
    r"(?:[a-z][a-z0-9+.-]{1,20}://|www\.|"
    r"\b(?:cookie|authorization|sessionid|x-tt-token|signature|encrypt_key)\s*[:=])",
    re.IGNORECASE)
_SCRIPT_TYPES = {"", "module", "text/javascript", "application/javascript",
                 "text/ecmascript", "application/ecmascript"}


def _result():
    return {"tracks": [], "tracks_available": False, "attempts": [],
            "catalogue_complete": False, "source": "official_public_share"}


def _secrets(values):
    if isinstance(values, str):
        return (values,) if values else ()
    if not isinstance(values, (tuple, list, set, frozenset)):
        return ()
    return tuple(value for value in values if isinstance(value, str) and value)


class _InlineScripts(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.scripts = []
        self._parts = None
        self._in_script = False

    def handle_starttag(self, tag, attrs):
        if tag.lower() != "script" or self._in_script:
            return
        self._in_script = True
        attributes = dict(attrs)
        script_type = (attributes.get("type") or "").strip().lower()
        if not any(key == "src" for key, _ in attrs) and script_type in _SCRIPT_TYPES:
            self._parts = []

    def handle_data(self, data):
        if self._parts is not None:
            self._parts.append(data)

    def handle_endtag(self, tag):
        if tag.lower() == "script" and self._in_script:
            if self._parts is not None:
                self.scripts.append("".join(self._parts))
            self._parts = None
            self._in_script = False

    def finish(self):
        self.close()
        if self._in_script:
            raise ValueError("Unclosed script")
        return self.scripts


def _object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("Duplicate JSON key")
        value[key] = item
    return value


def _constant(_value):
    raise ValueError("Nonfinite JSON number")


_DECODER = json.JSONDecoder(object_pairs_hook=_object, parse_constant=_constant)


def _literal(script, start):
    """Decode one bounded JSON object without accepting JS expressions."""
    if start >= len(script) or script[start] != "{":
        raise ValueError("Expected literal JSON object")
    depth, quoted, escaped, stop = 0, False, False, None
    for index in range(start, len(script)):
        char = script[index]
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in "{[":
            depth += 1
            if depth > MAX_JSON_DEPTH:
                raise ValueError("JSON too deep")
        elif char in "}]":
            depth -= 1
            if depth == 0:
                stop = index + 1
                break
    if stop is None:
        raise ValueError("Unclosed JSON")
    value, end = _DECODER.raw_decode(script, start)
    if end != stop or not isinstance(value, dict):
        raise ValueError("Invalid JSON object")
    pending, nodes = [(value, 1)], 0
    while pending:
        item, level = pending.pop()
        nodes += 1
        if nodes > MAX_JSON_NODES or level > MAX_JSON_DEPTH:
            raise ValueError("JSON complexity limit")
        if isinstance(item, float) and not math.isfinite(item):
            raise ValueError("Nonfinite JSON number")
        if isinstance(item, dict):
            pending.extend((child, level + 1) for child in item.values())
        elif isinstance(item, list):
            pending.extend((child, level + 1) for child in item)
    return value, end


def _space_comments(script, index):
    while index < len(script):
        if script[index].isspace():
            index += 1
        elif script.startswith("//", index):
            end = script.find("\n", index + 2)
            index = len(script) if end < 0 else end + 1
        elif script.startswith("/*", index):
            end = script.find("*/", index + 2)
            if end < 0:
                raise ValueError("Unclosed comment")
            index = end + 2
        else:
            break
    return index


def _quoted_end(script, start):
    quote, index = script[start], start + 1
    while index < len(script):
        if script[index] == "\\":
            index += 2
        elif script[index] == quote:
            # A template interpolation can contain executable code. Refuse an
            # uncertain router reference instead of pretending to interpret it.
            text = script[start:index + 1]
            if quote == "`" and "${" in text and "_ROUTER_DATA" in text:
                raise ValueError("Ambiguous template assignment")
            return index + 1
        else:
            index += 1
    raise ValueError("Unclosed JS string")


def _reject_extra_literals(script, start=0):
    """Inspect code tokens only; ignore strings/comments and empty resets."""
    index = start
    while index < len(script):
        index = _space_comments(script, index)
        if index >= len(script):
            break
        char = script[index]
        if char in "'\"`":
            index = _quoted_end(script, index)
            continue
        token = _IDENTIFIER.match(script, index)
        if token is None:
            index += 1
            continue
        index = token.end()
        if token.group() != "_ROUTER_DATA":
            continue
        equal = _space_comments(script, index)
        if (equal >= len(script) or script[equal] != "="
                or script[equal:equal + 2] in ("==", "=>")):
            continue
        rhs = _space_comments(script, equal + 1)
        if rhs < len(script) and script[rhs] == "{":
            extra, index = _literal(script, rhs)
            if extra:
                raise ValueError("Ambiguous router literal")


def _bootstrap(scripts):
    heads = [(index, match) for index, script in enumerate(scripts)
             if (match := _HEAD.match(script)) is not None]
    if len(heads) != 1:
        raise ValueError("Expected one bootstrap script")
    selected, head = heads[0]
    value, end = _literal(scripts[selected], head.end())
    suffix = scripts[selected][end:]
    if suffix.strip() and not suffix.lstrip().startswith(";"):
        raise ValueError("JSON literal is part of an expression")
    for index, script in enumerate(scripts):
        _reject_extra_literals(script, end if index == selected else 0)
    return value


def parse_page(html, artist_id, track_id, *, secrets=()):
    """Return a partial public catalogue, discarding private/player fields."""
    out, secrets = _result(), _secrets(secrets)
    artist_id = qishui._public_id(artist_id, secrets)
    track_id = qishui._public_id(track_id, secrets)
    if not artist_id or not track_id or not isinstance(html, str):
        return out
    try:
        if len(html.encode("utf-8")) > MAX_HTML_BYTES:
            return out
        parser = _InlineScripts()
        parser.feed(html)
        root = _bootstrap(parser.finish())
        loader = root.get("loaderData")
        page = loader.get("track_page") if isinstance(loader, dict) else None
        audio = page.get("audioWithLyricsOption") if isinstance(page, dict) else None
        main = audio.get("trackInfo") if isinstance(audio, dict) else None
        if (not isinstance(main, dict)
                or any(qishui._public_id(value, secrets) != track_id for value in (
                    page.get("track_id"), audio.get("track_id"), main.get("id")))
                or type(audio.get("status_code")) is not int
                or audio["status_code"] != 0 or audio.get("hasCopyright") is not True):
            return out
        main_tracks = qishui.parse_tracks({"tracks": [main]}, artist_id, secrets=secrets)
        if not main_tracks or type(main_tracks[0]["duration_ms"]) is not int:
            return out
        artist_rows = audio.get("artistTracks", [])
        if not isinstance(artist_rows, list) or len(artist_rows) > 200:
            return out
        tracks = main_tracks + qishui.parse_tracks(
            {"track_wrappers": artist_rows}, artist_id, secrets=secrets)
        seen = set()
        for track in tracks:
            if type(track["duration_ms"]) is not int or track["id"] in seen:
                continue
            if _UNSAFE_NAME.search(track["name"]):
                track["name"] = ""
            out["tracks"].append(track)
            seen.add(track["id"])
        out["tracks_available"] = True
    except (ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
        return _result()
    return out


def fetch_content(artist_id, track_id, *, transport=None, secrets=()):
    """Fetch one bounded page with no credentials, native claims or redirects."""
    out, secrets = _result(), _secrets(secrets)
    artist_id = qishui._public_id(artist_id, secrets)
    track_id = qishui._public_id(track_id, secrets)
    if not artist_id or not track_id:
        return out
    attempt = {"method": "GET", "endpoint": ENDPOINT, "http_status": None,
               "response_bytes": None, "body_kind": "network_error", "message": ""}
    out["attempts"].append(attempt)
    try:
        with httpx.Client(headers={"user-agent": USER_AGENT, "accept": "text/html"},
                          timeout=httpx.Timeout(18, connect=8), follow_redirects=False,
                          trust_env=False, transport=transport) as client:
            with client.stream("GET", ENDPOINT, params={"track_id": track_id}) as response:
                attempt.update(http_status=response.status_code, response_bytes=0)
                if response.is_redirect or not 200 <= response.status_code < 300:
                    attempt["body_kind"] = "redirect" if response.is_redirect else "http_error"
                    attempt["message"] = "公开分享页请求未通过，未采用响应。"
                    return out
                chunks = []
                for chunk in response.iter_bytes(chunk_size=65536):
                    attempt["response_bytes"] += len(chunk)
                    if attempt["response_bytes"] > MAX_HTML_BYTES:
                        attempt.update(body_kind="oversize", message="公开分享页超过大小限制，未采用。")
                        return out
                    chunks.append(chunk)
                if not chunks:
                    attempt.update(body_kind="empty", message="公开分享页未返回正文。")
                    return out
                try:
                    html = b"".join(chunks).decode("utf-8-sig", errors="strict")
                except UnicodeError:
                    attempt.update(body_kind="invalid_html", message="公开分享页编码无法核对。")
                    return out
                parsed = parse_page(html, artist_id, track_id, secrets=secrets)
                out.update(tracks=parsed["tracks"], tracks_available=parsed["tracks_available"])
                attempt["body_kind"] = "html" if out["tracks_available"] else "invalid_html"
                attempt["message"] = ("已读取公开曲目元数据；目录不完整，未核对播放权限或任务进度。"
                                      if out["tracks_available"] else "公开分享页结构或目标未能确认。")
    except httpx.HTTPError:
        attempt.update(body_kind="network_error", message="公开分享页请求未能完成。")
    return out
