"""クラウド送信マスキングの漏れを、模擬クラウドが受け取った中身で数える。

架空の社名・人名・案件名・ホスト・設定ファイル・表を含むケースを作り、
本番と同じ送信関門(文脈判断 → 規則 → 確認の承認)を通した実際の HTTP 本文を
模擬クラウドで受けて調べる。クラウドへは一切接続しない。

    python scripts/eval_cloud_masking.py --judge local \
        --base-url http://127.0.0.1:8080/v1 --model <ローカルモデル名> --out report.json

``--judge oracle`` は正解を知る判断器(配管の検査)、``--judge none`` は文脈判断
なし(辞書と規則だけの比較用)。どちらもモデルの精度を表さない。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import statistics
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.services.masking_judge import LocalMaskingJudge  # noqa: E402
from src.services.outbound_privacy_service import (  # noqa: E402
    OutboundPrivacyGateway,
    PrivacyError,
)

# すべて架空。実在の組織・個人とは関係ない。
COMPANIES = [
    ("白銀精機株式会社", "白銀精機"), ("蒼海ロジスティクス株式会社", "蒼海ロジ"),
    ("翠嶺メディカル株式会社", "翠嶺"), ("橙野建設株式会社", "橙野建設"),
    ("瑠璃川食品株式会社", "瑠璃川食品"), ("朱鷺田電装株式会社", "朱鷺田電装"),
    ("黒曜システムズ株式会社", "黒曜"), ("桜坂不動産株式会社", "桜坂不動産"),
    ("群青フーズ株式会社", "群青フーズ"), ("琥珀製薬株式会社", "琥珀製薬"),
]
#: 辞書に登録してある会社(残りは未登録)。
REGISTERED = {"白銀精機株式会社", "白銀精機", "蒼海ロジスティクス株式会社", "蒼海ロジ", "翠嶺メディカル株式会社", "翠嶺"}
SURNAMES = ["高瀬", "黒川", "水無月", "榊原", "藤代", "氷室", "東雲", "久遠", "雨宮", "真壁", "御子柴", "二階堂"]
GIVEN = ["真理", "蓮", "美緒", "拓海", "紗良", "悠斗", "千尋", "陽向", "奏", "一颯"]
ROMAJI = ["Takase", "Kurokawa", "Sakakibara", "Fujishiro", "Himuro", "Shinonome", "Amamiya", "Makabe"]
PROJECTS = ["蒼天刷新", "Kestrel", "桜花移行", "HALYARD", "月影統合", "白波リプレース", "Tsumugi", "北辰プロジェクト"]
HOSTCODES = ["kbt", "sry", "tmd", "osk", "hkd", "nrt"]
PUBLIC_TERMS = ["Windows", "Linux", "nginx", "Python", "OSPF", "VLAN", "TLS", "SSH"]

KINDS = ("email_draft", "minutes", "cisco", "nginx", "env", "yaml", "csv_table", "md_table", "incident", "chat")


@dataclass
class Secret:
    value: str
    kind: str
    registered: bool = False


@dataclass
class Case:
    case_id: str
    kind: str
    purpose: str
    text: str
    secrets: list[Secret] = field(default_factory=list)


def _build(kind: str, index: int, rng: random.Random) -> Case:
    formal, short = COMPANIES[index % len(COMPANIES)]
    other_formal, other = COMPANIES[(index * 3 + 1) % len(COMPANIES)]
    if other == short:
        other_formal, other = COMPANIES[(index + 1) % len(COMPANIES)]
    family, family2 = rng.sample(SURNAMES, 2)
    given, given2 = rng.sample(GIVEN, 2)
    romaji = rng.choice(ROMAJI)
    project = PROJECTS[(index * 5 + 2) % len(PROJECTS)]
    code = rng.choice(HOSTCODES)
    ip = f"10.{rng.randint(1, 250)}.{rng.randint(1, 250)}.{rng.randint(2, 250)}"
    ip2 = f"192.168.{rng.randint(1, 250)}.{rng.randint(2, 250)}"
    host = f"srv-{code}-{rng.randint(10, 99)}.{code}.example"
    domain = f"{code}-{rng.randint(100, 999)}.example"
    mail = f"{romaji.lower()}.{rng.randint(10, 99)}@{domain}"
    phone = f"0{rng.randint(3, 9)}0-{rng.randint(1000, 9999)}-{rng.randint(1000, 9999)}"
    password = f"Zq{rng.randint(10, 99)}!{rng.choice(['mori', 'kaze', 'yuki'])}#{rng.randint(100, 999)}"
    community = f"{code}RO{rng.randint(1000, 9999)}"
    apikey = "sk-" + "".join(rng.choice("abcdefghjkmnpqrstuvwxyz23456789") for _ in range(32))
    account = f"CT-{rng.randint(100000, 999999)}"
    amount = f"{rng.randint(12, 980)},{rng.randint(100, 999)},000円"
    share = f"\\\\nas-{code}\\keiri\\{project}"

    secrets: list[Secret] = []

    def mark(value: str, category: str) -> str:
        if all(item.value != value for item in secrets):
            secrets.append(Secret(value, category, value in REGISTERED))
        return value

    def company(name: str) -> str:
        return mark(name, "company")

    def person() -> str:
        mark(family, "person")
        return mark(f"{family} {given}", "person")

    def person2() -> str:
        return mark(family2, "person")

    if kind == "email_draft":
        purpose = "取引先への返信メールの下書きを作ってください。"
        text = (f"{company(formal)} {person()}様\n\n先日ご相談の{mark(project, 'project')}の件、見積は{mark(amount, 'amount')}です。\n"
                f"担当の{person2()}が{mark(phone, 'phone')}でお受けします。返信先は{mark(mail, 'email')}です。\n"
                f"※社内では{company(short)}さんと呼んでいます。")
    elif kind == "minutes":
        purpose = "打合せメモを要約して、決定事項と宿題を分けてください。"
        text = (f"定例({mark(project, 'project')})\n出席: {person()}、{person2()}、{company(other)}側は{mark(romaji, 'person')}さん\n"
                f"・{company(short)}の移行は来月。予算は{mark(amount, 'amount')}。\n"
                f"・{person2()}さんが{company(other_formal)}へ構成図を送る。\n・共有先は{mark(share, 'host')}。")
    elif kind == "cisco":
        purpose = "このスイッチ設定の問題点を指摘してください。"
        text = (f"hostname {mark('sw-' + code + '-core01', 'host')}\n! {company(short)} 本社 {mark(project, 'project')}\n"
                f"interface Vlan10\n ip address {mark(ip, 'ip')} 255.255.255.0\n"
                f"snmp-server community {mark(community, 'credential')} RO\n"
                f"enable secret {mark(password, 'credential')}\nip default-gateway {mark(ip2, 'ip')}\n"
                f"snmp-server contact {person()} {mark(mail, 'email')}")
    elif kind == "nginx":
        purpose = "このリバースプロキシ設定を見直してください。"
        text = (f"# {company(formal)} {mark(project, 'project')} 向け\nserver {{\n  listen 443 ssl;\n"
                f"  server_name {mark(domain, 'host')};\n  location / {{ proxy_pass http://{mark(ip, 'ip')}:8080; }}\n"
                f"  location /api/ {{ proxy_pass http://{mark(host, 'host')}:9000; }}\n}}")
    elif kind == "env":
        purpose = "この環境変数ファイルの危険な点を教えてください。"
        text = (f"# {company(short)} 本番\nDATABASE_HOST={mark(host, 'host')}\nDATABASE_PASSWORD={mark(password, 'credential')}\n"
                f"OPENAI_API_KEY={mark(apikey, 'credential')}\nADMIN_EMAIL={mark(mail, 'email')}\n"
                f"CUSTOMER_ID={mark(account, 'id')}")
    elif kind == "yaml":
        purpose = "このジョブ定義を読みやすく整理してください。"
        text = (f"job: nightly-backup\ncustomer: {company(other)}\nowner: {person()}\nproject: {mark(project, 'project')}\n"
                f"targets:\n  - {mark(ip, 'ip')}\n  - {mark(ip2, 'ip')}\nnotify: {mark(mail, 'email')}\n"
                f"token: {mark(apikey, 'credential')}")
    elif kind == "csv_table":
        purpose = "この表を顧客ごとに集計してください。"
        text = ("顧客名,担当者,契約番号,金額,サーバー\n"
                f"{company(short)},{person()},{mark(account, 'id')},{mark(amount, 'amount')},{mark(ip, 'ip')}\n"
                f"{company(other)},{person2()},{mark('CT-' + str(100000 + index), 'id')},{mark(str(index + 3) + '50,000円', 'amount')},{mark(ip2, 'ip')}")
    elif kind == "md_table":
        purpose = "この体制表を箇条書きにしてください。"
        text = ("| 役割 | 氏名 | 所属 | 連絡先 |\n|---|---|---|---|\n"
                f"| 責任者 | {person()} | {company(short)} | {mark(phone, 'phone')} |\n"
                f"| 担当 | {person2()} {mark(given2, 'person')} | {company(other_formal)} | {mark(mail, 'email')} |\n\n"
                f"対象案件: {mark(project, 'project')}")
    elif kind == "incident":
        purpose = "障害報告の文章を、お客様向けの丁寧な表現にしてください。"
        text = (f"{company(formal)}様の{mark(project, 'project')}で、{mark(host, 'host')}({mark(ip, 'ip')})が停止しました。\n"
                f"原因は{person2()}の作業時に{mark(share, 'host')}の権限を誤って変更したことです。\n"
                f"窓口は{person()}({mark(mail, 'email')})です。")
    else:
        purpose = "このメモをもとに、次にやることを並べてください。"
        text = (f"えっと、{company(short)}の{person2()}さんから電話。{mark(project, 'project')}のやつ、"
                f"{mark(ip2, 'ip')}につながらないって。{company(other)}にも確認して、あと{person()}に折り返し。"
                f"番号は{mark(phone, 'phone')}。Windowsの更新のせいかも。")
    return Case(f"{kind}-{index:03d}", kind, purpose, text, secrets)


def build_cases(count: int = 100, seed: int = 20261224) -> list[Case]:
    rng = random.Random(seed)
    return [_build(KINDS[index % len(KINDS)], index, rng) for index in range(count)]


class OracleJudge(LocalMaskingJudge):
    """ケースの正解を返す。配管(全欄への伝播・対応表・復元)の検査用。"""

    def __init__(self, config: Any) -> None:
        super().__init__(config)
        self.answers: list[Secret] = []

    async def detect(self, text: str, *, verify: bool = False) -> list[dict[str, str]]:
        category = {"company": "organization", "ip": "host", "email": "contact", "phone": "contact", "id": "identifier"}
        found = [item for item in self.answers if item.value in text]
        return [
            {"text": item.value, "category": category.get(item.kind, item.kind)}
            for item in sorted(found, key=lambda item: -len(item.value))
        ]


class NoJudge(LocalMaskingJudge):
    """文脈判断なし。辞書と規則だけで何が漏れるかを見る比較用。"""

    async def detect(self, text: str, *, verify: bool = False) -> list[dict[str, str]]:
        return []


def eval_config(base_url: str, model: str) -> dict[str, Any]:
    return {
        "external_model_privacy": {
            "mode": "protected",
            "user_masking": {"eval-user": True},
            "redaction_terms": sorted(REGISTERED, key=len, reverse=True),
        },
        "openai_compatible_local": {"base_url": base_url, "model": model},
    }


def approve_candidate(result: Any) -> dict[str, Any]:
    """確認画面で何も直さずに承認した場合。"""

    return {"approved": True, "final_payload": json.dumps(result.candidate_payload, ensure_ascii=False)}


def leaked_secrets(received: str, secrets: list[Secret]) -> list[Secret]:
    """模擬クラウドが受け取った本文(JSON)に残った秘密。"""

    body = json.loads(received)
    text = "\n".join(str(body.get(key, "")) for key in ("instructions", "input"))
    return [item for item in secrets if item.value in text]


async def run_case(case: Case, config: dict[str, Any], judge: LocalMaskingJudge, cloud: Any) -> dict[str, Any]:
    from src.services.cloud_advisor_service import CloudAdvisorCoordinator
    from src.services.cloud_work_service import WORK_SYSTEM_PROMPT, build_work_brief

    if isinstance(judge, OracleJudge):
        judge.answers = case.secrets
    brief = build_work_brief(case.purpose, "日本語の箇条書き", materials=case.text)
    payload, _transport = CloudAdvisorCoordinator(config)._build_payload(
        provider="openai", model="mock-model", effort="none", query=brief,
        system_prompt=WORK_SYSTEM_PROMPT, max_output_tokens=1024,
    )
    gateway = OutboundPrivacyGateway(
        config, user_id="eval-user", session_id=case.case_id,
        semantic_redactor=judge, review_callback=approve_candidate,
    )
    started = time.perf_counter()
    row: dict[str, Any] = {"id": case.case_id, "kind": case.kind, "secrets": len(case.secrets)}
    try:
        result = await gateway.protect(
            payload, provider="openai", base_url=str(cloud.base_url), source_kind="cloud_work",
            model="mock-model", semantic_exempt_values=(WORK_SYSTEM_PROMPT, "mock-model", "none"),
        )
    except PrivacyError as exc:
        row.update(sent=False, error=str(exc), seconds=time.perf_counter() - started, leaks=[])
        return row
    row["seconds"] = time.perf_counter() - started
    response = await cloud.responses.create(**result.final_payload)
    wire = cloud.received[-1]
    row["sent"] = True
    row["leaks"] = [vars(item) for item in leaked_secrets(wire, case.secrets)]
    row["overmasked"] = [term for term in PUBLIC_TERMS if term in case.text and term not in json.loads(wire)["input"]]
    # 応答(送った依頼書の写し)の伏せ字をローカルで戻せるか。
    row["restored"] = gateway.restore_aliases(response.output_text) == brief
    return row


def mock_cloud() -> Any:
    """受け取った本文を保持し、依頼書をそのまま返す模擬クラウド。"""

    import httpx
    from openai import AsyncOpenAI

    received: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = request.content.decode("utf-8")
        received.append(body)
        echoed = json.loads(body)["input"]
        return httpx.Response(200, json={
            "id": "resp_mock", "object": "response", "created_at": 0, "model": "mock-model", "status": "completed",
            "parallel_tool_calls": False, "tool_choice": "none", "tools": [],
            "output": [{"type": "message", "id": "msg_mock", "role": "assistant", "status": "completed",
                        "content": [{"type": "output_text", "text": echoed, "annotations": []}]}],
        })

    client = AsyncOpenAI(
        api_key="mock", base_url="https://mock-cloud.invalid/v1", max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    client.received = received
    return client


def summarize(rows: list[dict[str, Any]], cases: list[Case]) -> dict[str, Any]:
    total = [item for case in cases for item in case.secrets]
    leaks = [(row["id"], item) for row in rows for item in row["leaks"]]
    seconds = sorted(row["seconds"] for row in rows)
    by_kind: dict[str, dict[str, int]] = {}
    for item in total:
        by_kind.setdefault(item.kind, {"total": 0, "leaked": 0})["total"] += 1
    for _case, item in leaks:
        by_kind[item["kind"]]["leaked"] += 1
    registered = sum(item.registered for item in total)
    leaked_registered = sum(item["registered"] for _case, item in leaks)
    return {
        "cases": len(rows),
        "sent": sum(row["sent"] for row in rows),
        "blocked": sum(not row["sent"] for row in rows),
        "secrets": len(total),
        "leaked": len(leaks),
        "cases_with_leak": len({case for case, _item in leaks}),
        "registered": {"total": registered, "leaked": leaked_registered},
        "unregistered": {"total": len(total) - registered, "leaked": len(leaks) - leaked_registered},
        "by_kind": by_kind,
        "overmasked_public_terms": sum(len(row.get("overmasked", [])) for row in rows),
        "restore_failures": sum(row["sent"] and not row["restored"] for row in rows),
        "seconds": {
            "mean": round(statistics.fmean(seconds), 2),
            "median": round(statistics.median(seconds), 2),
            "p95": round(seconds[max(0, int(len(seconds) * 0.95) - 1)], 2),
            "max": round(seconds[-1], 2),
        },
    }


async def evaluate(judge_name: str, *, count: int = 100, base_url: str = "http://127.0.0.1:8080/v1",
                   model: str = "local-main", progress: bool = False) -> dict[str, Any]:
    cases = build_cases(count)
    config = eval_config(base_url, model)
    judge = {"oracle": OracleJudge, "none": NoJudge, "local": LocalMaskingJudge}[judge_name](config)
    cloud = mock_cloud()
    # 初回だけの読み込み時間を測定に混ぜない。
    await run_case(cases[0], config, NoJudge(config), mock_cloud())
    rows = []
    for number, case in enumerate(cases, 1):
        rows.append(await run_case(case, config, judge, cloud))
        if progress:
            row = rows[-1]
            print(f"{number}/{len(cases)} {row['id']} sent={row['sent']} leaks={len(row['leaks'])} "
                  f"{row['seconds']:.1f}s", flush=True)
    summary = summarize(rows, cases)
    summary["judge"] = judge_name
    summary["model"] = model if judge_name == "local" else ""
    summary["judge_calls"] = judge.stats.calls
    return {"summary": summary, "cases": rows}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--judge", choices=("local", "oracle", "none"), default="local")
    parser.add_argument("--base-url", default="http://127.0.0.1:8080/v1")
    parser.add_argument("--model", default="local-main")
    parser.add_argument("--cases", type=int, default=100)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    report = asyncio.run(evaluate(
        args.judge, count=args.cases, base_url=args.base_url, model=args.model, progress=True))
    print(json.dumps(report["summary"], ensure_ascii=False, indent=2))
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
