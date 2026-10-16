#!/usr/bin/env python3
"""Maintain versioned hypotheses from unique, dated evidence with replay-safe views."""

import argparse
import copy
import fcntl
import json
from datetime import date, timedelta
from pathlib import Path

from monitor_core import digest, load_config, read_json, write_atomic, write_json


def validate_event(event):
    required = ("signal_key", "version", "statement", "direction", "summary", "dimension",
                "evidence", "source", "criterion", "claim_kind")
    if any(not event.get(key) for key in required):
        raise ValueError("Evidence requires a versioned claim, criterion and source")
    if event["direction"] not in {"support", "contradict"}:
        raise ValueError("Evidence direction must be support or contradict")
    source = event["source"]
    for key in ("mcp", "tool", "entity", "scope", "observed_at", "payload", "reference"):
        if key not in source or source[key] in (None, ""):
            raise ValueError(f"Missing source.{key}")
    if source["mcp"] not in {"sellersprite-mcp", "sorftime_mcp"}:
        raise ValueError("Unsupported evidence source")
    date.fromisoformat(source["observed_at"][:10])
    if event["claim_kind"] not in {"observable", "causal", "financial"}:
        raise ValueError("Unknown claim kind")
    if source.get("type") == "review":
        polarity, expected = source.get("polarity"), event.get("claim_polarity")
        if polarity not in {"positive", "negative", "mixed"} or expected not in {"positive", "negative"}:
            raise ValueError("Review evidence requires explicit theme polarity")
        if polarity == "mixed" or ((polarity == expected) != (event["direction"] == "support")):
            raise ValueError("Review polarity conflicts with evidence direction")
    # Retrieval date and daily/weekly cadence must not create independent evidence.
    source_id = digest({k: source.get(k) for k in
                        ("mcp", "tool", "entity", "scope", "observed_at", "payload")})
    return digest([event["signal_key"], event["version"], source_id]), source_id


def evaluate(item, as_of, threshold=3, horizon=45, min_span=7):
    start = as_of - timedelta(days=horizon)
    events = [e for e in item.get("events_v2", [])
              if start <= date.fromisoformat(e["source"]["observed_at"][:10]) <= as_of]
    support = [e for e in events if e["direction"] == "support"]
    counter = [e for e in events if e["direction"] == "contradict"]

    def sufficient(rows):
        days = sorted({e["source"]["observed_at"][:10] for e in rows})
        return (len(days) >= threshold and
                (date.fromisoformat(days[-1]) - date.fromisoformat(days[0])).days >= min_span)

    item.update(evidence_count=len(support), contradiction_count=len(counter),
                independent_support_dates=len({e["source"]["observed_at"][:10] for e in support}),
                independent_counter_dates=len({e["source"]["observed_at"][:10] for e in counter}),
                last_reviewed=as_of.isoformat(), next_review=(as_of + timedelta(days=7)).isoformat(),
                confidence="low")
    if item.get("status") == "archived":
        return
    if not events:
        item["status"] = "watching" if item.get("legacy") or item.get("events_v2") else "new"
        item["assessment"] = "needs_revalidation"
    elif support and counter:
        item["status"], item["assessment"] = "watching", "conflicting_evidence"
    elif sufficient(counter):
        item["status"], item["assessment"] = "reversed", "counterevidence_threshold_met"
        item["confidence"] = "medium"
    elif sufficient(support) and item.get("claim_kind") == "observable":
        item["status"], item["assessment"] = "confirmed", "observable_only_not_causal"
        item["confidence"] = "medium"
    else:
        item["status"] = "new" if len(events) == 1 and not item.get("legacy") else "watching"
        item["assessment"] = "insufficient_independent_evidence"


def migrate(data, run_date):
    if data.get("schema_version") == 2:
        return False
    for item in data.get("hypotheses", []):
        item["legacy"] = {key: copy.deepcopy(item.get(key)) for key in
                          ("status", "confidence", "evidence_count", "contradiction_count", "last_reviewed")}
        item.update(version=1, claim_kind="causal", events_v2=[],
                    criterion="历史证据缺少事件 ID，需重新审查；旧记录保留，不计入新阈值。",
                    audit_note="旧 confirmed 不代表新机制确认；拆分父子体、评论变体及曝光/转化后重新立项。")
        if item.get("status") != "archived":
            item["status"] = "watching"
        evaluate(item, date.fromisoformat(run_date))
    data.update(schema_version=2, migrated_at=run_date)
    return True


def merge_event(data, event, event_id, source_id):
    item = next((x for x in data["hypotheses"] if x["id"] == event["signal_key"]), None)
    if item is None:
        item = {"id": event["signal_key"], "version": event["version"], "statement": event["statement"],
                "claim_kind": event["claim_kind"], "criterion": event["criterion"], "status": "new", "events_v2": []}
        data["hypotheses"].append(item)
    if any(item.get(k) != event[k] for k in ("version", "statement", "criterion", "claim_kind")):
        raise ValueError("Claim meaning changed: create a new signal_key/version")
    existing = next((x for x in item["events_v2"] if x["event_id"] == event_id), None)
    if existing:
        if existing["direction"] != event["direction"]:
            raise ValueError("Same source cannot be counted in opposite directions")
        return False
    item["events_v2"].append({**event, "event_id": event_id, "source_id": source_id})
    return True


