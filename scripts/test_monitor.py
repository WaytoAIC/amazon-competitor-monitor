import copy
import io
import json
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

from monitor_core import build_snapshot, exact_item, keyword_diff, normalize_keywords, payload, review_record
from update_memory import evaluate, merge_event, migrate, update, validate_event
from run_monitor import append_once, assess_alerts, record_actions, run
from generate_report_card import score_row

ROOT = Path(__file__).resolve().parent.parent


def event(day="2026-10-01", direction="support"):
    return {"signal_key": "test-visible", "version": 2, "statement": "可见自然排名在前十",
            "direction": direction, "summary": "排名观察", "dimension": "keyword", "evidence": "源排名",
            "criterion": "rank <= 10", "claim_kind": "observable",
            "source": {"mcp": "sellersprite-mcp", "tool": "keyword_asin_list", "entity": "TESTASIN01",
                       "scope": "child_keyword_rank", "observed_at": day,
                       "payload": {"rank": 2}, "reference": "synthetic-test.json"}}


def page(number, total, items, size=2):
    return {"args": {"request": {"asin": "TESTASIN01", "marketplace": "US", "page": number, "size": size}},
            "result": {"content": [{"type": "text", "text": json.dumps({"code": "OK", "data": {
                "total": total, "items": items}})}]}}


def current(tool, args, body):
    """A response of the current interface: a bare data block, then a billing block."""
    return {"tool": "mcp__sellersprite_mcp__" + tool, "args": {"marketplace": "US", **args},
            "retrieved_at": "2026-12-01T01:00:00Z", "result": {"content": [
                {"type": "text", "text": json.dumps(body)},
                {"type": "text", "text": json.dumps({"billing": {"units": 1}})}]}}


def current_page(cursor, total, words, analyzed=True, month=None, **args):
    """words: (keyword, share, natural rank, ad rank)"""
    return current("keyword_asin_list", {"asins": ["TESTASIN01"], "page": {"cursor": cursor, "size": 2}, **args}, {
        "items": [{"keyword": word, "trafficShare": share, "matchedAsins": [
            {"asin": "OTHER", "rank": 99, "adRank": 99},
            {"asin": "TESTASIN01", "rank": rank, "adRank": ad, "adRankTime": "2026-11-30 08:00:00" if ad else None}]}
            for word, share, rank, ad in words],
        "page": {"cursor": cursor, "size": 2, "hasMore": cursor + 2 < total, "truncated": False}, "dataMonth": month,
        "summary": {"keywordCount": total, "asins": [{"asin": "TESTASIN01", "analyzed": analyzed}]}})


def current_bundle():
    def row(asin, parent, **extra):
        return {"asin": asin, "parent": parent, "monthlySales": 50, "reviewCount": 7, "fulfillment": "FBA",
                "nodeIdPath": "1:2", "nodeLabelPath": "A:B", "amzUnitDate": "2026-11-30", "bsr": 9, **extra}
    detail = {"asin": "TESTASIN01", "parentAsin": None, "marketplace": "US", "price": 10, "coupon": "", "bsr": 9,
              "variationList": [], "recordUpdatedAt": "2026-11-30 07:00:00", "resultStatus": "success"}
    return {"source": "sellersprite-mcp", "asin": "TESTASIN01", "marketplace": "US", "calls": {
        "detail": current("asin_detail", {"asins": ["TESTASIN01"]}, {"items": [detail]}),
        "lookup_exact": current("asin_list", {"asins": ["TESTASIN01"]}, {"items": [
            row("WRONG", "WRONG", monthlySales=1), row("TESTASIN01", "TESTASIN01")]}),
        "peer_lookup": current("asin_list", {"asins": ["PEER"]}, {"items": [row("PEER", "PEERPARENT")]}),
        "reviews": current("asin_review_list", {"asin": "TESTASIN01"}, {"totalReviewCount": 3, "reviews": [
            {"reviewId": "US1", "date": "2026-11-29T00:00:00.000Z", "star": 0, "title": "t", "content": "c"}]}),
        "traffic_page1": current_page(0, 1, [("test", 1, 3, None)])}}


def edited(call, change):
    """Copy a call and change its data block in place."""
    call = copy.deepcopy(call)
    body = json.loads(call["result"]["content"][0]["text"])
    change(body)
    call["result"]["content"][0]["text"] = json.dumps(body)
    return call


def config():
    return {"task_id": "test", "enabled": True, "mcp": "sellersprite-mcp", "monitor_type": "asin",
            "memory": {"hypotheses_doc": "memory/test/hypotheses.yaml",
                       "signal_ledger": "memory/test/signal-ledger.jsonl",
                       "rolling_memory_doc": "memory/test/rolling-memory.md"}}


