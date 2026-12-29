/*
 * Smart Water Tank - ESP32 DevKit + DHT11 + HC-SR04 -> Supabase
 *
 * Library yang perlu di-install (Arduino IDE > Library Manager):
 *   - "DHT sensor library" oleh Adafruit (+ "Adafruit Unified Sensor")
 * Board: "ESP32 Dev Module" (paket esp32 by Espressif)
 *
 * Rangkaian:
 *   (tanpa resistor pada sensor)
 *   DHT11 modul 3 pin : VCC -> 3V3, DATA -> GPIO4, GND -> GND
 *                       (pull-up sudah ada di papan modul)
 *   HC-SR04P/RCWL-1601: VCC -> 3V3, TRIG -> GPIO18, ECHO -> GPIO19, GND -> GND
 *   HC-SR04 biasa (5V): VCC -> VIN, TRIG -> GPIO18, ECHO -> GPIO19, GND -> GND
 *                       (ECHO keluar 5V, di atas batas 3,3V ESP32)
 *   LED     GPIO25 -> resistor 220R -> kaki panjang LED, kaki pendek -> GND
 *
 * Arti LED:
 *   Menyala terus          : normal (air >= 25%)
 *   Kedip lambat (1x/detik): air hampir habis (< 25%)
 *   Kedip cepat            : model mendeteksi indikasi bocor (dari Supabase)
 *   Kedip 2x lalu jeda     : sensor ultrasonik gagal dibaca
 *   Mati                   : belum ada data
 * (Bonus tanpa kabel: LED biru bawaan board / GPIO2 menyala saat WiFi terhubung)
 */

#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <HTTPClient.h>
#include <DHT.h>

// ================== KONFIGURASI (WAJIB DIUBAH) ==================
const char* WIFI_SSID         = "NAMA_WIFI";
const char* WIFI_PASS         = "PASSWORD_WIFI";
const char* SUPABASE_URL      = "https://XXXXXXXX.supabase.co";  // Project URL
const char* SUPABASE_ANON_KEY = "sb_publishable_ISI_KEY";        // Publishable key (bukan secret!)
const char* DEVICE_ID         = "tank-01";

// ================== PIN ==================
#define DHT_PIN   4
#define DHT_TYPE  DHT11
#define TRIG_PIN  18
#define ECHO_PIN  19
#define LED_PIN   25
#define LED_WIFI  2     // LED biru bawaan ESP32 DevKit

// Batas "air hampir habis" (%)
const float LEVEL_LOW_PCT = 25.0;

// ================== UKURAN TANGKI ==================
// Ukur jarak sensor ke permukaan air saat KOSONG (= ke dasar tangki)
// dan saat PENUH. HC-SR04 tidak bisa membaca < ~3 cm, jadi beri jarak.
const float EMPTY_DISTANCE_CM = 30.0;  // sensor -> dasar tangki
const float FULL_DISTANCE_CM  = 5.0;   // sensor -> permukaan air saat penuh

// ================== INTERVAL ==================
const unsigned long SEND_INTERVAL_MS = 60UL * 1000UL;        // kirim tiap 1 menit
const unsigned long LEAK_CHECK_INTERVAL_MS = 10UL * 60000UL; // cek prediksi bocor tiap 10 menit

DHT dht(DHT_PIN, DHT_TYPE);
unsigned long lastSend = 0;
unsigned long lastLeakCheck = 0;
float lastTemp = 28.0;  // dipakai untuk kompensasi kecepatan suara
float lastPercent = NAN;

// Status untuk LED
enum LedMode { MODE_NONE, MODE_NORMAL, MODE_LOW_LEVEL, MODE_LEAK, MODE_SENSOR_ERROR };
LedMode ledMode = MODE_NONE;
bool leakDetected = false;

// ---------- LED ----------
void updateLedMode(float percent) {
  if (leakDetected)                 ledMode = MODE_LEAK;          // prioritas tertinggi
  else if (isnan(percent))          ledMode = MODE_SENSOR_ERROR;
  else if (percent < LEVEL_LOW_PCT) ledMode = MODE_LOW_LEVEL;
  else                              ledMode = MODE_NORMAL;
}

