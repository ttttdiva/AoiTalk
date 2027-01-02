"""計画の実行、失敗時の復元、画面確認後の後片付け。

旧環境は同じディスク内の `<元の名前>.retired-<計画ID>` へ名前を変えて退避し、
画面確認に合格して finalize するまで削除しない。移動は先に journal へ書く。
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path

from fi_common import (
    COMPOSE_PROJECT, CONFIG_ROOT, DATA_ROOT, ENV_PREFIX, INSTALL_ROOT, Context, SetupError,
    assert_no_link, render_env, require_narrow, sha256_file, write_json, write_text,
)
from fi_host import containers, docker, docker_lines, project_objects, router_key, router_models, router_request
from fi_plan import build_plan, current_env, require_verified

ROUTER_WAIT_SECONDS = 900
CHAT_TIMEOUT_SECONDS = 1200
LAUNCH_STEPS = (
    ("prerequisites", "build"), ("init",), ("up", "external"), ("verify", "external"),
)


def production_runtime(context: Context):
    """製品の durable_state が持つ「稼働中の設定をそのまま控えて作り直す」処理を使う。"""
    verify = context.load("verify.json")
    folder = str(Path(verify["stage"]) / "source" / "deploy" / "enterprise")
    if folder not in sys.path:
        sys.path.insert(0, folder)
    import durable_state  # 検証済み ZIP の中の実装

    return durable_state.DockerRuntime(COMPOSE_PROJECT)


class Journal:
    def __init__(self, context: Context, plan_id: str):
        self.context = context
        if context.exists("journal.json"):
            self.data = context.load("journal.json")
            if self.data["plan_id"] != plan_id:
                raise SetupError("別の計画の実行記録があります。status で状態を確かめてください", step="journal")
        else:
            self.data = {"plan_id": plan_id, "state": "NEW", "done": [], "moves": [],
                         "created": [], "install_started": False, "frozen": False, "networks": []}

    def save(self) -> None:
        self.context.save("journal.json", self.data)

    def done(self, step: str) -> bool:
        return step in self.data["done"]

    def mark(self, step: str) -> None:
        if step not in self.data["done"]:
            self.data["done"].append(step)
        self.save()

    def move(self, source: str, target: str, kind: str) -> None:
        """source と target は実機の絶対パス。再実行しても同じ結果になる。"""
        layout = self.context.layout
        origin, destination = layout.real(source), layout.real(target)
        record = {"from": source, "to": target, "kind": kind}
        # current -> releases/x のような相対リンクは、先に移した側のせいで切れて見える。
        # 有無はリンクそのものの存在(lexists)で判定する。
        if record not in self.data["moves"]:
            if not os.path.lexists(origin):
                return
            if os.path.lexists(destination):
                raise SetupError(f"移動先が既にあります: {target}", step=kind)
            self.data["moves"].append(record)
            self.save()
        if os.path.lexists(origin) and not os.path.lexists(destination):
            destination.parent.mkdir(parents=True, exist_ok=True)
            os.rename(origin, destination)


def suffix(plan: dict, label: str) -> str:
    return f".{label}-{plan['plan_id'][:8]}"


def require_operator(context: Context) -> None:
    if context.layout.production and (not hasattr(os, "geteuid") or os.geteuid() != 0 or not sys.platform.startswith("linux")):
        raise SetupError("Linux サーバー上で root として実行してください", step="preflight")


def load_plan(context: Context, confirm: str) -> dict:
    if not context.exists("plan.json"):
        raise SetupError("先に plan を実行してください", step="confirm")
    plan = context.load("plan.json")
    if confirm != plan["plan_id"]:
        raise SetupError("--confirm が計画 ID と一致しません。plan.md を持ち主が確認してから指定してください", step="confirm")
    return plan


def env_file(context: Context) -> Path:
    return context.layout.real(f"{CONFIG_ROOT}/.env")


# --- 実行の各段階 -------------------------------------------------------------

def step_freeze(context: Context, plan: dict, journal: Journal, runtime_factory) -> None:
    if plan["runtime_restorable"]:
        layout = context.layout
        previous = layout.real(f"{INSTALL_ROOT}/current").resolve()
        frozen = runtime_factory(context).capture_runtime(previous, layout.real(INSTALL_ROOT), layout.real(DATA_ROOT))
        write_json(context.work_path("frozen-runtime.json"), frozen)
        journal.data["frozen"] = True
    networks = []
    ids = project_objects(context, "network")
    if ids:
        networks = json.loads(docker(context, "network", "inspect", *ids).stdout)
    journal.data["networks"] = [
        {"name": row.get("Name"), "driver": row.get("Driver", "bridge"), "internal": bool(row.get("Internal")),
         "labels": row.get("Labels") or {}}
        for row in networks
    ]


def incoming_root(plan: dict) -> str:
    return plan["model_dir"] + suffix(plan, "incoming")


def step_place_models(context: Context, plan: dict) -> None:
    """古いものを動かす前に、新しいモデルをモデル置き場の隣へ写して検査する。"""
    for item in plan["place_models"]:
        if not item["copy"]:
            continue
        target = context.layout.real(f"{incoming_root(plan)}/{item['destination']}")
        final = context.layout.real(f"{plan['model_dir']}/{item['destination']}")
        for candidate in (target, final):
            if candidate.is_file() and candidate.stat().st_size == item["size"] and sha256_file(candidate) == item["sha256"]:
                break
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            partial = target.with_name(target.name + ".partial")
            context.say(f"  モデルを写しています: {item['destination']}")
            shutil.copyfile(item["source"], partial)
            if sha256_file(partial) != item["sha256"]:
                partial.unlink()
                raise SetupError(f"写したモデルの SHA-256 が一致しません: {item['name']}", step="place-models")
            os.chmod(partial, 0o644)
            os.replace(partial, target)


def step_stop_old(context: Context, journal: Journal) -> None:
    # 途中で失敗しても、restore が旧環境を起動し直せるように先に記録する。
    journal.data["stop_started"] = True
    journal.save()
    ids = [item["id"] for item in containers(context)]
    if ids:
        # ホストが再起動しても、退避したデータで旧コンテナが起き上がらないようにする。
        docker(context, "update", "--restart=no", *ids, step="stop-old")
        docker(context, "stop", "--time", "120", *ids, step="stop-old")
    if any(item["running"] for item in containers(context)):
        raise SetupError("旧コンテナが停止しません", step="stop-old")


def step_retire(context: Context, plan: dict, journal: Journal) -> None:
    for item in plan["retire_model_files"]:
        journal.move(f"{plan['model_dir']}/{item['path']}",
                     f"{plan['model_dir']}{suffix(plan, 'retired')}/{item['path']}", "model")
    install = plan["roots"]["install"]
    for entry in install["entries"]:
        journal.move(f"{install['path']}/{entry}", f"{install['path']}{suffix(plan, 'retired')}/{entry}", "install")
    for name in ("config", "data"):
        path = plan["roots"][name]["path"]
        journal.move(path, path + suffix(plan, "retired"), name)


def render_preset(plan: dict, models: dict) -> str:
    lines = ["version = 1", ""]
    placed: dict[str, list] = {}
    for item in plan["place_models"]:
        placed.setdefault(item["model"], []).append(item)
    for identifier, items in placed.items():
        lines.append(f"[{identifier}]")
        for item in items:
            if item["arg"]:
                lines.append(f"{item['arg']} = {plan['model_dir']}/{item['destination']}")
        lines.extend(f"{key} = {value}" for key, value in models[identifier].get("args", {}).items())
        lines.append("")
    return "\n".join(lines)


def restart_router(context: Context, plan: dict) -> None:
    context.runner.run(plan["restart_command"], step="router", timeout=600)


def smoke_model(context: Context, router: dict, identifier: str, fetch) -> None:
    body = fetch(router["url"].rstrip("/") + "/v1/chat/completions", api_key=router_key(context, router),
                 timeout=CHAT_TIMEOUT_SECONDS,
                 payload={"model": identifier, "max_tokens": 2048,
                          "messages": [{"role": "user", "content": "1+1の答えを数字だけで返してください。"}]})
    content = (((body.get("choices") or [{}])[0]).get("message") or {}).get("content") or ""
    if not content.strip():
        raise SetupError(f"モデル {identifier} が応答本文を返しません", step="router",
                         hint="router の llama.cpp がこのモデルに対応しているか確認する")


def step_router(context: Context, site: dict, plan: dict, journal: Journal, models: dict, fetch, sleep) -> None:
    for item in plan["place_models"]:
        if item["copy"]:
            journal.move(f"{incoming_root(plan)}/{item['destination']}", f"{plan['model_dir']}/{item['destination']}", "place")
    preset = plan["preset_file"]
    if preset:
        content = render_preset(plan, models)
        if preset not in journal.data["created"]:
            journal.move(preset, preset + suffix(plan, "retired"), "preset")
            journal.data["created"].append(preset)
            journal.save()
        write_text(context.layout.real(preset), content, mode=0o644)
    restart_router(context, plan)
    wanted = sorted({item["model"] for item in plan["place_models"]})
    deadline = time.monotonic() + ROUTER_WAIT_SECONDS
    listed: list[str] = []
    while True:
        try:
            listed = router_models(context, site["router"], fetch)
        except (OSError, ValueError):
            listed = []
        if set(wanted) <= set(listed):
            break
        if time.monotonic() >= deadline:
            raise SetupError(f"router にモデルが現れません。必要: {wanted} / 応答: {listed}", step="router")
        sleep(5)
    for identifier in wanted:
        context.say(f"  モデルの応答を確認しています: {identifier}")
        smoke_model(context, site["router"], identifier, fetch)


def step_install(context: Context, plan: dict, journal: Journal) -> None:
    verify = context.load("verify.json")
    script = Path(verify["stage"]) / "source" / "deploy" / "enterprise" / "bootstrap-from-handoff.sh"
    journal.data["install_started"] = True
    journal.save()
    context.runner.run(
        ["bash", script, verify["handoff"]["path"], plan["handoff_sha256"], INSTALL_ROOT, "external",
         "--fresh-install", "--offline-inputs", verify["companion"]["path"], plan["companion_sha256"]],
        step="install", timeout=14400,
    )


def step_carry_over(context: Context, plan: dict) -> None:
    roots = {"config": CONFIG_ROOT, "data": DATA_ROOT}
    for item in plan["carry_over"]:
        root = roots[item["root"]]
        origin = context.layout.real(f"{root}{suffix(plan, 'retired')}/{item['path']}")
        if not origin.exists():
            continue
        assert_no_link(context.layout, f"{root}{suffix(plan, 'retired')}/{item['path']}", "carry_over")
        target = context.layout.real(f"{root}/{item['path']}")
        target.parent.mkdir(parents=True, exist_ok=True)
        if origin.is_dir():
            shutil.copytree(origin, target, dirs_exist_ok=True, symlinks=True)
        else:
            shutil.copy2(origin, target)
        if context.layout.production:
            for source in [origin, *origin.rglob("*")]:
                info = source.lstat()
                os.chown(target / source.relative_to(origin), info.st_uid, info.st_gid, follow_symlinks=False)


def step_configure(context: Context, plan: dict) -> None:
    example = context.layout.real(f"{INSTALL_ROOT}/current/source/deploy/enterprise/.env.example")
    if not example.is_file():
        raise SetupError("新しい版の .env.example がありません", step="configure")
    path = env_file(context)
    base = path.read_text(encoding="utf-8") if path.is_file() else example.read_text(encoding="utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text(path, render_env(base, plan["env"]), mode=0o600)


def launcher(context: Context, *arguments, check=True):
    script = context.layout.real(f"{INSTALL_ROOT}/current/source/deploy/enterprise/deploy-compose.sh")
    return context.runner.run(["bash", script, *arguments], step="start", timeout=7200, check=check)


def step_start(context: Context, plan: dict) -> None:
    for arguments in LAUNCH_STEPS:
        context.say("  " + " ".join(("deploy-compose.sh", *arguments)))
        launcher(context, *arguments)
    report = json.loads(launcher(context, "diagnose", "--json").stdout)
    context.save("diagnose.json", report)
    commit = report.get("source_commit") or (report.get("release") or {})
    if plan["commit"] not in json.dumps(commit):
        raise SetupError("起動した版が計画の版と一致しません", step="start")


def execute(context: Context, site: dict, confirm: str, models: dict, *,
            runtime_factory=production_runtime, fetch=router_request, sleep=time.sleep) -> dict:
    require_operator(context)
    plan = load_plan(context, confirm)
    started = context.exists("journal.json")
    if not started:
        fresh = build_plan(context, site, fetch)
        if fresh["plan_id"] != plan["plan_id"]:
            raise SetupError("現状が計画を作った時から変わっています。新しい plan.md を確認してください", step="confirm")
    else:
        require_verified(context, site)
    journal = Journal(context, plan["plan_id"])
    if journal.data["state"] in ("RESTORING", "RESTORED", "FINALIZED", "INSTALLED_PENDING_SCREENS"):
        raise SetupError(f"この計画は {journal.data['state']} です", step="journal")
    journal.data["state"] = "RUNNING"
    journal.save()
    steps = (
        ("freeze", "旧環境の起動設定を控える", lambda: step_freeze(context, plan, journal, runtime_factory)),
        ("place-models", "新しいモデルを写して検査する", lambda: step_place_models(context, plan)),
        ("stop-old", "旧環境を停止する", lambda: step_stop_old(context, journal)),
        ("retire", "旧環境を退避する", lambda: step_retire(context, plan, journal)),
        ("router", "モデルを配置して router を確かめる", lambda: step_router(context, site, plan, journal, models, fetch, sleep)),
        ("install", "新しい版を構築する", lambda: step_install(context, plan, journal)),
        ("carry-over", "引き継ぐファイルを戻す", lambda: step_carry_over(context, plan)),
        ("configure", "サイト設定を書く", lambda: step_configure(context, plan)),
        ("start", "起動して機械検査を通す", lambda: step_start(context, plan)),
    )
    for number, (identifier, title, action) in enumerate(steps, 1):
        if journal.done(identifier):
            context.say(f"[{number}/{len(steps)}] {title}: 実行済み")
            continue
        context.say(f"[{number}/{len(steps)}] {title}")
        try:
            action()
        except SetupError as error:
            error.step = error.step or identifier
            journal.data["state"] = "FAILED"
            journal.data["failed_step"] = identifier
            journal.save()
            error.hint = (error.hint + " / " if error.hint else "") + \
                f"旧環境へ戻すには: restore --confirm {plan['plan_id']}"
            raise
        except Exception as error:
            journal.data["state"] = "FAILED"
            journal.data["failed_step"] = identifier
            journal.save()
            raise SetupError(f"{type(error).__name__}: {error}", step=identifier,
                             hint=f"旧環境へ戻すには: restore --confirm {plan['plan_id']}") from error
        journal.mark(identifier)
    journal.data["state"] = "INSTALLED_PENDING_SCREENS"
    journal.save()
    return journal.data


# --- 復元 ---------------------------------------------------------------------

def unused_name(context: Context, path: str) -> str:
    """同じ計画で2回失敗しても、前回の調査用フォルダに重ねない。"""
    candidate, number = path, 1
    while os.path.lexists(context.layout.real(candidate)):
        number += 1
        candidate = f"{path}-{number}"
    return candidate


def set_aside_new_state(context: Context, plan: dict) -> list[str]:
    """失敗した新環境は消さず、調査できるように別名で残す。"""
    kept = []
    layout = context.layout
    install = layout.real(INSTALL_ROOT)
    retired_install = layout.real(INSTALL_ROOT + suffix(plan, "retired"))
    if retired_install.exists() and install.is_dir():
        failed_install = unused_name(context, INSTALL_ROOT + suffix(plan, "failed"))
        for entry in sorted(item.name for item in install.iterdir()):
            if entry == ".operation.lock":
                continue
            target = layout.real(f"{failed_install}/{entry}")
            target.parent.mkdir(parents=True, exist_ok=True)
            os.rename(install / entry, target)
            kept = [failed_install]
    for root in (CONFIG_ROOT, DATA_ROOT):
        new = layout.real(root)
        if layout.real(root + suffix(plan, "retired")).exists() and new.exists():
            failed = unused_name(context, root + suffix(plan, "failed"))
            os.rename(new, layout.real(failed))
            kept.append(failed)
    return kept


def move_back(context: Context, journal: Journal) -> None:
    for record in reversed(journal.data["moves"]):
        origin = context.layout.real(record["from"])
        destination = context.layout.real(record["to"])
        if not os.path.lexists(destination):
            continue
        if os.path.lexists(origin):
            raise SetupError(f"戻し先が空いていません: {record['from']}", step="restore")
        origin.parent.mkdir(parents=True, exist_ok=True)
        os.rename(destination, origin)


def prune_empty(path: Path) -> None:
    if not path.is_dir() or path.is_symlink():
        return
    for folder, _, _ in os.walk(path, topdown=False):
        if not os.listdir(folder):
            os.rmdir(folder)


def restart_old_runtime(context: Context, journal: Journal, runtime_factory) -> str:
    if not journal.data["frozen"]:
        return "旧コンテナの起動設定は控えていません(退避前に停止していた)。データと配置だけ戻しました"
    present = set(docker_lines(context, "network", "ls", "--format", "{{.Name}}"))
    for network in journal.data["networks"]:
        if network["name"] in present:
            continue
        arguments = ["network", "create", "--driver", network["driver"]]
        if network["internal"]:
            arguments.append("--internal")
        for key, value in sorted(network["labels"].items()):
            arguments += ["--label", f"{key}={value}"]
        docker(context, *arguments, network["name"], step="restore")
    runtime = runtime_factory(context)
    runtime.start(context.work_path("frozen-runtime.json"))
    runtime.enable_restart()
    return "旧環境を元のイメージと設定で起動しました"


def restore(context: Context, confirm: str, *, runtime_factory=production_runtime) -> dict:
    require_operator(context)
    plan = load_plan(context, confirm)
    if not context.exists("journal.json"):
        raise SetupError("実行記録がないため、戻すものはありません", step="restore")
    journal = Journal(context, plan["plan_id"])
    if journal.data["state"] == "FINALIZED":
        raise SetupError("finalize 済みの旧環境は削除されているため戻せません", step="restore")
    if journal.data["state"] == "RESTORED":
        context.say("この計画は復元済みです")
        return journal.data
    journal.data["state"] = "RESTORING"
    journal.save()
    # 中断した restore を再実行した時に、戻した旧データを「新しい版」と取り違えないよう一度だけ行う。
    if journal.data["install_started"] and not journal.data.get("new_state_set_aside"):
        context.say("新しい版のコンテナを取り除きます")
        ids = [item["id"] for item in containers(context)]
        if ids:
            docker(context, "rm", "-f", *ids, step="restore")
        for identifier in project_objects(context, "network"):
            docker(context, "network", "rm", identifier, step="restore")
        journal.data["kept_for_diagnosis"] = journal.data.get("kept_for_diagnosis", []) + \
            set_aside_new_state(context, plan)
        journal.data["new_state_set_aside"] = True
        journal.save()
    context.say("退避したファイルを元の場所へ戻します")
    for created in journal.data["created"]:
        path = context.layout.real(created)
        if context.layout.real(created + suffix(plan, "retired")).exists() or \
                not any(row["from"] == created for row in journal.data["moves"]):
            path.unlink(missing_ok=True)
    move_back(context, journal)
    for label in ("incoming", "retired"):
        leftover = context.layout.real(plan["model_dir"] + suffix(plan, label))
        if label == "incoming" and leftover.is_dir():
            # 写しただけの新しいモデル。持ち込み元が残っているので消してよい。
            shutil.rmtree(leftover)
        else:
            prune_empty(leftover)
    prune_empty(context.layout.real(INSTALL_ROOT + suffix(plan, "retired")))
    context.say("router を再起動します")
    restart_router(context, plan)
    stopped = journal.data.get("stop_started") or journal.data["install_started"]
    message = restart_old_runtime(context, journal, runtime_factory) if stopped else "旧環境は停止していません"
    context.say(message)
    journal.data["state"] = "RESTORED"
    journal.save()
    return journal.data


# --- 画面確認の合格後 ---------------------------------------------------------

def remove_tree(context: Context, path: str) -> None:
    require_narrow(path, "削除対象")
    real = context.layout.real(path)
    if real.is_symlink():
        raise SetupError(f"削除対象がシンボリックリンクです: {path}", step="finalize")
    if real.is_dir():
        shutil.rmtree(real)
    elif real.exists():
        real.unlink()


def images_in_use(context: Context) -> set[str]:
    used = {item["image"] for item in containers(context)}
    used.update(value for key, value in current_env(env_file(context)).items()
                if key.startswith(ENV_PREFIX) and key.endswith("_IMAGE") and value)
    return used


def finalize(context: Context, confirm: str, gate) -> dict:
    require_operator(context)
    plan = load_plan(context, confirm)
    journal = Journal(context, plan["plan_id"])
    if journal.data["state"] == "FINALIZED":
        return journal.data
    if journal.data["state"] != "INSTALLED_PENDING_SCREENS":
        raise SetupError(f"構築が完了していません: {journal.data['state']}", step="finalize")
    problems = gate(context)
    if problems:
        raise SetupError("画面確認が揃っていません: " + " / ".join(problems[:10]), step="finalize")
    removed, skipped = [], []
    roots = [INSTALL_ROOT, CONFIG_ROOT, DATA_ROOT, plan["model_dir"]]
    for root in roots:
        target = root + suffix(plan, "retired")
        if context.layout.real(target).exists():
            remove_tree(context, target)
            removed.append(target)
    if plan["preset_file"]:
        target = plan["preset_file"] + suffix(plan, "retired")
        if context.layout.real(target).exists():
            remove_tree(context, target)
            removed.append(target)
    for path in plan["remove_after_screens"]["extra_paths"]:
        assert_no_link(context.layout, path, "remove.extra_paths")
        remove_tree(context, path)
        removed.append(path)
    used = images_in_use(context)
    for reference in plan["remove_after_screens"]["images"]:
        if reference in used:
            continue
        done = docker(context, "image", "rm", reference, check=False)
        (removed if done.code == 0 else skipped).append("image " + reference)
    if plan["remove_after_screens"]["build_cache"]:
        docker(context, "builder", "prune", "-af", step="finalize", timeout=3600)
        removed.append("docker build cache")
    context.work_path("frozen-runtime.json").unlink(missing_ok=True)
    journal.data["state"] = "FINALIZED"
    journal.data["removed"] = removed
    journal.data["not_removed"] = skipped
    journal.save()
    return journal.data


def status(context: Context) -> dict:
    values = {}
    for name in ("inspect.json", "verify.json", "plan.json", "journal.json", "checks.json"):
        if context.exists(name):
            document = context.load(name)
            values[name] = document.get("status") or document.get("state") or document.get("plan_id") or "あり"
    values["compose_project"] = COMPOSE_PROJECT
    return values