def update(workspace, task_id, events, run_date, migrate_legacy=False):
    workspace = Path(workspace)
    config = load_config(workspace, task_id)
    mem = config["memory"]
    state_path = workspace / mem["hypotheses_doc"]
    ledger_path = workspace / mem["signal_ledger"]
    rolling_path = workspace / mem["rolling_memory_doc"]
    current_path = workspace / mem.get("current_state_doc", f"memory/{task_id}/current-state.md")
    state_path.parent.mkdir(parents=True, exist_ok=True)
    with state_path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = read_json(state_path) if state_path.exists() else {"schema_version": 2, "task_id": task_id, "hypotheses": []}
        if data.get("schema_version") != 2:
            if not migrate_legacy:
                raise ValueError("Legacy memory requires explicit --migrate-legacy")
            backup = state_path.with_name(f"hypotheses.pre-v2-{run_date}.json")
            if not backup.exists():
                write_json(backup, data)
            migrate(data, run_date)
        ledger_text = ledger_path.read_text() if ledger_path.exists() else ""
        ledger = [json.loads(line) for line in ledger_text.splitlines() if line.strip()]
        known = {}
        # Replay repairs interruption after ledger commit but before view writes.
        for record in ledger:
            if record.get("schema_version") == 2:
                known[record["event_id"]] = record
                merge_event(data, record["event"], record["event_id"], record["source_id"])
        added = []
        for event in events:
            event_id, source_id = validate_event(event)
            if event["source"]["mcp"] != config["mcp"]:
                raise ValueError("Evidence source differs from task")
            if date.fromisoformat(event["source"]["observed_at"][:10]) > date.fromisoformat(run_date):
                raise ValueError("Future source evidence")
            merge_event(data, event, event_id, source_id)
            if event_id not in known:
                record = {"schema_version": 2, "event_id": event_id, "source_id": source_id,
                          "date": run_date, "signal_key": event["signal_key"], "event": event}
                added.append(record)
                known[event_id] = record
        for item in data["hypotheses"]:
            evaluate(item, date.fromisoformat(run_date), mem.get("signal_confirmation_threshold", 3),
                     mem.get("evidence_max_age_days", 45), mem.get("min_independent_span_days", 7))
        data["updated_at"] = run_date
        if added:
            write_atomic(ledger_path, ledger_text.rstrip() + ("\n" if ledger_text.strip() else "") +
                         "".join(json.dumps(x, ensure_ascii=False, sort_keys=True) + "\n" for x in added))
        write_json(state_path, data)
        lines = [f"# {task_id} 当前判断", "", f"复核日期：{run_date}。历史计数保留，但不参与 v2 确认。", "",
                 "| 假设 | 状态 | 独立支持日 / 反证日 | 证据边界 |", "| --- | --- | --- | --- |"]
        for item in data["hypotheses"]:
            lines.append(f"| {item['id']} | {item['status']} | {item.get('independent_support_dates', 0)} / "
                         f"{item.get('independent_counter_dates', 0)} | {item.get('assessment', 'unknown')} |")
        write_atomic(current_path, "\n".join(lines) + "\n")
        rolling = rolling_path.read_text() if rolling_path.exists() else "# 长期记忆\n"
        marker = "<!-- memory-v2-migration -->"
        if marker not in rolling:
            rolling += (f"\n{marker}\n## {run_date} 证据机制升级\n\n"
                        "历史记录保留供审计，旧 confirmed 和累计次数不再视作有效确认。"
                        "当前结论以 current-state.md 与 v2 事件为准。父体月销不等于子体销量；"
                        "ABA 周排名日期不等于流量查询窗口；未知盈利维度不评分。\n")
        for record in known.values():
            marker = f"<!-- event:{record['event_id']} -->"
            if marker not in rolling:
                event = record["event"]
                rolling += f"\n{marker}\n- {record['date']} {event['signal_key']}: {event['summary']}。{event['evidence']}\n"
        write_atomic(rolling_path, rolling)
        return {"added": len(added), "duplicates": len(events) - len(added),
                "hypotheses": len(data["hypotheses"]), "state_path": str(current_path)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--date", default=date.today().isoformat())
    parser.add_argument("--events", help="JSON array of sourced, versioned evidence events")
    parser.add_argument("--migrate-legacy", action="store_true")
    args = parser.parse_args()
    print(json.dumps(update(args.workspace, args.task_id, read_json(args.events) if args.events else [],
                            args.date, args.migrate_legacy), ensure_ascii=False))


if __name__ == "__main__":
    main()
