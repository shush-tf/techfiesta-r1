#!/usr/bin/env python3
"""
FT-04 Synthetic Banking World Generator (Arnav Verma)
Generates seed-reproducible synthetic transaction networks with:
  - Normal everyday banking traffic across 6 banks (BANK_A..BANK_F) over 36 days
  - 4 planted money-mule / layering typologies (0.2%–0.5% tx prevalence)
  - 7 mandatory hard-negative decoy archetypes (is_laundering=0, role=DECOY)
  - Isolated data/ground_truth.csv (FOR eval/scorecard.py ONLY)

Outputs (inside --out-dir, default: data/):
  - accounts.csv
  - transactions.csv
  - telemetry.csv
  - ground_truth.csv

Uses only Python standard library (zero external dependencies).
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import os
import random
from collections import defaultdict
from datetime import datetime, timedelta, timezone

BANKS = ["BANK_A", "BANK_B", "BANK_C", "BANK_D", "BANK_E", "BANK_F"]
ACCOUNT_TYPES = ["SAVINGS", "CURRENT", "SALARY", "MERCHANT"]
KYC_SEGMENTS = ["LOW_RISK", "MEDIUM_RISK", "HIGH_RISK", "STUDENT", "SALARIED", "SME"]
PIN_CODES = [
    "400001", "400050", "400076", "411001", "411038", "411045",
    "560001", "560034", "560100", "110001", "110016", "110085",
    "600001", "600028", "500001", "500081", "380001", "700001",
]
MCC_CODES_MERCHANT = ["5411", "5812", "5814", "5912", "5541", "5999", "7372"]
DIFFICULTY_TIERS_CORE = ["1", "2", "3"]
DIFFICULTY_TIERS_STEALTH = ["4", "5"]


def make_hash(prefix: str, seed_str: str) -> str:
    digest = hashlib.sha256(seed_str.encode("utf-8")).hexdigest()[:16]
    return f"{prefix}_{digest}"


def iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class SyntheticWorld:
    def __init__(self, n_accounts: int, total_days: int, seed: int) -> None:
        self.rng = random.Random(seed)
        self.seed = seed
        self.n_accounts = n_accounts
        self.total_days = total_days
        # Start on 2026-11-01 so the 1st of both Nov and Dec are inside the window.
        self.start_dt = datetime(2026, 11, 1, 0, 0, 0, tzinfo=timezone.utc)
        self.end_dt = self.start_dt + timedelta(days=total_days)

        self.accounts: list[dict] = []
        self.acc_by_id: dict[str, dict] = {}
        self.balances: dict[str, float] = {}
        self.device_by_acc: dict[str, str] = {}
        self.ip_by_acc: dict[str, str] = {}
        self.known_beneficiaries: dict[str, set[str]] = defaultdict(set)

        self.transactions: list[dict] = []
        self.telemetry: list[dict] = []
        self.ground_truth: list[dict] = []

        self.tx_counter = 0
        self.ring_counter = 0
        self.reserved_accounts: set[str] = set()
        self.sleeper_accounts: set[str] = set()

        self.last_laundering_dt: datetime | None = None
        self.laundering_tx_count = 0
        self.decoy_tx_count = 0

        # Track accounts by role/decoy for reporting
        self.decoy_groups: dict[str, list[str]] = defaultdict(list)

    def _next_tx_id(self) -> str:
        self.tx_counter += 1
        return f"TX_{self.tx_counter:07d}"

    def _next_ring_id(self) -> str:
        self.ring_counter += 1
        return f"RING_{self.ring_counter:03d}"

    def _pick_accounts(self, pool: list[str], k: int, reserve: bool = True) -> list[str]:
        available = [a for a in pool if a not in self.reserved_accounts]
        if len(available) < k:
            raise RuntimeError(f"Not enough available accounts: need {k}, have {len(available)}")
        chosen = self.rng.sample(available, k)
        if reserve:
            self.reserved_accounts.update(chosen)
        return chosen

    def _add_tx(
        self,
        ts: datetime,
        sender_id: str,
        receiver_id: str,
        amount_inr: float,
        rail: str,
        status: str = "COMPLETED",
        device_hash: str | None = None,
        ip_hash: str | None = None,
        ip_country: str = "IN",
        session_rat_flag: int = 0,
        force_new_beneficiary: bool | None = None,
        ensure_balance: bool = False,
    ) -> dict:
        amount = round(max(1.0, amount_inr), 2)
        if ensure_balance and self.balances[sender_id] < amount + 500.0:
            self.balances[sender_id] = round(self.balances[sender_id] + amount * 1.35 + 25000.0, 2)

        if status == "COMPLETED":
            self.balances[sender_id] = round(self.balances[sender_id] - amount, 2)
            self.balances[receiver_id] = round(self.balances[receiver_id] + amount, 2)

        tx_id = self._next_tx_id()
        s_acc = self.acc_by_id[sender_id]
        r_acc = self.acc_by_id[receiver_id]

        tx = {
            "tx_id": tx_id,
            "timestamp_iso": iso_utc(ts),
            "sender_id": sender_id,
            "sender_bank": s_acc["bank_id"],
            "receiver_id": receiver_id,
            "receiver_bank": r_acc["bank_id"],
            "amount_inr": f"{amount:.2f}",
            "rail": rail,
            "status": status,
        }
        self.transactions.append(tx)

        if force_new_beneficiary is not None:
            is_new = 1 if force_new_beneficiary else 0
        else:
            is_new = 0 if receiver_id in self.known_beneficiaries[sender_id] else 1
        self.known_beneficiaries[sender_id].add(receiver_id)

        tel = {
            "tx_id": tx_id,
            "device_hash": device_hash or self.device_by_acc[sender_id],
            "ip_hash": ip_hash or self.ip_by_acc[sender_id],
            "ip_country": ip_country,
            "is_new_beneficiary": str(is_new),
            "session_rat_flag": str(session_rat_flag),
        }
        self.telemetry.append(tel)
        return tx

    def _add_gt(
        self,
        entity_id: str,
        tx_id: str,
        is_laundering: int,
        ring_id: str,
        role: str,
        typology: str,
        decoy_archetype: str,
        difficulty_tier: str,
    ) -> None:
        self.ground_truth.append(
            {
                "entity_id": entity_id,
                "tx_id": tx_id,
                "is_laundering": str(is_laundering),
                "ring_id": ring_id,
                "role": role,
                "typology": typology,
                "decoy_archetype": decoy_archetype,
                "difficulty_tier": difficulty_tier,
            }
        )

    def _record_laundering_ts(self, ts: datetime) -> None:
        self.laundering_tx_count += 1
        if self.last_laundering_dt is None or ts > self.last_laundering_dt:
            self.last_laundering_dt = ts

    def generate_accounts(self) -> None:
        """Create n_accounts across BANK_A..BANK_F with realistic profiles."""
        type_weights = [0.55, 0.12, 0.25, 0.08]
        for i in range(1, self.n_accounts + 1):
            acc_id = f"ACC_{i:05d}"
            bank_id = self.rng.choice(BANKS)
            acc_type = self.rng.choices(ACCOUNT_TYPES, weights=type_weights, k=1)[0]

            # Open dates mostly 60 to 1500 days before simulation start
            days_old = self.rng.randint(60, 1500)
            open_date = (self.start_dt - timedelta(days=days_old)).strftime("%Y-%m-%d")

            if acc_type == "SALARY":
                income = self.rng.randint(30000, 220000)
                kyc = "SALARIED"
                mcc = ""
                bal = income * self.rng.uniform(0.8, 3.5)
            elif acc_type == "CURRENT":
                income = self.rng.randint(80000, 1200000)
                kyc = self.rng.choice(["SME", "MEDIUM_RISK", "LOW_RISK"])
                mcc = self.rng.choice(MCC_CODES_MERCHANT)
                bal = income * self.rng.uniform(0.6, 2.5)
            elif acc_type == "MERCHANT":
                income = self.rng.randint(40000, 500000)
                kyc = self.rng.choice(["SME", "LOW_RISK", "MEDIUM_RISK"])
                mcc = self.rng.choice(MCC_CODES_MERCHANT)
                bal = income * self.rng.uniform(0.5, 2.0)
            else:
                income = self.rng.randint(10000, 95000)
                kyc = self.rng.choices(
                    ["LOW_RISK", "MEDIUM_RISK", "STUDENT", "HIGH_RISK"],
                    weights=[0.55, 0.22, 0.18, 0.05],
                    k=1,
                )[0]
                mcc = ""
                bal = income * self.rng.uniform(0.5, 4.0)

            acc = {
                "account_id": acc_id,
                "bank_id": bank_id,
                "account_type": acc_type,
                "open_date": open_date,
                "declared_monthly_income": f"{income:.2f}",
                "kyc_segment": kyc,
                "mcc_code": mcc,
                "pin_code": self.rng.choice(PIN_CODES),
            }
            self.accounts.append(acc)
            self.acc_by_id[acc_id] = acc
            self.balances[acc_id] = round(max(5000.0, bal), 2)
            self.device_by_acc[acc_id] = make_hash("DEV", f"{self.seed}:{acc_id}")
            self.ip_by_acc[acc_id] = make_hash("IP", f"{self.seed}:{acc_id}")

    def _pool_by_type(self, types: set[str]) -> list[str]:
        return [a["account_id"] for a in self.accounts if a["account_type"] in types]

    def plant_laundering_rings(self) -> list[str]:
        """Plant all 4 required laundering typologies. Returns list of tainted bridge candidates."""
        savings_pool = self._pool_by_type({"SAVINGS", "SALARY"})
        current_pool = self._pool_by_type({"CURRENT", "SAVINGS"})
        all_ids = [a["account_id"] for a in self.accounts]

        crypto_source_accounts: list[str] = []

        # 1. Funnel + Gather-Scatter (16 rings, Days 3..26)
        for _ in range(16):
            ring_id = self._next_ring_id()
            tier = self.rng.choices(DIFFICULTY_TIERS_CORE, weights=[0.35, 0.40, 0.25], k=1)[0]
            n_victims = self.rng.randint(10, 22)
            victims = self._pick_accounts(savings_pool, n_victims, reserve=True)
            l1 = self._pick_accounts(current_pool, 1, reserve=True)[0]
            l2_mules = self._pick_accounts(savings_pool, 4, reserve=True)

            # Ensure multi-bank visibility across the ring
            base_day = self.rng.uniform(3.0, 26.0)
            base_ts = self.start_dt + timedelta(days=base_day, seconds=self.rng.randint(0, 36000))
            shared_dev = make_hash("DEV", f"MULE_{ring_id}")
            shared_ip = make_hash("IP", f"MULE_{ring_id}")

            total_in = 0.0
            t_cur = base_ts
            for v in victims:
                t_cur = t_cur + timedelta(seconds=self.rng.randint(45, 240))
                amt = round(self.rng.uniform(12000.0, 38000.0), 2)
                rail = self.rng.choice(["UPI_P2P", "IMPS"])
                tx = self._add_tx(
                    t_cur, v, l1, amt, rail,
                    status="COMPLETED",
                    force_new_beneficiary=True,
                    ensure_balance=True,
                )
                total_in += amt
                self._record_laundering_ts(t_cur)
                # Victim is innocent; Layer 1 mule is laundering entity
                self._add_gt(l1, tx["tx_id"], 1, ring_id, "LAYER1_MULE", "FUNNEL_GATHER_SCATTER", "", tier)
                self._add_gt(v, tx["tx_id"], 0, ring_id, "VICTIM", "FUNNEL_GATHER_SCATTER", "", tier)

            # Split to 4 Layer 2 mules within 5-15 minutes
            scatter_start = t_cur + timedelta(seconds=self.rng.randint(300, 900))
            remaining = total_in * self.rng.uniform(0.92, 0.98)
            for idx, m in enumerate(l2_mules):
                share = remaining / (len(l2_mules) - idx)
                if idx < len(l2_mules) - 1:
                    share *= self.rng.uniform(0.88, 1.12)
                share = round(share, 2)
                remaining -= share
                t_hop = scatter_start + timedelta(seconds=idx * self.rng.randint(30, 120))
                dev = shared_dev if tier != "3" else self.device_by_acc[l1]
                ip = shared_ip if tier != "3" else self.ip_by_acc[l1]
                rat = 1 if (tier == "1" and idx == 0) else 0
                tx = self._add_tx(
                    t_hop, l1, m, share, self.rng.choice(["IMPS", "UPI_P2P"]),
                    status="COMPLETED",
                    device_hash=dev,
                    ip_hash=ip,
                    session_rat_flag=rat,
                    force_new_beneficiary=True,
                    ensure_balance=True,
                )
                self._record_laundering_ts(t_hop)
                self._add_gt(m, tx["tx_id"], 1, ring_id, "LAYER2_SMURF", "FUNNEL_GATHER_SCATTER", "", tier)
            crypto_source_accounts.append(l2_mules[0])

        # 2. Scatter-Gather Smurfing (18 rings, Days 2..27)
        # Rs. 3L-10L split into Rs. 45k-49.5k chunks across 4-8 mules -> consolidator within 30-120 min
        for _ in range(18):
            ring_id = self._next_ring_id()
            tier = self.rng.choices(DIFFICULTY_TIERS_CORE, weights=[0.30, 0.45, 0.25], k=1)[0]
            n_mules = self.rng.randint(4, 8)
            origin = self._pick_accounts(current_pool, 1, reserve=True)[0]
            mules = self._pick_accounts(savings_pool, n_mules, reserve=True)
            consolidator = self._pick_accounts(current_pool, 1, reserve=True)[0]
            cashout = self._pick_accounts(all_ids, 1, reserve=True)[0]

            total_target = self.rng.uniform(300000.0, 950000.0)
            # Determine number of chunks sized Rs. 45,000 - 49,500
            chunk_sizes: list[float] = []
            running = 0.0
            while running < total_target and len(chunk_sizes) < n_mules * 2:
                c = round(self.rng.uniform(45000.0, 49500.0), 2)
                if running + c > 1000000.0:
                    break
                chunk_sizes.append(c)
                running += c

            base_day = self.rng.uniform(2.0, 27.0)
            base_ts = self.start_dt + timedelta(days=base_day, seconds=self.rng.randint(0, 40000))
            shared_dev = make_hash("DEV", f"SMURF_{ring_id}")

            # Scatter phase
            t_cur = base_ts
            gathered_total = 0.0
            mule_amounts: list[tuple[str, float, datetime]] = []
            for idx, chunk in enumerate(chunk_sizes):
                m = mules[idx % n_mules]
                t_cur = t_cur + timedelta(seconds=self.rng.randint(60, 240))
                tx = self._add_tx(
                    t_cur, origin, m, chunk, "UPI_P2P",
                    status="COMPLETED",
                    device_hash=shared_dev if tier == "1" else self.device_by_acc[origin],
                    force_new_beneficiary=True,
                    ensure_balance=True,
                )
                self._record_laundering_ts(t_cur)
                self._add_gt(origin, tx["tx_id"], 1, ring_id, "LAYER1_MULE", "SCATTER_GATHER", "", tier)
                mule_amounts.append((m, chunk, t_cur))

            # Gather phase (30-120 min total span)
            gather_base = base_ts + timedelta(minutes=self.rng.randint(30, 85))
            for idx, (m, amt, sent_t) in enumerate(mule_amounts):
                t_g = max(sent_t + timedelta(seconds=180), gather_base + timedelta(seconds=idx * self.rng.randint(60, 220)))
                fwd_amt = round(amt * self.rng.uniform(0.96, 0.99), 2)
                tx = self._add_tx(
                    t_g, m, consolidator, fwd_amt, self.rng.choice(["IMPS", "NEFT", "UPI_P2P"]),
                    status="COMPLETED",
                    device_hash=shared_dev if tier != "3" else self.device_by_acc[m],
                    force_new_beneficiary=True,
                    ensure_balance=True,
                )
                gathered_total += fwd_amt
                self._record_laundering_ts(t_g)
                self._add_gt(m, tx["tx_id"], 1, ring_id, "LAYER2_SMURF", "SCATTER_GATHER", "", tier)

            # Consolidator -> Cashout hop
            t_out = t_cur + timedelta(minutes=self.rng.randint(25, 90))
            if t_out < gather_base + timedelta(minutes=15):
                t_out = gather_base + timedelta(minutes=self.rng.randint(20, 45))
            out_amt = round(gathered_total * self.rng.uniform(0.90, 0.97), 2)
            tx_c = self._add_tx(
                t_out, consolidator, cashout, out_amt, "ATM_CASH" if self.rng.random() < 0.5 else "IMPS",
                status="COMPLETED",
                force_new_beneficiary=True,
                ensure_balance=True,
            )
            self._record_laundering_ts(t_out)
            self._add_gt(consolidator, tx_c["tx_id"], 1, ring_id, "CONSOLIDATOR", "SCATTER_GATHER", "", tier)
            self._add_gt(cashout, tx_c["tx_id"], 1, ring_id, "CASHOUT", "SCATTER_GATHER", "", tier)
            crypto_source_accounts.append(consolidator)

        # 3. Time-Respecting Cycles (22 rings, 3-5 hops, Days 4..28)
        # Conserving 92%-97% total value (1%-3% per-hop fee)
        for _ in range(22):
            ring_id = self._next_ring_id()
            tier = self.rng.choices(DIFFICULTY_TIERS_CORE, weights=[0.35, 0.40, 0.25], k=1)[0]
            k_hops = self.rng.randint(3, 5)
            nodes = self._pick_accounts(all_ids, k_hops, reserve=True)
            base_day = self.rng.uniform(4.0, 28.0)
            t_cur = self.start_dt + timedelta(days=base_day, seconds=self.rng.randint(0, 45000))
            amt = round(self.rng.uniform(80000.0, 450000.0), 2)
            # Choose per-hop fee so overall retention across k_hops is ~92%-97%
            per_hop_fee = self.rng.uniform(0.01, min(0.025, 0.08 / k_hops))

            for idx in range(k_hops):
                src = nodes[idx]
                dst = nodes[(idx + 1) % k_hops]
                t_cur = t_cur + timedelta(minutes=self.rng.randint(4, 45))
                tx = self._add_tx(
                    t_cur, src, dst, amt, self.rng.choice(["IMPS", "NEFT", "UPI_P2P"]),
                    status="COMPLETED",
                    force_new_beneficiary=True,
                    ensure_balance=True,
                )
                self._record_laundering_ts(t_cur)
                role = "LAYER1_MULE" if idx == 0 else "LAYER2_SMURF"
                self._add_gt(src, tx["tx_id"], 1, ring_id, role, "TEMPORAL_CYCLE", "", tier)
                amt = round(amt * (1.0 - per_hop_fee), 2)

        # 4. Sleeper Wakeup + Rs. 1 Micro-Test (16 rings)
        # Dormant for 30+ FULL days (days 0..30), wake up on day 30.05..30.85
        # Background continues through day 36 -> 5.15+ full days after last laundering ring!
        for _ in range(16):
            ring_id = self._next_ring_id()
            tier = self.rng.choices(DIFFICULTY_TIERS_CORE, weights=[0.40, 0.35, 0.25], k=1)[0]
            sleeper = self._pick_accounts(savings_pool, 1, reserve=True)[0]
            controller = self._pick_accounts(current_pool, 1, reserve=True)[0]
            cashout = self._pick_accounts(all_ids, 1, reserve=True)[0]
            self.sleeper_accounts.add(sleeper)

            # Give sleeper an older open_date (>180 days ago) and realistic dormant balance
            old_days = self.rng.randint(180, 720)
            self.acc_by_id[sleeper]["open_date"] = (self.start_dt - timedelta(days=old_days)).strftime("%Y-%m-%d")
            dormant_bal = round(self.rng.uniform(75000.0, 280000.0), 2)
            self.balances[sleeper] = dormant_bal

            # Wakeup at day 30.05..30.85 -> strictly 30+ days dormant, >5 full days buffer before day 36
            wake_day = self.rng.uniform(30.05, 30.85)
            t_test = self.start_dt + timedelta(days=wake_day)
            shared_dev = make_hash("DEV", f"SLEEPER_{ring_id}")
            shared_ip = make_hash("IP", f"SLEEPER_{ring_id}")
            rat_flag = 1 if (tier in {"1", "2"}) else 0

            # Rs. 1 micro-test
            tx_test = self._add_tx(
                t_test, controller, sleeper, 1.00, "UPI_P2P",
                status="COMPLETED",
                device_hash=shared_dev,
                ip_hash=shared_ip,
                session_rat_flag=rat_flag,
                force_new_beneficiary=True,
                ensure_balance=True,
            )
            self._record_laundering_ts(t_test)
            self._add_gt(controller, tx_test["tx_id"], 1, ring_id, "LAYER1_MULE", "SLEEPER_WAKEUP", "", tier)
            self._add_gt(sleeper, tx_test["tx_id"], 1, ring_id, "LAYER2_SMURF", "SLEEPER_WAKEUP", "", tier)

            # Instant drain in < 5 min (35 to 260 sec)
            t_drain = t_test + timedelta(seconds=self.rng.randint(35, 260))
            drain_amt = round(dormant_bal * self.rng.uniform(0.94, 0.99), 2)
            tx_drain = self._add_tx(
                t_drain, sleeper, cashout, drain_amt, self.rng.choice(["IMPS", "UPI_P2P"]),
                status="COMPLETED",
                device_hash=shared_dev,
                ip_hash=shared_ip,
                session_rat_flag=rat_flag,
                force_new_beneficiary=True,
                ensure_balance=True,
            )
            self._record_laundering_ts(t_drain)
            self._add_gt(sleeper, tx_drain["tx_id"], 1, ring_id, "LAYER2_SMURF", "SLEEPER_WAKEUP", "", tier)
            self._add_gt(cashout, tx_drain["tx_id"], 1, ring_id, "CASHOUT", "SLEEPER_WAKEUP", "", tier)

        # 5. Difficulty 4-5 Camouflaged "Existing Mules" (8 rings, held in late test window: Days 27.0..30.8)
        # Active benign accounts continuing normal retail spend while relaying slower 2-6h pass-through
        # hops on CLEAN devices (no shared device hash, no RAT flag).
        for _ in range(8):
            ring_id = self._next_ring_id()
            tier = self.rng.choice(DIFFICULTY_TIERS_STEALTH)
            # Pick WITHOUT reserving so background traffic continues to generate normal retail spend on them!
            camo_chain = self._pick_accounts(savings_pool, 3, reserve=False)
            origin = self._pick_accounts(current_pool, 1, reserve=False)[0]
            while origin in camo_chain:
                origin = self._pick_accounts(current_pool, 1, reserve=False)[0]
            nodes = [origin] + camo_chain

            base_day = self.rng.uniform(27.0, 30.2)
            t_cur = self.start_dt + timedelta(days=base_day, seconds=self.rng.randint(0, 14400))
            amt = round(self.rng.uniform(38000.0, 49000.0) if tier == "5" else self.rng.uniform(55000.0, 145000.0), 2)

            for idx in range(len(nodes) - 1):
                src, dst = nodes[idx], nodes[idx + 1]
                # Slower 2-6 hour pass-through dwell (clean device, no RAT flag)
                dwell_min = self.rng.randint(120, 360) if idx > 0 else self.rng.randint(5, 30)
                t_cur = t_cur + timedelta(minutes=dwell_min)
                # Keep inside <= Day 30.9 so 5+ full days of background remain
                if t_cur > self.start_dt + timedelta(days=30.85):
                    break
                tx = self._add_tx(
                    t_cur, src, dst, amt, self.rng.choice(["IMPS", "NEFT", "UPI_P2P"]),
                    status="COMPLETED",
                    device_hash=self.device_by_acc[src],
                    ip_hash=self.ip_by_acc[src],
                    session_rat_flag=0,
                    ensure_balance=True,
                )
                self._record_laundering_ts(t_cur)
                role = "LAYER1_MULE" if idx == 0 else ("CASHOUT" if idx == len(nodes) - 2 else "LAYER2_SMURF")
                self._add_gt(src, tx["tx_id"], 1, ring_id, role, "CAMOUFLAGED_MULE", "", tier)
                if idx == len(nodes) - 2:
                    self._add_gt(dst, tx["tx_id"], 1, ring_id, "CASHOUT", "CAMOUFLAGED_MULE", "", tier)
                amt = round(amt * self.rng.uniform(0.92, 0.98), 2)

        return crypto_source_accounts

    def plant_decoys(self, crypto_source_accounts: list[str]) -> None:
        """Plant all 7 mandatory hard-negative decoy archetypes (is_laundering=0, role=DECOY)."""
        salary_pool = self._pool_by_type({"SALARY", "SAVINGS"})
        savings_pool = self._pool_by_type({"SAVINGS"})
        current_pool = self._pool_by_type({"CURRENT"})
        merchant_pool = self._pool_by_type({"MERCHANT"})
        all_ids = [a["account_id"] for a in self.accounts]

        # 1. Corporate payroll (6 corps, each paying 55-75 staff on 1st of month)
        corps = self._pick_accounts(current_pool, 6, reserve=True)
        self.decoy_groups["CORPORATE_PAYROLL"].extend(corps)
        for c in corps:
            self.balances[c] = 15000000.0
            staff = self._pick_accounts(salary_pool, self.rng.randint(55, 75), reserve=False)
            for pay_day in [0, 30]:  # 2026-11-01 and 2026-12-01
                base_ts = self.start_dt + timedelta(days=pay_day, hours=9)
                for idx, emp in enumerate(staff):
                    ts = base_ts + timedelta(seconds=idx * 25)
                    sal = round(float(self.acc_by_id[emp]["declared_monthly_income"]), 2)
                    tx = self._add_tx(ts, c, emp, sal, "NEFT", status="COMPLETED", ensure_balance=True)
                    self.decoy_tx_count += 1
                    self._add_gt(c, tx["tx_id"], 0, "", "DECOY", "", "CORPORATE_PAYROLL", "")

        # 2. Small merchant / kirana shop (35 shops: high fan-in + end-of-day sweep)
        kiranas = self._pick_accounts(merchant_pool, 35, reserve=True)
        wholesalers = self._pick_accounts(current_pool, 10, reserve=True)
        self.decoy_groups["SMALL_MERCHANT"].extend(kiranas)
        customer_pool = [a for a in all_ids if a not in self.reserved_accounts and a not in self.sleeper_accounts]
        for k_acc in kiranas:
            wholesaler = self.rng.choice(wholesalers)
            for d in range(self.total_days):
                n_sales = self.rng.randint(8, 16)
                day_total = 0.0
                for _ in range(n_sales):
                    cust = self.rng.choice(customer_pool)
                    if cust == k_acc:
                        continue
                    ts = self.start_dt + timedelta(days=d, hours=self.rng.randint(8, 21), minutes=self.rng.randint(0, 59))
                    amt = round(self.rng.uniform(45.0, 950.0), 2)
                    tx = self._add_tx(ts, cust, k_acc, amt, "UPI_P2M", status="COMPLETED", ensure_balance=True)
                    day_total += amt
                    self.decoy_tx_count += 1
                    if d % 5 == 0:
                        self._add_gt(k_acc, tx["tx_id"], 0, "", "DECOY", "", "SMALL_MERCHANT", "")
                if day_total > 1000.0:
                    sweep_ts = self.start_dt + timedelta(days=d, hours=22, minutes=self.rng.randint(5, 45))
                    sweep_amt = round(day_total * self.rng.uniform(0.75, 0.90), 2)
                    tx_s = self._add_tx(sweep_ts, k_acc, wholesaler, sweep_amt, "UPI_P2P", status="COMPLETED", ensure_balance=True)
                    self.decoy_tx_count += 1
                    self._add_gt(k_acc, tx_s["tx_id"], 0, "", "DECOY", "", "SMALL_MERCHANT", "")

        # 3. Office/campus canteen (12 canteens: fixed prices Rs. 30/60/100 at meal hours)
        canteens = self._pick_accounts(merchant_pool, 12, reserve=True)
        self.decoy_groups["CAMPUS_CANTEEN"].extend(canteens)
        meal_windows = [(8, 10), (12, 14), (17, 19)]
        for c_acc in canteens:
            for d in range(self.total_days):
                if (self.start_dt + timedelta(days=d)).weekday() >= 6:
                    continue
                for h_lo, h_hi in meal_windows:
                    for _ in range(self.rng.randint(6, 12)):
                        cust = self.rng.choice(customer_pool)
                        if cust == c_acc:
                            continue
                        ts = self.start_dt + timedelta(
                            days=d,
                            hours=self.rng.randint(h_lo, h_hi),
                            minutes=self.rng.randint(0, 59),
                            seconds=self.rng.randint(0, 59),
                        )
                        amt = float(self.rng.choice([30, 60, 100]))
                        tx = self._add_tx(ts, cust, c_acc, amt, "UPI_P2M", status="COMPLETED", ensure_balance=True)
                        self.decoy_tx_count += 1
                        if d % 7 == 1:
                            self._add_gt(c_acc, tx["tx_id"], 0, "", "DECOY", "", "CAMPUS_CANTEEN", "")

        # 4. Gig freelancer (30 accounts: irregular client credits + spaced personal spending)
        freelancers = self._pick_accounts(savings_pool, 30, reserve=True)
        self.decoy_groups["GIG_FREELANCER"].extend(freelancers)
        for f_acc in freelancers:
            clients = self.rng.sample(current_pool, 4)
            vendors = self.rng.sample(merchant_pool, 5)
            for _ in range(self.rng.randint(6, 10)):
                ts_in = self.start_dt + timedelta(days=self.rng.uniform(0, self.total_days - 2))
                amt = round(self.rng.uniform(15000.0, 95000.0), 2)
                tx = self._add_tx(ts_in, self.rng.choice(clients), f_acc, amt, self.rng.choice(["IMPS", "NEFT"]), ensure_balance=True)
                self.decoy_tx_count += 1
                self._add_gt(f_acc, tx["tx_id"], 0, "", "DECOY", "", "GIG_FREELANCER", "")
                # Spaced personal spending days later
                ts_out = ts_in + timedelta(hours=self.rng.randint(18, 96))
                if ts_out < self.end_dt:
                    tx_o = self._add_tx(ts_out, f_acc, self.rng.choice(vendors), round(amt * self.rng.uniform(0.15, 0.35), 2), "UPI_P2M", ensure_balance=True)
                    self.decoy_tx_count += 1
                    self._add_gt(f_acc, tx_o["tx_id"], 0, "", "DECOY", "", "GIG_FREELANCER", "")

        # 5. Family/rent pooler (25 poolers: 4-8 members send near start of month -> landlord)
        poolers = self._pick_accounts(savings_pool, 25, reserve=True)
        landlords = self._pick_accounts(savings_pool, 25, reserve=True)
        self.decoy_groups["FAMILY_POOLER"].extend(poolers)
        for p_acc, ll_acc in zip(poolers, landlords):
            mates = self._pick_accounts(customer_pool, self.rng.randint(4, 8), reserve=False)
            for pay_day in [2, 32]:
                if pay_day >= self.total_days:
                    continue
                total_rent = 0.0
                for idx, m in enumerate(mates):
                    ts = self.start_dt + timedelta(days=pay_day, hours=10 + idx, minutes=self.rng.randint(0, 50))
                    amt = round(self.rng.uniform(5500.0, 14000.0), 2)
                    tx = self._add_tx(ts, m, p_acc, amt, "UPI_P2P", ensure_balance=True)
                    total_rent += amt
                    self.decoy_tx_count += 1
                    self._add_gt(p_acc, tx["tx_id"], 0, "", "DECOY", "", "FAMILY_POOLER", "")
                ts_rent = self.start_dt + timedelta(days=min(pay_day + 1, self.total_days - 1), hours=18)
                tx_r = self._add_tx(ts_rent, p_acc, ll_acc, total_rent, "NEFT", ensure_balance=True)
                self.decoy_tx_count += 1
                self._add_gt(p_acc, tx_r["tx_id"], 0, "", "DECOY", "", "FAMILY_POOLER", "")

        # 6. Friend bill-splitter clique (25 cliques of 3 nodes: non-causal static loops!)
        for _ in range(25):
            a, b, c = self._pick_accounts(savings_pool, 3, reserve=True)
            self.decoy_groups["BILL_SPLITTER_CLIQUE"].extend([a, b, c])
            # Intentionally NON-causal ordering: C->A earliest, B->C middle, A->B latest (days apart)
            d0 = self.rng.uniform(5.0, 22.0)
            t_ca = self.start_dt + timedelta(days=d0)
            t_bc = self.start_dt + timedelta(days=d0 + 3.2)
            t_ab = self.start_dt + timedelta(days=d0 + 7.5)
            edges = [(c, a, t_ca, 1850.0), (b, c, t_bc, 2400.0), (a, b, t_ab, 920.0)]
            for s, r, ts, base_amt in edges:
                amt = round(base_amt * self.rng.uniform(0.75, 1.35), 2)
                tx = self._add_tx(ts, s, r, amt, "UPI_P2P", ensure_balance=True)
                self.decoy_tx_count += 1
                self._add_gt(s, tx["tx_id"], 0, "", "DECOY", "", "BILL_SPLITTER_CLIQUE", "")

        # 7. Legitimate P2P crypto trader (6 accounts: ~Rs. 12L monthly turnover + ONE Rs. 50,000 tainted credit)
        traders = self._pick_accounts(current_pool, 6, reserve=True)
        self.decoy_groups["P2P_CRYPTO_TRADER"].extend(traders)
        for idx, tr in enumerate(traders):
            self.balances[tr] = 650000.0
            # Generate ~Rs. 12L legitimate turnover over 36 days
            turnover = 0.0
            target_turnover = 1200000.0
            while turnover < target_turnover:
                cp = self.rng.choice(customer_pool)
                if cp == tr:
                    continue
                ts = self.start_dt + timedelta(days=self.rng.uniform(0.5, self.total_days - 0.5))
                amt = round(self.rng.uniform(18000.0, 65000.0), 2)
                if self.rng.random() < 0.5:
                    tx = self._add_tx(ts, cp, tr, amt, self.rng.choice(["IMPS", "UPI_P2P"]), ensure_balance=True)
                else:
                    tx = self._add_tx(ts, tr, cp, amt, self.rng.choice(["IMPS", "UPI_P2P"]), ensure_balance=True)
                turnover += amt
                self.decoy_tx_count += 1
                self._add_gt(tr, tx["tx_id"], 0, "", "DECOY", "", "P2P_CRYPTO_TRADER", "")

            # Receive EXACTLY ONE Rs. 50,000 tainted credit from a laundering ring
            if crypto_source_accounts:
                src = crypto_source_accounts[idx % len(crypto_source_accounts)]
                ts_taint = self.start_dt + timedelta(days=self.rng.uniform(10.0, 27.0))
                tx_t = self._add_tx(ts_taint, src, tr, 50000.00, "IMPS", status="COMPLETED", ensure_balance=True)
                self._record_laundering_ts(ts_taint)
                # Crypto trader remains role=DECOY, is_laundering=0 (MUST NOT be poison-tainted!)
                self._add_gt(tr, tx_t["tx_id"], 0, "", "DECOY", "", "P2P_CRYPTO_TRADER", "")

    def generate_background_traffic(self, target_total_tx: int) -> None:
        """Fill remaining volume with realistic normal everyday transactions across the full 36 days."""
        active_pool = [
            a["account_id"] for a in self.accounts
            if a["account_id"] not in self.sleeper_accounts
        ]
        merchant_pool = self._pool_by_type({"MERCHANT"})
        remaining = max(0, target_total_tx - len(self.transactions))
        if remaining == 0:
            return

        # Precompute slight daytime diurnal curve weights (hours 0..23)
        hour_weights = [
            1, 1, 1, 1, 1, 2, 4, 7, 10, 11, 11, 12,
            13, 12, 10, 9, 10, 12, 14, 15, 13, 9, 5, 2,
        ]
        hours = list(range(24))

        for _ in range(remaining):
            day = self.rng.randint(0, self.total_days - 1)
            hour = self.rng.choices(hours, weights=hour_weights, k=1)[0]
            minute = self.rng.randint(0, 59)
            second = self.rng.randint(0, 59)
            ts = self.start_dt + timedelta(days=day, hours=hour, minutes=minute, seconds=second)

            sender = self.rng.choice(active_pool)
            if self.rng.random() < 0.45 and merchant_pool:
                receiver = self.rng.choice(merchant_pool)
                if receiver == sender:
                    continue
                rail = "UPI_P2M"
                amt = round(self.rng.lognormvariate(5.8, 0.9), 2)
                amt = min(amt, 18000.0)
            else:
                receiver = self.rng.choice(active_pool)
                if receiver == sender:
                    continue
                rail = self.rng.choices(
                    ["UPI_P2P", "IMPS", "NEFT", "ATM_CASH"],
                    weights=[0.55, 0.25, 0.15, 0.05],
                    k=1,
                )[0]
                if rail == "UPI_P2P":
                    amt = round(min(self.rng.lognormvariate(6.6, 1.0), 45000.0), 2)
                elif rail == "ATM_CASH":
                    amt = float(self.rng.choice([500, 1000, 2000, 5000, 10000]))
                else:
                    amt = round(min(self.rng.lognormvariate(8.0, 1.0), 150000.0), 2)

            # Respect realistic running balance (no PaySim zeroing!)
            if self.balances[sender] < amt + 1500.0:
                continue

            status = self.rng.choices(
                ["COMPLETED", "FAILED", "BLOCKED"],
                weights=[0.96, 0.03, 0.01],
                k=1,
            )[0]
            self._add_tx(ts, sender, receiver, amt, rail, status=status)

    def write_csvs(self, out_dir: str) -> None:
        os.makedirs(out_dir, exist_ok=True)

        # Sort transactions chronologically by timestamp_iso, preserving paired telemetry order
        tx_by_id = {t["tx_id"]: t for t in self.transactions}
        tel_by_id = {t["tx_id"]: t for t in self.telemetry}
        sorted_tx_ids = sorted(tx_by_id.keys(), key=lambda tid: (tx_by_id[tid]["timestamp_iso"], tid))

        # 1. accounts.csv
        with open(os.path.join(out_dir, "accounts.csv"), "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(
                f,
                fieldnames=[
                    "account_id", "bank_id", "account_type", "open_date",
                    "declared_monthly_income", "kyc_segment", "mcc_code", "pin_code",
                ],
            )
            writer.writeheader()
            writer.writerows(self.accounts)

        # 2. transactions.csv
        with open(os.path.join(out_dir, "transactions.csv"), "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(
                f,
                fieldnames=[
                    "tx_id", "timestamp_iso", "sender_id", "sender_bank",
                    "receiver_id", "receiver_bank", "amount_inr", "rail", "status",
                ],
            )
            writer.writeheader()
            for tid in sorted_tx_ids:
                writer.writerow(tx_by_id[tid])

        # 3. telemetry.csv
        with open(os.path.join(out_dir, "telemetry.csv"), "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(
                f,
                fieldnames=[
                    "tx_id", "device_hash", "ip_hash", "ip_country",
                    "is_new_beneficiary", "session_rat_flag",
                ],
            )
            writer.writeheader()
            for tid in sorted_tx_ids:
                writer.writerow(tel_by_id[tid])

        # 4. ground_truth.csv (ISOLATED - eval/ ONLY)
        with open(os.path.join(out_dir, "ground_truth.csv"), "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(
                f,
                fieldnames=[
                    "entity_id", "tx_id", "is_laundering", "ring_id",
                    "role", "typology", "decoy_archetype", "difficulty_tier",
                ],
            )
            writer.writeheader()
            writer.writerows(self.ground_truth)

    def run_leakage_tests(self) -> None:
        """
        Automated leakage & integrity unit tests (Research Briefing p. 30, Step 4):
          1. Zero self-loops (sender_id == receiver_id)
          2. 1:1 tx_id alignment between transactions and telemetry
          3. No PaySim-style zeroed/negative ending balances on laundering accounts
          4. Post-ring background buffer >= 5.0 full days (kills Day-10 truncation leak)
          5. Positive and negative timestamps share overlapping start/end support
          6. Laundering transaction prevalence within [0.2%, 0.5%]
        """
        # 1. Self-loops
        self_loops = sum(1 for t in self.transactions if t["sender_id"] == t["receiver_id"])
        assert self_loops == 0, f"Leakage test failed: found {self_loops} self-loops"

        # 2. Telemetry alignment
        tx_ids = {t["tx_id"] for t in self.transactions}
        tel_ids = {t["tx_id"] for t in self.telemetry}
        assert tx_ids == tel_ids, "Leakage test failed: transactions and telemetry tx_ids misaligned"

        # 3. No PaySim-style zeroing / negative balances
        neg_bal = sum(1 for b in self.balances.values() if b < 0)
        assert neg_bal == 0, f"Leakage test failed: {neg_bal} accounts have negative balance"
        laund_accs = {r["entity_id"] for r in self.ground_truth if r["is_laundering"] == "1"}
        zero_laund = sum(1 for a in laund_accs if self.balances.get(a, 0.0) == 0.0)
        assert zero_laund == 0, f"Leakage test failed: {zero_laund} laundering accounts zeroed out"

        # 4. Post-ring buffer >= 5.0 days
        assert self.last_laundering_dt is not None, "Leakage test failed: no laundering timestamps recorded"
        buffer_days = (self.end_dt - self.last_laundering_dt).total_seconds() / 86400.0
        assert buffer_days >= 5.0, f"Leakage test failed: post-ring buffer is {buffer_days:.2f}d (< 5.0d)"

        # 5. Timestamp support overlap (last laundering tx strictly before last benign tx)
        laund_tx_ids = {r["tx_id"] for r in self.ground_truth if r["is_laundering"] == "1"}
        benign_ts = [t["timestamp_iso"] for t in self.transactions if t["tx_id"] not in laund_tx_ids]
        assert min(benign_ts) < iso_utc(self.last_laundering_dt) < max(benign_ts), (
            "Leakage test failed: laundering timestamps not bounded by benign support"
        )

        # 6. Prevalence check [0.2%, 0.5%]
        prev_pct = (self.laundering_tx_count / len(self.transactions)) * 100.0
        assert 0.2 <= prev_pct <= 0.5, f"Leakage test failed: prevalence {prev_pct:.3f}% outside [0.2%, 0.5%]"

        print("[PASS] Automated leakage tests: 0 self-loops, 1:1 telemetry, no zeroing/negative balances,")
        print(f"       {buffer_days:.2f}d post-ring benign buffer, overlapping support, {prev_pct:.3f}% prevalence.")

    def print_summary(self) -> None:
        total_tx = len(self.transactions)
        prevalence = (self.laundering_tx_count / total_tx * 100.0) if total_tx else 0.0
        buffer_days = (self.end_dt - self.last_laundering_dt).total_seconds() / 86400.0 if self.last_laundering_dt else 0.0
        laundering_accounts = {r["entity_id"] for r in self.ground_truth if r["is_laundering"] == "1"}
        decoy_accounts = {r["entity_id"] for r in self.ground_truth if r["role"] == "DECOY"}
        victim_accounts = {r["entity_id"] for r in self.ground_truth if r["role"] == "VICTIM"}

        print("=== FT-04 Synthetic Data Generation Complete ===")
        print(f"Seed:                 {self.seed}")
        print(f"Accounts:             {len(self.accounts):,} across {len(BANKS)} banks ({', '.join(BANKS)})")
        print(f"Simulation span:      {iso_utc(self.start_dt)} -> {iso_utc(self.end_dt)} ({self.total_days} days)")
        print(f"Total transactions:   {total_tx:,}")
        print(f"Laundering txs:       {self.laundering_tx_count:,} ({prevalence:.3f}% prevalence)")
        print(f"Last laundering tx:   {iso_utc(self.last_laundering_dt) if self.last_laundering_dt else 'N/A'}")
        print(f"Post-ring buffer:     {buffer_days:.2f} days of pure normal background traffic")
        print(f"Planted rings:        {self.ring_counter}")
        print(f"Laundering accounts:  {len(laundering_accounts):,}")
        print(f"Victim accounts:      {len(victim_accounts):,}")
        print(f"Decoy accounts:       {len(decoy_accounts):,}")
        for archetype, accs in sorted(self.decoy_groups.items()):
            print(f"  - {archetype:22s}: {len(set(accs)):3d} primary accounts")
        print("Ground truth saved to data/ground_truth.csv (ISOLATED - FOR eval/ ONLY)")


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate synthetic FT-04 banking dataset.")
    parser.add_argument("--accounts", type=int, default=12000, help="Number of accounts (10,000-25,000)")
    parser.add_argument("--days", type=int, default=36, help="Total span in days (default: 36)")
    parser.add_argument("--target-tx", type=int, default=260000, help="Target total transactions (controls prevalence)")
    parser.add_argument("--seed", type=int, default=42, help="Random seed for reproducibility")
    parser.add_argument("--out-dir", type=str, default="data", help="Output directory (default: data)")
    args = parser.parse_args()

    world = SyntheticWorld(n_accounts=args.accounts, total_days=args.days, seed=args.seed)
    world.generate_accounts()
    crypto_sources = world.plant_laundering_rings()
    world.plant_decoys(crypto_sources)
    world.generate_background_traffic(target_total_tx=args.target_tx)
    world.write_csvs(args.out_dir)
    world.run_leakage_tests()
    world.print_summary()


if __name__ == "__main__":
    main()
