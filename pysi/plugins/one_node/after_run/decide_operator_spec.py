# pysi/plugins/one_node/after_run/decide_operator_spec.py

# pysi/plugins/one_node/after_run/decide_operator_spec.py

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from pysi.core.hooks.core import HookBus


def _bus_register(bus: HookBus, event_name: str, fn) -> None:
    """
    HookBus の実装差（on / add_action など）を吸収して登録する。
    V0R2_template4single_node では bus.on が無いので add_action を使う。
    """
    if hasattr(bus, "on"):
        getattr(bus, "on")(event_name, fn)
        return
    if hasattr(bus, "add_action"):
        getattr(bus, "add_action")(event_name, fn)
        return
    if hasattr(bus, "register"):
        getattr(bus, "register")(event_name, fn)
        return
    raise AttributeError(f"HookBus has no supported register method for event={event_name}")


# ------------------------------------------------------------
# utilities
# ------------------------------------------------------------
def _get_issue_severity(issue_code: str) -> str:
    if issue_code in ("SHORTAGE", "STOCKOUT"):
        return "HIGH"
    if issue_code in ("LOW_STOCK",):
        return "MEDIUM"
    return "LOW"


def _get_model_production_series(model) -> Optional[Any]:
    """Return the production series (pandas Series / ndarray-like) if exists."""
    if hasattr(model, "production"):
        return getattr(model, "production")
    if hasattr(model, "production_plan"):
        return getattr(model, "production_plan")
    if hasattr(model, "prod_plan"):
        return getattr(model, "prod_plan")
    return None


def _safe_sum(x: Any) -> float:
    try:
        return float(x.sum())
    except Exception:
        try:
            return float(sum(x))
        except Exception:
            return 0.0


def _calc_total_gap(model) -> float:
    """
    GAP = 累計S − 累計P（正のときのみ）
    RICE の最初の一歩として「年度総量の不足」を見る。
    """
    demand = getattr(model, "demand", None)
    prod = _get_model_production_series(model)
    if demand is None or prod is None:
        return 0.0

    gap = _safe_sum(demand) - _safe_sum(prod)
    return float(gap) if gap > 0 else 0.0


def _get_prod_window_months(run_ctx: Dict[str, Any], model) -> List[str]:
    """
    RICE domain knowledge: prod_window（月リスト）
    テンプレ互換のため複数キーを探索。
    """
    cfg = (run_ctx.get("config") or {}) if isinstance(run_ctx, dict) else {}

    candidates = []
    # config.domain.rice.prod_window
    candidates.append(((cfg.get("domain") or {}).get("rice") or {}).get("prod_window"))
    # config.rice.prod_window
    candidates.append((cfg.get("rice") or {}).get("prod_window"))
    # config.templates.rice.prod_window
    candidates.append((((cfg.get("templates") or {}).get("rice") or {}).get("prod_window")))

    for v in candidates:
        if isinstance(v, list) and v:
            return [str(m) for m in v]

    return []


def _map_months_to_recent_production_months(
    months: List[str], all_months: List[str], production_series
) -> List[str]:
    mapped: List[str] = []
    idx_by_month = {m: i for i, m in enumerate(all_months)}

    for m in months:
        if m not in idx_by_month:
            continue
        i = idx_by_month[m]
        j = i
        while j >= 0:
            try:
                if float(production_series[j]) > 0:
                    mapped.append(all_months[j])
                    break
            except Exception:
                pass
            j -= 1
        else:
            mapped.append(m)

    # dedup (preserve order)
    out: List[str] = []
    for x in mapped:
        if x not in out:
            out.append(x)
    return out


# ------------------------------------------------------------
# hook registration
# ------------------------------------------------------------
def register(bus: HookBus):

    # bus.on("one_node.after_run", _on_after_run)
    # _bus_register(bus, "one_node.after_run", _on_after_run)

    bus.add_action("one_node.after_run", _on_after_run, priority=70)


