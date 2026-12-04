# Collar GPS con SIM · Simulador PC (.exe) + App del Pastor (Web / APK Android)

Simulación interactiva completa basada en el dossier **"El pastor en el bolsillo: precisión, cobertura y autonomía de un collar GPS con SIM para el pastoreo preventivo de incendios" (1º Bachillerato · Bizkaia)**.

## Contenido del proyecto

- **`CollarGPS_Simulador.exe`** — Programa ejecutable de Windows que simula un rebaño multi-collar (**2 a 20 collares LilyGO T-SIM7000G**), recintos virtuales de distintas formas (**polígono libre, rectángulo, triángulo, hexágono, forma en L y círculo**), cálculo del **conjunto de ovejas por las 4 esquinas del mapa** (*izq. abajo, izq. arriba, der. arriba y der. abajo*), **traslado guiado del conjunto**, **intercomunicación real entre collares por Internet (MQTT Mesh)** y los **Experimentos 1, 2 y 3** del dossier.
- **`collar_gps_logs.txt`** — Archivo de texto donde se guardan automáticamente todos los logs en tiempo real (arranque, GPS, valla virtual, zumbador, tramas SMS `C1;seq;HH:MM:SS;lat;lon;CSQ=xx`, comandos recibidos desde el móvil y resúmenes de experimentos).
- **`docs/`** — **App del Pastor** (aplicación móvil PWA lista para abrir en navegador o publicar en **GitHub Pages** e instalar en Android como app).
- **`android-apk/`** — Proyecto nativo de Android (Gradle/WebView) que empaqueta la App del Pastor en un archivo **`.apk`** instalable.
- **`.github/workflows/build-and-deploy.yml`** — Flujo automático de GitHub Actions que al subir el proyecto a GitHub:
  1. Publica automáticamente la App del Pastor en **GitHub Pages** (`https://<tu-usuario>.github.io/<tu-repo>/`).
  2. Compila automáticamente el archivo **`AppPastor-CollarGPS.apk`** listo para descargar e instalar en Android.
- **`firmware_arduino/Collar_GPS_TSIM7000G.ino`** — Código de referencia en Arduino/TinyGSM para la placa real LilyGO T-SIM7000G.

---

## Cómo funciona la conexión por Internet (sin red local)

Tanto el `.exe` del PC como la App del Pastor en el móvil (APK o web en GitHub Pages) se comunican **a través de Internet** mediante **MQTT sobre WebSockets seguros (`wss://broker.emqx.io:8084/mqtt`)**, con servidor de respaldo `wss://test.mosquitto.org:8081/mqtt`.

- **No necesita estar en el mismo Wi-Fi** (el PC puede estar en casa o clase y el móvil en 4G/5G en cualquier lugar).
- **No necesita cuentas ni contraseñas para conectarse**: ambos lados se emparejan poniendo el mismo **Código de Canal** (por defecto `COLLAR-BIZKAIA-01`).

---

## Guía rápida de uso

### 1. Ejecutar el simulador del collar en el PC
Haz doble clic en **`CollarGPS_Simulador.exe`**.
- Verás el radar interactivo de la valla virtual (haz clic o arrastra para mover la oveja, o usa **Simular Fuga**).
- Comprueba arriba a la derecha que el indicador muestre **`● Conectado (EMQX)`** y anota el **Canal Internet** (por defecto `COLLAR-BIZKAIA-01`).
- Todos los eventos se van guardando en **`collar_gps_logs.txt`** (puedes abrirlo con el botón **Abrir collar_gps_logs.txt**).

### 2. Abrir la App del Pastor en el teléfono (2 opciones)

#### Opción A: Web en GitHub Pages + APK compilado automáticamente con GitHub
1. Crea un repositorio nuevo en tu cuenta de [GitHub](https://github.com/new) (por ejemplo, `collar-gps-pastor`).
2. Sube esta carpeta completa al repositorio (`git init`, `git add .`, `git commit -m "Collar GPS"`, `git push`).
3. En GitHub, entra en **Settings → Pages → Build and deployment → Source: GitHub Actions**.
4. En unos 2 minutos, en la pestaña **Actions**:
   - Tendrás tu **URL pública de GitHub Pages** para abrir directamente desde el móvil (y pulsar *«Añadir a pantalla de inicio / Instalar app»*).
   - En el trabajo **`Compilar AppPastor-CollarGPS.apk`**, en la sección **Artifacts**, podrás descargar **`AppPastor-CollarGPS.apk`** e instalarlo directamente en tu móvil Android.

#### Opción B: Probar ya mismo desde el navegador del PC
Abre directamente `docs/index.html` en Chrome/Edge (junto con `CollarGPS_Simulador.exe`) para comprobar la comunicación en vivo por Internet antes de subirlo a GitHub.
