"""会話とカードを実行する KT は AoiTalk の終了後も動く。"""
import asyncio
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile

import httpx
import psutil
import yaml

from src.runtime_paths import HOME_ROOT, SOURCE_ROOT
from src.utils.subprocess_env import build_aoitalk_subprocess_env, USER_PLACE_ENV_NAMES
from .. import process_guard, trash

VENV = HOME_ROOT / "apps/terrarium/venv"
HOME = HOME_ROOT / "data/aoidots/terrarium"


def serve(home, command, *args, trusted=False):
    from src.tools.os_operations.command_executor import keeps_deleted

    scratch = home / "scratch"
    scratch.mkdir(parents=True, exist_ok=True)
    env = build_aoitalk_subprocess_env(inherit_keys=USER_PLACE_ENV_NAMES if trusted else ())
    if trusted:
        env.setdefault("HOME", str(Path.home()))
    else:
        env.update(dict.fromkeys(("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"), str(home)))
    env.update(KT_CONFIG_DIR=str(home), TEMP=str(scratch), TMP=str(scratch), TMPDIR=str(scratch),
               PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
    if keeps_deleted():
        env.update(trash.environment(own=[scratch]))

    def run(program, *arguments):
        # KT とそこから始まるコマンドは、AoiTalk の Job Object が閉じても続く。
        flags = subprocess.CREATE_NO_WINDOW
        if program == "kt.exe" and command == "start":
            flags |= subprocess.CREATE_BREAKAWAY_FROM_JOB
        subprocess.run([VENV / "Scripts" / program, *arguments], cwd=HOME_ROOT, env=env,
                       creationflags=flags, check=True, capture_output=True)

    if trusted and command == "start":
        # setup の疎通試験や既定モデルの変更は不要。ログインの読み書きは KT だけが行う。
        run("python.exe", "-c", "from kohakuterrarium.llm.profiles import login_consent as c; "
            "c.allowed(c.CODEX_CLI) or c.allow(c.CODEX_CLI)")
    run("kt.exe", "serve", command, *args)


async def connect(home, config, owner):
    from src.jobs.executors.tool_bridge import native_windows_owner_allowed

    path = home / "run/web.json"
    # 既存プロセスの照合も KT が行う。稼働中なら同じサーバーが返る。
    await asyncio.to_thread(serve, home, "start", trusted=native_windows_owner_allowed(config, str(owner)))
    while True:
        state = json.loads(path.read_text("utf8"))
        if not psutil.pid_exists(state["pid"]):
            raise RuntimeError("KT が起動中に終了しました。")
        if not state.get("bound"):  # 起動が遅い間は希望のポートだけが書かれ、そこには別の KT がいることがある。
            await asyncio.sleep(1)
            continue
        client = httpx.AsyncClient(base_url=f"http://127.0.0.1:{int(state['port'])}", trust_env=False, timeout=None)
        try:
            (await client.get("/api/sessions/open", timeout=5)).raise_for_status()
            return client
        except httpx.TransportError:
            await client.aclose()
            await asyncio.sleep(1)
        except BaseException:
            await client.aclose()
            raise


def graph_plugin():
    """KT は保存したモジュールの絶対パスを、元の配信世代の回収後も参照する。"""
    source = Path(__file__).with_name("graph_command.py")
    path = source
    if SOURCE_ROOT != HOME_ROOT:
        code = source.read_bytes()
        path = HOME_ROOT / "cache" / "terrarium" / f"graph_{hashlib.sha256(code).hexdigest()}.py"
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
                staged = Path(tmp) / path.name
                staged.write_bytes(code)
                staged.replace(path)
    return {"name": "aoitalk_graph", "type": "custom", "class": "GraphPlugin", "module": str(path)}


def creature(folder, url, token, read_only, standard=None, prompt=None, *, member=None):
    path = VENV / "Lib/site-packages/kohakuterrarium/studio/editors/starters/data/creatures/coder.yaml"
    form = yaml.safe_load(path.read_text("utf8"))["form"]
    config = form["config"]
    if read_only:
        config["tools"] = [t for t in config["tools"] if t["name"] in ("read", "glob", "grep")]
        config.pop("subagents")
        config.update(fork_enabled=False, project_subagents=False)
    else:
        # explore と fork が親から借りる tree は KT 3.0.5 の coder に含まれていない。
        config["tools"].append({"name": "tree"})
        if member:
            # 既存フォルダでの作業は場所だけでは本人のプログラムと区別できない。
            bash = next(t for t in config["tools"] if t["name"] == "bash")
            bash["env"] = {"AOITALK_CARD_MEMBER": member}
        if standard:
            config["child_models"] = {"default": standard}
    config["tools"].extend([{"name": "web_search"}, {"name": "web_fetch"}])
    config.update(system_prompt=form["prompt"], mcp_servers=[{
        "name": "aoitalk", "transport": "streamable_http", "url": url,
        "headers": {"Authorization": "Bearer " + token}}])
    if not read_only:
        config["system_prompt"] += "\n\n" + process_guard.RULE
        config["plugins"] = [{"name": "process_guard", "type": "custom", "class": "ProcessGuard",
                              "module": str(trash.process_guard_file())}]
        if member:
            config["plugins"].append(graph_plugin())
    if prompt is not None:
        config["system_prompt"] += "\n\n" + prompt
        config["mcp_tool_listing"] = "full"
        seed_skills(folder)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "config.yaml").write_text(yaml.safe_dump(config), "utf8")


def seed_skills(folder):
    for source in (HOME_ROOT / "config/agent_skills").glob("*.md"):
        _, _, rest = source.read_text("utf8").partition("---\n")
        head, _, body = rest.partition("\n---")
        fields = dict(line.split(":", 1) for line in head.splitlines() if ":" in line)
        if fields.get("name") and fields.get("runtime"):
            name = fields["name"].strip()
            path = folder / "prompts/skills" / name / "SKILL.md"
            path.parent.mkdir(parents=True, exist_ok=True)
            header = yaml.safe_dump({"name": name, "description": fields["runtime"].strip()}, allow_unicode=True)
            path.write_text(f"---\n{header}---\n{body.strip()}\n", "utf8")
