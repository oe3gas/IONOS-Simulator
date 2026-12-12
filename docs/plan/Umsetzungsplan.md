# IONOS Software-Simulator – Umsetzungsplan (7 Schritte)

Grundlage: `IONOS_Software_Implementierungsspezifikation.md` (Spez.) und `HFSimulator-master.zip`, Firmware `src/HFSim_BFD_2_06/HFSim_BFD_2_06.ino` (F, 2793 Zeilen) samt mitgelieferter Teensy-Audio-Bibliothek `src/libraries/Audio` (v1.3).
Stand: 12.12.2026. Nur Plan, noch keine Implementierung.

## Schritte

### 1. Fundament und Teensy-Bausteine nachbauen
**Ziel:** Projektgerüst (Python, `pyproject.toml`, pytest), `dsp/constants.json`, Lizenzhinweise (MIT, ARSFI), kurze Architektur-Entscheidung (ADR). Dazu kleine, einzeln getestete Nachbauten der Teensy-Bausteine, auf denen der Kompatibilitätsmodus aufsetzt.
**Referenz:** Spez. Anhang A (Konstanten, gegen F geprüft: alle 5 Arrays identisch). Audio-Bibliothek: `filter_fir.*` (arm_fir_fast_q15, Q15), `mixer.h` (Gain als Q16, Klemmung), `effect_delay.h` (Rundung `ms*Fs/1000+0.5`), `synth_sine.cpp` (Phasenakkumulator, lineare FM), `synth_whitenoise.cpp` (Park-Miller-LCG 16807), `analyze_fft1024`, `analyze_rms/peak`. Blockgröße 128 Samples.

### 2. Offline-DSP-Kern „IONOS Compatibility“
**Ziel:** Kompletter Signalfluss als `ChannelEngine`, blockweise mit erhaltenem Zustand: Eingangsmischer, LP-FIR, I-Delay (59 Samples) / Q-Hilbert, Delay-Taps, Pfadgewichtung, WGN-Pfad (.5·.8498), Rauschen, SNR-Gains, Flat Fade (2.06-Logik nach PR-7), Offset/FM über 7700-Hz-Up/Downmix. Koeffizienten-Updates samplegenau statt `micros()`.
**Referenz:** F 184–235 (AudioConnections), 849–978 (Bandbreite, Tap-Delays, ApplyChannelMode), 590–770 (fir_float, QuadGauss12/34FIR128, Polarmethode), 440–524 (AdjustS_N, Fade), 1160–1205 (Offset/FM), 1843–1905 (Setup, Hilbert-Umkehr ×33702), 2552–2589 (Update-Timer).
**Tests:** FIR-Impulsantwort, 1500-Hz-I/Q, Delay ±1 Sample, Doppler-FIR ±0,1 dB, SNR-Gainformel exakt, Blockgrößen-Unabhängigkeit.

### 3. Profil „Scientific Watterson“
**Ziel:** Echte Normalverteilung, Pfadleistung normiert (Σp=1), kalibrierte SNR über P_ref, Fractional Delay, analytischer Frequenzversatz, unabhängige Seeds aus Masterseed.
**Referenz:** Spez. 3.2–3.4; Algorithmen aus `doc/Reference Documentation` (ITU-R F.520/F.1487, Watterson/Furman, PathSim-Doku) nur als Hintergrund.
**Tests:** SNR ±0,5 dB, Rayleigh-Amplituden-CDF, Doppler-PSD, Pfadunabhängigkeit.

### 4. Offline-Werkzeug (erster nutzbarer Meilenstein)
**Ziel:** CLI `ionos render` (WAV rein/raus, PCM16/24/float) und `ionos sweep`; Ergebnis-JSON mit Config, Seed, Version, Input-Hash, SNR-Ist, Clipping. Damit lassen sich Modems schon mit Dateien testen.
**Referenz:** Spez. 4, 8.

### 5. Live-Audio
**Ziel:** Geräteliste, Ein-/Ausgang getrennt, Ringbuffer + DSP-Worker (Callback ohne Locks/Logs), zustandsbehafteter Resampler (48 kHz ↔ 44,1 kHz), XRun/Latenz-Zähler, Duplex mit zwei Engines. Tests mit virtuellen Kabeln auf Windows/Linux/macOS.
**Referenz:** Spez. 4–5; PR-8 (blockierende Ausgabe als Warnbeispiel).