# ------------------------------------------------------------
# main hook
# ------------------------------------------------------------
def _on_after_run(
    run_dir: str,
    data_dir: str,
    data_dir_effective: str,
    args: Dict[str, Any],
    model: Any,
    run_ctx: Dict[str, Any],
):
    meta_dir = Path(run_dir) / "meta"
    meta_dir.mkdir(parents=True, exist_ok=True)
    output_dir = Path(run_ctx.get("output_dir", Path(run_dir) / "output"))

    config = run_ctx.get("config", {}) or {}
    issues = (run_ctx.get("issues") or [])

    picks = _pick_operator_spec(
        issues=issues,
        config=config,
        model=model,
        run_ctx=run_ctx,
        output_dir=output_dir,
    )

    out_path = meta_dir / "operator_spec.json"

    # @STOP
    # out_path.write_text(
    #     json.dumps(picks, ensure_ascii=False, indent=2),
    #     encoding="utf-8",
    # )
    # print(f"[one_node.decide_spec] wrote: {out_path}")

    if picks and isinstance(picks, dict) and picks.get("operator"):
        out_path.write_text(
            json.dumps(picks, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"[one_node.decide_spec] wrote: {out_path}")

    #@STOP    
    #else:
    #    print("[one_node.decide_spec] no valid operator picked; skip writing operator_spec.json")
    #
    #
    ## after writing meta/operator_spec.json
    #try:
    #    runs_root = Path(run_dir).parent
    #    latest_meta = runs_root / "_latest" / "meta"
    #    latest_meta.mkdir(parents=True, exist_ok=True)
    #    (latest_meta / "operator_spec.json").write_text(
    #        out_path.read_text(encoding="utf-8"), encoding="utf-8"
    #    )
    #except Exception:
    #    pass

        # update fixed latest (debug friendly)
        try:
            runs_root = Path(run_dir).parent
            latest_meta = runs_root / "_latest" / "meta"
            latest_meta.mkdir(parents=True, exist_ok=True)
            (latest_meta / "operator_spec.json").write_text(
                out_path.read_text(encoding="utf-8"), encoding="utf-8"
            )
        except Exception:
            pass
    else:
        print("[one_node.decide_spec] no valid operator picked; skip writing operator_spec.json")


# ------------------------------------------------------------
# decision logic
# ------------------------------------------------------------
def _pick_operator_spec(
    issues: List[str],
    config: Dict[str, Any],
    model: Any,
    run_ctx: Dict[str, Any],
    output_dir: Path,
) -> Dict[str, Any]:

    deny_ops = (config.get("decide", {}) or {}).get("deny_operators", []) or []

    # @STOP
    # recommend = (config.get("decide", {}) or {}).get("recommend", []) or []
    #
    # if not recommend:
    #     return {}

    def _load_recommend_from_diagnosis_json(out_dir: Path) -> List[Dict[str, Any]]:
        """
        Prefer output/diagnosis.json (produced by diagnose_one_node).
        Expected shape:
          {"issues":[{"code":"SHORTAGE", "recommend":[{"operator":..., "hint":...}, ...]}, ...]}
        """
        try:
            p = out_dir / "diagnosis.json"
            if not p.exists():
                return []
            obj = json.loads(p.read_text(encoding="utf-8"))
            iss = obj.get("issues") or []
            if not isinstance(iss, list):
                return []
            out: List[Dict[str, Any]] = []
            for it in iss:
                if not isinstance(it, dict):
                    continue
                recs = it.get("recommend") or []
                if isinstance(recs, list):
                    for r in recs:
                        if isinstance(r, dict) and r.get("operator"):
                            out.append(r)
            return out
        except Exception:
            return []

    # 1) recommendations: prefer output/diagnosis.json
    recommend: List[Dict[str, Any]] = []

    recommend = _load_recommend_from_diagnosis_json(output_dir)

    # 2) fallback: run_ctx.issues[*].recommend (if issues are dicts)
    raw_issues = run_ctx.get("issues") or []
    # run_ctx.issues may be List[Dict] (each issue has recommend list)
    if not recommend and isinstance(raw_issues, list):
        for it in raw_issues:
            if isinstance(it, dict):
                recs = it.get("recommend") or []
                if isinstance(recs, list):
                    for r in recs:
                        if isinstance(r, dict):
                            recommend.append(r)

    # 3) fallback: config.decide.recommend
    if not recommend:
        rec2 = (config.get("decide", {}) or {}).get("recommend", []) or []
        if isinstance(rec2, list):
            recommend = [r for r in rec2 if isinstance(r, dict)]

    # 2) apply deny_operators (skip denied)
    if deny_ops:
        recommend = [r for r in recommend if r.get("operator") not in set(deny_ops)]

    if not recommend:
        # Do NOT emit empty spec; return {} and caller should decide whether to write.
        return {}

    # pick first recommendation
    operator = recommend[0].get("operator")
    hint = recommend[0].get("hint", {}) or {}
    months = hint.get("months") or []
    rate = hint.get("rate", None)
    delta = hint.get("delta", None)

    # --------------------------------------------------------
    # RICE: GAP を prod_window に均等配分（スムージング）
    # --------------------------------------------------------
    if operator == "production_adjust_timeseries_csv":
        gap_total = _calc_total_gap(model)
        prod_window = _get_prod_window_months(run_ctx, model)

        if gap_total > 0 and prod_window:
            delta_each = float(gap_total) / float(len(prod_window))
            print(
                "[STEP:DECIDE] RICE smoothing:",
                f"gap_total={gap_total}",
                f"prod_window={prod_window}",
                f"delta_each={delta_each}",
            )

            return {
                "operator": operator,
                "params": {
                    "months": prod_window,
                    "delta": delta_each,
                    "enabled": True,
                },
                "reason": {
                    "picked_from_issue": issues[0] if issues else None,
                    "severity": _get_issue_severity(issues[0]) if issues else None,
                    "summary_status": "WARN" if issues else "OK",
                    "strategy": "rice_gap_smoothing_equal",
                    "gap_total": gap_total,
                    "prod_window": prod_window,
                },
            }

    # --------------------------------------------------------
    # generic fallback (rate / delta)
    # --------------------------------------------------------

    #@STOP
    #diag_cfg = (config.get("diagnose") or {})
    #if rate is not None and "seasonal_prebuild_reco_rate" in diag_cfg:
    #    try:
    #        rate = float(diag_cfg.get("seasonal_prebuild_reco_rate"))
    #        print(
    #            "[STEP:DECIDE] override rate by "
    #            f"config.diagnose.seasonal_prebuild_reco_rate={rate}"
    #        )
    #    except Exception:
    #        pass
    # NOTE:
    # ここではまだ rate override しない（delta 優先のため）。
    # operator_spec を組んだ後に「delta が無い場合のみ」override する。


    try:
        if months and hasattr(model, "production") and hasattr(model, "months"):
            months2 = _map_months_to_recent_production_months(
                months, model.months, model.production
            )
            if months2 and months2 != months:
                print(f"[STEP:DECIDE] months remapped (prod>0): {months} -> {months2}")
                months = months2
    except Exception:
        pass

    operator_spec: Dict[str, Any] = {
        "operator": operator,
        "params": {
            "months": months,
        },
        "reason": {
            "picked_from_issue": issues[0] if issues else None,
            "severity": _get_issue_severity(issues[0]) if issues else None,
            "summary_status": "WARN" if issues else "OK",
        },
    }

    # ---- delta があるなら rate override は禁止（delta 優先）
    params = (operator_spec.get("params") or {}) if isinstance(operator_spec, dict) else {}
    has_delta = isinstance(params, dict) and float(params.get("delta") or 0.0) != 0.0
    if has_delta:
        print("[STEP:DECIDE] has delta; skip rate override")
    else:
        # delta が無い場合のみ、seasonal_prebuild_reco_rate で rate を上書き
        diag_cfg = (config.get("diagnose") or {})
        if rate is not None and "seasonal_prebuild_reco_rate" in diag_cfg:
            try:
                rate = float(diag_cfg.get("seasonal_prebuild_reco_rate"))
                print(
                    "[STEP:DECIDE] override rate by "
                    f"config.diagnose.seasonal_prebuild_reco_rate={rate}"
                )
            except Exception:
                pass




    if rate is not None:
        operator_spec["params"]["rate"] = rate
    if delta is not None:
        operator_spec["params"]["delta"] = delta

    return operator_spec

