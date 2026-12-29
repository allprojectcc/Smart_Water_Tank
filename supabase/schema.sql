-- =========================================================
-- Smart Water Tank - skema database Supabase
-- Jalankan di Supabase Dashboard > SQL Editor > New query
-- =========================================================

-- 1) Data mentah dari ESP32
create table if not exists public.sensor_readings (
  id              bigint generated always as identity primary key,
  created_at      timestamptz not null default now(),
  device_id       text not null,
  distance_cm     real,
  water_level_cm  real,
  water_percent   real,
  temperature     real,
  humidity        real
);
create index if not exists sensor_readings_created_idx
  on public.sensor_readings (device_id, created_at desc);

-- 2) Riwayat training (diisi GitHub Actions)
create table if not exists public.model_runs (
  id             bigint generated always as identity primary key,
  run_at         timestamptz not null default now(),
  model_version  text not null,
  n_samples      int,
  mae            real,
  rmse           real,
  r2             real,
  anomaly_rate   real,
  notes          text
);

-- 3) Hasil prediksi terbaru (diisi GitHub Actions)
create table if not exists public.predictions (
  id                 bigint generated always as identity primary key,
  created_at         timestamptz not null default now(),
  device_id          text not null,
  model_version      text not null,
  current_percent    real,
  predicted_percent_1h real,
  predicted_change_1h  real,
  hours_until_empty  real,
  is_anomaly         boolean,
  anomaly_score      real
);

-- =========================================================
-- Row Level Security
-- anon key (ESP32 & dashboard): boleh INSERT data sensor dan
-- SELECT semua tabel. Tidak boleh UPDATE/DELETE.
-- service_role key (GitHub Actions) otomatis melewati RLS.
-- =========================================================
alter table public.sensor_readings enable row level security;
alter table public.model_runs      enable row level security;
alter table public.predictions     enable row level security;

drop policy if exists "esp32 insert readings" on public.sensor_readings;
create policy "esp32 insert readings" on public.sensor_readings
  for insert to anon with check (true);

drop policy if exists "public read readings" on public.sensor_readings;
create policy "public read readings" on public.sensor_readings
  for select to anon using (true);

drop policy if exists "public read runs" on public.model_runs;
create policy "public read runs" on public.model_runs
  for select to anon using (true);

drop policy if exists "public read predictions" on public.predictions;
create policy "public read predictions" on public.predictions
  for select to anon using (true);

-- =========================================================
-- Izin akses (GRANT). Project Supabase baru tidak otomatis
-- memberi izin ke tabel yang dibuat lewat SQL.
-- =========================================================
grant usage on schema public to anon, service_role;
grant select, insert on public.sensor_readings to anon;
grant select on public.model_runs, public.predictions to anon;
grant select, insert, update, delete on public.sensor_readings, public.model_runs, public.predictions to service_role;
grant usage, select on all sequences in schema public to anon, service_role;

-- Aktifkan Realtime supaya dashboard update otomatis
alter publication supabase_realtime add table public.sensor_readings;
alter publication supabase_realtime add table public.predictions;
