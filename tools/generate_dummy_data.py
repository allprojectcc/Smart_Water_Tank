"""
Buat data dummy tandon air (7 hari, tiap 5 menit) untuk uji coba
sebelum data asli dari ESP32 cukup banyak.

  python tools/generate_dummy_data.py                 # simpan ke data/dummy.csv
  python tools/generate_dummy_data.py --upload        # sekaligus upload ke Supabase
      (butuh env SUPABASE_URL dan SUPABASE_SERVICE_KEY)

Polanya: air dipakai pagi (05-08) dan sore (16-20), pompa mengisi
ulang saat level < 25%, plus satu "kebocoran" tengah malam.
"""

import argparse
import json
import os
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import requests

EMPTY_CM, FULL_CM = 30.0, 5.0


def generate(days=7, step_min=5, seed=1):
    rng = np.random.default_rng(seed)
    start = datetime.now(timezone.utc) - timedelta(days=days)
    level = 90.0
    rows = []
    for i in range(days * 24 * 60 // step_min):
        t = start + timedelta(minutes=i * step_min)
        hour_local = (t.hour + 8) % 24  # WITA
        temp = 27 + 4 * np.sin((hour_local - 9) / 24 * 2 * np.pi) + rng.normal(0, 0.5)
        hum = 75 - 10 * np.sin((hour_local - 9) / 24 * 2 * np.pi) + rng.normal(0, 2)

        use = 0.0
        if 5 <= hour_local < 8:
            use = 1.2
        elif 16 <= hour_local < 20:
            use = 1.0
        elif 8 <= hour_local < 16:
            use = 0.25
        use *= 1 + (temp - 27) * 0.05            # makin panas, makin boros
        if i // (24 * 60 // step_min) == days - 2 and 1 <= hour_local < 4:
            use += 0.8                            # simulasi bocor tengah malam
        level -= use * step_min / 5 * rng.uniform(0.7, 1.3)
        if level < 25:
            level = 95.0                          # pompa mengisi
        level = float(np.clip(level, 0, 100))

        distance = EMPTY_CM - level / 100 * (EMPTY_CM - FULL_CM) + rng.normal(0, 0.2)
        rows.append({
            "created_at": t.isoformat(),
            "device_id": "tank-01",
            "distance_cm": round(distance, 2),
            "water_level_cm": round(EMPTY_CM - distance, 2),
            "water_percent": round(level, 2),
            "temperature": round(temp, 1),
            "humidity": round(hum, 1),
        })
    return pd.DataFrame(rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--upload", action="store_true")
    args = ap.parse_args()

    df = generate(args.days)
    os.makedirs("data", exist_ok=True)
    df.to_csv("data/dummy.csv", index=False)
    print(f"Tersimpan data/dummy.csv ({len(df)} baris)")

    if args.upload:
        url = os.environ["SUPABASE_URL"].rstrip("/")
        key = os.environ["SUPABASE_SERVICE_KEY"]
        headers = {"apikey": key,
                   "Content-Type": "application/json", "Prefer": "return=minimal"}
        records = df.to_dict(orient="records")
        for i in range(0, len(records), 500):
            r = requests.post(f"{url}/rest/v1/sensor_readings", headers=headers,
                              data=json.dumps(records[i:i + 500]), timeout=60)
            r.raise_for_status()
        print("Data dummy terupload ke Supabase.")


if __name__ == "__main__":
    main()
