#!/usr/bin/env python3
"""
FT-04 Evaluation Scorecard (Arnav Verma)
Compares Karthik's data/out_scores.json against the isolated data/ground_truth.csv.

Metrics reported (NO raw accuracy — severe class imbalance makes it meaningless):
  1. Account-level Precision, Recall, F1, PR-AUC (at TARGETED_LIEN / MFA / MONITOR bands)
  2. Per-archetype decoy false-positive rate (specifically count hitting TARGETED_LIEN)
  3. Precision & Recall at Top-50 alerts
  4. Per-typology & per-difficulty-tier recall

Uses only Python standard library (zero external dependencies).
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import defaultdict
from pathlib import Path

ACTION_BAND_THRESHOLDS = [
    ("MONITOR", 0.40),
    ("CONTEXTUAL_MFA", 0.65),
    ("TARGETED_LIEN", 0.85),
]


def load_ground_truth(
    gt_path: Path,
) -> tuple[dict[str, int], dict[str, str], dict[str, set[str]], dict[str, set[str]], dict[str, set[str]]]:
    """
    Returns:
      - account_label: account_id -> 1 (laundering mule) or 0 (benign/victim/decoy)
      - account_decoy: account_id -> decoy_archetype (only for role=DECOY)
      - typology_accounts: typology -> set of laundering account_ids
      - tier_accounts: difficulty_tier -> set of laundering account_ids
      - ring_accounts: ring_id -> set of laundering account_ids
    """
    account_label: dict[str, int] = {}
    account_decoy: dict[str, str] = {}
    typology_accounts: dict[str, set[str]] = defaultdict(set)
    tier_accounts: dict[str, set[str]] = defaultdict(set)
    ring_accounts: dict[str, set[str]] = defaultdict(set)

    with open(gt_path, "r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            acc_id = row["entity_id"].strip()
            if not acc_id:
                continue
            is_laund = 1 if row.get("is_laundering", "0").strip() == "1" else 0
            # Once marked laundering, keep label=1
            if account_label.get(acc_id, 0) == 0:
                account_label[acc_id] = is_laund

            if row.get("role", "").strip() == "DECOY" and row.get("decoy_archetype", "").strip():
                account_decoy[acc_id] = row["decoy_archetype"].strip()

            if is_laund == 1:
                typ = row.get("typology", "").strip()
                tier = row.get("difficulty_tier", "").strip()
                rid = row.get("ring_id", "").strip()
                if typ:
                    typology_accounts[typ].add(acc_id)
                if tier:
                    tier_accounts[tier].add(acc_id)
                if rid:
                    ring_accounts[rid].add(acc_id)

    return account_label, account_decoy, typology_accounts, tier_accounts, ring_accounts


def evaluate_rings(
    rings_path: Path,
    account_label: dict[str, int],
    ring_accounts: dict[str, set[str]],
) -> None:
    """Compute Ring Detection Rate, Account Coverage, and Cluster Purity (Research Briefing p. 30)."""
    if not rings_path.exists():
        print(f"[SKIP] Ring file not found: {rings_path}")
        return
    with open(rings_path, "r", encoding="utf-8") as f:
        payload = json.load(f)
    pred_rings = payload.get("rings", [])
    true_mule_accs = {a for a, y in account_label.items() if y == 1}
    pred_accs: set[str] = set()
    purities: list[float] = []

    for r in pred_rings:
        accs = set(r.get("accounts", []))
        if not accs:
            continue
        pred_accs.update(accs)
        true_in_ring = sum(1 for a in accs if account_label.get(a, 0) == 1)
        purities.append(true_in_ring / len(accs))

    detected_rings = sum(
        1 for true_set in ring_accounts.values()
        if any(a in pred_accs for a in true_set)
    )
    ring_det_rate = safe_div(detected_rings, len(ring_accounts))
    acc_coverage = safe_div(len(true_mule_accs & pred_accs), len(true_mule_accs))
    avg_purity = safe_div(sum(purities), len(purities))

    print("--- 6. Ring-Level Metrics (from out_rings.json) ---")
    print(f"Predicted rings:      {len(pred_rings)}")
    print(f"Ring Detection Rate:  {ring_det_rate*100:.1f}% ({detected_rings}/{len(ring_accounts)} planted rings hit)")
    print(f"Account Coverage:     {acc_coverage*100:.1f}% ({len(true_mule_accs & pred_accs)}/{len(true_mule_accs)} true mules in rings)")
    print(f"Avg Cluster Purity:   {avg_purity*100:.1f}%")
    print()


def load_all_accounts(accounts_path: Path | None) -> set[str]:
    if not accounts_path or not accounts_path.exists():
        return set()
    accs: set[str] = set()
    with open(accounts_path, "r", encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            if row.get("account_id"):
                accs.add(row["account_id"].strip())
    return accs


def load_scores(scores_path: Path) -> dict[str, dict]:
    with open(scores_path, "r", encoding="utf-8") as f:
        payload = json.load(f)
    return payload.get("account_scores", {})


def safe_div(num: float, den: float) -> float:
    return (num / den) if den > 0 else 0.0


def compute_pr_auc(y_true: list[int], y_score: list[float]) -> float:
    """Exact Average Precision (area under precision-recall curve) in pure Python."""
    total_pos = sum(y_true)
    if total_pos == 0:
        return 0.0
    paired = sorted(zip(y_score, y_true), key=lambda x: x[0], reverse=True)
    tp = 0
    fp = 0
    prev_recall = 0.0
    ap = 0.0
    for _, label in paired:
        if label == 1:
            tp += 1
        else:
            fp += 1
        recall = tp / total_pos
        precision = tp / (tp + fp)
        ap += (recall - prev_recall) * precision
        prev_recall = recall
    return ap


def metrics_at_threshold(
    all_accounts: list[str],
    account_label: dict[str, int],
    scores: dict[str, dict],
    threshold: float,
    use_band: str | None = None,
) -> dict[str, float | int]:
    tp = fp = fn = tn = 0
    for acc_id in all_accounts:
        y = account_label.get(acc_id, 0)
        entry = scores.get(acc_id)
        if entry is None:
            pred = 0
        elif use_band is not None and "action_band" in entry:
            band = entry.get("action_band", "")
            if use_band == "TARGETED_LIEN":
                pred = 1 if band == "TARGETED_LIEN" else 0
            elif use_band == "CONTEXTUAL_MFA":
                pred = 1 if band in {"CONTEXTUAL_MFA", "TARGETED_LIEN"} else 0
            else:
                pred = 1 if band in {"MONITOR", "CONTEXTUAL_MFA", "TARGETED_LIEN"} else 0
        else:
            pred = 1 if float(entry.get("risk_score", 0.0)) >= threshold else 0

        if y == 1 and pred == 1:
            tp += 1
        elif y == 0 and pred == 1:
            fp += 1
        elif y == 1 and pred == 0:
            fn += 1
        else:
            tn += 1

    precision = safe_div(tp, tp + fp)
    recall = safe_div(tp, tp + fn)
    f1 = safe_div(2 * precision * recall, precision + recall)
    return {
        "tp": tp, "fp": fp, "fn": fn, "tn": tn,
        "precision": precision, "recall": recall, "f1": f1,
    }


def evaluate(
    scores_path: Path,
    gt_path: Path,
    accounts_path: Path | None,
    top_k: int = 50,
    rings_path: Path | None = None,
) -> None:
    if not scores_path.exists():
        print(f"[ERROR] Scores file not found: {scores_path}", file=sys.stderr)
        sys.exit(1)
    if not gt_path.exists():
        print(f"[ERROR] Ground truth file not found: {gt_path}", file=sys.stderr)
        sys.exit(1)

    account_label, account_decoy, typology_accounts, tier_accounts, ring_accounts = load_ground_truth(gt_path)
    scores = load_scores(scores_path)
    universe = load_all_accounts(accounts_path)
    universe.update(account_label.keys())
    universe.update(scores.keys())
    all_accounts = sorted(universe)

    y_true = [account_label.get(a, 0) for a in all_accounts]
    y_score = [float(scores.get(a, {}).get("risk_score", 0.0)) for a in all_accounts]
    total_mules = sum(y_true)
    total_innocents = len(all_accounts) - total_mules
    pr_auc = compute_pr_auc(y_true, y_score)

    print("=" * 72)
    print("FT-04 EVALUATION SCORECARD  (Account-Level | NO Raw Accuracy Reported)")
    print("=" * 72)
    print(f"Scores file:         {scores_path}")
    print(f"Ground truth file:   {gt_path}")
    print(f"Evaluated accounts:  {len(all_accounts):,} ({total_mules:,} true mules | {total_innocents:,} innocent/decoy)")
    print(f"PR-AUC (Avg Prec):   {pr_auc:.4f}")
    print()

    # 1. Operating points table
    print("--- 1. Account-Level Metrics by Action Band / Threshold ---")
    print(f"{'Band':<18} {'Thr':>5} {'TP':>6} {'FP':>6} {'FN':>6} {'Prec':>8} {'Recall':>8} {'F1':>8}")
    print("-" * 72)
    for band, thr in ACTION_BAND_THRESHOLDS:
        m = metrics_at_threshold(all_accounts, account_label, scores, thr, use_band=band)
        print(
            f"{band:<18} {thr:>5.2f} {m['tp']:>6d} {m['fp']:>6d} {m['fn']:>6d} "
            f"{m['precision']:>8.4f} {m['recall']:>8.4f} {m['f1']:>8.4f}"
        )
    print()

    # Highlight TARGETED_LIEN plainly
    lien_m = metrics_at_threshold(all_accounts, account_label, scores, 0.85, use_band="TARGETED_LIEN")
    print(
        f"Summary (TARGETED_LIEN): Caught {lien_m['tp']}/{total_mules} real mules "
        f"({lien_m['recall']*100:.1f}% recall); falsely blamed {lien_m['fp']} innocent accounts."
    )
    print()

    # 2. Top-K alerts (Precision@50, Recall@50)
    print(f"--- 2. Top-{top_k} Ranked Alerts ---")
    ranked = sorted(
        all_accounts,
        key=lambda a: float(scores.get(a, {}).get("risk_score", 0.0)),
        reverse=True,
    )
    top_slice = ranked[:top_k]
    top_tp = sum(account_label.get(a, 0) for a in top_slice)
    top_fp = len(top_slice) - top_tp
    prec_k = safe_div(top_tp, len(top_slice))
    rec_k = safe_div(top_tp, total_mules)
    print(f"Precision@{top_k}:  {prec_k:.4f} ({top_tp}/{len(top_slice)} alerts are real mules)")
    print(f"Recall@{top_k}:     {rec_k:.4f} ({top_tp}/{total_mules} total mules captured in Top-{top_k})")
    print(f"False Alerts@{top_k}: {top_fp}")
    print()

    # 3. Per-archetype decoy false-positive rate
    print("--- 3. Per-Archetype Decoy False-Positive Rate ---")
    by_arch: dict[str, list[str]] = defaultdict(list)
    for acc_id, arch in account_decoy.items():
        if account_label.get(acc_id, 0) == 0:
            by_arch[arch].append(acc_id)

    print(f"{'Decoy Archetype':<24} {'Total':>6} {'LIEN':>6} {'LIEN_FPR':>9} {'MFA+':>6} {'MON+':>6}")
    print("-" * 64)
    for arch in sorted(by_arch.keys()):
        accs = by_arch[arch]
        total = len(accs)
        lien_cnt = mfa_cnt = mon_cnt = 0
        for a in accs:
            entry = scores.get(a, {})
            band = entry.get("action_band", "")
            sc = float(entry.get("risk_score", 0.0))
            if band == "TARGETED_LIEN" or sc >= 0.85:
                lien_cnt += 1
                mfa_cnt += 1
                mon_cnt += 1
            elif band == "CONTEXTUAL_MFA" or sc >= 0.65:
                mfa_cnt += 1
                mon_cnt += 1
            elif band == "MONITOR" or sc >= 0.40:
                mon_cnt += 1
        print(
            f"{arch:<24} {total:>6d} {lien_cnt:>6d} {safe_div(lien_cnt, total)*100:>8.2f}% "
            f"{mfa_cnt:>6d} {mon_cnt:>6d}"
        )
    print()

    # 4. Per-typology & per-difficulty recall at TARGETED_LIEN (>= 0.85)
    print("--- 4. Recall by Laundering Typology (at TARGETED_LIEN) ---")
    print(f"{'Typology':<24} {'Caught':>7} {'Total':>6} {'Recall':>8}")
    print("-" * 50)
    for typ in sorted(typology_accounts.keys()):
        accs = typology_accounts[typ]
        caught = sum(
            1 for a in accs
            if scores.get(a, {}).get("action_band") == "TARGETED_LIEN"
            or float(scores.get(a, {}).get("risk_score", 0.0)) >= 0.85
        )
        print(f"{typ:<24} {caught:>7d} {len(accs):>6d} {safe_div(caught, len(accs))*100:>7.1f}%")
    print()

    print("--- 5. Recall by Difficulty Tier (at TARGETED_LIEN) ---")
    print(f"{'Difficulty':<14} {'Caught':>7} {'Total':>6} {'Recall':>8}")
    print("-" * 40)
    tier_order = ["1", "2", "3", "4", "5", "EASY", "MEDIUM", "HARD"]
    for tier in tier_order:
        accs = tier_accounts.get(tier, set())
        if not accs:
            continue
        caught = sum(
            1 for a in accs
            if scores.get(a, {}).get("action_band") == "TARGETED_LIEN"
            or float(scores.get(a, {}).get("risk_score", 0.0)) >= 0.85
        )
        print(f"{tier:<14} {caught:>7d} {len(accs):>6d} {safe_div(caught, len(accs))*100:>7.1f}%")
    if rings_path is not None:
        print()
        evaluate_rings(rings_path, account_label, ring_accounts)
    print("=" * 72)


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate FT-04 out_scores.json against ground_truth.csv.")
    parser.add_argument("--scores", type=Path, default=Path("data/out_scores.json"), help="Path to out_scores.json")
    parser.add_argument("--ground-truth", type=Path, default=Path("data/ground_truth.csv"), help="Path to ground_truth.csv")
    parser.add_argument("--accounts", type=Path, default=Path("data/accounts.csv"), help="Optional path to accounts.csv")
    parser.add_argument("--rings", type=Path, default=None, help="Optional path to out_rings.json for ring-level metrics")
    parser.add_argument("--top-k", type=int, default=50, help="Top-K alert cutoff (default: 50)")
    args = parser.parse_args()
    evaluate(args.scores, args.ground_truth, args.accounts, top_k=args.top_k, rings_path=args.rings)


if __name__ == "__main__":
    main()
