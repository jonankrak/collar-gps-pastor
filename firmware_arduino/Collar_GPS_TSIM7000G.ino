/*
 * Collar GPS con SIM · LilyGO T-SIM7000G (ESP32 + SIM7000G + GNSS)
 * Proyecto 1º Bachillerato · Bizkaia
 *
 * Referencia de firmware basada en los ejemplos oficiales de LilyGO (TinyGSM):
 * - Comprueba cada segundo la posición GPS y la distancia a la valla virtual (Haversine)
 * - Activa el zumbador pasivo al acercarse al borde o salir de la valla
 * - Envía avisos SMS en formato del dossier: C1;<seq>;<HH:MM:SS>;<lat>;<lon>;CSQ=<csq>
 * - Opcionalmente imprime filas por el Monitor Serie para el Experimento 1
 *
 * Bibliotecas necesarias en Arduino IDE:
 *   - TinyGSM (vshymanskyy)
 *   - Placa ESP32 (Espressif Systems)
 */

#define TINY_GSM_MODEM_SIM7000
#define TINY_GSM_RX_BUFFER 1024

#include <Arduino.h>
#include <TinyGsmClient.h>
#include <math.h>

// Pines estándar de la placa LilyGO T-SIM7000G
#define UART_BAUD   115200
#define PIN_TX      27
#define PIN_RX      26
#define PWR_PIN     4
#define PIN_BUZZER  13   // Zumbador pasivo conectado al pin GPIO 13

// Configuración del operador y teléfono del pastor
const char APN[]          = "movistar.es";   // Cambiar según operador (vodafone / orange / movistar)
const char PHONE_PASTOR[] = "+34600000000";  // Número del móvil receptor del grupo
const char COLLAR_ID[]    = "C1";

// Configuración de la Valla Virtual (Ejemplo: Monte Pagasarri, Bilbao)
const double FENCE_LAT       = 43.226500;
const double FENCE_LON       = -2.942800;
const double FENCE_RADIUS_M  = 50.0;
const double WARNING_MARGIN  = 8.0;

// Intervalo de envío de SMS (Experimento 3: 60000 = 1 min, 300000 = 5 min, 900000 = 15 min)
const unsigned long SMS_INTERVAL_MS = 60000UL;
const bool SOLO_REGISTRO_EXP1 = false; // true para Experimento 1 (sin enviar SMS)

HardwareSerial SerialAT(1);
TinyGsm modem(SerialAT);

unsigned long lastSmsMs = 0;
unsigned long smsSeq = 0;
bool wasOutside = false;

double haversineMeters(double lat1, double lon1, double lat2, double lon2) {
  const double R = 6371000.0;
  double dLat = radians(lat2 - lat1);
  double dLon = radians(lon2 - lon1);
  double a = sin(dLat / 2.0) * sin(dLat / 2.0) +
             cos(radians(lat1)) * cos(radians(lat2)) *
             sin(dLon / 2.0) * sin(dLon / 2.0);
  return R * 2.0 * asin(min(1.0, sqrt(a)));
}

void powerOnModem() {
  pinMode(PWR_PIN, OUTPUT);
  digitalWrite(PWR_PIN, HIGH);
  delay(1000);
  digitalWrite(PWR_PIN, LOW);
  delay(2000);
}

void setup() {
  Serial.begin(115200);
  delay(200);
  pinMode(PIN_BUZZER, OUTPUT);
  Serial.println("[BOOT] Iniciando Collar GPS LilyGO T-SIM7000G...");

  powerOnModem();
  SerialAT.begin(UART_BAUD, SERIAL_8N1, PIN_RX, PIN_TX);
  delay(3000);

  modem.restart();
  Serial.print("[MODEM] Info: ");
  Serial.println(modem.getModemInfo());

  // Activar receptor GNSS (GPS)
  modem.sendAT("+SGPIO=0,4,1,1");
  modem.enableGPS();
  Serial.println("[GPS] Receptor GNSS activado. Esperando fix...");

  if (!SOLO_REGISTRO_EXP1) {
    Serial.println("[NET] Esperando red móvil (LTE-M / NB-IoT)...");
    if (modem.waitForNetwork(60000L)) {
      Serial.println("[NET] Registrado en red móvil.");
    } else {
      Serial.println("[NET] Sin cobertura móvil inicial.");
    }
  }
}

void loop() {
  float lat = 0, lon = 0, speed = 0, alt = 0, accuracy = 0;
  int vsat = 0, usat = 0, year = 0, month = 0, day = 0, hour = 0, minute = 0, sec = 0;

  if (modem.getGPS(&lat, &lon, &speed, &alt, &vsat, &usat, &accuracy, &year, &month, &day, &hour, &minute, &sec)) {
    // Hora local invierno en España = UTC + 1
    int localHour = (hour + 1) % 24;
    char timeBuf[16];
    snprintf(timeBuf, sizeof(timeBuf), "%02d:%02d:%02d", localHour, minute, sec);

    double distCenter = haversineMeters(FENCE_LAT, FENCE_LON, lat, lon);
    double distBorder = FENCE_RADIUS_M - distCenter;

    // Salida por Monitor Serie (compatible con Experimento 1)
    Serial.printf("%s,%.6f,%.6f,%d,%.2f,%.2f\n", timeBuf, lat, lon, usat, accuracy, distCenter);

    // Lógica de Valla Virtual y Zumbador Pasivo
    bool isOutside = (distCenter > FENCE_RADIUS_M);
    bool isWarning = (!isOutside && distCenter > (FENCE_RADIUS_M - WARNING_MARGIN));

    if (isOutside) {
      tone(PIN_BUZZER, 2800, 300);
    } else if (isWarning) {
      tone(PIN_BUZZER, 2000, 150);
    } else {
      noTone(PIN_BUZZER);
    }

    // Envío de SMS periódico o por alarma de fuga
    unsigned long nowMs = millis();
    bool triggerAlarm = isOutside && !wasOutside;
    bool triggerPeriodic = (nowMs - lastSmsMs >= SMS_INTERVAL_MS);

    if (!SOLO_REGISTRO_EXP1 && (triggerAlarm || triggerPeriodic)) {
      smsSeq++;
      int csq = modem.getSignalQuality(); // 0..31 (99 = desconocido)
      char smsBody[96];
      snprintf(smsBody, sizeof(smsBody), "%s;%lu;%s;%.6f;%.6f;CSQ=%d",
               COLLAR_ID, smsSeq, timeBuf, lat, lon, csq);

      bool ok = modem.sendSMS(PHONE_PASTOR, String(smsBody));
      Serial.printf("[SMS_TX] %s | %s\n", smsBody, ok ? "OK" : "FALLO");
      lastSmsMs = nowMs;
    }
    wasOutside = isOutside;
  } else {
    Serial.println("[GPS] Buscando satélites...");
  }

  delay(1000); // Comprobación cada 1 segundo (1 Hz)
}
