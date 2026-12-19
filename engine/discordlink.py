"""Print Lads: link a Discord channel and post to it.

"Connect Discord" uses Discord's OAuth2 scope `webhook.incoming` with PKCE:
the person picks a server and channel on Discord's own page, Discord makes a
webhook for that channel and hands it back to this PC. Nothing goes through
anyone else's server. The webhook is kept in %LOCALAPPDATA%\\BeigeSlicer only.

The application ID below is public by design. There is no client secret in
this program, and there must never be one.
"""
import base64
import hashlib
import json
import mimetypes
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from paths import DATA

CLIENT_ID = "1576531693052100828"
AUTH_URL = "https://discord.com/oauth2/authorize"
TOKEN_URL = "https://discord.com/api/oauth2/token"
FILE = DATA / "discord.json"
UA = "PrintLads (https://github.com/ladbeige/beige-slicer, 1)"   # Discord refuses the default urllib one
LOCK = threading.RLock()
PENDING = {}   # state -> {"verifier", "redirect", "at"}
BEIGE = 0xD8C9A8


class DiscordError(Exception):
    pass


def load():
    with LOCK:
        try:
            return json.loads(FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}


def save(cfg):
    with LOCK:
        FILE.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


def webhook_url(cfg=None):
    cfg = cfg if cfg is not None else load()
    return (cfg.get("webhook") or {}).get("url") or ""


def connected():
    return bool(webhook_url())


def public_status():
    """What the app may know: never the webhook address (it works like a password)."""
    cfg = load()
    w = cfg.get("webhook") or {}
    return {"connected": bool(w.get("url")), "channel": w.get("channel_name") or "",
            "server": w.get("guild_name") or "", "enabled": cfg.get("enabled", True),
            "broken": bool(cfg.get("broken")), "names": cfg.get("names") or {},
            "off": cfg.get("off") or [], "background": bool(cfg.get("background", True))}


# ---------------------------------------------------------------- connect
def begin(port):
    """The address to send the browser to, for this server port."""
    redirect = f"http://127.0.0.1:{port}/discord/callback"
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    state = secrets.token_urlsafe(24)
    now = time.time()
    for k in [k for k, v in PENDING.items() if now - v["at"] > 900]:
        PENDING.pop(k, None)
    PENDING[state] = {"verifier": verifier, "redirect": redirect, "at": now}
    q = urllib.parse.urlencode({
        "client_id": CLIENT_ID, "response_type": "code", "redirect_uri": redirect,
        "scope": "webhook.incoming", "state": state,
        "code_challenge": challenge, "code_challenge_method": "S256"})
    return f"{AUTH_URL}?{q}"


