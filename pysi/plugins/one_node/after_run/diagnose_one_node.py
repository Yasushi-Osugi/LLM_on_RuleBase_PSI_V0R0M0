#pysi.plugins.one_node.after_run.diagnose_one_node.py

# ********
# SEASONAL_PREBUILD追加
# ********
#**端境期（cap_P==0 が続く期間）**に
#backlog>0 または inventory が需要に対して薄い（=在庫が底を打つ）を検知
#その直前の **収穫期（cap_P>0 の期間）**で
#production/cap_P が低く 作り溜め余地（slack）があったを検知
#すると「前年のPを前倒しで積むべき」＝ SEASONAL_PREBUILD を出す

#pysi.plugins.one_node.after_run.diagnose_one_node.py

# ********
# SEASONAL_PREBUILD追加
# ********
#**端境期（cap_P==0 が続く期間）**に
#backlog>0 または inventory が需要に対して薄い（=在庫が底を打つ）を検知
#その直前の **収穫期（cap_P>0 の期間）**で
#production/cap_P が低く 作り溜め余地（slack）があったを検知
#すると「前年のPを前倒しで積むべき」＝ SEASONAL_PREBUILD を出す

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd


def register(bus) -> None:
    # export_bundle(priority=50) の後に実行して、output/one_node_result_timeseries.csv を読む
    bus.add_action("one_node.after_run", diagnose_after_run, priority=60)


@dataclass
class Thresholds:
    # backlog が連続何期>0で「供給不足」とみなすか
    backlog_streak_n: int = 2
    # service level 平均がこれ未満なら警告（demand>0の期のみ）
    service_level_target: float = 0.95
    # cap 利用率がこれ以上で「張り付き」とみなす
    cap_bind_ratio: float = 0.95
    # 張り付きが連続何期で問題とみなすか
    cap_bind_streak_n: int = 2
    # 需要変動（CV）がこれ以上で「需要が暴れている」
    demand_cv_threshold: float = 0.30
    # 在庫がcap_I超過が連続何期で問題とみなすか
    inv_over_cap_streak_n: int = 2

    # --- SEASONAL_PREBUILD (前年P→翌年端境期I を拾う最小診断) ---
    # stress月（在庫薄 or backlog増）から遡って、prebuild候補（月）を探す最大遡り
    seasonal_prebuild_lookback_months: int = 6

    # 在庫が「平均需要×この月数」を下回ると stress とみなす（例: 0.25なら “0.25ヶ月分”）
    seasonal_prebuild_inv_months: float = 0.25
    seasonal_prebuild_reco_rate: float = 1.00  # reco production +rate
    # backlogがこの値を超える月は stress とみなす（0なら backlog>0）
    seasonal_prebuild_backlog_threshold: float = 0.0


def _safe_mean(x: np.ndarray) -> float:
    x = x[np.isfinite(x)]
    return float(x.mean()) if len(x) else float("nan")


def _to_float_array(df: pd.DataFrame, col: str, default: float = 0.0) -> np.ndarray:
    if col not in df.columns:
        return np.full(len(df), default, dtype=float)
    return pd.to_numeric(df[col], errors="coerce").fillna(default).astype(float).to_numpy()


def _streak_months(mask: Sequence[bool], months: Sequence[str]) -> Tuple[int, List[str]]:
    """
    最長の連続Trueの長さと、その代表区間（月のリスト）を返す。
    （同率が複数ある場合は後ろ側を採用）
    """
    best_len = 0
    best_end = -1
    cur = 0
    for i, b in enumerate(mask):
        cur = (cur + 1) if b else 0
        if cur >= best_len:
            best_len = cur
            best_end = i
    if best_len <= 0:
        return 0, []
    start = best_end - best_len + 1
    return int(best_len), list(months[start : best_end + 1])





# ============================
# Calc Crop Year demand and supply balance
# ============================
def _ym(s: str) -> Tuple[int, int]:
    y, m = s.split("-")
    return int(y), int(m)