class EvidenceTests(unittest.TestCase):
    def test_weekly_alert_baseline_and_persistence(self):
        def observation(day, total, fingerprint, candidate=False):
            return {"schema_version": 2, "date": day, "collected_at": day,
                    "product": {"parent_asin": "P", "price_child": 10},
                    "traffic": {"complete": True, "window": "rolling_30_days", "query_month": None,
                                "total": total, "fingerprint": fingerprint},
                    "alerts": {"candidate": candidate}}
        history = [observation(day, 100, day) for day in ("2026-10-01", "2026-10-08", "2026-10-15")]
        current = observation("2026-10-22", 70, "low-1")
        first = assess_alerts(current, history, {})
        self.assertEqual(first["status"], "evaluated")
        self.assertTrue(first["candidate"])
        self.assertFalse(first["keyword_alert"])
        current["alerts"] = first
        history.append(current)
        second = assess_alerts(observation("2026-10-29", 68, "low-2"), history, {})
        self.assertTrue(second["keyword_alert"])
        repeated = assess_alerts(observation("2026-10-29", 70, "low-1"), history, {})
        self.assertFalse(repeated["keyword_alert"])
        duplicates = [observation(day, 100, "same-source") for day in ("2026-10-01", "2026-10-08", "2026-10-15")]
        result = assess_alerts(current, duplicates, {})
        self.assertEqual(result["baseline_days_observed"], 1)
        self.assertEqual(result["status"], "insufficient_baseline")

    def test_incomplete_day_status_and_price_alert(self):
        def observation(day, price, words, mode):
            return {"schema_version": 2, "date": day, "collected_at": day, "collection_mode": mode,
                    "product": {"parent_asin": "P", "price_child": price},
                    "traffic": {"complete": False, "window": None, "query_month": None, "retrieved_count": words}}
        yesterday = [observation("2026-12-01", 10, 20, "light")]
        for words, mode, status, notify in ((20, "light", "sampled_daily", False), (0, "light", "partial_data", True),
                                            (0, "full", "partial_data", True), (40, "full", "partial_data", True)):
            result = assess_alerts(observation("2026-12-02", 10, words, mode), yesterday, {})
            self.assertEqual((result["status"], result["should_notify"], result["price_alert"]), (status, notify, False))
            result = assess_alerts(observation("2026-12-02", 15, words, mode), yesterday, {})
            self.assertEqual((result["status"], result["should_notify"], result["price_alert"]), (status, True, True))

    def test_legacy_snapshot_missing_date_not_used_as_v2_baseline(self):
        snapshot = {"date": "2026-10-16", "traffic": {"complete": True},
                    "product": {"parent_asin": "P"}}
        result = assess_alerts(snapshot, [{"collected_at": "2026-04-20"}], {})
        self.assertEqual(result["status"], "insufficient_baseline")

    def test_exact_asin_not_first_result(self):
        self.assertEqual(exact_item([{"asin": "WRONG"}, {"asin": "RIGHT", "price": 16}], "RIGHT")["price"], 16)
        with self.assertRaises(ValueError):
            exact_item([{"asin": "WRONG"}], "RIGHT")

    def test_full_pagination_preserves_zero_and_null(self):
        result = normalize_keywords([page(1, 3, [{"keyword": "a", "trafficPercentage": 0}, {"keyword": "b"}]),
                                     page(2, 3, [{"keyword": "c", "trafficPercentage": .9}])], "TESTASIN01", "US")
        self.assertTrue(result["complete"])
        by_key = {x["key"]: x for x in result["items"]}
        self.assertEqual(by_key["a"]["exposure_share"], 0)
        self.assertIsNone(by_key["b"]["exposure_share"])
        self.assertEqual(result["window"], "rolling_30_days")

    def test_missing_pages_and_duplicate_rows_not_complete(self):
        result = normalize_keywords([page(1, 4, [{"keyword": "a"}, {"keyword": "b"}]),
                                     page(3, 4, [{"keyword": "a"}, {"keyword": "c"}])], "TESTASIN01", "US")
        self.assertFalse(result["complete"])
        self.assertGreaterEqual(len(result["errors"]), 3)

    def test_ok_with_missing_shape_rejected(self):
        value = page(1, 0, [])
        value["result"]["content"][0]["text"] = '{"code":"OK","data":{"keyword":null}}'
        with self.assertRaises(ValueError):
            normalize_keywords([value], "TESTASIN01", "US")

    def test_partial_baseline_cannot_infer_lost_words(self):
        result = keyword_diff({"complete": True}, {"complete": False})
        self.assertIsNone(result["removed"])

    def test_review_identity_ignores_likes(self):
        row = {"author": "synthetic", "date": 1791849600000, "title": "x", "content": "y", "skus": ["a"]}
        self.assertEqual(review_record(row, "P")["event_id"], review_record({**row, "likes": 2}, "P")["event_id"])
        self.assertNotEqual(review_record(row, "P")["event_id"], review_record(row, "OTHER")["event_id"])

    def test_review_calendar_does_not_shift_back_a_day(self):
        row = {"date": 1789747200000, "title": "synthetic", "content": "test"}
        result = review_record(row, "P")
        self.assertEqual(result["date"], "2026-09-19")
        self.assertTrue(result["source_timestamp_utc"].startswith("2026-09-18T16:00"))

    def test_daily_weekly_same_source_has_one_event(self):
        value = event()
        first, source = validate_event(value)
        later = {**value, "cadence": "weekly", "date": "2026-10-08", "summary": "周度复述"}
        self.assertEqual(first, validate_event(later)[0])
        state = {"hypotheses": []}
        self.assertTrue(merge_event(state, value, first, source))
        self.assertFalse(merge_event(state, later, first, source))

    def test_positive_review_cannot_support_negative_claim(self):
        value = event()
        value["claim_polarity"] = "negative"
        value["source"].update(type="review", polarity="positive")
        with self.assertRaises(ValueError):
            validate_event(value)
        value["direction"] = "contradict"
        validate_event(value)

    def test_three_fetches_same_day_cannot_confirm(self):
        item = {"claim_kind": "observable", "events_v2": [event()] * 3}
        evaluate(item, date(2026, 10, 10))
        self.assertNotEqual(item["status"], "confirmed")

    def test_three_distinct_days_and_span_can_confirm_observation(self):
        item = {"claim_kind": "observable", "events_v2": [event(x) for x in ("2026-10-01", "2026-10-04", "2026-10-09")]}
        evaluate(item, date(2026, 10, 10))
        self.assertEqual(item["status"], "confirmed")
        item["claim_kind"] = "financial"
        evaluate(item, date(2026, 10, 10))
        self.assertEqual(item["status"], "watching")

    def test_conflict_does_not_toggle_to_reversed_or_confirmed(self):
        item = {"claim_kind": "observable", "events_v2": [event(x) for x in ("2026-10-01", "2026-10-04", "2026-10-09")]}
        item["events_v2"].append(event("2026-10-10", "contradict"))
        evaluate(item, date(2026, 10, 10))
        self.assertEqual(item["status"], "watching")
        item["events_v2"].append(event("2026-10-11"))
        evaluate(item, date(2026, 10, 11))
        self.assertEqual(item["status"], "watching")

    def test_evidence_expires(self):
        item = {"status": "confirmed", "claim_kind": "observable", "events_v2": [event()]}
        evaluate(item, date(2026, 12, 1))
        self.assertEqual(item["status"], "watching")
        self.assertEqual(item["evidence_count"], 0)

    def test_legacy_audit_keeps_evidence_and_counts(self):
        state = {"hypotheses": [{"id": "old", "status": "confirmed", "evidence_count": 74, "evidence": ["old"]}]}
        migrate(state, "2026-10-16")
        item = state["hypotheses"][0]
        self.assertEqual(item["legacy"]["evidence_count"], 74)
        self.assertEqual(item["evidence"], ["old"])
        self.assertEqual(item["evidence_count"], 0)
        self.assertEqual(item["status"], "watching")

    def test_statement_change_requires_new_version(self):
        value = event()
        key, source = validate_event(value)
        state = {"hypotheses": []}
        merge_event(state, value, key, source)
        with self.assertRaises(ValueError):
            merge_event(state, {**value, "statement": "different"}, key, source)

    def test_unknown_radar_has_no_default_score(self):
        output = score_row("capital", {})
        self.assertNotIn("3/5", output)
        self.assertNotIn("width:", output)

    def test_current_pages_follow_cursor(self):
        first = current_page(0, 3, [("a", .5, 4, 2), ("b", 0, None, None)])
        last = current_page(2, 3, [("c", None, 1, None)])
        result = normalize_keywords([first, last], "TESTASIN01", "US")
        self.assertTrue(result["complete"])
        self.assertEqual((result["window"], result["query_month"]), ("rolling_30_days", None))
        by_key = {x["key"]: x for x in result["items"]}
        self.assertEqual((by_key["a"]["natural_rank"], by_key["a"]["ad_rank"]), (4, 2))
        self.assertEqual(by_key["a"]["ad_observed_at"], "2026-11-30 08:00:00")
        self.assertIsNone(by_key["a"]["natural_observed_at"])
        self.assertEqual(by_key["b"]["exposure_share"], 0)
        self.assertIsNone(by_key["c"]["exposure_share"])
        self.assertIn("Missing or repeated pages", normalize_keywords([last], "TESTASIN01", "US")["errors"])
        self.assertFalse(normalize_keywords([first], "TESTASIN01", "US")["complete"])

    def test_current_unanalyzed_asin_is_unknown_not_zero(self):
        self.assertTrue(normalize_keywords([current_page(0, 0, [])], "TESTASIN01", "US")["complete"])
        unknown = normalize_keywords([current_page(0, 0, [], analyzed=False)], "TESTASIN01", "US")
        self.assertEqual((unknown["complete"], unknown["total"]), (False, None))

    def test_current_month_comes_from_response(self):
        result = normalize_keywords([current_page(0, 0, [], month="202611", dataRange="MONTH")], "TESTASIN01", "US")
        self.assertEqual((result["window"], result["query_month"]), ("calendar_month", "202611"))

    def test_current_wider_scope_rejected(self):
        for args in ({"asins": ["TESTASIN01", "OTHER"]}, {"asins": ["OTHER"]}, {"variationScope": "ALL_VARIATIONS"}):
            with self.assertRaises(ValueError):
                normalize_keywords([current_page(0, 0, [], **args)], "TESTASIN01", "US")

    def test_current_error_and_trimmed_responses_rejected(self):
        page_one = current_page(0, 1, [("a", 1, 1, 1)])
        for change in (lambda x: x.pop("items"), lambda x: x.pop("summary"),
                       lambda x: x["items"][0].pop("matchedAsins"),
                       lambda x: x.update(error={"code": "QUERY_ANCHOR_REQUIRED"})):
            with self.assertRaises(ValueError):
                payload(edited(page_one, change))
        bundle = current_bundle()
        bundle["calls"]["traffic_page2"] = {**page_one, "result": {"isError": True, "content": []}}
        with self.assertRaisesRegex(ValueError, "failed_traffic_page2"):  # Says which page and what to do about it.
            build_snapshot(bundle, {**config(), "marketplace": "US", "targets": {"asin": "TESTASIN01"}}, "r", "2026-12-01")

    def test_unreadable_page_is_named_and_a_required_one_is_never_renamed(self):
        def text(*blocks):
            return {"content": [{"type": "text", "text": x} for x in blocks]}
        billing = json.dumps({"billing": {"units": 1}})
        shapes = [{"isError": True, "content": []}, text(), text(billing), text("Gateway Time-out"), text("null", billing),
                  text("[]", billing), text("{}", billing), text("{}", "{}"), text('{"code": "QUOTA"}'),
                  text('{"error": {"code": "QUOTA"}}', billing),
                  text('{"items": null, "reviews": null, "summary": null}', billing),
                  text('{"items": [], "reviews": [{}], "summary": {}}', billing)]
        cfg = {**config(), "marketplace": "US", "targets": {"asin": "TESTASIN01"}, "comparison": {"peers": [
            {"asin": "PEER", "parent_asin": "PEERPARENT", "role": "direct", "reason": "synthetic"}]}}
        bundle = current_bundle()
        for name in bundle["calls"]:
            for shape in shapes:
                with self.subTest(page=name, shape=shape):
                    calls = {**bundle["calls"], name: {**bundle["calls"][name], "result": shape}}
                    with self.assertRaises(ValueError) as caught:
                        build_snapshot({**bundle, "calls": calls}, cfg, "r", "2026-12-01")
                    message = str(caught.exception)
                    self.assertTrue(message.startswith(name + ": "), message)
                    self.assertIn("retry it", message)
                    # A run cannot do without the other four, so renaming them only leads to the next error.
                    self.assertEqual(f"failed_{name}" in message, name == "traffic_page1", message)
        first = {**page(1, 3, [{"keyword": "a"}, {"keyword": "b"}]), "name": "traffic_page1"}
        for item in ({"keyword": "c", "trafficPercentage": 2}, {"trafficPercentage": .5}):
            with self.assertRaisesRegex(ValueError, "^traffic_page2: .+; retry it, or rename"):
                normalize_keywords([first, {**page(2, 3, [item]), "name": "traffic_page2"}], "TESTASIN01", "US")
        for name in ("detail", "lookup_exact", "reviews", "peer_lookup"):
            calls = {("failed_" * (key == name)) + key: call for key, call in bundle["calls"].items()}
            with self.assertRaisesRegex(ValueError, f"^{name}: "):
                build_snapshot({**bundle, "calls": calls}, cfg, "r", "2026-12-01")

    def test_current_review_date_is_the_calendar_day(self):
        result = review_record({"id": "US1", "date": "2026-09-19T00:00:00.000Z"}, "P", "America/New_York")
        self.assertEqual(result["date"], "2026-09-19")
        self.assertIsNone(result["source_calendar_timezone"])

    def test_current_bundle_builds_same_snapshot_fields(self):
        cfg = {**config(), "marketplace": "US", "targets": {"asin": "TESTASIN01"}, "comparison": {"peers": [
            {"asin": "PEER", "parent_asin": "PEERPARENT", "role": "direct", "reason": "synthetic"}]}}
        bundle = current_bundle()
        snapshot = build_snapshot(bundle, cfg, "r", "2026-12-01")
        product = snapshot["product"]
        self.assertEqual(product["parent_asin"], "TESTASIN01")  # No variants: the list row names itself as parent.
        self.assertEqual((product["monthly_units_parent_estimate"], product["ratings_parent"]), (50, 7))
        self.assertEqual((product["variation_count"], product["bsr_detail"]), (0, 9))
        self.assertEqual(snapshot["peers"][0]["monthly_units_parent_estimate"], 50)
        self.assertEqual((snapshot["reviews"]["total"], snapshot["reviews"]["latest_date"]), (3, "2026-11-29"))
        self.assertIsNone(snapshot["reviews"]["items"][0]["star"])
        for name, change in (("detail", lambda x: x["items"][0].update(resultStatus="no_data")),
                             ("lookup_exact", lambda x: x["items"][1].update(parent="CHANGED")),
                             ("peer_lookup", lambda x: x["items"][0].update(nodeIdPath="1:3")),
                             ("peer_lookup", lambda x: x["items"][0].update(nodeIdPath=None, nodeLabelPath=None))):
            calls = {**bundle["calls"], name: edited(bundle["calls"][name], change)}
            with self.assertRaises(ValueError):
                build_snapshot({**bundle, "calls": calls}, cfg, "r", "2026-12-01")

    def test_publish_marker_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "report.md"
            self.assertTrue(append_once(path, "<!-- r:1 -->", "data"))
            self.assertFalse(append_once(path, "<!-- r:1 -->", "data"))
            self.assertEqual(path.read_text().count("<!-- r:1 -->"), 1)

    def test_action_completion_requires_result(self):
        action = dict(id="a", status="completed", owner="owner", trigger="trigger", action="action",
                      baseline="baseline", metric="metric", acceptance="acceptance", review_on="2026-10-23")
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                record_actions(Path(tmp) / "actions.jsonl", [action], "2026-10-16")
            action.update(execution_evidence="synthetic-test-receipt", outcome={"measured": 12})
            records = record_actions(Path(tmp) / "actions.jsonl", [action], "2026-10-16")
            self.assertEqual(records[0]["status"], "completed")

    def test_memory_replay_after_interrupted_view_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "tasks").mkdir()
            (root / "tasks/test.yaml").write_text(json.dumps(config()))
            with patch("update_memory.write_json", side_effect=OSError("interrupted")):
                with self.assertRaises(OSError):
                    update(root, "test", [event()], "2026-10-16")
            result = update(root, "test", [event()], "2026-10-16")
            self.assertEqual(result["added"], 0)
            state = json.loads((root / "memory/test/hypotheses.yaml").read_text())
            self.assertEqual(len(state["hypotheses"][0]["events_v2"]), 1)
            self.assertEqual(len((root / "memory/test/signal-ledger.jsonl").read_text().splitlines()), 1)

    def test_full_pipeline_and_monthly_publication_are_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "tasks").mkdir()
            cfg = config()
            cfg.update(marketplace="US", targets={"asin": "TESTASIN01"}, cadences=["daily", "weekly"],
                       outputs={"snapshot_dir": "snapshots/test", "daily_doc": "docs/daily.md",
                                "weekly_doc": "docs/weekly.md", "monthly_doc": "docs/monthly.md"})
            cfg["memory"]["action_ledger"] = "memory/test/actions.jsonl"
            (root / "tasks/test.yaml").write_text(json.dumps(cfg))
            def call(tool, data):
                return {"tool": "mcp__sellersprite_mcp__" + tool, "args": {},
                        "retrieved_at": "2026-11-01T01:00:00Z", "result": {"content": [{
                            "type": "text", "text": json.dumps({"code": "OK", "data": data})}]}}
            traffic = page(1, 1, [{"keyword": "test", "trafficPercentage": 1}])
            traffic.update(tool="mcp__sellersprite_mcp__keyword_asin_list", retrieved_at="2026-11-01T01:00:00Z")
            bundle = {"source": "sellersprite-mcp", "asin": "TESTASIN01", "marketplace": "US", "calls": {
                "detail": call("asin_detail", {"asin": "TESTASIN01", "parent": "P", "marketplace": "US", "price": 10}),
                "lookup_exact": call("asin_list", {"items": [{"asin": "WRONG", "price": 99},
                    {"asin": "TESTASIN01", "parent": "P", "price": 10, "units": 50}]}),
                "reviews": call("asin_review_list", {"items": [], "total": 0}), "traffic_page1": traffic}}
            (root / "raw.json").write_text(json.dumps(bundle))
            (root / "assessment.json").write_text(json.dumps({"headline": "test", "actions": [], "events": []}))
            args = SimpleNamespace(workspace=tmp, task_id="test", input=str(root / "raw.json"),
                                   assessment=str(root / "assessment.json"), baseline=None,
                                   run_id="2026-11-01-test", date="2026-11-01", migrate_legacy=False)
            first = run(args)
            self.assertEqual(first["status"], "published")
            self.assertEqual(first["periodic"], ["monthly"])
            report = (root / "docs/daily.md").read_bytes()
            self.assertEqual(run(args)["status"], "already_published")
            self.assertEqual((root / "docs/daily.md").read_bytes(), report)
            data = json.loads(Path(first["snapshot"]).read_text())
            self.assertEqual(data["product"]["price_child"], 10)
            self.assertEqual(data["product"]["monthly_units_parent_estimate"], 50)
            args.date = "2026-11-02"
            args.run_id = "2026-11-02-test"
            args.baseline = first["snapshot"]
            monday = run(args)
            self.assertEqual(monday["periodic"], ["weekly"])
            self.assertEqual((root / "docs/weekly.md").read_text().count("<!-- weekly:"), 1)
            # A day without a single keyword page still publishes: unknown, not zero and not a crash.
            del bundle["calls"]["traffic_page1"]
            (root / "raw.json").write_text(json.dumps(bundle))
            args.date, args.run_id = "2026-11-03", "2026-11-03-test"
            empty = run(args)
            self.assertEqual(empty["status"], "published")
            data = json.loads(Path(empty["snapshot"]).read_text())
            self.assertEqual(data["alerts"]["status"], "partial_data")
            self.assertIn("| 关键词 | 0 / 未知 |", (root / "docs/daily.md").read_text())
            # On a reporting day the period report waits, and a rerun of the same date writes it.
            weekly = (root / "docs/weekly.md").read_bytes()
            args.date, args.run_id = "2026-11-09", "2026-11-09-empty"
            empty = run(args)
            self.assertEqual((empty["periodic"], empty["periodic_held"]), ([], ["weekly"]))
            self.assertEqual((root / "docs/weekly.md").read_bytes(), weekly)
            self.assertFalse((root / "snapshots/test/2026-11-09.weekly.json").exists())
            self.assertIn("周报先不写", (root / "docs/daily.md").read_text())
            self.assertIn("关键词当天没和历史比", (root / "docs/daily.md").read_text())
            bundle["calls"]["traffic_page1"] = traffic
            (root / "raw.json").write_text(json.dumps(bundle))
            args.run_id = "2026-11-09-rerun"
            rerun = run(args)
            self.assertEqual((rerun["periodic"], rerun["periodic_held"]), (["weekly"], []))
            self.assertIn("关键词采集：1 / 1（完整）", (root / "docs/weekly.md").read_text())
            self.assertIn("完整词表变化（对比 2026-11-02）", Path(rerun["standalone_report"]).read_text())