def finish(code, state):
    """Trade the code Discord sent back for the webhook, and keep it."""
    p = PENDING.pop(state or "", None)
    if not p or time.time() - p["at"] > 900:
        raise DiscordError("That connect link ran out. Press Connect Discord again.")
    body = urllib.parse.urlencode({
        "client_id": CLIENT_ID, "grant_type": "authorization_code", "code": code,
        "redirect_uri": p["redirect"], "code_verifier": p["verifier"]}).encode()
    req = urllib.request.Request(TOKEN_URL, data=body, method="POST", headers={
        "Content-Type": "application/x-www-form-urlencoded", "User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            data = json.loads(r.read())
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = json.loads(e.read()).get("error_description") or ""
        except Exception:
            pass
        raise DiscordError(f"Discord said no ({e.code}). {detail}".strip())
    except (OSError, ValueError) as e:
        raise DiscordError(f"Couldn't reach Discord ({e}).")
    w = data.get("webhook") or {}
    if not (w.get("id") and w.get("token")):
        raise DiscordError("Discord didn't give a channel. Try again and pick one on its page.")
    hook = {"id": w["id"], "token": w["token"],
            "url": w.get("url") or f"https://discord.com/api/webhooks/{w['id']}/{w['token']}",
            "channel_id": w.get("channel_id"), "guild_id": w.get("guild_id"),
            "channel_name": "", "guild_name": ""}
    # The names are only for showing "Connected to #channel"; skipping them is fine.
    try:
        info = _json(hook["url"])
        hook["channel_name"] = info.get("name") or ""
    except DiscordError:
        pass
    cfg = load()
    cfg.update(webhook=hook, broken=False)
    cfg.setdefault("enabled", True)
    save(cfg)
    return public_status()


def disconnect():
    cfg = load()
    cfg.pop("webhook", None)
    cfg.pop("broken", None)
    save(cfg)
    return public_status()


def set_options(opts):
    cfg = load()
    for k in ("enabled", "background"):
        if k in opts:
            cfg[k] = bool(opts[k])
    if isinstance(opts.get("names"), dict):
        cfg["names"] = {str(k): str(v).strip()[:32] for k, v in opts["names"].items() if str(v).strip()}
    if isinstance(opts.get("off"), list):
        cfg["off"] = [str(x) for x in opts["off"]]
    save(cfg)
    return public_status()


# ---------------------------------------------------------------- posting
def _json(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise DiscordError(f"Discord said {e.code}.")
    except (OSError, ValueError) as e:
        raise DiscordError(str(e))


def post(content=None, embed=None, username=None, image=None, image_name="photo.png"):
    """One message to the linked channel. Raises DiscordError; a webhook that has
    been deleted (404/401) marks Discord as disconnected so the app can say so."""
    cfg = load()
    url = webhook_url(cfg)
    if not url:
        raise DiscordError("Discord isn't connected.")
    payload = {"allowed_mentions": {"parse": []}}
    if content:
        payload["content"] = content[:1900]
    if username:
        payload["username"] = username[:80]
    if embed:
        if image:
            embed = {**embed, "image": {"url": f"attachment://{image_name}"}}
        payload["embeds"] = [embed]
    target = url + ("&" if "?" in url else "?") + "wait=true"
    if image:
        boundary = uuid.uuid4().hex
        ctype = mimetypes.guess_type(image_name)[0] or "image/png"
        parts = [
            f'--{boundary}\r\nContent-Disposition: form-data; name="payload_json"\r\n'
            f'Content-Type: application/json\r\n\r\n{json.dumps(payload)}\r\n'.encode(),
            f'--{boundary}\r\nContent-Disposition: form-data; name="files[0]"; filename="{image_name}"\r\n'
            f'Content-Type: {ctype}\r\n\r\n'.encode(), image, f'\r\n--{boundary}--\r\n'.encode()]
        data, headers = b"".join(parts), {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    else:
        data, headers = json.dumps(payload).encode(), {"Content-Type": "application/json"}
    headers["User-Agent"] = UA
    for attempt in range(3):
        req = urllib.request.Request(target, data=data, method="POST", headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                r.read()
            if cfg.get("broken"):
                cfg["broken"] = False
                save(cfg)
            return True
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 2:      # slow down, as asked
                try:
                    wait = float(json.loads(e.read()).get("retry_after", 2))
                except Exception:
                    wait = 2
                time.sleep(min(wait, 10) + 0.5)
                continue
            if e.code in (401, 404):
                cfg["broken"] = True
                save(cfg)
                raise DiscordError("The webhook was deleted in Discord. Connect again.")
            raise DiscordError(f"Discord said {e.code}.")
        except OSError as e:
            if attempt < 2:
                time.sleep(2)
                continue
            raise DiscordError(f"Couldn't reach Discord ({e}).")
    return False


def embed(title, description="", fields=None, footer=None):
    e = {"description": description[:3800], "color": BEIGE}
    if title:
        e["title"] = title[:250]
    fl = [{"name": n[:250], "value": str(v)[:1000], "inline": True} for n, v in (fields or []) if v not in (None, "")]
    if fl:
        e["fields"] = fl
    if footer:
        e["footer"] = {"text": footer[:200]}
    return e