def _infer_harvest_month_numbers(config: Dict[str, Any]) -> List[int]:
    """
    config.domain.rice.prod_window=["2026-09","2026-10"] みたいな設定から
    harvest month (9,10) を抽出。無ければ [9,10]。
    """
    dom = (config.get("domain") or {}).get("rice") or {}
    prod_window = dom.get("prod_window") or []
    out: List[int] = []
    if isinstance(prod_window, list):
        for it in prod_window:
            if isinstance(it, str) and "-" in it:
                _, m = _ym(it)
                out.append(m)
    out = sorted(set(out))
    return out if out else [9, 10]

def _crop_year_label(y: int) -> str:
    # crop year "2026" means 2026-09 .. 2027-08
    return str(y)

def _crop_year_of_month(month: str, start_month: int = 9) -> int:
    y, m = _ym(month)
    return y if m >= start_month else (y - 1)

def _recommend_production_by_crop_year(
    ts_csv_path: Path,
    config: Dict[str, Any],
    crop_year_start_month: int = 9,
) -> List[Dict[str, Any]]:
    """
    Demand(MKT) をベースに CropYear(9..翌8) の需給ギャップを計算し、
    収穫月に production_adjust_timeseries_csv の delta を配賦する recommend を返す。
    """
    if not ts_csv_path.exists():
        return []

    df = pd.read_csv(ts_csv_path)
    if "month" not in df.columns or "demand" not in df.columns or "production" not in df.columns:
        return []

    # safety factor: 1.0ならギャップ埋め、>1なら余裕を積む
    diag = (config.get("diagnose") or {})
    safety = float(diag.get("seasonal_prebuild_reco_rate", 1.0) or 1.0)

    harvest_month_nums = _infer_harvest_month_numbers(config)

    # crop year groups
    months = [m for m in df["month"].tolist() if isinstance(m, str) and "-" in m]
    cy_set = sorted(set(_crop_year_of_month(m, crop_year_start_month) for m in months))

    recs: List[Dict[str, Any]] = []
    for cy in cy_set:
        # crop year months: cy-09 .. cy+1-08
        cy_months = []
        for m in months:
            y, mm = _ym(m)
            if (y == cy and mm >= crop_year_start_month) or (y == cy + 1 and mm < crop_year_start_month):
                cy_months.append(m)

        if not cy_months:
            continue

        sub = df[df["month"].isin(cy_months)].copy()
        demand_total = float(sub["demand"].fillna(0).sum())
        prod_total = float(sub["production"].fillna(0).sum())

        # beginning inventory at cy-08 (end of previous month)
        prev_month = f"{cy}-{crop_year_start_month-1:02d}"  # for start=9 -> "YYYY-08"
        i_start = 0.0
        prev_row = df[df["month"] == prev_month]
        if len(prev_row) == 1 and "inventory" in df.columns:
            i_start = float(prev_row["inventory"].iloc[0] or 0.0)

        supply_total = i_start + prod_total
        gap = demand_total - supply_total  # >0 means shortage on total (crop-year balance)

        # 小さいギャップは無視（誤差・丸め）
        if gap <= 1e-6:
            continue

        delta_total = gap * safety

        # allocate to harvest months of that crop year (e.g., cy-09 & cy-10)
        harvest_months = [f"{cy}-{mm:02d}" for mm in harvest_month_nums]
        # only keep months that exist in df timeline
        harvest_months = [m for m in harvest_months if m in set(months)]
        if not harvest_months:
            continue

        delta_each = delta_total / len(harvest_months)

        recs.append(
            {
                "operator": "production_adjust_timeseries_csv",
                "hint": {
                    "months": harvest_months,
                    "delta": float(delta_each),
                    "rate": 0.0,
                    "enabled": True,
                    # explainability (後で diagnosis.json を読めるように)
                    "reason": {
                        "method": "crop_year_balance",
                        "crop_year": _crop_year_label(cy),
                        "crop_year_months": [cy_months[0], cy_months[-1]],
                        "demand_total": demand_total,
                        "production_total": prod_total,
                        "begin_inventory": i_start,
                        "supply_total": supply_total,
                        "gap": gap,
                        "safety_factor": safety,
                        "delta_total": delta_total,
                    },
                },
            }
        )

    return recs



