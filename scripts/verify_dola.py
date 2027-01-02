"""Prepare a dedicated Edge profile or verify one explicitly confirmed free chat mode."""
import argparse
from contextlib import asynccontextmanager
import asyncio
import json
import os
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from scripts.dola_login import endpoint, native_login, reap_background
from src.services.dola_transport import DolaChannel, MODELS, edge, free_plan, profile, proof
from src.services.remote_agent_channel import RemoteAgentError

ROOT = Path(__file__).resolve().parents[1]


def configured_owner(config):
    from src.jobs.team_composition import setting

    owners = {UUID(str(value)) for key in ("dola.owner_user_id", "agent_jobs.native_windows_owner_user_id",
                                          "gemini_web.owner_user_id", "sakana_web.owner_user_id",
                                          "claude_duet.owner_user_id")
              if (value := setting(config, key))}
    if len(owners) != 1:
        raise ValueError("Missing or ambiguous Windows owner")
    return owners.pop()


async def active_owner():
    from src.app_config_store import GLOBAL_CONFIG_KEY
    from src.memory.database import DatabaseManager
    from src.memory.models import AppConfigSetting, User

    # Do not initialize/migrate the database or keep a connection open while waiting.
    db = DatabaseManager(existing_only=True)
    try:
        with db.get_sync_session() as session:
            row = session.get(AppConfigSetting, GLOBAL_CONFIG_KEY)
            owner = configured_owner(row.value if row else {})
            user = session.get(User, owner)
            if not user or not user.is_active:
                raise ValueError("Inactive Windows owner")
            return owner
    finally:
        db.sync_engine.dispose()
        await db.close()


async def confirm_free_chat(owner):
    async with edge(profile(owner)) as page:
        return await check_free_page(page)


async def check_free_page(page):
    await DolaChannel("", {}).open_chat(page)
    return await free_plan(page)


@asynccontextmanager
async def probe_page(directory, identity):
    if identity is None:
        async with edge(directory) as page:
            yield page
        return

    from playwright.async_api import async_playwright

    url = await asyncio.to_thread(endpoint, directory, identity)
    async with async_playwright() as pw:
        browser = await pw.chromium.connect_over_cdp(url, timeout=10000)
        # Never select a tab from multiple windows or navigate an identity page.
        context, = browser.contexts
        page, = context.pages
        if urlsplit(page.url)[:3] != ("https", "www.dola.com", "/chat/"):
            raise ValueError("Dedicated chat changed")
        page.set_default_timeout(15000)
        try:
            yield page
        finally:
            # Close only our sole chat tab. Never wait on the Edge process.
            if (context.pages == [page] and urlsplit(page.url)[:2] == ("https", "www.dola.com")
                    and urlsplit(page.url).path.startswith("/chat/")):
                await asyncio.wait_for(page.close(), timeout=8)


class _ChatProbe(DolaChannel):
    """Before the first receipt exists, check the plan in the very same chat."""

    async def check_ready(self):
        if not await free_plan(self.page):
            raise ValueError("Free plan unconfirmed")
        await self.page.keyboard.press("Escape")
        await self.page.locator('[role=dialog]:visible').first.wait_for(state="hidden", timeout=5000)


async def probe_chat(owner, identity):
    async with probe_page(profile(owner), identity) as page:
        channel = _ChatProbe(f"dola-web:{owner}", {})
        channel.deadline = time.monotonic() + 120
        page.on("response", channel._response)
        try:
            await channel.open_chat(page)
            token = uuid4().hex
            await channel.send(f"Reply with only this token: {token}", attachments=None, use_connector=False)
            if await channel.receive(token) != token:
                raise ValueError("Unexpected Dola response")
        finally:
            page.remove_listener("response", channel._response)


async def watch(owner, report):
    report("opening")
    try:
        identity = await asyncio.to_thread(native_login, profile(owner), report)
    except ValueError:
        report("dedicated_edge_unavailable")
        return False
    try:
        return await verify_session(owner, report, identity)
    finally:
        await asyncio.to_thread(reap_background, profile(owner), identity)


async def verify_session(owner, report, identity):
    if await active_owner() != owner:
        raise ValueError("Windows owner changed")
    verified = {}
    for model in MODELS:
        report("checking_" + model)
        try:
            verified.update(await verify(owner, model, identity))
        except (ValueError, OSError, RemoteAgentError):
            continue
    if not verified:
        report("no_verified_modes")
        return False
    report("saving")
    await enable(owner, verified, replace_modes=True)
    report("enabled_dola-chat")
    return True


