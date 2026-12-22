#!/usr/bin/env python3
"""Publish validated MCP bundles, append-only reports and action outcomes."""

import argparse
import fcntl
import json
import statistics
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from monitor_core import build_snapshot, digest, keyword_diff, load_config, read_json, write_atomic, write_json
from update_memory import update


def assess_alerts(snapshot, history, config):
    """Use comparable full sets and independent days, never an uncalibrated 100-word line."""
    today = date.fromisoformat(snapshot["date"])
    policy = config.get("alerts", {})
    by_date = {}
    for item in history:
        if item.get("schema_version") != 2:
            continue
        elapsed = (today - date.fromisoformat(item["date"])).days
        traffic = item.get("traffic", {})
        if (item.get("schema_version") == 2 and 0 < elapsed <= policy.get("baseline_days", 28)
                and traffic.get("complete") and traffic.get("window") == snapshot["traffic"]["window"]
                and traffic.get("query_month") == snapshot["traffic"]["query_month"]
                and item["product"]["parent_asin"] == snapshot["product"]["parent_asin"]):
            by_date[item["date"]] = item
    by_source = {}
    for item in sorted(by_date.values(), key=lambda x: x["date"]):
        by_source[item["traffic"]["fingerprint"]] = item
    previous = sorted(by_source.values(), key=lambda x: x["date"])
    result = {"calibration": "provisional_not_backtested", "baseline_days_observed": len(previous),
              "keyword_alert": False, "should_notify": False, "status": "insufficient_baseline"}
    if not snapshot["traffic"]["complete"]:
        sampled = snapshot.get("collection_mode") == "light" and snapshot["traffic"]["retrieved_count"] > 0
        result.update(status="sampled_daily" if sampled else "partial_data", should_notify=not sampled)
    if snapshot["traffic"]["complete"] and len(previous) >= policy.get("minimum_baseline_observations", 3):
        median = statistics.median(x["traffic"]["total"] for x in previous)
        ratio = snapshot["traffic"]["total"] / median - 1 if median else None
        candidate = ratio is not None and ratio <= -policy.get("keyword_drop_ratio", .25)
        last = previous[-1]
        independent = snapshot["traffic"]["fingerprint"] != last["traffic"]["fingerprint"]
        persistent = last.get("alerts", {}).get("candidate", False)
        result.update(status="evaluated", baseline_median=median, relative_change=ratio,
                      candidate=candidate, keyword_alert=bool(candidate and persistent and independent),
                      should_notify=bool(candidate and persistent and independent))
    # Out of stock there is no price: nothing to compare that day, and it is not what later days compare with.
    priced = [x for x in history if x.get("schema_version") == 2 and x["date"] < snapshot["date"]
              and x["product"]["parent_asin"] == snapshot["product"]["parent_asin"] and x["product"].get("price_child")]
    price = snapshot["product"]["price_child"] if priced else None
    if price:  # Zero is shown as it came, but it is no price to compare with.
        latest = max(priced, key=lambda x: (x["date"], x["collected_at"]))
        old_price = latest["product"]["price_child"]
        price_change = abs(price / old_price - 1)
        if price_change:
            result["price_change"] = {"since": latest["date"], "from": old_price, "to": price}
        result["price_alert"] = price_change >= policy.get("price_change_ratio", .05)
        result["should_notify"] |= result["price_alert"]
    return result


def with_report(text, marker, body, complete=False, own=()):
    """The document with this report added, or None when the one already under its marker stays.

    A period report with complete keywords takes the place of an incomplete one. Reports from before the
    完整/不完整 tag count as incomplete when their two numbers differ, such as "0 / None".
    own: the action lines the replaced report ended with. Everything else written under it stays.
    """
    if marker not in text:
        return text.rstrip() + f"\n\n{marker}\n{body.rstrip()}\n"
    # A period report ends with one line under the last heading. Of what follows, only the action lines are ours.
    last = "监控效用" if "monthly" in marker else "策略与结果"
    old = complete and re.search(re.escape(marker) + r"\n### .*?\n关键词(?:完整)?采集：(\S+) / (\S+?)(?:（(完整|不完整)）)?；"
                                 r".*?\n#### " + last + r"\n\n[^\n]+", text, re.S)
    if not old or "\n<!-- " in old.group():
        return None
    done, total, tag = old.groups()
    if tag == "完整" or (not tag and done == total):
        return None
    rest = text[old.end():]
    end = re.search(r"\n(?=#|<!-- )|$(?!\n)", rest).start()
    kept = "\n".join(line for line in rest[:end].split("\n") if line not in own)
    return text[:old.start()] + f"{marker}\n{body.rstrip()}" + kept + rest[end:]