# ============================
# PATCHED: threshold loader
# ============================
def _load_thresholds(run_dir: Path) -> Thresholds:
    """
    しきい値（Thresholds）のロード優先順位

    1) meta/output の run_meta.json に書かれた args.run_meta（= シナリオ設定JSON）を参照し、
       その中の config.diagnose を採用（最優先）
    2) meta/output の run_meta.json に config.diagnose があれば採用
    3) 上記が無ければデフォルト（Thresholds()）

    併せて、採用したファイルとキーをログ出力する。
    """

    def _read_json(path: Path) -> Dict[str, Any]:
        return json.loads(path.read_text(encoding="utf-8"))

    def _repo_root_from_run_dir(rd: Path) -> Path:
        # rd = <REPO>/runs/one_node/<timestamp>
        # parents[0]=<timestamp>, [1]=one_node, [2]=runs, [3]=<REPO>
        try:
            return rd.parents[3]
        except Exception:
            return rd.parent

    def _resolve_path(rd: Path, p: str) -> Path:
        cand = Path(p)
        if cand.is_absolute():
            return cand
        repo_root = _repo_root_from_run_dir(rd)
        # まず repo ルートから解決（configs/... を想定）
        c1 = repo_root / cand
        if c1.exists():
            return c1
        # 次に run_dir から解決（念のため）
        c2 = rd / cand
        if c2.exists():
            return c2
        # 最後にそのまま（後段で exists 判定）
        return cand

    def _pick_run_meta(rd: Path) -> Tuple[Optional[Path], Dict[str, Any]]:
        # meta 優先、無ければ output へフォールバック
        for rel in ("meta/run_meta.json", "output/run_meta.json"):
            path = rd / rel
            if path.exists():
                try:
                    return path, _read_json(path)
                except Exception:
                    # 壊れていても診断の失敗で run を止めない
                    print(f"[one_node.diagnose] WARN: failed to read JSON: {path}")
                    return path, {}
        return None, {}

    th = Thresholds()

    meta_path, meta = _pick_run_meta(run_dir)
    if not meta:
        # 何も読めない場合はデフォルト
        if meta_path is None:
            print("[one_node.diagnose] thresholds: use defaults (run_meta.json not found)")
        else:
            print(f"[one_node.diagnose] thresholds: use defaults (run_meta.json unreadable: {meta_path})")
        return th

    # --- 最優先: args.run_meta (scenario config json) ---
    scenario_cfg_path: Optional[Path] = None
    cfg: Any = None
    try:
        args = meta.get("args") or {}
        run_meta_ref = args.get("run_meta")  # e.g., "configs/rice_demand_adjust_demo.json"
        if isinstance(run_meta_ref, str) and run_meta_ref.strip():
            scenario_cfg_path = _resolve_path(run_dir, run_meta_ref.strip())
            if scenario_cfg_path.exists():
                scenario_cfg = _read_json(scenario_cfg_path)
                cfg = ((scenario_cfg.get("config") or {}).get("diagnose")) or None
    except Exception:
        cfg = None

    # --- 次点: run_meta.json の中の config.diagnose ---
    if not isinstance(cfg, dict):
        cfg = ((meta.get("config") or {}).get("diagnose")) or {}

    # --- 採用元ログ ---
    src = "defaults"
    if (
        scenario_cfg_path
        and scenario_cfg_path.exists()
        and isinstance(((meta.get("args") or {}).get("run_meta")), str)
        and isinstance(cfg, dict)
        and cfg
    ):
        src = f"scenario_config:{scenario_cfg_path}"
    elif meta_path and isinstance(cfg, dict) and cfg:
        src = f"run_meta:{meta_path}"

    print(f"[one_node.diagnose] thresholds source = {src}")

    # --- Thresholds apply (alias-friendly) ---
    try:
        th.backlog_streak_n = int(cfg.get("backlog_streak_n", th.backlog_streak_n))
        th.service_level_target = float(cfg.get("service_level_target", th.service_level_target))
        th.cap_bind_ratio = float(cfg.get("cap_bind_ratio", th.cap_bind_ratio))
        th.cap_bind_streak_n = int(cfg.get("cap_bind_streak_n", th.cap_bind_streak_n))
        th.demand_cv_threshold = float(cfg.get("demand_cv_threshold", th.demand_cv_threshold))
        th.inv_over_cap_streak_n = int(cfg.get("inv_over_cap_streak_n", th.inv_over_cap_streak_n))

        # --- SEASONAL_PREBUILD (alias-friendly) ---
        th.seasonal_prebuild_lookback_months = int(
            cfg.get(
                "prebuild_lookback_months",
                cfg.get(
                    "seasonal_prebuild_lookback_months",
                    th.seasonal_prebuild_lookback_months,
                ),
            )
        )

        th.seasonal_prebuild_inv_months = float(
            cfg.get(
                "lean_inv_vs_demand_ratio",
                cfg.get(
                    "seasonal_prebuild_inv_months",
                    th.seasonal_prebuild_inv_months,
                ),
            )
        )

        th.seasonal_prebuild_reco_rate = float(
            cfg.get(
                "prebuild_reco_rate",
                cfg.get(
                    "seasonal_prebuild_reco_rate",
                    th.seasonal_prebuild_reco_rate,
                ),
            )
        )

        th.seasonal_prebuild_backlog_threshold = float(
            cfg.get(
                "prebuild_backlog_threshold",
                cfg.get(
                    "seasonal_prebuild_backlog_threshold",
                    th.seasonal_prebuild_backlog_threshold,
                ),
            )
        )

        # 主要パラメータを一行でログ（確認用）
        print(
            "[one_node.diagnose] thresholds applied: "
            f"lookback_months={th.seasonal_prebuild_lookback_months}, "
            f"inv_months={th.seasonal_prebuild_inv_months}, "
            f"reco_rate={th.seasonal_prebuild_reco_rate}, "
            f"backlog_thr={th.seasonal_prebuild_backlog_threshold}"
        )

    except Exception:
        # 診断の失敗で run を止めない
        print("[one_node.diagnose] WARN: thresholds parse failed; use defaults")
        return Thresholds()

    return th



