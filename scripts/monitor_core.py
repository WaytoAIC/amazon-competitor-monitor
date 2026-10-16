#!/usr/bin/env python3
"""Validate SellerSprite evidence without conflating scope, windows or missing data."""

import hashlib
import json
import os
import statistics
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_atomic(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        stream.write(text)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def write_json(path, value):
    write_atomic(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def load_config(workspace, task_id):
    config = yaml.safe_load((Path(workspace) / "tasks" / f"{task_id}.yaml").read_text())
    if config["task_id"] != task_id or not config.get("enabled"):
        raise ValueError("Task identity mismatch or task disabled")
    if config["mcp"] not in {"sellersprite-mcp", "sorftime_mcp"}:
        raise ValueError("Unsupported task source")
    return config


def timestamp(value):
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000, timezone.utc).isoformat()
    return str(value)


def payload(call):
    result = call["result"]
    if result.get("isError"):
        raise ValueError("MCP error result")
    blocks = [x["text"] for x in result.get("content", []) if x.get("type") == "text"]
    if len(blocks) != 1:
        raise ValueError("Expected one JSON response")
    body = json.loads(blocks[0])
    if body.get("code") != "OK" or "data" not in body:
        raise ValueError(f"Source rejected request: {body.get('code')}")
    return body["data"]


def exact_item(items, asin):
    matches = [x for x in items if x.get("asin") == asin]
    if len(matches) != 1:
        raise ValueError(f"Expected exactly one record for {asin}; got {len(matches)}")
    return matches[0]


def normalize_keywords(calls, asin, marketplace):
    if not calls:
        return {"complete": False, "total": None, "retrieved_count": 0, "items": [],
                "errors": ["No keyword pages"]}
    rows, totals, pages, sizes, signatures = [], set(), [], set(), set()
    for call in calls:
        query = call["args"]["request"]
        if query["asin"] != asin or query["marketplace"] != marketplace:
            raise ValueError("Keyword target mismatch")
        signature = {k: v for k, v in query.items() if k not in {"page", "returnFields"}}
        signatures.add(digest(signature))
        data = payload(call)
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            raise ValueError("OK response lacks keyword items; retry without returnFields")
        if not isinstance(data.get("total"), int):
            raise ValueError("Missing keyword total")
        totals.add(data["total"])
        pages.append(query.get("page", 1))
        sizes.add(query["size"])
        rows.extend(data["items"])
    unique = {}
    duplicates = []
    for row in rows:
        key = row["keyword"].strip().casefold()
        if key in unique:
            duplicates.append(key)
        unique[key] = row
    errors = []
    if len(totals) != 1 or len(signatures) != 1 or len(sizes) != 1:
        errors.append("Pagination query or total changed")
    if duplicates:
        errors.append("Duplicate keywords across pages")
    if sorted(pages) != list(range(1, len(pages) + 1)):
        errors.append("Missing or repeated pages")
    total = max(totals)
    if len(unique) != total:
        errors.append("Retrieved keyword count differs from total")
    items = []
    for key, row in unique.items():
        natural = row.get("rankPosition") or {}
        ad = row.get("adPosition") or {}
        share = row.get("trafficPercentage")
        if share is not None and not 0 <= share <= 1:
            raise ValueError("Invalid exposure share")
        items.append({"keyword": row["keyword"], "key": key, "exposure_share": share,
                      "natural_rank": natural.get("position"), "ad_rank": ad.get("position"),
                      "natural_observed_at": timestamp(natural.get("updatedTime")),
                      "ad_observed_at": timestamp(ad.get("updatedTime")),
                      "source_updated_at": timestamp(row.get("updatedTime")),
                      "aba_week_start": timestamp(row.get("searchesRankTimeFrom")),
                      "aba_week_end": timestamp(row.get("searchesRankTimeTo"))})
    items.sort(key=lambda x: (-(x["exposure_share"] or 0), x["key"]))
    return {"complete": not errors, "total": total, "retrieved_count": len(items),
            "query_month": calls[0]["args"]["request"].get("month"),
            "window": "calendar_month" if calls[0]["args"]["request"].get("month") else "rolling_30_days",
            "share_basis": "estimated_exposure_not_clicks_or_orders",
            "fingerprint": digest(items), "errors": errors, "items": items}


def keyword_diff(current, previous):
    if not previous or not current["complete"] or not previous.get("complete"):
        return {"comparable": False, "added": None, "removed": None,
                "reason": "Two complete same-query keyword sets required"}
    if (current["window"], current["query_month"]) != (previous["window"], previous["query_month"]):
        return {"comparable": False, "added": None, "removed": None, "reason": "Window mismatch"}
    old, new = {x["key"] for x in previous["items"]}, {x["key"] for x in current["items"]}
    return {"comparable": True, "added": sorted(new - old), "removed": sorted(old - new),
            "changed_source_evidence": current["fingerprint"] != previous["fingerprint"]}


def review_record(row, parent, calendar_timezone="Asia/Shanghai"):
    # Some responses have no review ID. Identity excludes retrieval time and mutable likes.
    identity = {k: row.get(k) for k in ("author", "date", "title", "content", "skus")}
    identity["parent"] = parent
    instant = datetime.fromtimestamp(row["date"] / 1000, timezone.utc)
    return {"event_id": row.get("id") or digest(identity),
            "date": instant.astimezone(ZoneInfo(calendar_timezone)).date().isoformat(),
            "source_timestamp_utc": instant.isoformat(), "source_calendar_timezone": calendar_timezone,
            "star": row.get("star"), "title": row.get("title"), "content": row.get("content"),
            "skus": row.get("skus", []), "scope": "parent_review_feed_variant_labeled"}


def product_record(row):
    return {"asin": row["asin"], "parent_asin": row.get("parent"), "brand": row.get("brand"),
            "title": row.get("title"), "price_child": row.get("price"),
            "monthly_units_parent_estimate": row.get("units"),
            "child_units_30d_source_value": row.get("amzUnit"),
            "child_units_observed_at": timestamp(row.get("amzUnitDate")),
            "bsr_lookup": row.get("bsr"), "rating": row.get("rating"),
            "ratings_parent": row.get("ratings"), "fulfillment": row.get("fulfillment"),
            "sku": row.get("sku"), "image_url": row.get("imageUrl")}


def compare_peers(product, peers, previous):
    if not previous:
        return {"status": "baseline_only", "causal_attribution": False, "relative_change_pp": None}
    old = {x["asin"]: x for x in previous.get("peers", [])}
    same_cohort = set(old) == {x["asin"] for x in peers}
    changes = []
    for row in peers:
        before = old.get(row["asin"], {})
        units = before.get("monthly_units_parent_estimate")
        if (row["role"] == "direct" and before.get("role") == "direct" and units and
                row["parent_asin"] == before.get("parent_asin") and row["monthly_units_parent_estimate"] is not None):
            changes.append(row["monthly_units_parent_estimate"] / units - 1)
    prior = previous["product"].get("monthly_units_parent_estimate")
    valid = same_cohort and len(changes) >= 2 and prior and product["monthly_units_parent_estimate"] is not None
    return {"status": "matched_cohort" if valid else "insufficient_matching_controls",
            "direct_peer_count": len(changes), "causal_attribution": False,
            "relative_change_pp": round((product["monthly_units_parent_estimate"] / prior - 1 -
                                          statistics.median(changes)) * 100, 2) if valid else None,
            "scope_note": "父体月销量估计相对直接对照的变化差，仅描述相关性；不混入邻近场景"}


def build_snapshot(bundle, config, run_id, run_date, baseline=None):
    if config["mcp"] != "sellersprite-mcp" or config["monitor_type"] != "asin":
        raise ValueError("Snapshot runner supports SellerSprite single-ASIN tasks only")
    asin, market = config["targets"]["asin"], config["marketplace"]
    if (bundle.get("source"), bundle.get("asin"), bundle.get("marketplace")) != (config["mcp"], asin, market):
        raise ValueError("Raw bundle source/target mismatch")
    calls = bundle["calls"]
    for call in calls.values():
        if not call["tool"].startswith("mcp__sellersprite_mcp__"):
            raise ValueError("Mixed MCP sources")
    detail = payload(calls["detail"])
    if detail.get("asin") != asin or detail.get("marketplace") != market:
        raise ValueError("Detail identity mismatch")
    lookup = exact_item(payload(calls["lookup_exact"])["items"], asin)
    if not detail.get("parent") or detail["parent"] != lookup.get("parent"):
        raise ValueError("Parent identity missing or disagrees between tools")
    product = product_record(lookup)
    product.update({"price_child": detail["price"], "coupon_child": detail.get("coupon"),
                    "bsr_detail": detail.get("bsrRank"), "variations": detail.get("variationList", []),
                    "variation_count": detail.get("variations"), "subcategory": detail.get("subcategories", []),
                    "source_updated_at": timestamp(detail.get("updatedTime"))})
    keyword_calls = [v for k, v in calls.items() if k.startswith("traffic_page")]
    traffic = normalize_keywords(keyword_calls, asin, market)
    old_v2 = baseline if baseline and baseline.get("schema_version") == 2 else None
    same_parent = bool(old_v2 and old_v2["product"]["parent_asin"] == product["parent_asin"])
    if old_v2 and not same_parent:
        raise ValueError("Parent changed; establish a new comparable baseline")
    watchlist = []
    by_key = {x["key"]: x for x in traffic["items"]}
    fixed_query_keys = set()
    for name, call in calls.items():
        if not name.startswith("watch_keyword_"):
            continue
        query = call["args"]["request"]
        if query["asin"] != asin or query["marketplace"] != market:
            raise ValueError("Fixed keyword target mismatch")
        data = payload(call)
        if not isinstance(data.get("items"), list):
            raise ValueError("Fixed keyword response lacks items")
        key = query["keyword"].strip().casefold()
        matches = [x for x in data["items"] if x["keyword"].strip().casefold() == key]
        if len(matches) == 1:
            row = matches[0]
            by_key[key] = {"natural_rank": (row.get("rankPosition") or {}).get("position"),
                           "exposure_share": row.get("trafficPercentage")}
            fixed_query_keys.add(key)
    for word in config.get("collection", {}).get("keyword_watchlist", []):
        row = by_key.get(word.casefold())
        watchlist.append({"keyword": word, "status": ("observed_fixed_query" if word.casefold() in fixed_query_keys else "observed") if row else
                          ("not_returned_in_complete_set" if traffic["complete"] else "unknown_partial"),
                          "natural_rank": row["natural_rank"] if row else None,
                          "exposure_share": row["exposure_share"] if row else None})
    reviews_data = payload(calls["reviews"])
    reviews = [review_record(x, product["parent_asin"], config.get("collection", {}).get(
        "source_calendar_timezone", "Asia/Shanghai")) for x in reviews_data["items"]]
    old_ids = {r["event_id"] for r in (old_v2 or {}).get("reviews", {}).get("items", [])}
    old_latest = (baseline or {}).get("summary", {}).get("latest_review_date")
    if old_v2:
        old_latest = old_v2["reviews"].get("latest_date")
    new_reviews = [r for r in reviews if r["event_id"] not in old_ids and old_latest and r["date"] > old_latest]
    peers = []
    peer_items = payload(calls["peer_lookup"])["items"] if "peer_lookup" in calls else []
    seen_parents = {product["parent_asin"]}
    for peer in config.get("comparison", {}).get("peers", []):
        row = exact_item(peer_items, peer["asin"])
        if row.get("parent") in seen_parents or row.get("parent") != peer["parent_asin"]:
            raise ValueError("Peer parent duplicated or changed")
        if row.get("fulfillment") != "FBA" or row.get("nodeIdPath") != detail.get("nodeIdPath"):
            raise ValueError("Peer no longer matches category/fulfillment")
        seen_parents.add(row["parent"])
        peers.append({**product_record(row), "role": peer["role"], "selection_reason": peer["reason"]})
    warnings = list(traffic["errors"])
    if product["bsr_lookup"] != product["bsr_detail"]:
        warnings.append("两个工具的 BSR 不一致，分别保留，不合并解释")
    if not old_v2:
        warnings.append("首次 v2 基线，旧关键词局部样本不能推断历史丢失词")
    if old_latest and not new_reviews:
        warnings.append("采样未见更新评论，不代表 Amazon 没有新增评论")
    return {"schema_version": 2, "task_id": config["task_id"], "run_id": run_id, "date": run_date,
            "collection_mode": bundle.get("collection_mode", "full"),
            "asin": asin, "marketplace": market, "source_mcp": config["mcp"],
            "collected_at": max(c["retrieved_at"] for c in calls.values()),
            "baseline": {"run_id": (baseline or {}).get("run_id"),
                         "date": (baseline or {}).get("date"), "same_parent_verified": same_parent,
                         "legacy": bool(baseline and not old_v2)},
            "product": product, "traffic": traffic, "watchlist": watchlist,
            "keyword_changes": keyword_diff(traffic, (old_v2 or {}).get("traffic")),
            "reviews": {"total": reviews_data.get("total"), "sample_size": len(reviews),
                        "latest_date": max((r["date"] for r in reviews), default=None),
                        "items": reviews, "new_since_baseline": new_reviews,
                        "new_status": "baseline_only" if not old_latest else "sample_compared"},
            "peers": peers, "peer_trend": compare_peers(product, peers, old_v2),
            "quality": {"warnings": warnings, "keyword_complete": traffic["complete"],
                        "source_payload_hash": digest(bundle), "raw_preserved": True},
            "radar": {key: {"score": None, "status": "unknown", "confidence": "low",
                            "reason": reason} for key, reason in {
                            "traffic_efficiency": "缺少获客成本；仅能观察曝光与排名",
                            "conversion_efficiency": "缺少该子体真实点击与订单转化率",
                            "supply_chain_efficiency": "缺少采购、交期和库存数据",
                            "capital_strength": "缺少资金与库存周转数据"}.items()}}