class SameDateRerunTests(unittest.TestCase):
    """2027-02-01 is a Monday and the first of the month, so a run on that day owes a weekly and a monthly report."""

    PAGES = [current_page(0, 3, [("a", .5, 1, None), ("b", .3, 2, None)]), current_page(2, 3, [("c", .2, 3, None)])]

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        (self.root / "tasks").mkdir()
        cfg = config()
        cfg.update(marketplace="US", targets={"asin": "TESTASIN01"}, cadences=["daily", "weekly"], outputs={
            "snapshot_dir": "snapshots/test", "daily_doc": "docs/daily.md", "weekly_doc": "docs/weekly.md",
            "monthly_doc": "docs/monthly.md"})
        cfg["memory"]["action_ledger"] = "memory/test/actions.jsonl"
        (self.root / "tasks/test.yaml").write_text(json.dumps(cfg))
        (self.root / "assessment.json").write_text(json.dumps({"headline": "test"}))
        self.periods = [self.root / name for name in ("docs/weekly.md", "docs/monthly.md",
                                                      "snapshots/test/2027-02-01.weekly.json")]

    def assess(self, *actions):
        """The next runs carry these actions: (id, what to do)."""
        same = {"status": "proposed", "owner": "me", "trigger": "t", "baseline": "b", "metric": "m", "acceptance": "a",
                "review_on": "2027-03-01"}
        (self.root / "assessment.json").write_text(json.dumps({
            "headline": "test", "actions": [{**same, "id": name, "action": text} for name, text in actions]}))

    def set_zone(self, zone):
        cfg = json.loads((self.root / "tasks/test.yaml").read_text())
        cfg["collection"] = {**cfg.get("collection", {}), "source_calendar_timezone": zone}
        (self.root / "tasks/test.yaml").write_text(json.dumps(cfg))

    def publish(self, run_id, pages, day="2027-02-01", price=10):
        """Publish one day; returns what the runner said and what the reader sees."""
        bundle = current_bundle()
        del bundle["calls"]["traffic_page1"]
        bundle["calls"].update({f"traffic_page{number}": page for number, page in enumerate(pages, 1)})
        bundle["calls"]["detail"] = edited(bundle["calls"]["detail"], lambda x: x["items"][0].update(price=price))
        (self.root / "raw.json").write_text(json.dumps(bundle))
        result = run(SimpleNamespace(workspace=str(self.root), task_id="test", input=str(self.root / "raw.json"),
                                     assessment=str(self.root / "assessment.json"), baseline=None, run_id=run_id,
                                     date=day, migrate_legacy=False))
        return result, Path(result["standalone_report"]).read_text()

    def test_complete_rerun_replaces_the_incomplete_period_reports(self):
        first, _ = self.publish("part", self.PAGES[:1])
        self.assertEqual(first["periodic"], ["weekly", "monthly"])
        for path in self.periods[:2]:
            self.assertIn("关键词采集：2 / 3（不完整）", path.read_text())
            path.write_text("我写在前面的话\n\n" + path.read_text() + "我紧跟着写的话\n")
        second, _ = self.publish("full", self.PAGES)
        self.assertEqual((second["periodic"], second["periodic_held"]), (["weekly", "monthly"], []))
        for path in self.periods[:2]:
            text = path.read_text()
            self.assertIn("关键词采集：3 / 3（完整）", text)
            self.assertNotIn("不完整", text)
            self.assertEqual(text.count("### "), 1 + text.count("#### "))  # One report, not two.
            self.assertTrue(text.startswith("我写在前面的话\n") and text.endswith("\n我紧跟着写的话\n"))
        self.assertTrue(json.loads(self.periods[2].read_text())["traffic"]["complete"])

    def test_complete_rerun_keeps_a_list_written_right_under_the_report(self):
        self.assess(("act-1", "第一行\n第二行"))
        self.publish("part", self.PAGES[:1])
        for path in self.periods[:2]:
            path.write_text(path.read_text() + "- 我补一条：周三谈价\n")
        self.publish("full", self.PAGES)
        for path in self.periods[:2]:
            text = path.read_text()
            self.assertIn("关键词采集：3 / 3（完整）", text)
            self.assertEqual(text.count("- act-1 / proposed：第一行 第二行；验收：a；结果：未验证。"), 1)
            self.assertEqual(text.count("第二行"), 1)  # Nothing of the replaced report is left behind.
            self.assertTrue(text.endswith("\n- 我补一条：周三谈价\n"))

    def test_complete_rerun_removes_only_the_action_lines_it_wrote(self):
        self.assess(("act-1", "换主图"), ("act-2", "调价"), ("act-3", "补评论"))
        self.publish("part", self.PAGES[:1])
        mine = "- act-1 / completed：主图已换；验收：点击率；结果：涨了 12%"  # Written by hand the way the tool words it.
        note = "- 批注：供应商同意了\n"
        weekly, monthly = self.periods[:2]
        weekly.write_text(weekly.read_text().replace("- act-2", note + "- act-2") + mine + "\n")
        monthly.write_text(monthly.read_text() + mine + "\n")
        self.publish("full", self.PAGES)
        for path in (weekly, monthly):
            text = path.read_text()
            self.assertIn("关键词采集：3 / 3（完整）", text)
            self.assertEqual([text.count(f"- act-{number} / proposed") for number in (1, 2, 3)], [1, 1, 1])
            self.assertTrue(text.endswith(mine + "\n"))
        self.assertIn(note + mine, weekly.read_text())  # The note stays, below the new action lines.

    def test_complete_rerun_leaves_later_reports_and_sections_alone(self):
        self.assess(("act-1", "换主图"), ("act-2", "调价"))
        self.publish("part", self.PAGES[:1])
        weekly = self.periods[0]
        weekly.write_text(weekly.read_text() + "\n#### 我的小结\n\n下周继续\n")
        self.publish("next", self.PAGES, "2027-02-08")  # The next week's report carries the very same action lines.
        later = weekly.read_text()[weekly.read_text().index("\n#### 我的小结"):]
        self.publish("full", self.PAGES)
        self.assertNotIn("不完整", weekly.read_text())
        self.assertTrue(weekly.read_text().endswith(later))

    def test_complete_rerun_removes_action_lines_an_earlier_version_split(self):
        self.assess(("act-1", "第一行\n第二行"))
        self.publish("part", self.PAGES[:1])
        weekly = self.periods[0]
        weekly.write_text(weekly.read_text().replace("第一行 第二行", "第一行\n第二行"))
        self.publish("full", self.PAGES)
        self.assertEqual(weekly.read_text().count("第二行"), 1)

    def test_an_unusable_time_zone_only_costs_the_note(self):
        for number, zone in enumerate((None, "", 8, 480.5, "US", "北京时间", "UTC+8", "Asia/Nowhere")):
            with self.subTest(zone=zone):
                self.set_zone(zone)
                self.assertNotIn("数据实际是", self.publish(f"zone-{number}", self.PAGES, "2027-02-02")[1])

    def test_the_day_retrieved_follows_the_time_zone_of_the_task(self):
        bundle = current_bundle()
        for call in bundle["calls"].values():
            call["retrieved_at"] = "2027-02-01T17:30:00Z"  # Already the 2nd in Shanghai, still the 1st in Los Angeles.
        with patch(f"{__name__}.current_bundle", lambda: copy.deepcopy(bundle)), \
                patch.object(self, "PAGES", [{**x, "retrieved_at": "2027-02-01T17:30:00Z"} for x in self.PAGES]):
            self.assertNotIn("数据实际是", self.publish("shanghai", self.PAGES, "2027-02-02")[1])
            self.set_zone("America/Los_Angeles")
            self.assertIn("数据实际是 2027-02-01 取的（按 America/Los_Angeles）",
                          self.publish("los-angeles", self.PAGES, "2027-02-02")[1])

    def test_actions_with_unusual_line_breaks_can_be_read_back(self):
        self.assess(("act-1", "第一行\u2028第二行"))
        self.publish("day-1", self.PAGES, "2027-02-02")
        self.assertIn("第一行", self.publish("day-2", self.PAGES, "2027-02-03")[1])

    def test_events_with_unusual_line_breaks_can_be_read_back(self):
        (self.root / "assessment.json").write_text(json.dumps({
            "headline": "test", "events": [{**event("2027-02-02"), "summary": "第一行\u2028第二行"}]}))
        self.publish("day-1", self.PAGES, "2027-02-02")
        self.publish("day-2", self.PAGES, "2027-02-03")

    def test_reports_say_when_the_data_was_really_retrieved(self):
        said = "数据实际是 2026-12-01 取的（按 Asia/Shanghai）"
        _, report = self.publish("late", self.PAGES)  # The canned responses are from 2026-12-01.
        for text in (report, *(path.read_text() for path in self.periods[:2])):
            self.assertEqual(text.count(said), 1)
        self.assertNotIn("数据实际是", self.publish("same-day", self.PAGES, "2026-12-01")[1])

    def test_missing_numbers_are_unknown_not_a_crash(self):
        self.publish("day-1", self.PAGES, "2027-02-02")
        cfg = json.loads((self.root / "tasks/test.yaml").read_text())
        cfg["comparison"] = {"peers": [{"asin": "PEER", "parent_asin": "PEERPARENT", "role": "direct", "reason": "r"}]}
        (self.root / "tasks/test.yaml").write_text(json.dumps(cfg))
        _, report = self.publish("day-2", self.PAGES, "2027-02-03", price=None)  # Out of stock: no price.
        self.assertIn("| 子体价格 | 未知 | TESTASIN01 |", report)
        self.assertIn("| PEER | direct | 未知 | 50 | r |", report)
        self.assertNotIn("None", report)
        # The next price is compared with the last day that had one.
        self.assertIn("价格比 2027-02-02 从 $10.00 变到 $15.00", self.publish("day-3", self.PAGES, "2027-02-04", 15)[1])

    def test_a_price_of_zero_is_shown_but_not_compared(self):
        self.publish("day-1", self.PAGES, "2027-02-02")
        for day in ("2027-02-03", "2027-02-04"):
            _, report = self.publish(day, self.PAGES, day, price=0)
            self.assertIn("| 子体价格 | $0.00 | TESTASIN01 |", report)
            self.assertNotIn("变到", report)

    def test_a_missing_rank_is_unknown(self):
        bundle = current_bundle()
        for name in ("detail", "lookup_exact"):
            bundle["calls"][name] = edited(bundle["calls"][name], lambda x: x["items"][-1].update(bsr=None))
        with patch(f"{__name__}.current_bundle", lambda: copy.deepcopy(bundle)):
            self.assertIn("| BSR | detail 未知 / lookup 未知 |", self.publish("day-1", self.PAGES, "2027-02-02")[1])

    def test_worse_rerun_never_touches_a_written_period_report(self):
        for good in (self.PAGES, self.PAGES[:1]):
            with self.subTest(pages=len(good)):
                self.setUp()
                self.publish("first", good)
                before = [path.read_bytes() for path in self.periods]
                for number, pages in enumerate(([], good[:1], good)):
                    result, report = self.publish(f"again-{number}", pages)
                    self.assertEqual((result["periodic"], result["periodic_held"]), ([], []))  # Only what it wrote.
                    self.assertNotIn("先不写", report)
                    self.assertEqual([path.read_bytes() for path in self.periods], before)

    def test_complete_rerun_replaces_incomplete_reports_in_the_earlier_wording(self):
        for counts, replaced in (("0 / None", True), ("40 / 100", True), ("97 / 97", False)):
            with self.subTest(counts=counts):
                self.setUp()
                self.publish("part", self.PAGES[:1])
                for path in self.periods[:2]:
                    path.write_text(path.read_text().replace("关键词采集：2 / 3（不完整）", f"关键词完整采集：{counts}"))
                result, _ = self.publish("full", self.PAGES)
                self.assertEqual(result["periodic"], ["weekly", "monthly"] if replaced else [])
                self.assertEqual("3 / 3（完整）" in self.periods[0].read_text(), replaced)

    def test_price_change_is_spelled_out_in_the_alert_line(self):
        self.publish("day-1", self.PAGES, "2027-02-02")
        for number, (pages, price, said) in enumerate((
                (self.PAGES, 15, "价格比 2027-02-02 从 $10.00 变到 $15.00"), ([], 15, "价格比 2027-02-02 从 $10.00 变到 $15.00"),
                (self.PAGES[:1], 9.9, "价格比 2027-02-02 从 $10.00 变到 $9.90"), ([], 10, None))):
            _, report = self.publish(f"day-2-{number}", pages, "2027-02-03", price)
            line = next(x for x in report.splitlines() if x.startswith("- 告警："))
            self.assertIn(said, line) if said else self.assertNotIn("价格", line)
            self.assertEqual("关键词当天没和历史比" in line, not pages)  # The price was compared all the same.

    def test_later_days_remind_of_a_period_report_never_written(self):
        def reminders(run_id, day):
            return re.findall(r"[-0-9]+ 的[周月报、]+还没写，用原日期补跑", self.publish(run_id, self.PAGES, day)[1])
        self.publish("empty", [])
        for day in ("2027-02-02", "2027-02-07"):
            self.assertEqual(reminders(day, day), ["2027-02-01 的周报、月报还没写，用原日期补跑"])
        self.assertEqual(self.publish("rerun", self.PAGES)[0]["periodic"], ["weekly", "monthly"])
        self.assertEqual(reminders("after-rerun", "2027-02-07"), [])
        # Nobody ran on Monday the 8th at all.
        self.assertEqual(reminders("day-10", "2027-02-10"), ["2027-02-08 的周报还没写，用原日期补跑"])
        self.setUp()  # A task that only began on Tuesday owes nothing for the day before.
        self.assertEqual(reminders("began", "2027-02-02") + reminders("next", "2027-02-03"), [])

    def card(self, *options):
        """Run the card script; returns the card and what it said on screen."""
        done = subprocess.run([sys.executable, str(ROOT / "scripts/generate_report_card.py"), "--workspace",
                               str(self.root), "--task-id", "test", "--html-out", str(self.root / "card.html"), *options],
                              check=True, stdout=subprocess.PIPE)
        return (self.root / "card.html").read_text(), done.stdout.decode()

    def test_card_says_what_was_not_retrieved(self):
        for run_id, pages, said in (("full", self.PAGES, "完整"), ("part", self.PAGES[:1], "局部采样"),
                                    ("none", [], "没取到")):
            path = Path(self.publish(run_id, pages)[0]["snapshot"])
            path.write_text(json.dumps({**json.loads(path.read_text()), "peers": [
                {"asin": "PEER", "brand": None, "role": "direct", "price_child": None,
                 "monthly_units_parent_estimate": None}]}))
            card, _ = self.card("--cadence", "daily", "--snapshot", str(path))
            self.assertEqual([x for x in ("完整", "局部采样", "没取到") if x in card], [said])
            self.assertNotIn("None", card)

    def test_weekly_card_says_which_week_it_shows(self):
        (self.root / "snapshots/test").mkdir(parents=True)
        (self.root / "snapshots/test/2027-W04.weekly.json").write_text(json.dumps(  # Sorts after every 2027 date.
            {"week_window": {"start": "2027-01-25", "end": "2027-01-31", "label": "2027-W04"}}))
        first, second = "2027-01-26 至 2027-02-01", "2027-02-02 至 2027-02-08"
        self.publish("week-1", self.PAGES)
        self.publish("week-2-empty", [], "2027-02-08")
        for options in ((), ("--date", "2027-02-08"), ("--date", "2027-02-10")):
            card, said = self.card("--cadence", "weekly", *options)
            self.assertIn(first, card)
            self.assertIn(f"提醒：{(options or ('', '2027-02-08'))[1]} 往前一周没有周报，这张卡是 {first} 那周的", said)
        self.publish("week-2-full", self.PAGES, "2027-02-08")
        for options, week in (((), second), (("--date", "2027-02-10"), second), (("--date", "2027-02-01"), first)):
            card, said = self.card("--cadence", "weekly", *options)
            self.assertIn(week, card)
            self.assertNotIn("提醒", said)