# ============================
# ADD: scenario config loader
# ============================
def _load_scenario_config(run_dir: Path) -> Dict[str, Any]:
    """
    scenario json（--run_metaで指定されたもの）から config を回収する。
    優先順位:
      1) meta/run_meta.json -> args.run_meta を辿って scenario json の config を読む
      2) meta/run_meta.json の直下に config があればそれ
      3) output/run_meta.json も同様に見る
      4) {}（空）
    """
    for rel in ("meta/run_meta.json", "output/run_meta.json"):
        p = run_dir / rel
        if not p.exists():
            continue
        try:
            meta = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            meta = {}

        # 1) args.run_meta -> scenario json の config
        args = meta.get("args") or {}
        run_meta_ref = args.get("run_meta")
        if isinstance(run_meta_ref, str) and run_meta_ref.strip():
            # _load_thresholds と同じ発想で repo_root を推定
            try:
                repo_root = run_dir.parents[3]
            except Exception:
                repo_root = run_dir.parent
            cand = Path(run_meta_ref)
            cfg_path = cand if cand.is_absolute() else (repo_root / cand)
            if cfg_path.exists():
                try:
                    scenario = json.loads(cfg_path.read_text(encoding="utf-8"))
                    cfg = scenario.get("config") or {}
                    if isinstance(cfg, dict):
                        return cfg
                except Exception:
                    pass

        # 2) run_meta.json の直下 config があればそれ
        cfg2 = meta.get("config") or {}
        if isinstance(cfg2, dict) and cfg2:
            return cfg2

    return {}




