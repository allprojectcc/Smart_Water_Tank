# Smart Water Tank

Monitoring level air tandon dengan ESP32 + HC-SR04 + DHT11. Data dikirim ke Supabase, model machine learning dilatih ulang otomatis lewat GitHub Actions, dan hasilnya tampil di dashboard (localhost / Vercel).

```
ESP32 (HC-SR04 + DHT11) ──► Supabase: sensor_readings
                                   │
          Google Colab (eksplorasi) │  GitHub Actions (tiap hari, train.py)
                                   ▼
                 models/*.pkl + metrics.json ──► commit ke GitHub
                                   │
                                   ▼
               Supabase: model_runs + predictions ──► Dashboard (Vercel)
```

## Struktur folder

| Path | Isi |
|---|---|
| `firmware/smart_water_tank/` | Kode Arduino untuk ESP32 |
| `supabase/schema.sql` | Tabel, RLS, dan Realtime Supabase |
| `train.py` | Ambil data, training, kirim hasil ke Supabase |
| `notebooks/eksplorasi_training.ipynb` | Notebook Google Colab |
| `tools/generate_dummy_data.py` | Data dummy untuk uji coba |
| `.github/workflows/train.yml` | Retrain otomatis setiap hari |
| `dashboard/index.html` | Dashboard web |

## Rangkaian

| Komponen | Pin komponen | Pin ESP32 |
|---|---|---|
| DHT11 (modul 3 pin) | VCC | 3V3 |
| DHT11 (modul 3 pin) | DATA | GPIO4 |
| DHT11 (modul 3 pin) | GND | GND |
| HC-SR04 | VCC | 3V3 untuk HC-SR04P / RCWL-1601, atau VIN (5V) untuk HC-SR04 biasa |
| HC-SR04 | TRIG | GPIO18 |
| HC-SR04 | ECHO | GPIO19 |
| HC-SR04 | GND | GND |
| LED | Kaki panjang (anoda) | GPIO25 lewat resistor 220Ω |
| LED | Kaki pendek (katoda) | GND |

### Arti LED indikator

| Pola LED | Arti |
|---|---|
| Menyala terus | Normal (air ≥ 25%) |
| Kedip lambat (1x per detik) | Air hampir habis (< 25%) |
| Kedip cepat | Model mendeteksi indikasi bocor (dicek dari tabel `predictions` tiap 10 menit) |
| Kedip 2x lalu jeda | Sensor ultrasonik gagal dibaca |
| Mati | Belum ada data |

LED biru bawaan board (GPIO2) menyala saat WiFi terhubung. Saat ESP32 baru dinyalakan, LED berkedip 3x sebagai tes.

Sensor dipasang tanpa resistor. DHT11 versi modul 3 pin sudah punya resistor pull-up di papannya. Untuk sensor ultrasonik, sebaiknya pakai HC-SR04P atau RCWL-1601 yang bisa jalan di 3,3V, supaya sinyal ECHO aman untuk ESP32. HC-SR04 biasa yang diberi 5V mengeluarkan ECHO 5V, di atas batas pin ESP32 (3,3V). Biasanya tetap jalan, tapi berisiko merusak pin dalam jangka panjang.

Pasang HC-SR04 di tutup tangki menghadap ke bawah. Untuk tandon sungguhan, gunakan sensor tahan air JSN-SR04T (pin dan kodenya sama).

## Langkah setup

### 1. Supabase
1. Buat project di supabase.com.
2. Buka **SQL Editor**, tempel isi `supabase/schema.sql`, lalu **Run**.
3. Catat **Project URL** (Project Settings → Data API) serta **Publishable key** (`sb_publishable_...`) dan **Secret key** (`sb_secret_...`) dari Project Settings → API Keys. Project lama yang masih memakai anon key dan service_role key juga tetap bisa dipakai.

### 2. ESP32
1. Arduino IDE: install board **esp32 by Espressif** dan library **DHT sensor library** (Adafruit).
2. Buka `firmware/smart_water_tank/smart_water_tank.ino`, isi WiFi, `SUPABASE_URL`, dan `SUPABASE_ANON_KEY`.
3. Ukur tangki lalu isi `EMPTY_DISTANCE_CM` (sensor → dasar) dan `FULL_DISTANCE_CM` (sensor → permukaan air saat penuh, minimal 3–5 cm).
4. Upload (board: **ESP32 Dev Module**), buka Serial Monitor 115200. Cek tabel `sensor_readings` di Supabase.

### 3. GitHub
1. Push folder ini ke repo GitHub baru.
2. **Settings → Secrets and variables → Actions**, tambahkan:
   - `SUPABASE_URL`
   - `SUPABASE_SERVICE_KEY` (isi dengan Secret key `sb_secret_...`, **jangan** ditaruh di kode)
3. Tab **Actions → Retrain model Smart Water Tank → Run workflow** untuk uji manual. Setelah itu otomatis jalan tiap 00:00 WITA.

### 4. Google Colab
Buka `notebooks/eksplorasi_training.ipynb` di Colab (File → Open notebook → GitHub). Simpan `SUPABASE_URL` dan `SUPABASE_SERVICE_KEY` di Colab Secrets.

### 5. Dashboard
1. Isi `SUPABASE_URL` dan `SUPABASE_ANON_KEY` di `dashboard/index.html`.
2. Localhost: `cd dashboard && python -m http.server 8000`, buka http://localhost:8000.
3. Vercel: import repo, set **Root Directory** ke `dashboard`, framework **Other**, lalu deploy.

## Kalau data asli belum cukup
Model butuh minimal 24 jam data. Untuk uji coba lebih cepat:

```bash
pip install -r requirements.txt
python tools/generate_dummy_data.py              # buat data/dummy.csv
python train.py --csv data/dummy.csv              # uji training lokal
SUPABASE_URL=... SUPABASE_SERVICE_KEY=... python tools/generate_dummy_data.py --upload
```

Ingat untuk menghapus data dummy (`device_id = 'tank-01'` dengan waktu lama) sebelum memakai data asli, atau ubah `DEVICE_ID` di ESP32.

## Model
- **RandomForestRegressor**: memprediksi perubahan level air 1 jam ke depan dari jam, hari, suhu, kelembapan, level sekarang, dan perubahan 1–3 jam terakhir. Dari prediksi ini dihitung perkiraan jam sampai air habis.
- **IsolationForest**: mendeteksi pola penurunan air yang tidak wajar (misalnya tengah malam) sebagai indikasi bocor.

## Keamanan
- Publishable key (ESP32 & dashboard) hanya bisa INSERT data sensor dan membaca data, karena dibatasi RLS.
- Secret key hanya disimpan di GitHub Secrets / Colab Secrets.
- Key dikirim lewat header `apikey` saja, bukan `Authorization: Bearer`.
