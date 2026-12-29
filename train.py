"""
Smart Water Tank - training & prediksi.

Alur:
  1. Ambil data sensor dari Supabase (atau dari CSV untuk uji coba)
  2. Rata-ratakan per jam, buat fitur
  3. Latih 2 model:
       - RandomForestRegressor : prediksi perubahan level air 1 jam ke depan
       - IsolationForest       : deteksi pola tidak wajar (indikasi bocor)
  4. Simpan model ke folder models/ dan ringkasan ke metrics.json
  5. Kirim hasil (riwayat training + prediksi terbaru) ke Supabase

Dipakai oleh GitHub Actions, tapi juga bisa dijalankan di laptop / Colab:
  SUPABASE_URL=... SUPABASE_SERVICE_KEY=... python train.py
  python train.py --csv data/dummy.csv --dry-run      # uji tanpa Supabase
"""

import argparse
import json
import math
import os
from datetime import datetime, timedelta, timezone

import joblib
import numpy as np
import pandas as pd
import requests
from sklearn.ensemble import IsolationForest, RandomForestRegressor
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score

FEATURES = [
    "hour_sin", "hour_cos", "dayofweek",
    "temperature", "humidity", "water_percent",
    "delta_1h", "delta_3h",
]
ANOMALY_FEATURES = ["hour_sin", "hour_cos", "delta_1h"]
MIN_HOURLY_ROWS = 24          # minimal 1 hari data per jam
REFILL_THRESHOLD = 2.0        # level naik > 2%/jam dianggap pompa sedang mengisi
LOCAL_TZ = "Asia/Makassar"    # WITA, supaya fitur "jam" sesuai waktu lokal


# ------------------------------------------------------------------ Supabase
def supabase_headers(key):
    return {
        # Key baru Supabase (sb_secret_...) cukup lewat header apikey.
        # Jangan dikirim di header Authorization karena bukan JWT.
        "apikey": key,
        "Content-Type": "application/json",
    }


def fetch_readings(url, key, days):
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    rows, offset, page = [], 0, 1000
    while True:
        r = requests.get(
            f"{url}/rest/v1/sensor_readings",
            headers=supabase_headers(key),
            params={
                "select": "*",
                "created_at": f"gte.{since}",
                "order": "created_at.asc",
                "offset": offset,
                "limit": page,
            },
            timeout=30,
        )
        r.raise_for_status()
        batch = r.json()
        rows.extend(batch)
        if len(batch) < page:
            break
        offset += page
    return pd.DataFrame(rows)


def insert_rows(url, key, table, rows):
    r = requests.post(
        f"{url}/rest/v1/{table}",
        headers={**supabase_headers(key), "Prefer": "return=minimal"},
        data=json.dumps(rows),
        timeout=30,
    )
    if r.status_code >= 300:
        raise RuntimeError(f"Gagal insert ke {table}: {r.status_code} {r.text}")


# ------------------------------------------------------------------ Fitur
def build_hourly(df, freq="1h"):
    """Data mentah -> satu baris per interval (default per jam) per device, plus fitur.

    freq bisa "1h" (per jam, untuk data berhari-hari) atau "1min" (per menit,
    untuk data yang baru beberapa jam). Kolom delta_1h / target_change_1h
    berarti "1 langkah" sesuai interval yang dipilih.
    """
    df = df.copy()
    df["created_at"] = pd.to_datetime(df["created_at"], utc=True).dt.tz_convert(LOCAL_TZ)
    num_cols = ["water_percent", "temperature", "humidity"]
    for c in num_cols:
        df[c] = pd.to_numeric(df[c], errors="coerce")

    out = []
    for device, g in df.groupby("device_id"):
        h = (
            g.set_index("created_at")[num_cols]
            .resample(freq).mean()
            .interpolate(limit=2)          # isi celah pendek (maks 2 jam)
        )
        h["device_id"] = device
        h["hour"] = h.index.hour
        h["hour_sin"] = np.sin(2 * np.pi * h["hour"] / 24)
        h["hour_cos"] = np.cos(2 * np.pi * h["hour"] / 24)
        h["dayofweek"] = h.index.dayofweek
        h["delta_1h"] = h["water_percent"].diff(1)
        h["delta_3h"] = h["water_percent"].diff(3)
        # Target: perubahan level 1 jam ke depan
        h["target_change_1h"] = h["water_percent"].shift(-1) - h["water_percent"]
        out.append(h)
    return pd.concat(out) if out else pd.DataFrame()


