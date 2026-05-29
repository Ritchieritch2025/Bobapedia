"""蜜雪冰城 成本传导引擎 (MVP) — §10.4 的可运行实现。

读 data/mixue_model.json（由 aggregate.py 从可溯源原子事实重算），
给定某原料价格冲击，沿"营收 → COGS → 原材料 → 单品"价值链传导，量化：
  Δ毛利率 / Δ客单价 / Δ销量 / Δ毛利额。

数据驱动的部分（成本结构权重、毛利基准、客单价）全部来自财报/研报。
两个参数 facts 里没有、是经济学假设，显式可调并在输出中标注【假设】：
  - pass_through : 成本上升中转嫁给售价的比例 (0=自己全扛, 1=全转嫁)
  - elasticity   : 价格弹性 (涨价 1% → 销量变动百分比，平价高频饮品通常 -0.3~-0.8)

不依赖 Neo4j。 运行:  python src/transmission.py
"""

import os
import json
import io
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

MODEL_PATH = os.path.join(os.path.dirname(__file__), "..", "data", "mixue_model.json")

# —— 经济学假设 (数据缺口，待补真实弹性/转嫁率) ——
DEFAULT_PASS_THROUGH = 0.0   # 默认：蜜雪自己扛全部成本冲击（最保守，看纯毛利冲击）
DEFAULT_ELASTICITY = -0.5    # 默认：平价高频，涨价1%销量降0.5%


def load_model():
    with open(MODEL_PATH, encoding="utf-8") as fh:
        return json.load(fh)


def ingredient_revenue_share(model, ingredient):
    """某原料成本占营收的比例 (fraction)。

    = COGS占营收 × 原材料占COGS × 该单品占原材料(归一)
    """
    gm = model["gross_margin_baseline"]["pct"] / 100.0
    cogs_rate = 1 - gm
    rm_share = model["raw_material_share_of_cogs_pct"] / 100.0
    item = model["raw_material_breakdown"][ingredient]
    item_share = item["normalized_pct"] / 100.0
    return cogs_rate * rm_share * item_share


def shock(model, ingredient, delta_pct,
          pass_through=DEFAULT_PASS_THROUGH, elasticity=DEFAULT_ELASTICITY):
    """某原料价格 +delta_pct%，返回传导结果 (单位：百分点 / %)。"""
    rev_share = ingredient_revenue_share(model, ingredient)        # 占营收比例
    cogs_increase_pp = rev_share * (delta_pct / 100.0) * 100       # COGS 上升的营收百分点

    gm_base = model["gross_margin_baseline"]["pct"]
    # 自己扛的部分压毛利；转嫁的部分变成涨价
    gm_drop_pp = cogs_increase_pp * (1 - pass_through)
    gm_new = gm_base - gm_drop_pp

    price_change_pct = cogs_increase_pp * pass_through             # 涨价幅度(%)
    volume_change_pct = price_change_pct * elasticity             # 销量变动(%)
    # 营收变动 ≈ 涨价 + 量变 (一阶近似)
    revenue_change_pct = price_change_pct + volume_change_pct

    return {
        "ingredient": ingredient,
        "delta_pct": delta_pct,
        "ingredient_share_of_revenue_pct": round(rev_share * 100, 2),
        "cogs_increase_pp": round(cogs_increase_pp, 3),
        "gross_margin_base_pct": gm_base,
        "gross_margin_new_pct": round(gm_new, 3),
        "gross_margin_drop_pp": round(gm_drop_pp, 3),
        "price_change_pct": round(price_change_pct, 3),
        "volume_change_pct": round(volume_change_pct, 3),
        "revenue_change_pct": round(revenue_change_pct, 3),
        "assumptions": {"pass_through": pass_through, "elasticity": elasticity},
    }


def sensitivity_table(model, delta_pct=10):
    """对每种原料 +delta_pct%，按毛利冲击排序。"""
    rows = []
    for ing in model["raw_material_breakdown"]:
        r = shock(model, ing, delta_pct, pass_through=0.0)  # 纯毛利冲击口径
        rows.append((ing, r["ingredient_share_of_revenue_pct"], r["gross_margin_drop_pp"]))
    return sorted(rows, key=lambda x: -x[2])


def main():
    model = load_model()
    gm = model["gross_margin_baseline"]
    print(f"== 蜜雪冰城 成本传导引擎 (基准毛利率 {gm['pct']}% @ {model['gross_margin_baseline_period']}) ==")
    print(f"   来源: {gm['source_doc']} p.{gm['page']}\n")

    # 算例 1：柠檬(水果类) +10%，自扛 (pass_through=0)
    print("【算例】水果类(柠檬为主) 价格 +10%，蜜雪自扛（pass_through=0）:")
    r = shock(model, "水果类", 10, pass_through=0.0)
    print(f"   水果占营收 {r['ingredient_share_of_revenue_pct']}% → COGS+{r['cogs_increase_pp']}pp")
    print(f"   毛利率 {r['gross_margin_base_pct']}% → {r['gross_margin_new_pct']}%  (降 {r['gross_margin_drop_pp']}pp)\n")

    # 算例 2：同样冲击，转嫁 50% 给售价
    print("【算例】同上，但 50% 转嫁给售价（pass_through=0.5, ε=-0.5）:")
    r2 = shock(model, "水果类", 10, pass_through=0.5, elasticity=-0.5)
    print(f"   毛利率降 {r2['gross_margin_drop_pp']}pp | 涨价 {r2['price_change_pct']}% "
          f"→ 销量 {r2['volume_change_pct']}% → 营收 {r2['revenue_change_pct']}%")
    print(f"   【假设】pass_through={r2['assumptions']['pass_through']}, "
          f"elasticity={r2['assumptions']['elasticity']}（数据缺口，可调）\n")

    # 敏感度排名
    print("【敏感度排名】各原料 +10% 对毛利的冲击（自扛口径，pp）:")
    print(f"   {'原料':8} {'占营收%':>8} {'毛利冲击pp':>10}")
    for ing, share, drop in sensitivity_table(model, 10):
        print(f"   {ing:8} {share:>8} {drop:>10}")


if __name__ == "__main__":
    main()
