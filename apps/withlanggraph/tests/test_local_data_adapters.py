"""Tests for read-only local data adapters (sgcc / huawei) and info pack builders."""

from __future__ import annotations

import sqlite3

from gacore import daily_info_pack as dip
from gacore.config import Config
from gacore.local_data import huawei, sgcc


def _make_sgcc_db(cfg: Config) -> None:
    cfg.sgcc_db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(cfg.sgcc_db_path)
    conn.executescript(
        """
        CREATE TABLE households (
          household_key TEXT PRIMARY KEY, account_name TEXT, cons_name TEXT, cons_no_tail TEXT
        );
        CREATE TABLE daily_usage (
          household_key TEXT, date TEXT, total REAL, valley REAL, flat REAL, peak REAL, tip REAL,
          updated_at TEXT, PRIMARY KEY (household_key, date)
        );
        CREATE TABLE monthly_bills (
          household_key TEXT, ym TEXT, fee REAL, pq REAL, avg_price REAL, updated_at TEXT,
          PRIMARY KEY (household_key, ym)
        );
        CREATE TABLE payment_records (
          record_id TEXT PRIMARY KEY, household_key TEXT, pay_date TEXT, amount REAL,
          mode TEXT, type_name TEXT, first_seen_at TEXT
        );
        CREATE TABLE balance_snapshots (
          id INTEGER PRIMARY KEY AUTOINCREMENT, household_key TEXT, recorded_date TEXT,
          recorded_at TEXT, balance REAL, prepay_bal REAL, payable REAL, settled_amt REAL,
          month_pq REAL, esti_amt REAL, balance_mode TEXT
        );
        """
    )
    conn.execute("INSERT INTO households VALUES ('h1','152****0000','*测试','000123')")
    conn.executemany(
        "INSERT INTO daily_usage VALUES (?,?,?,?,?,?,?,?)",
        [
            ("h1", "2026-12-29", 12.5, 6.0, 0.0, 6.5, 0.0, "2026-12-30T08:00:00+08:00"),
            ("h1", "2026-12-28", 10.0, 5.0, 0.0, 5.0, 0.0, "2026-12-29T08:00:00+08:00"),
        ],
    )
    conn.execute("INSERT INTO monthly_bills VALUES ('h1','2026-11',88.8,180.0,0.493,'2026-12-05T08:00:00+08:00')")
    conn.execute(
        "INSERT INTO payment_records VALUES ('p1','h1','2026-12-27',100.0,'wechat','微信缴费','2026-12-27T10:00:00+08:00')"
    )
    conn.execute(
        "INSERT INTO balance_snapshots (household_key, recorded_date, recorded_at, balance, prepay_bal, payable, settled_amt, month_pq, esti_amt, balance_mode)"
        " VALUES ('h1','2026-12-30','2026-12-30T09:00:00+08:00',12.3,0,0,88.8,180,0,'')"
    )
    conn.commit()
    conn.close()


