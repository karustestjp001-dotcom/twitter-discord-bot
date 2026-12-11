"""Forward new original X media from public FxEmbed timelines to Discord."""

import json
import os
import time
from collections import defaultdict
from pathlib import Path
from urllib.parse import quote

import requests
from urllib3.util.retry import Retry

from config import CHANNELS

API = "https://api.fxtwitter.com/2/profile"
STATE = Path("last_seen.json")
IDS = Path("user_ids.json")
PAGE_SIZE = 40


class SuspendedAccount(Exception):
    pass


def load_state(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or any(not str(v).isdigit() for v in data.values()):
        raise ValueError(f"Invalid state file: {path}")
    return data


def save_state(path, data):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)


def resolve_id(session, handle):
    response = session.get(f"https://api.vxtwitter.com/{quote(handle, safe='')}", timeout=20)
    user = response.json()
    if response.status_code != 200 or str(user.get("screen_name", "")).lower() != handle:
        raise RuntimeError(f"Profile lookup failed (HTTP {response.status_code})")
    user_id = str(user["id"])
    if not user_id.isdigit():
        raise ValueError("Invalid X user ID")
    return user_id


def fetch_media(session, user_id, after):
    """Page back to the saved post; the media timeline may start with an old pin."""
    url = f"{API}/id:{user_id}"
    params = {"count": PAGE_SIZE}
    posts = {}
    used_cursors = set()
    while True:
        response = session.get(f"{url}/media", params=params, timeout=25)
        if response.status_code in (404, 500) and "cursor" not in params:
            profile = session.get(url, timeout=20)
            details = profile.json()
            if profile.status_code == 404 and details.get("message") == "User is suspended":
                raise SuspendedAccount()
            user = details.get("user") or {}
            if (profile.status_code == 200 and str(user.get("id")) == str(user_id)
                    and user.get("media_count") == 0 and user.get("protected") is False):
                return []
        if response.status_code != 200:
            raise RuntimeError(f"Media timeline HTTP {response.status_code}")
        data = response.json()
        rows = data.get("results")
        if data.get("code") != 200 or not isinstance(rows, list):
            raise ValueError("Invalid media timeline")
        if not rows:
            if "cursor" not in params:
                raise RuntimeError("Media timeline returned no verifiable posts")
            break
        for post in rows:
            post_id = int(post["id"])
            if str(post["author"]["id"]) == str(user_id) and post_id > after:
                posts[post_id] = post
        cursor = (data.get("cursor") or {}).get("bottom")
        if not after or not cursor or int(rows[-1]["id"]) <= after:
            break
        if cursor in used_cursors:
            raise RuntimeError("Timeline repeated a pagination cursor")
        used_cursors.add(cursor)
        params = {"count": PAGE_SIZE, "cursor": cursor}
    return [posts[key] for key in sorted(posts)]


def matches_media(post, media_type):
    if post.get("reposted_by"):
        return False
    reply = post.get("replying_to") or {}
    if reply and str(reply.get("screen_name", "")).lower() != str(post["author"].get("screen_name", "")).lower():
        return False
    kinds = {m["type"] for m in (post.get("media") or {}).get("all", [])}
    if media_type == "any":
        return bool(kinds & {"photo", "video", "gif"})
    return media_type in kinds


def send_post(webhook, link):
    for attempt in range(3):
        try:
            response = requests.post(webhook, params={"wait": "true"}, json={"content": link},
                                     timeout=20, allow_redirects=False)
        except requests.RequestException as exc:
            # Webhook URLs in requests exceptions contain the credential.
            raise RuntimeError(f"Discord delivery unconfirmed ({type(exc).__name__})") from None
        if response.status_code != 429 or attempt == 2:
            break
        retry_after = float(response.json()["retry_after"])
        if not 0 <= retry_after <= 120:
            break
        time.sleep(retry_after + 0.25)
    if response.status_code != 200:
        raise RuntimeError(f"Discord delivery unconfirmed (HTTP {response.status_code})")
    message = response.json()
    if (not str(message.get("id", "")).isdigit() or not str(message.get("channel_id", "")).isdigit()
            or message.get("content") != link):
        raise RuntimeError("Discord did not acknowledge the expected post")
    return message["channel_id"], message["id"]


def deliver(handle, routes, posts, state):
    baseline = int(state.get(handle, 0))
    if not baseline:
        state[handle] = str(max((int(post["id"]) for post in posts), default=1))
        save_state(STATE, state)
        return 0
    sent = 0
    for channel, webhook, media_type in routes:
        route_key = handle if len(routes) == 1 else f"{handle}:{channel}"
        cursor = int(state.get(route_key, baseline))
        for post in posts:
            post_id = int(post["id"])
            if post_id <= cursor:
                continue
            if matches_media(post, media_type):
                author = post["author"].get("screen_name") or handle
                link = f"https://fixupx.com/{author}/status/{post_id}"
                send_post(webhook, link)
                print(f"DELIVERED {channel} {post_id}", flush=True)
                sent += 1
            state[route_key] = str(post_id)
            save_state(STATE, state)
    if len(routes) > 1:
        state[handle] = str(min(int(state.get(f"{handle}:{ch}", baseline)) for ch, _, _ in routes))
        save_state(STATE, state)
    return sent


def main():
    state = load_state(STATE)
    ids = load_state(IDS)
    routes = defaultdict(list)
    for channel in CHANNELS:
        webhook = os.environ[channel["webhook_env"]]
        if not webhook:
            raise ValueError(f"Missing {channel['webhook_env']}")
        for item in channel["accounts"]:
            handle = item if isinstance(item, str) else item["username"]
            kind = "any" if isinstance(item, str) else item.get("media_type", "any")
            routes[handle.lower()].append((channel["name"], webhook, kind))

    scanned = suspended = sent = failed = 0
    with requests.Session() as session:
        # Only public GET requests use this session. Never replay a Discord POST.
        retry = Retry(total=2, backoff_factor=1, status_forcelist=(429, 502, 503, 504),
                      allowed_methods={"GET"}, raise_on_status=False)
        session.mount("https://", requests.adapters.HTTPAdapter(max_retries=retry))
        for handle, destinations in routes.items():
            try:
                if handle not in ids:
                    ids[handle] = resolve_id(session, handle)
                    save_state(IDS, ids)
                posts = fetch_media(session, ids[handle], int(state.get(handle, 0)))
                sent += deliver(handle, destinations, posts, state)
                scanned += 1
            except SuspendedAccount:
                suspended += 1
                print(f"SUSPENDED @{handle}", flush=True)
            except (requests.RequestException, ValueError, KeyError, RuntimeError) as exc:
                failed += 1
                print(f"FAILED @{handle}: {exc}", flush=True)
            time.sleep(1)
    print(f"Accounts={len(routes)} scanned={scanned} suspended={suspended} failed={failed} sent={sent}")
    return 1 if failed or not scanned else 0


if __name__ == "__main__":
    raise SystemExit(main())
