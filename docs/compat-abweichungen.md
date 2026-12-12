# Compatibility-Profil: Quellen, Messergebnisse, Abweichungen

## Geklärte Punkte (Spezifikation Abschnitt 10 „offen“)

| Punkt | Ergebnis | Quelle |
|---|---|---|
| Samplerate / Blockgröße | 44100,0 Hz, 128 Samples | cores/teensy4/AudioStream.h (Tag 1.62) |
| Q15-FIR-Reihenfolge | CMSIS kehrt um: wirksam ist h[j] = c[N-1-j]. Beim Hilbert ergibt das genau die Iowa-Hills-Reihenfolge. | filter_fir.*, F 1884–1888 |
| FIR-Arithmetik | 32-bit-Akkumulator (läuft über), >>15, Sättigung auf int16 | arm_fir_fast_q15 |
| Hilbert | Q eilt I um +90,0° vor; Pegel Q/I 0 dB ±0,2 dB von 500 bis 3000 Hz, −0,8 dB bei 300 Hz | Test `test_iq_quadrature` |
| Delay-Rundung | n = (ms·44,1)+0,5 abgeschnitten: I 59, 0,25 ms → 11, 0,5 ms → 22 | effect_delay.h |
| NoiseWhite | Park-Miller-LCG (16807), Seed 1, Ausgabe (level·int16(lo))>>16: **gleichverteilt** | synth_whitenoise.* |
| FM-Kennlinie | linear: f = f0·(1+mod/32768); Hub = 100·L Hz | synth_sine.cpp, F 1181 |
| Mixer | Gain → int(gain·65536) (float32), ssat16 je Eingang, qadd16 | mixer.* |
| RNG Doppler | avr-libc random(), Startwert 0 → 123459876 | cores/teensy4/WMath.cpp |
| Offset-Vorzeichen | +100 Hz: 1500 → 1600 Hz | Test `test_offset_sign_and_value` |

## Messergebnisse aus der Emulation

* **Gesamtlatenz WGN: 630 Samples (14,3 ms).** Das sind 3 Blöcke Graph-Latenz (Eingangs-LP,
  delayI, i2s-Ausgang) plus 1 Block Puffer, dazu LP-Gruppenlaufzeit 59,5 und I-Delay 59.
* **Offset-Zweig** (Up/Downmix ×2,0819) und direkter Zweig (×0,5) haben bei 1500 Hz denselben
  Pegel (< 0,5 dB Unterschied).
* **Mittlere Kanalleistung Multipath vs. WGN:** Σ E|c_k|² = 0,906 (2 Pfade) bzw. 0,935 (4 Pfade),
  WGN 0,8498² = 0,722. Mehrwege-Kanäle liegen damit **ca. +1,0 dB (2 Pfade) bzw. +1,1 dB (4 Pfade)**
  über WGN, bei gleicher Rauschleistung. Das Original-SNR ist in MP-Modi also etwas besser als
  eingestellt (gilt nur, wenn die Emulation stimmt; Hardwaremessung steht aus).

## Bewusste Vereinfachungen (dokumentiert, nicht still)

1. **S:N-Update an jeder Blockgrenze.** Das Original prüft in loop() bei jedem Durchlauf
   `elapsed > random(2000,5000)` µs, wirksam wird der Gain erst mit dem nächsten Block (2,9 ms).
   Ohne Flat Fade sind die Gains konstant, das Ergebnis ist also identisch. Mit Flat Fade kann das
   Original einzelne Blöcke länger auf dem alten Gain halten.
2. **Zufallsfolge der Doppler-Werte.** Im Gerät verbraucht dieselbe random()-Folge auch der
   S:N-Timer, und zwar in jedem loop()-Durchlauf. Die genaue Folge hängt also von der
   Schleifengeschwindigkeit ab und ist nicht reproduzierbar. Die Emulation nutzt einen eigenen
   random()-Strom nur für Doppler: gleiche Verteilung, andere Realisierung.
3. **Gauß-FIR in float32 mit np.dot.** Die Summationsreihenfolge weicht von der C-Schleife ab;
   die Unterschiede liegen in der letzten float32-Stelle.
4. **Fade-Zeitnullpunkt = Engine-Start** (Original: millis() seit dem Einschalten).
5. **Startzustand.** `startup="warm"` füllt die Gauß-FIRs vorab mit 128 Updates.
   `startup="original"` beginnt kalt wie nach dem Booten (MPG: ca. 20 s Einschwingen).
6. **Nicht emuliert:** Analysatoren (Peak/RMS/FFT) als Graph-Objekte, Testmodi TEST3K/TEST6K,
   Busy-Detector, EEPROM, Display. Testton und TEST-Modi kommen mit dem Legacy-Adapter (Schritt 7).
7. **Befehlsreihenfolge-Effekte.** Im Original schaltet z. B. der OFFSET-Befehl die FM-Modulation
   ab (`sine_VLF.amplitude(0)`), bis FM RATE erneut gesetzt wird. Die Engine wendet stattdessen
   immer den vollständigen Konfigurationszustand an. Der Legacy-Adapter muss diesen Effekt später
   bei Bedarf nachbilden.
8. **Eingangspegel.** Standard ist Stufe 1 (×1) statt Original {4,4,7,7} (×10 am Eingang). Der
   Originalwert setzt Hardwarepegel um 100 mV p-p voraus. Die Stufen selbst sind unverändert.

## Noch offen

* Hardwarevergleich (Frequenzgang, Latenz, SNR, Doppler-PSD) mit einem echten IONOS 2.06.
* Sättigungsverhalten des SGTL5000-Codecs (Ein-/Ausgangspegel) gehört nicht zur DSP-Emulation.