def _make_huawei_db(cfg: Config) -> None:
    cfg.huawei_db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(cfg.huawei_db_path)
    conn.executescript(
        """
        CREATE TABLE hw_activities (
          activity_id TEXT PRIMARY KEY, day TEXT, start_time TEXT, end_time TEXT,
          activity_type INTEGER, active_time_ms INTEGER, duration_seconds REAL,
          distance_m REAL, calories REAL, ascent_m REAL, descent_m REAL, steps INTEGER,
          avg_heart_rate REAL, max_heart_rate REAL, min_heart_rate REAL,
          avg_pace REAL, best_pace REAL, vo2_max REAL, recovery_time_h REAL,
          training_load REAL, created_at TEXT, updated_at TEXT
        );
        CREATE TABLE hw_sleep (
          record_id TEXT PRIMARY KEY, night_of TEXT, start_time TEXT, end_time TEXT,
          go_bed_time TEXT, fall_asleep_time TEXT, wakeup_time TEXT,
          light_min INTEGER, deep_min INTEGER, dream_min INTEGER, awake_min INTEGER,
          total_min INTEGER, sleep_score INTEGER, efficiency_pct INTEGER,
          latency_min INTEGER, wakeup_count INTEGER, created_at TEXT, updated_at TEXT
        );
        CREATE TABLE hw_daily_metrics (
          day TEXT, metric TEXT, avg REAL, max REAL, min REAL, count INTEGER,
          created_at TEXT, updated_at TEXT, PRIMARY KEY (day, metric)
        );
        CREATE TABLE hw_performance (
          day TEXT PRIMARY KEY, running_ability REAL, condition REAL, fitness REAL,
          fatigue REAL, ranking REAL, predicted_times_json TEXT, created_at TEXT, updated_at TEXT
        );
        CREATE TABLE hw_personal_bests (
          activity_type TEXT, name TEXT, value REAL, start_time TEXT, end_time TEXT,
          created_at TEXT, updated_at TEXT, PRIMARY KEY (activity_type, name)
        );
        CREATE TABLE sync_state (
          resource TEXT PRIMARY KEY, watermark TEXT, last_success_at TEXT,
          last_error TEXT, updated_at TEXT
        );
        """
    )
    conn.execute(
        "INSERT INTO hw_activities (activity_id, day, start_time, end_time, activity_type, duration_seconds, distance_m, calories, avg_heart_rate, max_heart_rate, vo2_max, recovery_time_h, training_load) "
        "VALUES ('a1','2026-12-30','2026-12-30T12:00:00+00:00','2026-12-30T12:30:00+00:00',56,1800,5000,300,150,175,48,24,3.2)"
    )
    conn.execute(
        "INSERT INTO hw_activities (activity_id, day, start_time, end_time, activity_type, duration_seconds, distance_m, calories) "
        "VALUES ('old','2026-12-20','2026-12-20T12:00:00+00:00','2026-12-20T12:20:00+00:00',56,1200,3000,180)"
    )
    conn.execute(
        "INSERT INTO hw_sleep (record_id, night_of, total_min, sleep_score, deep_min, dream_min) "
        "VALUES ('s1','2026-12-30',420,88,90,80)"
    )
    conn.execute(
        "INSERT INTO hw_daily_metrics VALUES ('2026-12-30','resting_hr',62,62,62,1,'','')"
    )
    conn.execute(
        "INSERT INTO hw_daily_metrics VALUES ('2026-12-29','hrv',45.5,52,38,10,'','')"
    )
    conn.execute(
        "INSERT INTO hw_performance VALUES ('2026-12-30',45.5,1.2,75.0,20.0,60.0,'{\"marathon\": 12600}','','')"
    )
    conn.execute(
        "INSERT INTO hw_personal_bests VALUES ('running','bestRunPartTime5KM',1500,'2026-12-01','2026-12-01','','')"
    )
    conn.commit()
    conn.close()


def test_sgcc_adapter_day_facts_and_builder(tmp_path) -> None:
    cfg = Config.for_tests(tmp_path)
    _make_sgcc_db(cfg)
    facts = sgcc.fetch_day_facts("2026-12-30", cfg)
    assert len(facts["daily"]) == 1
    row = facts["daily"][0]
    assert row["date"] == "2026-12-29"
    assert row["total"] == 12.5
    assert row["delta"] == 2.5
    assert row["month_to_date"] == 22.5
    assert facts["balance"][0]["balance"] == 12.3
    assert facts["monthly"][0]["ym"] == "2026-11"

    title, pack, detail = dip._build_sgcc("2026-12-30", cfg)
    assert title == "〔生活·用电〕"
    assert "12.5 kWh" in pack and "+2.5 kWh" in pack
    assert "本月累计：22.5 kWh" in pack
    assert "尾号000123" in detail


def test_sgcc_adapter_missing_db_raises(tmp_path) -> None:
    cfg = Config.for_tests(tmp_path)
    try:
        sgcc.fetch_day_facts("2026-12-30", cfg)
    except sgcc.DataUnavailable:
        pass
    else:
        raise AssertionError("expected DataUnavailable")


def test_huawei_adapter_day_facts_and_builder(tmp_path) -> None:
    cfg = Config.for_tests(tmp_path)
    _make_huawei_db(cfg)
    facts = huawei.fetch_day_facts("2026-12-30", cfg)
    assert len(facts["activities_today"]) == 1
    assert facts["sleep"]["total_min"] == 420
    assert facts["metrics"]["resting_hr"]["avg"] == 62
    assert facts["metrics"]["hrv"]["day"] == "2026-12-29"
    assert facts["metrics"]["hrv"]["stale_days"] == 1
    assert facts["week"]["summary"]["count"] == 1
    assert facts["week"]["previous_summary"]["count"] == 1
    assert facts["performance"]["predicted_times"]["marathon"] == 12600
    assert facts["personal_bests"][0]["name"] == "bestRunPartTime5KM"

    title, pack, detail = dip._build_health("2026-12-30", cfg)
    assert title == "〔生活·运动健康〕"
    assert "今日运动" in pack and "5.00 km" in pack
    assert "睡眠" in pack and "总睡眠 7h00m" in pack
    assert "静息心率 62" in pack
    assert "近7天" in pack
    assert "运动 2026-12-30" in detail
    assert "bestRunPartTime5KM" in detail


def test_builders_missing_db_are_fail_open(tmp_path) -> None:
    cfg = Config.for_tests(tmp_path)
    t1, p1, _ = dip._build_sgcc("2026-12-30", cfg)
    t2, p2, _ = dip._build_health("2026-12-30", cfg)
    assert t1 and t2
    assert p1.startswith("- 该源失败") and p2.startswith("- 该源失败")