def append_once(path, marker, body):
    path = Path(path)
    text = with_report(path.read_text() if path.exists() else "", marker, body)
    if text is None:
        return False
    write_atomic(path, text)
    return True


def reports_due(config, day):
    """The period reports a run on this day owes."""
    due = []
    if "weekly" in config.get("cadences", []) and day.weekday() == config.get("reporting", {}).get("weekly_weekday", 0):
        due.append("weekly")
    if day.day == config.get("reporting", {}).get("monthly_day", 1):
        due.append("monthly")
    return due


def period_marker(cadence, day):
    return f"<!-- weekly:{day} -->" if cadence == "weekly" else f"<!-- monthly:{day[:7]} -->"


def period_written(workspace, config, cadence, day):
    document = workspace / (config["outputs"].get(f"{cadence}_doc") or "")
    return document.is_file() and period_marker(cadence, day) in document.read_text()


def record_actions(path, actions, run_date):
    path = Path(path)
    text = path.read_text() if path.exists() else ""
    records = [json.loads(line) for line in text.split("\n") if line.strip()]
    known = {r["event_id"] for r in records}
    for action in actions:
        for field in ("id", "status", "owner", "trigger", "action", "baseline", "metric", "acceptance", "review_on"):
            if not action.get(field):
                raise ValueError(f"Missing action.{field}")
        if action["status"] not in {"proposed", "blocked", "in_progress", "completed", "rejected"}:
            raise ValueError("Invalid action status")
        date.fromisoformat(action["review_on"])
        if action["status"] == "completed" and (not action.get("execution_evidence") or not action.get("outcome")):
            raise ValueError("Completed actions need execution evidence and measured outcome")
        event_id = digest(action)
        if event_id not in known:
            records.append({"schema_version": 2, "event_id": event_id, "recorded_at": run_date, **action})
            known.add(event_id)
    write_atomic(path, "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in records))
    latest = {}
    for record in records:
        latest[record["id"]] = record
    return list(latest.values())


def shown(value, form="{}"):
    return "未知" if value is None else form.format(value)


def one_line(text):
    return re.sub(r"\s*[\r\n]\s*", " ", str(text).strip())


def action_line(action):
    return (f"- {action['id']} / {action['status']}：{action['action']}；验收：{action['acceptance']}；"
            f"结果：{action.get('outcome') or '未验证'}。")


def written_action_lines(weekly_path):
    """The action lines of the weekly report already written for this date, also as earlier versions broke them."""
    actions = read_json(weekly_path).get("actions", [])[:3] if weekly_path.exists() else []
    return {x for line in map(action_line, actions) for x in (one_line(line), *line.split("\n")) if x}


def late_note(snapshot, config):
    """When the data was really retrieved, if that is not the day the report is for."""
    zone = config.get("collection", {}).get("source_calendar_timezone", "Asia/Shanghai")
    try:
        moment = datetime.fromisoformat(snapshot["collected_at"].replace("Z", "+00:00"))
        day = str((moment.astimezone(ZoneInfo(zone)) if moment.tzinfo else moment).date())
    except (ArithmeticError, AttributeError, LookupError, OSError, TypeError, ValueError):
        # An unreadable time or zone only costs the note.
        return ""
    return "" if day == snapshot["date"] else f"数据实际是 {day} 取的（按 {zone}）"


def daily_report(snapshot, snapshot_path):
    p, traffic = snapshot["product"], snapshot["traffic"]
    findings = snapshot.get("findings", [])
    baseline = snapshot["baseline"]
    total = "未知" if traffic["total"] is None else traffic["total"]
    lines = [f"### {snapshot['date']} / {snapshot['run_id']}", "",
             f"**结论：{snapshot['headline']}**", "",
             f"对比基线：{baseline.get('date') or '首次建档'}；数据源：sellersprite-mcp；站点：{snapshot['marketplace']}。",
             "本次是采集时点快照；关键词默认近 30 天，ABA 周排名日期另存；月销量估计属于父体。", "",
             "| 指标 | 本次 | 口径 |", "| --- | --- | --- |",
             f"| 子体价格 | {shown(p['price_child'], '${:.2f}')} | {p['asin']} |",
             f"| 父体月销量估计 | {shown(p['monthly_units_parent_estimate'])} | {p['parent_asin']}；非真实订单 |",
             f"| 子体近 30 日销量源值 | {shown(p['child_units_30d_source_value'])} | amzUnit；保留平台估计/档位局限 |",
             f"| BSR | detail {shown(p['bsr_detail'])} / lookup {shown(p['bsr_lookup'])} | 不合并不同工具观测 |",
             f"| 关键词 | {traffic['retrieved_count']} / {total} | 完整：{'是' if traffic['complete'] else '否'}；零与缺失分开 |",
             f"| 评论采样 | {snapshot['reviews']['sample_size']} / {shown(snapshot['reviews']['total'])} | "
             f"最新 {shown(snapshot['reviews']['latest_date'])} |",
             "", "#### 变化、证据和决策", ""]
    for correction in snapshot.get("corrections", []):
        lines.append(f"- 校验修正：{correction}")
    for item in findings:
        lines.append(f"- **{item['label']}**：{item['text']}（{item['kind']}；{item['evidence']}）")
    changes = snapshot["keyword_changes"]
    if changes["comparable"]:
        since = snapshot.get("keyword_baseline_date") or baseline["date"]
        lines.append(f"- 完整词表变化（对比 {since}）：新增 {changes['added']}；移出 {changes['removed']}。移出不代表真实曝光为零。")
    else:
        lines.append("- 完整词表首次建档或不可比，不能列出历史丢失词；不沿用 100 词整数线判断经营恢复。")
    lines.extend(["", "#### 固定关键词", "", "| 词 | 自然排名 | 估计曝光份额 | 可见性 |",
                  "| --- | --- | --- | --- |"])
    for word in snapshot["watchlist"]:
        share = "未知" if word["exposure_share"] is None else f"{word['exposure_share']:.2%}"
        lines.append(f"| {word['keyword']} | {word['natural_rank'] or '未知'} | {share} | {word['status']} |")
    lines.extend(["", "#### 对照组", "", "| ASIN | 角色 | 子体价格 | 父体月销估计 | 选择依据 |",
                  "| --- | --- | --- | --- | --- |"])
    for peer in snapshot["peers"]:
        lines.append(f"| {peer['asin']} | {peer['role']} | {shown(peer['price_child'], '${:.2f}')} | "
                     f"{shown(peer['monthly_units_parent_estimate'])} | {peer['selection_reason']} |")
    relative = snapshot['peer_trend'].get('relative_change_pp')
    relative_label = "暂无可比基线" if relative is None else f"{relative} 个百分点"
    lines.extend(["", f"相对变化：{relative_label}；"
                  f"状态：{snapshot['peer_trend']['status']}。同父体不重复，邻近场景不混算，不作因果归因。", "",
                  "#### 行动清单", "", "| 动作 / 状态 | 负责人 | 指标与验收 | 复盘日 |",
                  "| --- | --- | --- | --- |"])
    for action in snapshot["actions"]:
        lines.append(one_line(f"| {action['action']} / {action['status']} | {action['owner']} | "
                              f"{action['metric']}；{action['acceptance']} | {action['review_on']} |"))
    alerts = snapshot["alerts"]
    compared = (f"可比基线 {alerts['baseline_days_observed']} 天" if traffic["window"]
                else "关键词当天没和历史比（一页都没取到）")
    price = alerts.get("price_change")
    if price:
        compared += f"；价格比 {price['since']} 从 ${price['from']:.2f} 变到 ${price['to']:.2f}"
    lines.extend(["", "#### 证据边界", "",
                  "- 流量成本、真实转化率、供应链效率、资金实力均为未知；四维雷达不填默认中间分。",
                  f"- 本次新评论事件 {len(snapshot['reviews']['new_since_baseline'])} 条；旧评论复读不增加证据。",
                  f"- 告警：{alerts['status']}；{compared}；"
                  f"重要变化通知标志：{'是' if alerts['should_notify'] else '否'}。阈值是待回测规则，不是已验证预测。",
                  f"- 数据质量：{'；'.join(snapshot['quality']['warnings']) or '通过'}。",
                  f"- 独立快照：`{snapshot_path}`。"])
    return "\n".join(lines)


def periodic_report(workspace, config, snapshot, cadence):
    today = date.fromisoformat(snapshot["date"])
    start = today - timedelta(days=6 if cadence == "weekly" else 29)
    files = sorted((workspace / config["outputs"]["snapshot_dir"]).glob("*.daily.json"))
    eligible = []
    for path in files:
        item = read_json(path)
        if item.get("schema_version") == 2 and start.isoformat() <= item["date"] <= today.isoformat():
            eligible.append(item)
    dates = {x["date"] for x in eligible}
    state = read_json(workspace / config["memory"]["hypotheses_doc"])
    relative = snapshot["peer_trend"].get("relative_change_pp")
    relative_label = "暂无可比基线" if relative is None else f"{relative} 个百分点"
    late = late_note(snapshot, config)
    traffic = snapshot["traffic"]
    total = "未知" if traffic["total"] is None else traffic["total"]
    lines = [f"### {start} 至 {today} / {cadence}", "",
             f"v2 有效观测覆盖 {len(dates)} / {(today - start).days + 1} 个自然日。缺失日期不补造。"
             + (f"{today} 这天的{late}。" if late else ""),
             "", "#### 主线变化", "", snapshot["headline"],
             f"关键词采集：{traffic['retrieved_count']} / {total}（{'完整' if traffic['complete'] else '不完整'}）；"
             f"相对直接对照变化：{relative_label}。",
             "", "#### 假设复盘", "", "| 假设 | 状态 | 支持日 / 反证日 |",
             "| --- | --- | --- | --- |"]
    for h in state["hypotheses"]:
        lines.append(f"| {h['id']} | {h['status']} | {h.get('independent_support_dates', 0)} / {h.get('independent_counter_dates', 0)} |")
    lines.extend(["", "#### 盈利模型雷达", "", "流量成本、转化率、供应链和资金：均缺直接证据，score=null。",
                  "", "#### 策略与结果", "", "最多复盘三个在途动作；提案不等于执行，不凭竞品估计宣称我方收益。"])
    for action in snapshot["actions"][:3]:
        lines.append(one_line(action_line(action)))
    if cadence == "monthly":
        lines.extend(["", "#### 监控效用", "",
                      "预警命中率、提前量、误报率、节省时间及利润增量均需已登记预测和已测结果；没有记录时为未知。"])
    return "\n".join(lines)


def run(args):
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]*", args.run_id):
        raise ValueError("run_id must be a safe lowercase filename component")
    date.fromisoformat(args.date)
    workspace = Path(args.workspace).resolve()
    config = load_config(workspace, args.task_id)
    bundle = read_json(args.input)
    assessment = read_json(args.assessment)
    baseline = read_json(args.baseline) if args.baseline else None
    snapshot = build_snapshot(bundle, config, args.run_id, args.date, baseline)
    snapshot.update(headline=assessment["headline"], findings=assessment.get("findings", []),
                    corrections=assessment.get("corrections", []))
    if len(assessment.get("actions", [])) > 3:
        raise ValueError("At most three proposed actions per run")
    directory = workspace / config["outputs"]["snapshot_dir"]
    directory.mkdir(parents=True, exist_ok=True)
    history = [read_json(p) for p in sorted(directory.glob("*.daily.json"))]
    complete_history = [x for x in history if x.get("schema_version") == 2 and x["date"] < args.date
                        and x.get("traffic", {}).get("complete") and
                        x["product"]["parent_asin"] == snapshot["product"]["parent_asin"]]
    if complete_history:
        last_complete = sorted(complete_history, key=lambda x: (x["date"], x["collected_at"]))[-1]
        snapshot["keyword_changes"] = keyword_diff(snapshot["traffic"], last_complete["traffic"])
        snapshot["keyword_baseline_date"] = last_complete["date"]
    snapshot["alerts"] = assess_alerts(snapshot, history, config)
    today = date.fromisoformat(args.date)
    due = reports_due(config, today)
    names = {"weekly": "周报", "monthly": "月报"}
    path = directory / f"{args.run_id}.daily.json"
    manifest_path = directory / f"{args.run_id}.manifest.json"
    input_hash = digest({"bundle": bundle, "assessment": assessment, "config": config,
                         "baseline": baseline, "date": args.date})
    with (directory / ".publish.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if manifest_path.exists():
            manifest = read_json(manifest_path)
            if manifest["input_hash"] != input_hash:
                raise ValueError("run_id already exists with different input")
            return {"status": "already_published", **manifest}
        if path.exists() and read_json(path).get("input_hash") != input_hash:
            raise ValueError("Refusing to overwrite an existing snapshot")
        if late_note(snapshot, config):
            snapshot["quality"]["warnings"].append(late_note(snapshot, config))
        periodic, held = [], []
        if not snapshot["traffic"]["window"]:
            # Without any keyword page a period report waits for a rerun of the same date, unless one is written.
            due, held = [], [x for x in due if not period_written(workspace, config, x, args.date)]
        if held:
            snapshot["quality"]["warnings"].append(
                f"一页关键词都没取到，{'、'.join(names[x] for x in held)}先不写，同一日期补跑成功后再写")
        began = min((x["date"] for x in history if x.get("schema_version") == 2), default=args.date)
        for day in (today - timedelta(days=back) for back in range(6, 0, -1)):
            missing = [x for x in reports_due(config, day) if not period_written(workspace, config, x, str(day))]
            if missing and str(day) >= began:
                snapshot["quality"]["warnings"].append(
                    f"{day} 的{'、'.join(names[x] for x in missing)}还没写，用原日期补跑")
        actions = record_actions(workspace / config["memory"]["action_ledger"],
                                 assessment.get("actions", []), args.date)
        snapshot["actions"] = actions
        snapshot["input_hash"] = input_hash
        snapshot["raw_path"] = str(Path(args.input).resolve().relative_to(workspace))
        snapshot["memory_result"] = update(workspace, args.task_id, assessment.get("events", []),
                                           args.date, args.migrate_legacy)
        write_json(path, snapshot)
        report_body = daily_report(snapshot, path.relative_to(workspace))
        append_once(workspace / config["outputs"]["daily_doc"], f"<!-- run:{args.run_id} -->", report_body)
        standalone = workspace / "docs" / f"{args.task_id}-{args.run_id}-report.md"
        write_atomic(standalone, report_body + "\n")
        for cadence in due:
            document = workspace / config["outputs"][f"{cadence}_doc"]
            own = written_action_lines(directory / f"{args.date}.weekly.json") if cadence == "weekly" else ()
            text = with_report(document.read_text() if document.exists() else "", period_marker(cadence, args.date),
                               periodic_report(workspace, config, snapshot, cadence), snapshot["traffic"]["complete"], own)
            if text is None:
                continue
            if cadence == "weekly":
                start = (today - timedelta(days=6)).isoformat()
                observed = {x["date"] for x in history if x.get("schema_version") == 2 and start <= x["date"] <= args.date}
                observed.add(args.date)
                weekly = {**snapshot, "cadence": "weekly", "headline": assessment.get("weekly_headline") or
                          f"本周期 v2 观测覆盖 {len(observed)}/7 天；以下为期末快照与待验证动作",
                          "week_window": {"start": start, "end": args.date, "label": f"{start}_to_{args.date}"},
                          "observed_dates": sorted(observed)}
                write_json(directory / f"{args.date}.weekly.json", weekly)
            write_atomic(document, text)
            periodic.append(cadence)
        manifest = {"run_id": args.run_id, "input_hash": input_hash, "snapshot": str(path),
                    "daily_doc": str(workspace / config["outputs"]["daily_doc"]),
                    "standalone_report": str(standalone),
                    "keyword_complete": snapshot["traffic"]["complete"],
                    "keyword_count": snapshot["traffic"]["retrieved_count"], "peers": len(snapshot["peers"]),
                    "new_reviews": len(snapshot["reviews"]["new_since_baseline"]),
                    "memory": snapshot["memory_result"], "periodic": periodic, "periodic_held": held}
        write_json(manifest_path, manifest)
        return {"status": "published", **manifest}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("workspace", "task-id", "input", "assessment", "run-id", "date"):
        parser.add_argument("--" + key, required=True)
    parser.add_argument("--baseline")
    parser.add_argument("--migrate-legacy", action="store_true")
    print(json.dumps(run(parser.parse_args()), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