async def start_watch():
    owner = await active_owner()
    directory = profile(owner)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / ".aoitalk-setup.json"
    last = None

    def report(phase):
        nonlocal last
        now = time.time()
        if last and last[0] == phase and now - last[1] < 10:
            return
        # Never persist page text, URLs, screenshots, credentials or browser errors.
        pending = directory / f".aoitalk-{uuid4().hex}.tmp"
        try:
            with pending.open("x", encoding="ascii") as stream:
                json.dump({"phase": phase, "pid": os.getpid(), "time": int(now)}, stream)
            pending.replace(path)
            last = phase, now
        finally:
            pending.unlink(missing_ok=True)

    import msvcrt

    # Windows releases the byte lock automatically even if a watcher dies.
    lock = directory / ".aoitalk-setup.lock"
    if lock.resolve() != lock:
        raise ValueError("Invalid setup lock")
    try:
        with lock.open("a+b") as stream:
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                return False
            return await watch(owner, report)
    except Exception:
        report("stopped")
        return False


async def verify(owner, model, identity=None):
    if model not in MODELS:
        raise ValueError("Unknown chat mode")
    directory = profile(owner)
    await probe_chat(owner, identity)
    receipt = directory / f".aoitalk-{model}"
    pending = directory / f".aoitalk-{uuid4().hex}.tmp"
    try:
        with pending.open("x", encoding="ascii") as output:
            output.write(uuid4().hex)
        pending.replace(receipt)
    finally:
        pending.unlink(missing_ok=True)
    value = proof(owner, model)
    if not value:
        raise ValueError("Missing Dola profile")
    return {model: value}


async def enable(owner, verified, *, replace_modes=False):
    from sqlalchemy import select
    from src.app_config_store import APP_CONFIG_MISSING, load_stored_app_config_sync, update_app_config_keys_sync
    from src.jobs.team_composition import setting
    from src.memory.database import get_database_manager
    from src.memory.models.users import User

    db = get_database_manager()
    if not await db.initialize(max_retries=1):
        raise ValueError("Database unavailable")
    with db.get_sync_session() as session:
        if not session.scalar(select(User.id).where(User.id == owner, User.is_active.is_(True))):
            raise ValueError("Inactive owner")
    stored = load_stored_app_config_sync()
    if replace_modes and configured_owner(stored) != owner:
        raise ValueError("Windows owner changed")
    previous = setting(stored, "dola", APP_CONFIG_MISSING)
    if isinstance(previous, dict) and previous.get("owner_user_id") not in (None, "", str(owner)):
        raise ValueError("Different Dola owner")
    expected = {"dola": previous}
    models = {name: value for name, value in verified.items() if name in MODELS and value and value == proof(owner, name)}
    if not models:
        raise ValueError("No verified mode")
    if not replace_modes and isinstance(previous, dict) and previous.get("enabled") is True and previous.get("free_only") is True:
        for name in MODELS:
            value = proof(owner, name)
            if value and previous.get("verified_models", {}).get(name) == value:
                models[name] = value
    changes = {"dola": dict(enabled=True, free_only=True, owner_user_id=str(owner), verified_models=models)}
    if not update_app_config_keys_sync(changes, expected_values=expected, raise_on_error=True):
        raise ValueError("Concurrent configuration change")
    from src.services.dola_transport import ready

    saved = load_stored_app_config_sync()
    if not all(ready(saved, name, owner) for name in models):
        raise ValueError("Dola configuration readback failed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner", type=UUID)
    operation = parser.add_mutually_exclusive_group(required=True)
    operation.add_argument("--watch", action="store_true")
    operation.add_argument("--model", choices=MODELS)
    parser.add_argument("--confirmed-free", action="store_true")
    parser.add_argument("--enable", action="store_true", help="save only after successful verification")
    args = parser.parse_args()
    if args.watch:
        if args.owner or args.enable or args.confirmed_free:
            parser.error("--watch uses the configured Windows owner and automatic verification")
        import logging
        from dotenv import load_dotenv

        logging.disable(logging.CRITICAL)
        load_dotenv(ROOT / ".env")
        try:
            base = ROOT / "temp"
            if base.resolve() != base:
                raise ValueError("Invalid setup root")
            base.mkdir(exist_ok=True)
            with TemporaryDirectory(dir=base, prefix="dola-watch-live-") as scratch:
                os.environ.update(TEMP=scratch, TMP=scratch, TMPDIR=scratch)
                raise SystemExit(0 if asyncio.run(start_watch()) else 1)
        except Exception:
            raise SystemExit("Dola setup unavailable") from None
    if not args.owner:
        parser.error("--owner required for individual verification")
    if args.enable and not args.model:
        parser.error("--enable requires --model")
    if args.model and not args.confirmed_free:
        parser.error("--confirmed-free is required for a verified free account and mode")
    try:
        verified = asyncio.run(verify(args.owner, args.model))
        if args.enable:
            asyncio.run(enable(args.owner, verified))
        print(json.dumps({"verified": list(verified), "enabled": args.enable}))
    except (RemoteAgentError, ValueError, OSError, TimeoutError):
        raise SystemExit("Dola の確認を完了できませんでした。有効化状態を確認してください。") from None