def diagnose_after_run(**ctx: Any) -> None:
    """
    Minimal diagnosis plugin for one-node PSI.
    Reads:  output/one_node_result_timeseries.csv
    Writes: output/diagnosis.json  (+ meta/diagnosis_report.json for traceability)
    """
    run_dir = Path(str(ctx.get("run_dir", "")))
    if not run_dir.exists():
        # ctxにrun_dirが無い/壊れている場合は何もしない
        print("[one_node.diagnose] run_dir missing; skip")
        return

    out_dir = run_dir / "output"
    meta_dir = run_dir / "meta"
    out_dir.mkdir(parents=True, exist_ok=True)
    meta_dir.mkdir(parents=True, exist_ok=True)

    ts_path = out_dir / "one_node_result_timeseries.csv"
    if not ts_path.exists():
        print("[one_node.diagnose] missing output/one_node_result_timeseries.csv; skip")
        return

    # PATCHED: meta_dir ではなく run_dir を渡す
    th = _load_thresholds(run_dir)


    # ----------------------------
    # ADD: scenario config を拾う（CropYear recommend 用）
    # ----------------------------
    config = ctx.get("config")
    if not isinstance(config, dict) or not config:
        config = _load_scenario_config(run_dir)

    #@ADD
    print("[STEP:DIAGNOSE] purpose=make issues from PSI result")
    print(
        f"[STEP:DIAGNOSE] thresholds seasonal_prebuild_lookback_months={th.seasonal_prebuild_lookback_months} "
        f"inv_months={th.seasonal_prebuild_inv_months} "
        f"backlog_th={th.seasonal_prebuild_backlog_threshold} "
        f"reco_rate={th.seasonal_prebuild_reco_rate}"
    )

    try:
        df = pd.read_csv(ts_path)
    except Exception as e:
        print(f"[one_node.diagnose] failed to read timeseries: {e}")
        return

    if "month" not in df.columns:
        print(f"[one_node.diagnose] month column missing. cols={list(df.columns)}; skip")
        return

    months = df["month"].astype(str).tolist()

    # --- required-ish series (fallback to zeros if missing)
    demand = _to_float_array(df, "demand", 0.0)
    sales = _to_float_array(df, "sales", 0.0)
    production = _to_float_array(df, "production", 0.0)
    inventory = _to_float_array(df, "inventory", 0.0)
    backlog = _to_float_array(df, "backlog", 0.0)
    waste = _to_float_array(df, "waste", 0.0)
    over_i = _to_float_array(df, "over_i", 0.0)

    cap_s = _to_float_array(df, "cap_S", np.nan)
    cap_p = _to_float_array(df, "cap_P", np.nan)
    cap_i = _to_float_array(df, "cap_I", np.nan)

    # --- KPI computations
    service = np.where(demand > 0, sales / np.maximum(demand, 1e-9), np.nan)
    service_level_avg = _safe_mean(service)

    ship_util = np.where(np.isfinite(cap_s) & (cap_s > 0), sales / cap_s, np.nan)
    prod_util = np.where(np.isfinite(cap_p) & (cap_p > 0), production / cap_p, np.nan)
    ship_util_avg = _safe_mean(ship_util)
    prod_util_avg = _safe_mean(prod_util)

    d_mean = float(np.mean(demand)) if len(demand) else 0.0
    d_std = float(np.std(demand)) if len(demand) else 0.0
    demand_cv = float(d_std / d_mean) if d_mean > 0 else float("nan")

    # --- issue detection (rule-based minimal)
    issues: List[Dict[str, Any]] = []

    # SHORTAGE: backlog streak or low service
    backlog_mask = [b > 0 for b in backlog.tolist()]
    bl_streak, bl_months = _streak_months(backlog_mask, months)
    if (bl_streak >= th.backlog_streak_n) or (
        np.isfinite(service_level_avg) and service_level_avg < th.service_level_target
    ):
        severity = "HIGH" if bl_streak >= th.backlog_streak_n else "MED"

        #@ADD
        # 収穫・生産月（cap_P>0）を候補にする：SHORTAGE期間より前の「直近の生産可能月」
        try:
            stress_start = None
            for i, b in enumerate(backlog.tolist()):
                if b > 0:
                    stress_start = i
                    break
            cap_p_pos = [i for i in range(len(cap_p)) if np.isfinite(cap_p[i]) and cap_p[i] > 0]
            if stress_start is not None:
                cap_p_pos = [i for i in cap_p_pos if i < stress_start]
            harvest_months = [months[i] for i in cap_p_pos[-2:]]  # 直近2ヶ月（米なら 9-10月想定）
        except Exception:
            harvest_months = []

        # ----------------------------
        # ADD: CropYear(9月→翌8月) 需給ギャップから production_adjust を自動生成
        # Demand(MKT) を使い、gap を harvest_months に delta 配賦する
        # ----------------------------
        crop_recs: List[Dict[str, Any]] = []
        try:
            crop_recs = _recommend_production_by_crop_year(
                ts_csv_path=ts_path, config=config, crop_year_start_month=9
            )
        except Exception:
            crop_recs = []

        # まずは最初の1件を採用（後で「どのCropYearを選ぶか」を decide 側で賢くしてもよい）
        prod_reco: Dict[str, Any]
        if crop_recs:
            prod_reco = crop_recs[0]
        else:
            # fallback（従来挙動）
            prod_reco = {
                "operator": "production_adjust_timeseries_csv",
                "hint": {"months": (harvest_months or bl_months[:2]), "rate": 0.10},
            }



        #issues.append(
        #    {
        #        "code": "SHORTAGE",
        #        "severity": severity,
        #        "evidence": {
        #            "backlog_streak": bl_streak,
        #            "months": bl_months,
        #            "service_level_avg": service_level_avg,
        #            "service_level_target": th.service_level_target,
        #        },
        #
        #        "recommend": [
        #            {"operator": "demand_adjust_csv", "hint": {"months": bl_months[:2], "rate": -0.10}},
        #
        #        #    {
        #        #        "operator": "production_adjust_timeseries_csv",
        #        #        "hint": {"months": (harvest_months or bl_months[:2]), "rate": 0.10},
        #        #    },
        #
        #            prod_reco,
        #        ],
        #    }
        #)


        # --- NEW: production recommend by CropYear balance (Demand(MKT))
        try:
            config = ctx.get("config") or {}
            crop_recs = _recommend_production_by_crop_year(
                ts_csv_path=ts_path,
                config=config,
                crop_year_start_month=9,
            )
            prod_reco = crop_recs[0] if crop_recs else {
                "operator": "production_adjust_timeseries_csv",
                "hint": {"months": (harvest_months or bl_months[:2]), "rate": 0.10},
            }
        except Exception:
            prod_reco = {
                "operator": "production_adjust_timeseries_csv",
                "hint": {"months": (harvest_months or bl_months[:2]), "rate": 0.10},
            }

        issues.append(
            {
                "code": "SHORTAGE",
                "severity": severity,
                "evidence": {
                    "backlog_streak": bl_streak,
                    "months": bl_months,
                    "service_level_avg": service_level_avg,
                    "service_level_target": th.service_level_target,
                },
                "recommend": [
                    {"operator": "demand_adjust_csv", "hint": {"months": bl_months[:2], "rate": -0.10}},
                    prod_reco,
                ],
            }
        )






    # INVENTORY_OVER_CAP: inventory > cap_I streak, or over_i exists
    inv_over_mask: List[bool] = []
    for i in range(len(inventory)):
        if np.isfinite(cap_i[i]) and cap_i[i] > 0:
            inv_over_mask.append(inventory[i] > cap_i[i])
        else:
            inv_over_mask.append(False)
    inv_streak, inv_months = _streak_months(inv_over_mask, months)
    over_i_sum = float(np.nansum(over_i))
    if (inv_streak >= th.inv_over_cap_streak_n) or (over_i_sum > 0):
        issues.append(
            {
                "code": "INVENTORY_OVER_CAP",
                "severity": "MED",
                "evidence": {
                    "inv_over_cap_streak": inv_streak,
                    "months": inv_months,
                    "over_i_sum": over_i_sum,
                },
                "recommend": [
                    {"operator": "buffer_policy_csv", "hint": {"cap_I_months": inv_months[:2], "delta": 10}},
                    {"operator": "demand_adjust_csv", "hint": {"months": inv_months[:2], "rate": -0.05}},
                ],
            }
        )

    # SHIP_CAP_BINDING: sales/cap_S binding streak
    ship_bind_mask: List[bool] = []
    for i in range(len(sales)):
        if np.isfinite(cap_s[i]) and cap_s[i] > 0:
            ship_bind_mask.append((sales[i] / cap_s[i]) >= th.cap_bind_ratio)
        else:
            ship_bind_mask.append(False)
    ship_streak, ship_months = _streak_months(ship_bind_mask, months)
    if ship_streak >= th.cap_bind_streak_n:
        issues.append(
            {
                "code": "SHIP_CAP_BINDING",
                "severity": "MED",
                "evidence": {
                    "ship_bind_streak": ship_streak,
                    "months": ship_months,
                    "cap_bind_ratio": th.cap_bind_ratio,
                },
                "recommend": [
                    {"operator": "allocation_csv", "hint": {"cap_S_months": ship_months[:2], "delta": 10}},
                    {"operator": "demand_adjust_csv", "hint": {"months": ship_months[:2], "rate": -0.10}},
                ],
            }
        )

    # PROD_CAP_BINDING: production/cap_P binding streak（必要なら）
    prod_bind_mask: List[bool] = []
    for i in range(len(production)):
        if np.isfinite(cap_p[i]) and cap_p[i] > 0:
            prod_bind_mask.append((production[i] / cap_p[i]) >= th.cap_bind_ratio)
        else:
            prod_bind_mask.append(False)
    prod_streak, prod_months = _streak_months(prod_bind_mask, months)
    if prod_streak >= th.cap_bind_streak_n:
        issues.append(
            {
                "code": "PROD_CAP_BINDING",
                "severity": "LOW",
                "evidence": {
                    "prod_bind_streak": prod_streak,
                    "months": prod_months,
                    "cap_bind_ratio": th.cap_bind_ratio,
                },
                "recommend": [
                    {"operator": "allocation_csv", "hint": {"cap_P_months": prod_months[:2], "delta": 10}},
                ],
            }
        )

    # DEMAND_VOLATILITY
    if np.isfinite(demand_cv) and demand_cv > th.demand_cv_threshold:
        issues.append(
            {
                "code": "DEMAND_VOLATILITY",
                "severity": "LOW",
                "evidence": {
                    "demand_cv": demand_cv,
                    "threshold": th.demand_cv_threshold,
                },
                "recommend": [
                    {"operator": "demand_adjust_csv", "hint": {"months": [], "rate": -0.05}},
                ],
            }
        )

    # SEASONAL_PREBUILD: 前年P→翌年端境期I に“着目”する最小診断
    # stress: backlog>threshold OR inventory < mean_demand * inv_months
    mean_demand = float(np.mean(demand[demand > 0])) if np.any(demand > 0) else 0.0
    inv_lean_th = mean_demand * float(th.seasonal_prebuild_inv_months)

    stress_month_idx: List[int] = []
    for i in range(len(months)):
        if backlog[i] > float(th.seasonal_prebuild_backlog_threshold):
            stress_month_idx.append(i)
            continue
        if (mean_demand > 0) and (inventory[i] < inv_lean_th):
            stress_month_idx.append(i)

    # unique & keep order
    stress_month_idx = sorted(set(stress_month_idx))

    if stress_month_idx and th.seasonal_prebuild_lookback_months > 0:
        # prebuild candidates: within lookback months before first stress month,
        # cap_P>0 を最優先（“収穫できる月” に寄せる）
        first_stress = stress_month_idx[0]
        lb = max(0, first_stress - int(th.seasonal_prebuild_lookback_months))

        cand_idx: List[int] = []
        for j in range(lb, first_stress):
            # cap_P>0 の月だけを候補にする（NaNも除外）
            if np.isfinite(cap_p[j]) and cap_p[j] > 0:
                cand_idx.append(j)

        # --- ★ここが変更点：cap_P>0 の “直近の連続ブロック” を拾う ---
        prebuild_idx: List[int] = []
        if cand_idx:
            s = set(cand_idx)

            # first_stress 直前から逆向きに「候補が現れる月」まで戻る
            k = first_stress - 1
            while k >= lb and k not in s:
                k -= 1

            # そこから「連続して cap_P>0 の月」を遡ってブロックを拾う
            while k >= lb and k in s:
                prebuild_idx.append(k)
                k -= 1

            prebuild_idx = sorted(prebuild_idx)

        # ブロックが取れない場合は、従来通り “直前の数ヶ月” にフォールバック
        if not prebuild_idx and cand_idx:
            prebuild_idx = cand_idx[-3:]

        stress_months = [months[i] for i in stress_month_idx[:3]]
        prebuild_months = [months[j] for j in prebuild_idx]

        if prebuild_months:
            #@ADD
            print(f"[STEP:DIAGNOSE] SEASONAL_PREBUILD stress={stress_months} cand={prebuild_months}")

            issues.append(
                {
                    "code": "SEASONAL_PREBUILD",
                    "severity": "MED",
                    "evidence": {
                        "stress_months": stress_months,
                        "inv_lean_threshold": inv_lean_th,
                        "mean_demand": mean_demand,
                        "lookback_months": int(th.seasonal_prebuild_lookback_months),
                        "prebuild_candidate_months": prebuild_months,
                    },
                    "recommend": [
                        {
                            "operator": "production_adjust_timeseries_csv",
                            "hint": {"months": prebuild_months, "rate": th.seasonal_prebuild_reco_rate},
                        }
                    ],
                }
            )

    # --- status summary
    if any(x.get("severity") == "HIGH" for x in issues):
        status = "WARN"
    elif issues:
        status = "INFO"
    else:
        status = "OK"

    #@ADD
    print(f"[STEP:DIAGNOSE] issues={[i.get('code') for i in issues]}")

    diagnosis = {
        "summary": {
            "status": status,
            "top_issues": [x["code"] for x in issues[:2]],
        },
        "kpi": {
            "service_level_avg": service_level_avg,
            "ship_util_avg": ship_util_avg,
            "prod_util_avg": prod_util_avg,
            "demand_cv": demand_cv,
            "backlog_end": float(backlog[-1]) if len(backlog) else 0.0,
            "inventory_end": float(inventory[-1]) if len(inventory) else 0.0,
            "waste_sum": float(np.nansum(waste)),
            "over_i_sum": over_i_sum,
        },
        "issues": issues,
    }

    # write diagnosis to output/ (artifact)
    out_path = out_dir / "diagnosis.json"
    out_path.write_text(json.dumps(diagnosis, ensure_ascii=False, indent=2), encoding="utf-8")

    # write report to meta/ (trace)
    report = {
        "plugin": "one_node.after_run.diagnose_one_node",
        "inputs": {"timeseries": str(ts_path)},
        "thresholds": {
            "backlog_streak_n": th.backlog_streak_n,
            "service_level_target": th.service_level_target,
            "cap_bind_ratio": th.cap_bind_ratio,
            "cap_bind_streak_n": th.cap_bind_streak_n,
            "demand_cv_threshold": th.demand_cv_threshold,
            "inv_over_cap_streak_n": th.inv_over_cap_streak_n,
            "seasonal_prebuild_lookback_months": th.seasonal_prebuild_lookback_months,
            "seasonal_prebuild_inv_months": th.seasonal_prebuild_inv_months,
            "seasonal_prebuild_reco_rate": th.seasonal_prebuild_reco_rate,
            "seasonal_prebuild_backlog_threshold": th.seasonal_prebuild_backlog_threshold,
        },
        "outputs": {"diagnosis": str(out_path)},
        "result": {"status": status, "issue_count": len(issues)},
    }
    meta_path = meta_dir / "diagnosis_report.json"
    meta_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    # copy report to output/ as well (export_bundleのmetaコピーは既に終わっているため)
    try:
        shutil.copy(meta_path, out_dir / meta_path.name)
    except Exception:
        pass

    print(f"[one_node.diagnose] wrote: {out_path}")
    print(f"[one_node.diagnose] wrote: {meta_path}")