### 6. Lokale API und WebGUI
**Ziel:** FastAPI (REST + Telemetrie-WebSocket, angewandte Konfigurationsgeneration), Svelte-Oberfläche mit 4-Schritte-Start, Spektrum, Presets, Offline-Seite, Diagnose; nur Loopback.
**Referenz:** Spez. 6–7; FFT-Darstellung F `PlotSpectrum` (1024 Punkte, Hann).

### 7. Legacy-Adapter, Busy-Detector, Testlabor, Release
**Ziel:** TCP-Zeilenadapter mit Original-Befehlssyntax (STATUS/LEVEL/HELP, ACK, TEST3K/TEST6K), Busy-Detector, Testlabor (Sweeps mit Streuung), PyInstaller-Pakete je OS, Doku und Testreport.
**Referenz:** F 1030–1255, 1257–1380, 1569–1640, 2610 ff., 2693–2793 (Parser, Busy, PrintHelp); `tests/*.py` im Archiv (39 Quelltext-Tests) als Verhaltensreferenz; Release Notes PR-4/5/7/8 und die Nachträge (BUSY-ACK-Fix, `TEST3K:<300..3300>`, `TEST6K:<300..6300>`).

## Lücken und Widersprüche Spezifikation ↔ Code

1. **Viele „offene Punkte“ der Spez. sind im Archiv schon beantwortet**, weil die Teensy-Audio-Bibliothek v1.3 mitgeliefert ist:
   - NoiseWhite ist **gleichverteilt** (Park-Miller-LCG, Startwert `1 + instance_count`), nicht gaußförmig; erst der LP-Filter macht es annähernd normalverteilt.
   - Delay-Rundung: `round(ms · Fs/1000)` → I-Delay 59 Samples, 0,25 ms → 11, 0,5 ms → 22.
   - FM ist linear: `ph += inc·(1 + mod)`; Modulationsamplitude `L·0,012987` × 7700 Hz ergibt Hub = 100·L Hz (1…200 Hz).
   - Mixer-Gains werden als Q16 abgeschnitten und auf ±32767 begrenzt; die Ausgänge sättigen auf int16.
   Nicht im Archiv ist nur der Teensy-Core (`AudioStream.h`: genaue Samplerate, 128 Samples/Block). Laut Release Notes wurde mit Teensy-Core 1.62.0 gebaut.
2. **Original-RNG ist deterministisch:** In F gibt es kein `randomSeed()`, also startet jedes Gerät nach dem Einschalten mit derselben Fading-Folge. Zusätzlich holt der SNR-Timer `random(2000,5000)` aus demselben Generator. Bitgenaue Nachbildung der Fading-Folge hängt damit am Timing im Hauptprogramm und ist realistisch nicht erreichbar. Empfehlung: Verteilung nachbilden, nicht die Sequenz.
3. **Fade-Zeitbasis:** `Fade()` nutzt `millis()` seit dem Einschalten, die Phase hängt also von der Laufzeit ab. Die Spez. lässt den Zeitnullpunkt offen; die Software sollte ihn festlegen (z. B. ab Start).
4. **Commit-Hash in der Spez.** (`7af739e8…f034`) hat 37 statt 40 Hex-Zeichen, und das ZIP enthält kein `.git`. Die Quellversion lässt sich so nicht prüfen. Besser: REV 2.06 / Build `e1eb36e` aus den Release Notes plus SHA-256 des ZIP festhalten.
5. **Archiv ist neuer als Teile der Spez.:** TEST3K/TEST6K sind seriell erreichbar, BUSY-ACK ist korrigiert, und es gibt eine Testsuite (`tests/`). Die Spez. erwähnt das nicht.
6. **Kleinigkeiten:** Der Hilbert-FIR (sauber antisymmetrisch) dämpft unter 300 Hz deutlich (ca. −8 dB bei 100 Hz). Das ist kein Fehler, sollte aber im Frequenzgangtest stehen. Im Multipath-Modus setzt jedes Doppler-Update den direkten Zweig (0,5) und schaltet Offset/FM damit stillschweigend ab; das passt zur Spez. („Offset/FM nur WGN“), sollte in der GUI aber sichtbar sein.

Konstanten-Check: Alle Arrays aus Anhang A (Doppler 128, HP 7500, LP 3k/6k je 120, Hilbert 120) stimmen exakt mit F überein, ebenso I-Delay, 4,28 dB, 0,6452, 7700 Hz und die Update-Intervalle.