// Dipanggil terus di loop() supaya kedipan tidak memblokir program
void refreshLed() {
  unsigned long t = millis();
  bool on = false;
  switch (ledMode) {
    case MODE_NORMAL:    on = true; break;
    case MODE_LOW_LEVEL: on = (t / 500) % 2; break;               // kedip 1x/detik
    case MODE_LEAK:      on = (t / 120) % 2; break;               // kedip cepat
    case MODE_SENSOR_ERROR: {                                     // kedip 2x lalu jeda
      unsigned long p = t % 1600;
      on = (p < 150) || (p >= 300 && p < 450);
      break;
    }
    default: on = false; break;
  }
  digitalWrite(LED_PIN, on);
  digitalWrite(LED_WIFI, WiFi.status() == WL_CONNECTED);
}

// Tes LED saat ESP32 baru menyala: kedip 3x
void ledSelfTest() {
  for (int i = 0; i < 3; i++) {
    digitalWrite(LED_PIN, HIGH); delay(200);
    digitalWrite(LED_PIN, LOW);  delay(200);
  }
}

// ---------- Ambil status bocor dari prediksi terbaru di Supabase ----------
void checkLeakFromSupabase() {
  if (WiFi.status() != WL_CONNECTED) return;
  WiFiClientSecure client;
  client.setInsecure();
  HTTPClient http;
  String url = String(SUPABASE_URL) +
               "/rest/v1/predictions?select=is_anomaly&device_id=eq." + DEVICE_ID +
               "&order=created_at.desc&limit=1";
  if (!http.begin(client, url)) return;
  http.addHeader("apikey", SUPABASE_ANON_KEY);
  int code = http.GET();
  if (code == 200) {
    String body = http.getString();          // contoh: [{"is_anomaly":true}]
    leakDetected = body.indexOf("\"is_anomaly\":true") >= 0;
    Serial.printf("Cek bocor: %s\n", leakDetected ? "INDIKASI BOCOR" : "normal");
  } else {
    Serial.printf("Gagal cek prediksi (%d)\n", code);
  }
  http.end();
}

// ---------- WiFi ----------
void connectWiFi() {
  if (WiFi.status() == WL_CONNECTED) return;
  Serial.printf("Menghubungkan ke WiFi %s", WIFI_SSID);
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  unsigned long start = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - start < 20000) {
    delay(500);
    Serial.print(".");
  }
  if (WiFi.status() == WL_CONNECTED) {
    Serial.printf("\nTerhubung, IP: %s\n", WiFi.localIP().toString().c_str());
  } else {
    Serial.println("\nGagal konek WiFi, coba lagi nanti.");
  }
}

// ---------- Ultrasonik ----------
float readDistanceOnce(float tempC) {
  digitalWrite(TRIG_PIN, LOW);
  delayMicroseconds(2);
  digitalWrite(TRIG_PIN, HIGH);
  delayMicroseconds(10);
  digitalWrite(TRIG_PIN, LOW);

  unsigned long duration = pulseIn(ECHO_PIN, HIGH, 30000UL);  // timeout ~5 m
  if (duration == 0) return NAN;

  // Kecepatan suara bergantung suhu: v = 331.3 + 0.606*T (m/s)
  float speedCmPerUs = (331.3 + 0.606 * tempC) / 10000.0;
  return duration * speedCmPerUs / 2.0;
}

// Ambil 5 bacaan, pakai median supaya tahan noise
float readDistanceMedian(float tempC) {
  const int N = 5;
  float v[N];
  int count = 0;
  for (int i = 0; i < N; i++) {
    float d = readDistanceOnce(tempC);
    if (!isnan(d) && d > 2.0 && d < 400.0) v[count++] = d;
    delay(60);
  }
  if (count == 0) return NAN;
  for (int i = 0; i < count - 1; i++)
    for (int j = i + 1; j < count; j++)
      if (v[j] < v[i]) { float t = v[i]; v[i] = v[j]; v[j] = t; }
  return v[count / 2];
}