class InstallTests(unittest.TestCase):
    """Run the real install.sh on made-up packages. A stand-in curl copies a local tarball; nothing goes online."""

    def package(self, version, *extra):
        real = [ROOT / "scripts/init_monitor_workspace.py", *(ROOT / "assets").glob("*.template.*")]
        return {**{str(path.relative_to(ROOT)): path.read_text() for path in real},
                **{name: version for name in ("SKILL.md", "install.sh", "docs/usage-sop.zh.md",
                                              "references/task-schema.md", *extra)}}

    def install(self, tmp, files, rsync):
        with tarfile.open(tmp / "package.tar.gz", "w:gz") as archive:
            for name, text in files.items():
                info = tarfile.TarInfo("amazon-competitor-monitor-main/" + name)
                info.size = len(text.encode())
                archive.addfile(info, io.BytesIO(text.encode()))
        tools = tmp / ("tools-rsync" if rsync else "tools")
        if not tools.exists():
            tools.mkdir()
            for name in ("tar", "gzip", "find", "head", "mktemp", "mkdir", "dirname", "rm", "cp", "cut", "sort",
                         "uniq") + ("rsync",) * rsync:
                if shutil.which(name):
                    (tools / name).symlink_to(shutil.which(name))
            (tools / "curl").write_text('#!/bin/sh\nwhile [ $# -gt 1 ]; do\n'
                                        '  if [ "$1" = -o ]; then cp "$PACKAGE" "$2"; fi\n  shift\ndone\n')
            (tools / "curl").chmod(0o755)
        done = subprocess.run([shutil.which("bash"), str(ROOT / "install.sh"), "--dest", str(tmp / "skills")],
                              env={"PATH": str(tools), "HOME": str(tmp), "PACKAGE": str(tmp / "package.tar.gz")},
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        output = done.stdout.decode()
        self.assertEqual(done.returncode, 0, output)
        return output

    def test_reinstall_keeps_monitoring_data_and_replaces_the_skill(self):
        def contents(folder):
            return {str(path.relative_to(folder)): path.read_text() for path in folder.rglob("*") if path.is_file()}
        for rsync in (True, False):
            with self.subTest(rsync=rsync), tempfile.TemporaryDirectory() as tmp:
                tmp = Path(tmp).resolve()
                skill = tmp / "skills/amazon-competitor-monitor"
                old = self.package("old skill", "scripts/gone.py", "references/gone.md")
                self.assertNotIn("competitor-monitor\"", self.install(tmp, old, rsync))
                self.assertEqual(contents(skill), old)
                # The published examples put the workspace right here, and the monitor then writes into it.
                subprocess.run([sys.executable, "scripts/init_monitor_workspace.py", "--workspace", ".", "--task-id",
                                "demo", "--monitor-type", "asin", "--target", "TESTASIN01"],
                               cwd=str(skill), check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                for name in ("snapshots/demo/2026-12-01.daily.json", "docs/demo-2026-12-01-report.md",
                             "docs/demo-2026-12-01-daily-card.html", "docs/demo-monthly.md", "logs/run.log",
                             "memory/demo/action-ledger.jsonl", "events.json", "my exports/words.csv", ".env"):
                    (skill / name).parent.mkdir(exist_ok=True)
                    (skill / name).write_text("mine")
                mine = {name: text for name, text in contents(skill).items() if name not in old}
                self.assertIn("tasks/demo.yaml", mine)
                new = self.package("new", "references/added.md")
                output = self.install(tmp, new, rsync)
                # Nothing of mine lost, nothing of the old skill left.
                self.assertEqual(sorted(contents(skill)), sorted({**mine, **new}))
                self.assertEqual(contents(skill), {**mine, **new})
                for word in ("tasks", "snapshots", "memory", "logs", "docs", "events.json", "$HOME/competitor-monitor"):
                    self.assertIn(word, output)

    def test_init_reminds_when_the_workspace_is_the_skill_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            skill = Path(tmp).resolve() / "skill"
            shutil.copytree(ROOT / "assets", skill / "assets")
            (skill / "scripts").mkdir()
            shutil.copy(ROOT / "scripts/init_monitor_workspace.py", skill / "scripts")
            for workspace, reminded in ((skill, True), (skill / "work", True), (skill.parent / "outside", False)):
                done = subprocess.run([sys.executable, str(skill / "scripts/init_monitor_workspace.py"), "--workspace",
                                       str(workspace)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                self.assertEqual(done.returncode, 0)  # A reminder, not a refusal.
                self.assertEqual("$HOME/competitor-monitor" in done.stdout.decode(), reminded)
                self.assertTrue((workspace / "snapshots").is_dir())


if __name__ == "__main__":
    unittest.main()