# ------------------------------------------------------------------ Training
def train(hourly):
    data = hourly.dropna(subset=FEATURES + ["target_change_1h"]).sort_index()
    if len(data) < MIN_HOURLY_ROWS:
        return None

    # Split berdasarkan waktu: 80% awal untuk train, 20% akhir untuk test
    split = int(len(data) * 0.8)
    train_df, test_df = data.iloc[:split], data.iloc[split:]

    reg = RandomForestRegressor(n_estimators=150, max_depth=8, random_state=42)
    reg.fit(train_df[FEATURES], train_df["target_change_1h"])
    pred = reg.predict(test_df[FEATURES])

    metrics = {
        "mae": float(mean_absolute_error(test_df["target_change_1h"], pred)),
        "rmse": float(math.sqrt(mean_squared_error(test_df["target_change_1h"], pred))),
        "r2": float(r2_score(test_df["target_change_1h"], pred)) if len(test_df) > 1 else None,
    }

    # Latih ulang dengan semua data supaya model final memakai data terbaru
    reg.fit(data[FEATURES], data["target_change_1h"])

    # Model anomali hanya belajar dari jam-jam pemakaian (level turun/tetap).
    # Jam pengisian pompa (level naik tajam) itu normal, jadi tidak diikutkan
    # supaya tidak dianggap "aneh" dan menutupi pola bocor.
    iso = IsolationForest(n_estimators=150, contamination=0.05, random_state=42)
    anomaly_data = hourly.dropna(subset=ANOMALY_FEATURES)
    usage = anomaly_data[anomaly_data["delta_1h"] <= REFILL_THRESHOLD]
    iso.fit(usage[ANOMALY_FEATURES])
    flags = iso.predict(usage[ANOMALY_FEATURES])
    metrics["anomaly_rate"] = float(((flags == -1) & (usage["delta_1h"] < 0)).mean())
    metrics["n_samples"] = int(len(data))
    return reg, iso, metrics


def predict_latest(hourly, reg, iso, model_version, step_hours=1.0):
    """step_hours = panjang 1 langkah dalam jam (1.0 untuk per jam, 1/60 untuk per menit)."""
    rows = []
    for device, g in hourly.groupby("device_id"):
        g = g.dropna(subset=FEATURES).sort_index()
        if g.empty:
            continue
        last = g.iloc[[-1]]
        change = float(reg.predict(last[FEATURES])[0])
        current = float(last["water_percent"].iloc[0])
        predicted = min(max(current + change, 0.0), 100.0)

        # Estimasi jam sampai habis: hanya jika level diprediksi turun
        hours_left = None
        if change < -0.5 * step_hours:
            hours_left = round(min(current / -change * step_hours, 999.0), 1)

        score = float(iso.decision_function(last[ANOMALY_FEATURES])[0])
        is_outlier = iso.predict(last[ANOMALY_FEATURES])[0] == -1
        dropping = float(last["delta_1h"].iloc[0]) < 0
        rows.append({
            "device_id": device,
            "model_version": model_version,
            "current_percent": round(current, 2),
            "predicted_percent_1h": round(predicted, 2),
            "predicted_change_1h": round(change, 2),
            "hours_until_empty": hours_left,
            # Dianggap anomali (indikasi bocor) jika pola tidak wajar DAN air turun
            "is_anomaly": bool(is_outlier and dropping),
            "anomaly_score": round(score, 4),
        })
    return rows


# ------------------------------------------------------------------ Main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", help="Pakai file CSV, bukan Supabase")
    ap.add_argument("--days", type=int, default=int(os.getenv("TRAIN_DAYS", "30")))
    ap.add_argument("--dry-run", action="store_true", help="Jangan kirim ke Supabase")
    args = ap.parse_args()

    url = os.getenv("SUPABASE_URL", "").rstrip("/")
    key = os.getenv("SUPABASE_SERVICE_KEY", "")

    if args.csv:
        raw = pd.read_csv(args.csv)
    else:
        if not url or not key:
            raise SystemExit("Set SUPABASE_URL dan SUPABASE_SERVICE_KEY terlebih dahulu.")
        raw = fetch_readings(url, key, args.days)

    print(f"Data mentah: {len(raw)} baris")
    model_version = datetime.now(timezone.utc).strftime("v%Y%m%d-%H%M")
    os.makedirs("models", exist_ok=True)

    hourly = build_hourly(raw) if not raw.empty else pd.DataFrame()
    result = train(hourly) if not hourly.empty else None

    if result is None:
        summary = {
            "model_version": model_version,
            "status": "skipped",
            "reason": f"Data per jam kurang dari {MIN_HOURLY_ROWS} baris. Kumpulkan data lebih lama.",
        }
        print(summary["reason"])
        with open("metrics.json", "w") as f:
            json.dump(summary, f, indent=2)
        return

    reg, iso, metrics = result
    joblib.dump(reg, "models/regressor.pkl")
    joblib.dump(iso, "models/anomaly.pkl")
    predictions = predict_latest(hourly, reg, iso, model_version)

    summary = {"model_version": model_version, "status": "trained", **metrics,
               "predictions": predictions}
    with open("metrics.json", "w") as f:
        json.dump(summary, f, indent=2)
    print(json.dumps(summary, indent=2))

    if args.dry_run or args.csv:
        print("Dry run: hasil tidak dikirim ke Supabase.")
        return

    insert_rows(url, key, "model_runs", [{
        "model_version": model_version,
        "n_samples": metrics["n_samples"],
        "mae": metrics["mae"],
        "rmse": metrics["rmse"],
        "r2": metrics["r2"],
        "anomaly_rate": metrics["anomaly_rate"],
        "notes": "GitHub Actions" if os.getenv("GITHUB_ACTIONS") else "manual",
    }])
    if predictions:
        insert_rows(url, key, "predictions", predictions)
    print("Hasil training & prediksi terkirim ke Supabase.")


if __name__ == "__main__":
    main()
