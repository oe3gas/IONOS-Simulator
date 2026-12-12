# ADR 0001: Architektur und Definition von „Compatibility“

Status: angenommen (Schritt 1/2), 12.12.2026

## Entscheidung

1. **Sprache und Abhängigkeiten:** Python ≥ 3.11, DSP-Kern nur mit NumPy. SciPy wird
   nicht benötigt. Web, Audio und Dateien kommen in eigenen Paketen dazu (Schritte 4–6).
2. **Compatibility = Festkomma-Emulation des Teensy-Audiographen.** Die Spezifikation
   schlägt einen Float64-Kern mit Originalkoeffizienten vor und macht die Festkomma-Nachbildung
   optional. Weil das Referenzarchiv die Teensy Audio Library v1.3 enthält, bilden wir
   stattdessen direkt das int16-Verhalten nach: arm_fir_fast_q15, Q16-Mixer-Gains, Sättigung,
   Tabellen-Sinus, Park-Miller-Rauschen. Damit sind Pegel, Clipping und Quantisierung genau
   wie im Gerät, und es gibt keine zweite Implementierung, die abweichen könnte.
   Das Scientific-Profil (Schritt 3) wird ein eigener Float64-Kern.
3. **Graph-Ausführung wie im Teensy-Core:** Die Objekte werden in Anlage-Reihenfolge
   aktualisiert (AudioStream::update_all), transmit() füllt nur leere Eingangs-Slots. Die daraus
   entstehenden Blockverzögerungen sind Teil des Originalverhaltens und werden mit nachgebildet.
4. **Zeitbasis:** Ein Sample-Zähler ersetzt micros()/millis(). Doppler-Updates laufen mit festem
   Raster (156250/31250/15625/7812 µs) ohne Drift. Wirksam werden sie wie im Original an der
   nächsten Blockgrenze.
5. **Blockgrößen-Unabhängigkeit:** Intern wird immer mit 128er-Blöcken gerechnet. Der Aufrufer
   darf beliebig große Stücke liefern, das Ergebnis ist bitgleich. Das kostet konstant 128 Samples
   Zusatzlatenz.
6. **Seeds:** `seed=None` liefert die Original-Startwerte (random() ohne randomSeed(),
   NoiseWhite-Seed 1). Bei einer Ganzzahl werden zwei unabhängige 31-bit-Startwerte per
   `numpy.random.SeedSequence` abgeleitet.

## Folgen

* Kern-API: `CompatEngine(config)`, `process(x) -> (n,2)`, `reset(config)`,
  `apply_config(config, generation)`, `status()`.
* Rechenzeit: ca. 9-fache Echtzeit auf einem Cloud-Kern (WGN und MPD/4 Pfade). Für den Live-Betrieb
  reicht das; ein nativer Kern ist nur nach Profiling nötig.
