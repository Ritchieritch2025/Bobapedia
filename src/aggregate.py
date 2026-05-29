"""Aggregate atomic facts (data/facts.jsonl) into a structured transmission-model
parameter set for 蜜雪冰城 → data/mixue_model.json.

This is the §11.1 aggregation layer: the model is recomputed from the auditable
atomic-fact layer, never hand-entered. Every derived parameter keeps the
source_doc + page of the fact it came from, so the model stays traceable.

Run:  python src/aggregate.py
"""

import os
import re
import json
import io
import sys

# Windows console is cp1252 by default; force UTF-8 so 中文 prints/writes cleanly.
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

FACTS_PATH = os.path.join(os.path.dirname(__file__), "..", "data", "facts.jsonl")
OUT_PATH = os.path.join(os.path.dirname(__file__), "..", "data", "mixue_model.json")
BRAND = "蜜雪冰城"


def parse_value(raw):
    """Turn a messy value string into a float.

    Handles: ranges ("约20%-25%" -> 22.5), '超/约' prefixes ("超600" -> 600),
    thousands separators, and trailing units. Returns None if no number found.
    """
    s = str(raw).replace(",", "").replace("约", "").replace("%", "")
    # All model quantities here are non-negative; do NOT treat a range '-' as a sign.
    nums = re.findall(r"\d+(?:\.\d+)?", s)
    if not nums:
        return None
    nums = [float(n) for n in nums]
    # range like "20-25" / "15~18" / "10—15" -> midpoint
    if len(nums) >= 2 and re.search(r"\d\s*[-~—－]\s*\d", s):
        return (nums[0] + nums[1]) / 2
    return nums[0]


def load_brand_facts():
    facts = []
    with open(FACTS_PATH, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                facts.append(json.loads(line))
    return [f for f in facts if f.get("brand") == BRAND]


def src(fact):
    """Compact traceability stamp for a fact."""
    return {"value": fact.get("value"), "source_doc": fact.get("source_doc"),
            "page": fact.get("page"), "period": fact.get("period")}


def build_model(facts):
    by_field = {}
    for f in facts:
        # keep first occurrence per (field, period) so repeats don't clobber
        by_field.setdefault(f.get("field"), f)

    model = {"brand": BRAND, "_note": "由 src/aggregate.py 从 facts.jsonl 重算，参数附带来源；区间值取中点。"}

    # ---- 1. 毛利率时间序列 (取核验过的财报/研报值) ----
    gm_series = {}
    for f in facts:
        fld = f.get("field", "")
        if fld.startswith("gross_margin_") and "main_business" not in fld and "excl" not in fld:
            v = parse_value(f.get("value"))
            period = f.get("period") or fld.replace("gross_margin_", "")
            if v is not None and 10 < v < 60:  # sanity: overall GM band
                gm_series[period] = {"pct": v, **src(f)}
    model["gross_margin_series"] = gm_series
    # baseline = most recent period we have (prefer 2025H1)
    baseline_key = "2025H1" if "2025H1" in gm_series else (sorted(gm_series)[-1] if gm_series else None)
    model["gross_margin_baseline"] = gm_series.get(baseline_key)
    model["gross_margin_baseline_period"] = baseline_key

    # ---- 2. COGS 构成 (从合并字段 "销售成本构成" 解析) ----
    cogs = {}
    comp = by_field.get("销售成本构成")
    if comp:
        for label, num in re.findall(r"([一-龥]+?)([\d.]+)%", str(comp.get("value"))):
            cogs[label] = float(num)
        model["cogs_composition_pct"] = cogs
        model["cogs_composition_src"] = src(comp)
    # 原材料占 COGS 比例 (优先用合并字段里的"原材料"，否则用单列 raw_material_cost_pct 最新值)
    rm_share = cogs.get("原材料")
    if rm_share is None:
        rm_facts = [f for f in facts if f.get("field", "").startswith("raw_material_cost_pct")]
        if rm_facts:
            rm_share = parse_value(rm_facts[-1].get("value"))
    model["raw_material_share_of_cogs_pct"] = rm_share

    # ---- 3. 原材料单品占比 (字段 原材料成本占比_X)，取中点后归一到 100 ----
    raw_items = {}
    for f in facts:
        m = re.match(r"^原材料成本占比_(.+)$", f.get("field", ""))
        if m:
            v = parse_value(f.get("value"))
            if v is not None:
                raw_items[m.group(1)] = {"midpoint_pct": v, **src(f)}
    total = sum(d["midpoint_pct"] for d in raw_items.values())
    if total:
        for d in raw_items.values():
            d["normalized_pct"] = round(d["midpoint_pct"] / total * 100, 2)
    model["raw_material_breakdown"] = raw_items
    model["raw_material_breakdown_sum_raw"] = round(total, 2)

    # ---- 4. 价格 / 销量 / 加盟 ----
    def pick(field_names, lo=None, hi=None):
        for name in field_names:
            f = by_field.get(name)
            if f:
                v = parse_value(f.get("value"))
                if v is not None and (lo is None or v >= lo) and (hi is None or v <= hi):
                    return {"value": v, **src(f)}
        return None

    model["price_per_cup_rmb"] = pick(["客单价_2023", "人均价格"], lo=1, hi=30)
    model["cups_per_store_per_day"] = pick(["日均出杯量", "单店日均销量"], lo=50)
    model["store_gross_margin_pct"] = pick(["单店毛利率"], lo=10, hi=90)
    fr = [f for f in facts if f.get("field", "").startswith("franchise_service_gross_margin")]
    if fr:
        model["franchise_service_gross_margin_pct"] = {"value": parse_value(fr[-1].get("value")), **src(fr[-1])}

    return model


def main():
    facts = load_brand_facts()
    model = build_model(facts)
    # newline="\n" keeps line endings as LF on Windows too (avoids CRLF churn in git).
    with open(OUT_PATH, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(model, fh, ensure_ascii=False, indent=2)
        fh.write("\n")

    gm = model.get("gross_margin_baseline")
    print(f"蜜雪模型参数已生成 -> {os.path.relpath(OUT_PATH)}")
    print(f"  毛利率基准 ({model.get('gross_margin_baseline_period')}): {gm['pct'] if gm else 'NA'}%")
    print(f"  原材料占COGS: {model.get('raw_material_share_of_cogs_pct')}%")
    print(f"  COGS构成: {model.get('cogs_composition_pct')}")
    print("  原材料单品(归一%):")
    for name, d in sorted(model["raw_material_breakdown"].items(),
                          key=lambda kv: -kv[1]["normalized_pct"]):
        print(f"    {name:6} 中点{d['midpoint_pct']:>5}% -> 归一{d['normalized_pct']:>5}%")
    price = model.get("price_per_cup_rmb")
    print(f"  客单价: {price['value'] if price else 'NA'} 元 | 日均出杯: "
          f"{model['cups_per_store_per_day']['value'] if model.get('cups_per_store_per_day') else 'NA'} 杯")


if __name__ == "__main__":
    main()