// ---------- Format angka JSON (NaN -> null) ----------
String jsonNum(float x, int decimals = 2) {
  if (isnan(x)) return "null";
  return String(x, decimals);
}

// ---------- Kirim ke Supabase ----------
bool sendToSupabase(float distance, float levelCm, float percent, float temp, float hum) {
  if (WiFi.status() != WL_CONNECTED) return false;

  WiFiClientSecure client;
  client.setInsecure();  // sederhana untuk tugas kuliah (tanpa verifikasi sertifikat)

  HTTPClient http;
  String url = String(SUPABASE_URL) + "/rest/v1/sensor_readings";
  if (!http.begin(client, url)) return false;

  http.addHeader("Content-Type", "application/json");
  http.addHeader("apikey", SUPABASE_ANON_KEY);
  http.addHeader("Prefer", "return=minimal");

  String body = "{";
  body += "\"device_id\":\"" + String(DEVICE_ID) + "\",";
  body += "\"distance_cm\":" + jsonNum(distance) + ",";
  body += "\"water_level_cm\":" + jsonNum(levelCm) + ",";
  body += "\"water_percent\":" + jsonNum(percent) + ",";
  body += "\"temperature\":" + jsonNum(temp, 1) + ",";
  body += "\"humidity\":" + jsonNum(hum, 1);
  body += "}";

  int code = http.POST(body);
  if (code != 201) {
    Serial.printf("Supabase error %d: %s\n", code, http.getString().c_str());
  }
  http.end();
  return code == 201;
}

void setup() {
  Serial.begin(115200);
  delay(500);
  pinMode(TRIG_PIN, OUTPUT);
  pinMode(ECHO_PIN, INPUT);
  digitalWrite(TRIG_PIN, LOW);
  pinMode(LED_PIN, OUTPUT);
  pinMode(LED_WIFI, OUTPUT);
  ledSelfTest();
  dht.begin();
  connectWiFi();
  checkLeakFromSupabase();
  lastLeakCheck = millis();
  lastSend = millis() - SEND_INTERVAL_MS;  // langsung kirim saat pertama nyala
}

void loop() {
  refreshLed();

  if (millis() - lastLeakCheck >= LEAK_CHECK_INTERVAL_MS) {
    lastLeakCheck = millis();
    checkLeakFromSupabase();
    updateLedMode(lastPercent);
  }

  if (millis() - lastSend < SEND_INTERVAL_MS) {
    delay(20);
    return;
  }
  lastSend = millis();
  connectWiFi();

  float temp = dht.readTemperature();
  float hum  = dht.readHumidity();
  if (!isnan(temp)) lastTemp = temp;

  float distance = readDistanceMedian(lastTemp);
  float levelCm = NAN, percent = NAN;
  if (!isnan(distance)) {
    levelCm = constrain(EMPTY_DISTANCE_CM - distance, 0.0f, EMPTY_DISTANCE_CM);
    percent = (EMPTY_DISTANCE_CM - distance) / (EMPTY_DISTANCE_CM - FULL_DISTANCE_CM) * 100.0;
    percent = constrain(percent, 0.0f, 100.0f);
  }
  lastPercent = percent;
  updateLedMode(percent);
  refreshLed();

  Serial.printf("Jarak: %.1f cm | Level: %.1f cm (%.0f%%) | Suhu: %.1f C | RH: %.0f%%\n",
                distance, levelCm, percent, temp, hum);

  if (isnan(distance) && isnan(temp)) {
    Serial.println("Semua sensor gagal dibaca, data tidak dikirim. Cek kabel.");
    return;
  }

  bool ok = sendToSupabase(distance, levelCm, percent, temp, hum);
  Serial.println(ok ? "Terkirim ke Supabase" : "Gagal kirim ke Supabase");
}
