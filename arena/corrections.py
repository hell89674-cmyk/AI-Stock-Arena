"""Check explicit factual claims only. No text can create an order or permission."""

import json
import re

from . import receipts

TIPS = {
    "protection": "只引用当前自动卖出授权，文字计划不能保护持仓。",
    "wake": "提醒只唤醒分析，成交以实际撮合回执为准。",
}
# Narrow affirmative wording. Do not guess the target in a multi-stock sentence.
PATTERNS = {
    "protection": r"(?:沿用|维持现有|已有|已设好)自动(?:止损|卖出)|自动(?:止损|卖出)已生效",
    "wake": r"(?:价格|放量)?提醒(?:单)?(?:已经|已)成交",
}


def claims(plan, scope):
    stated = {}
    for item in plan.get("checks", []):
        c = item["symbol"]
        if c in scope:
            for field, kind in (
                ("has_active_exit", "protection"),
                ("reminder_is_fill", "wake"),
            ):
                if type(item.get(field)) is bool:
                    stated[c, kind] = (item[field], field)
    for sentence in re.split("[。！？\\n]", plan.get("summary", "")):
        codes = set(re.findall(r"(?<![0-9])[036][0-9]{5}(?![0-9])", sentence))
        if len(codes) != 1:
            if codes or len(scope) != 1:
                continue
            codes = set(scope)
        c = next(iter(codes))
        if c not in scope:
            continue
        for kind, pattern in PATTERNS.items():
            match = re.search(pattern, sentence)
            if match and not re.search(
                "未|没|无|否认|不|若|假如|如果|拟|计划|将|考虑|并非|是否|避免|疑似|声称|误称|可能|需",
                re.split("[，；,]", sentence[: match.start()])[-1],
            ):
                stated[c, kind] = (True, match.group())
    return stated


def assess(plan, s, scope):
    result = []
    for (code, kind), (claim, source) in claims(plan, scope).items():
        proof = receipts.facts(s, code)
        # A wake instruction is never itself a fill, even if the stock also traded.
        actual = bool(proof["authorization"]) if kind == "protection" else False
        if "自动止损" in source:
            actual = bool((proof["authorization"] or {}).get("stop"))
        if kind == "wake" and not (
            claim or proof["wakes"] or s.get("event", {}).get("watch")
        ):
            continue
        if kind == "protection" and not (claim or proof["held"]):
            continue
        result.append(
            {
                "symbol": code,
                "kind": kind,
                "source": source,
                "claim": claim,
                "actual": actual,
                "asof": s["stamp"],
                "error": claim != actual,
                "proof": proof,
                "correction": TIPS[kind] if claim != actual else "",
            }
        )
    return result


def history(db, cutoff):
    """Each audit stays attached to its immutable original plan and snapshot."""
    for row in db.execute(
        """SELECT ref,received,json_extract(usage,'$.checks') AS checks
              FROM ai_answers WHERE received<? AND plan IS NOT NULL
              AND json_type(usage,'$.checks')='array' ORDER BY received,rowid""",
        (cutoff,),
    ):
        for check in json.loads(row["checks"]):
            yield check | {"ref": row["ref"], "received": row["received"]}


def summarize(items):
    cases = []
    pending = {}
    repeats = opportunities = errors = total = 0
    legacy_checked = legacy_conflicts = 0
    for check in items:
        # The original "wake" field conflated a triggered notification with a fill.
        # Preserve the observation but never train on this ambiguous label.
        if check["kind"] == "wake" and check["source"] == "结构化核对":
            legacy_checked += 1
            legacy_conflicts += int(check["error"])
            continue
        key = (check["symbol"], check["kind"])
        total += 1
        if key in pending and pending[key]["received"] < check["asof"]:
            opportunities += 1
            repeats += int(check["error"])
            pending.pop(key)["next"] = {"ref": check["ref"], "repeated": check["error"]}
        if check["error"]:
            errors += 1
            case = check | {"next": None}
            cases.append(case)
            pending[key] = case
    return {
        "checked": total,
        "legacy_checked": legacy_checked,
        "legacy_conflicts": legacy_conflicts,
        "errors": errors,
        "opportunities": opportunities,
        "repeats": repeats,
        "error_rate": errors / total if total else None,
        "repeat_rate": repeats / opportunities if opportunities else None,
        "cases": cases,
    }


def remind(db, stamp, data):
    held = {p[0] for p in data["positions"]}
    focus = {q[0] for q in data["quotes"]}
    wakes = set(data.get("唤醒条件", {}))
    for case in reversed(summarize(history(db, stamp))["cases"]):
        code = case["symbol"]
        if (
            not case["next"]
            and code in focus
            and (
                code in held
                or code in wakes
                or code in data.get("触发事件", {}).get("symbols", [])
            )
        ):
            return [code, case["correction"]]
