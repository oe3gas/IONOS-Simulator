# ADR 0001: Architecture and definition of "Compatibility"

Status: accepted (steps 1/2), 2026-12-12

## Decision

1. **Language and dependencies:** Python ≥ 3.11, DSP core uses NumPy only (no SciPy). Web, audio and file
   handling come in separate packages (steps 4–6).
2. **Compatibility = fixed-point emulation of the Teensy audio graph.** The spec suggests a float64 core with
   the original coefficients and makes fixed-point emulation optional. Because the reference archive contains
   Teensy Audio Library v1.3, we emulate the int16 behavior directly instead: arm_fir_fast_q15, Q16 mixer
   gains, saturation, table sine, Park-Miller noise. Levels, clipping and quantization thus match the device,
   and there is no second implementation that could drift. The Scientific profile (step 3) is a separate
   float64 core.
3. **Graph execution as in the Teensy core:** objects are updated in construction order
   (AudioStream::update_all); transmit() only fills empty input slots. The resulting block delays are part
   of the original behavior and are reproduced.
4. **Time base:** a sample counter replaces micros()/millis(). Doppler updates run on a fixed grid
   (156250/31250/15625/7812 µs) without drift and, as in the original, take effect at the next block boundary.
5. **Block size independence:** internally always 128-sample blocks. Callers may pass chunks of any size; the
   result is bit-identical. Cost: a constant 128 samples of extra latency.
6. **Seeds:** `seed=None` gives the original seeds (random() without randomSeed(), NoiseWhite seed 1). For an
   integer, two independent 31-bit seeds are derived via `numpy.random.SeedSequence`.

## Consequences

* Core API: `CompatEngine(config)`, `process(x) -> (n,2)`, `reset(config)`, `apply_config(config, generation)`,
  `status()`.
* Run time: about 9× real time on one cloud core (WGN and MPD/4 paths). Sufficient for live operation; a native
  core is only needed after profiling.
