#!/usr/bin/env python3
"""Watch the CommaLinkFSBot chat for new lecture media, upload it to a GitHub Release,
notify Instinct's inbox with a permanent link and leave a note in Saved Messages."""
import asyncio
import json
import os
import pathlib
import re
import time
import urllib.parse
import urllib.request

import requests
from telethon import TelegramClient
from telethon.sessions import StringSession

API_ID = int(os.environ["TG_API_ID"])
API_HASH = os.environ["TG_API_HASH"]
SESSION_STR = os.environ["TG_SESSION"]
GH_TOKEN = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN", "")
REPO = os.environ.get("GITHUB_REPOSITORY", "comma2-agent/comma2-workspace")
BOX = os.environ.get("INSTINCT_BOX", "https://noble-orbit-2654.de.deplexo.com/inbox/c2-instinct")
BOX_KEY = os.environ["INSTINCT_BOX_KEY"]
TAG = os.environ.get("FSB_RELEASE_TAG", "fsb-lectures")
STATE_FILE = pathlib.Path("state/fsb_watch.json")
API = "https://api.github.com"
GH_HEADERS = {
    "Authorization": f"Bearer {GH_TOKEN}",
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
}


def load_state():
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text())
        except Exception:
            return {}
    return {}


def save_state(state):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2) + "\n")


def ensure_release():
    r = requests.get(f"{API}/repos/{REPO}/releases/tags/{TAG}", headers=GH_HEADERS, timeout=30)
    if r.status_code == 200:
        return r.json()
    if r.status_code != 404:
        raise RuntimeError(f"release lookup failed: {r.status_code} {r.text[:200]}")
    r = requests.post(
        f"{API}/repos/{REPO}/releases",
        headers=GH_HEADERS,
        json={
            "tag_name": TAG,
            "name": "FSB Lectures",
            "body": "Lectures forwarded to CommaLinkFSBot, archived automatically.",
            "draft": False,
            "prerelease": False,
        },
        timeout=30,
    )
    if r.status_code in (200, 201):
        return r.json()
    r2 = requests.get(f"{API}/repos/{REPO}/releases/tags/{TAG}", headers=GH_HEADERS, timeout=30)
    if r2.status_code == 200:
        return r2.json()
    raise RuntimeError(f"release create failed: {r.status_code} {r.text[:200]}")


def safe_name(orig, msg_id):
    base = (orig or f"lecture_{msg_id}.mp4").replace("\\", "_").replace("/", "_")
    base = re.sub(r"[^0-9A-Za-z ._\-()]+", "_", base).strip(" ._") or f"lecture_{msg_id}.mp4"
    ext = os.path.splitext(base)[1] or ".mp4"
    stem = (os.path.splitext(base)[0][:80] or f"lecture_{msg_id}").strip(" ._")
    return f"{msg_id}_{stem}{ext}"


def upload_asset(release, name, path, size):
    for a in release.get("assets", []):
        if a.get("name") == name and a.get("state") == "uploaded":
            return a["browser_download_url"]
    upload_url = release["upload_url"].split("{")[0]
    url = f"{upload_url}?name={urllib.parse.quote(name)}"
    with open(path, "rb") as fh:
        r = requests.post(
            url,
            headers={**GH_HEADERS, "Content-Type": "application/octet-stream", "Content-Length": str(size)},
            data=fh,
            timeout=900,
        )
    if r.status_code not in (200, 201):
        raise RuntimeError(f"asset upload failed: {r.status_code} {r.text[:300]}")
    return r.json()["browser_download_url"]


def post_box(msg_id, text):
    body = json.dumps({"id": f"c2-fsb-{msg_id}", "text": text[:2900], "ts": int(time.time())}).encode()
    req = urllib.request.Request(BOX, data=body, headers={"Content-Type": "application/json", "x-key": BOX_KEY})
    r = urllib.request.urlopen(req, timeout=30).read().decode(errors="ignore")
    print("BOX", r[:120], flush=True)


async def main():
    state = load_state()
    client = TelegramClient(StringSession(SESSION_STR), API_ID, API_HASH)
    await client.connect()
    bot = await client.get_entity("CommaLinkFSBot")
    last_id = int(state.get("last_id", 0))
    if not last_id:
        msgs = await client.get_messages(bot, limit=1)
        last_id = msgs[0].id if msgs else 0
        state["last_id"] = last_id
        save_state(state)
        print("BASELINE", last_id, flush=True)
        await client.disconnect()
        return
    msgs = sorted(await client.get_messages(bot, min_id=last_id, limit=20), key=lambda m: m.id)
    print("NEW_COUNT", len(msgs), flush=True)
    for m in msgs:
        f = getattr(m, "file", None)
        is_media = bool(getattr(m, "media", None)) and (
            f is not None or getattr(m, "document", None) or getattr(m, "video", None) or getattr(m, "photo", None)
        )
        if is_media:
            name = getattr(f, "name", None) if f else None
            title = ((m.text or "").strip().replace("\n", " "))[:160] or (name or f"lecture_{m.id}")
            asset_name = safe_name(name, m.id)
            tmp = pathlib.Path("/tmp") / asset_name
            print("DL_START", m.id, name, getattr(f, "size", None), flush=True)
            await client.download_media(m, file=str(tmp))
            size = tmp.stat().st_size if tmp.exists() else 0
            if size <= 0:
                print("EMPTY", m.id, flush=True)
                continue
            release = ensure_release()
            link = upload_asset(release, asset_name, str(tmp), size)
            print("UPLOADED", m.id, size, link, flush=True)
            try:
                tmp.unlink()
            except OSError:
                pass
            text = (
                f"يا instinct — محاضرة جديدة نزلت على السحابة من تلغرام (forward واصل لـ CommaLinkFSBot): «{title}». "
                f"الحجم {size} بايت. رابط دائم: {link} — نزّله وفرّغه."
            )
            try:
                post_box(m.id, text)
            except Exception as e:
                print("BOX_ERR", repr(e), flush=True)
            try:
                await client.send_message("me", f"[CommaFSB→Cloud] {title}\n{size} bytes\n{link}")
            except Exception as e:
                print("ME_ERR", repr(e), flush=True)
        state["last_id"] = max(last_id, m.id)
        last_id = state["last_id"]
        save_state(state)
    await client.disconnect()
    print("DONE last_id", last_id, flush=True)


if __name__ == "__main__":
    asyncio.run(main())
