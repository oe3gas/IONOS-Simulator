# Web GUI and local API (`ionos serve`)

```bash
pip install -e ".[gui,audio]"     # FastAPI, Uvicorn, websockets; sounddevice for real devices
ionos serve                        # opens http://127.0.0.1:8765/ in the browser
ionos serve --no-browser --port 9000
```

The GUI is plain HTML/CSS/JavaScript served by the API itself: no Node.js, no build step and no CDN or
web fonts, so it works offline. (The specification suggested Svelte + Vite; a build-free page was
chosen so that the package installs with pip alone. The layout follows the agreed mockup.)

## Live page

* **Header:** status (stopped / running / error), profile, seed, configuration generation
  *requested / applied* (equal values mean the DSP runs exactly what the page shows), EN/DE, Start/Stop.
* **Audio input / output:** devices (plus a *simulated device* that needs no hardware), device rate,
  routing (L+R mixed like the original, L, R, or duplex with two engines), input and output level,
  gains, test tone, mute. The output starts muted.
* **Sample rate:** the core runs at 44100 Hz. Any other device rate shows the conversion chain and
  **blocks Start until resampling is approved** for the session; the approval is shown in the
  measurements and in the signal flow. The API refuses such a start with HTTP 409 unless
  `allow_resample` is set.
* **Channel:** profile, channel with plain-language description and tooltip, ITU-R F.1487 badge (MPG,
  MPM, MPP with 2 paths) or *IONOS* (MPD and 4-path variants), SNR slider and field, the SNR referred to
  3 kHz and to 2500 Hz, bandwidth, paths. In duplex mode tabs select route A or B.
* **Measurements:** SNR target / measured (also referred to 3 kHz), latency with breakdown (input buffer,
  DSP, resamplers, output buffer), clipping, xruns, DSP load, crest factor, drift corrections, resampling.
* **Signal flow:** the stages of the applied configuration with their real values (taps, delays,
  Doppler, update interval, S:N gains, noise source); bypassed stages are dashed with the reason.
* **Displays:** spectrum in/out (1024-point Hann at 44.1 kHz, dBFS with a full-scale sine at 0 dBFS),
  waterfall of the output, SNR and levels over the last 60 s. *Path coefficients* is planned.
* **Advanced:** flat fade, offset/FM (disabled with the reason in the Compatibility profile for
  channels other than WGN), seed, noise on/off, engine restart, block size, Scientific signal reference.

Invalid values are rejected by the server and the page shows why; nothing is half-applied.
The German translation covers labels and help texts; some dynamic texts are still English.

## API (`/api/v1`)

Interactive documentation: `http://127.0.0.1:8765/api/docs`.

| Method and path | Purpose |
|---|---|
| `GET /version`, `/options`, `/channels` | software version, value sets, channel catalogue with F.1487 relation |
| `GET /devices` | audio devices (and the simulated device); explains a missing PortAudio |
| `GET /rates?rate=48000` | resampling check for a device rate |
| `GET /config?route=0`, `PUT /config?route=0` | read / change the configuration (partial JSON, validated as a whole; 422 if invalid); `&fresh=true` restarts the engine from its seed (used by `ionos modemtest`) |
| `GET /flow?route=0` | signal-flow description of the configuration |
| `POST /start` | `{input_device, output_device, rate, block_size, routing, allow_resample, latency}`; 409 if running or resampling not approved, 503 for device errors |
| `POST /stop`, `/reset`, `/mute {muted}`, `/tone {hz}` | session control |
| `GET /status?spectrum=true` | snapshot: state, configs, telemetry, spectra |
| `WS /telemetry` | the same snapshot at 10 Hz while running (2 Hz when stopped) |

Example:

```bash
curl -X PUT http://127.0.0.1:8765/api/v1/config -H 'Content-Type: application/json' -d '{"channel":"MPP","snr_db":6}'
curl -X POST http://127.0.0.1:8765/api/v1/start -H 'Content-Type: application/json' -d '{"routing":"LR"}'
```

## Security

* The server binds to the loopback interface only; `ionos serve --host` accepts only `127.0.0.1`,
  `localhost` or `::1`. LAN access would need authentication and TLS, which are not implemented.
* Requests whose `Host` header is not a loopback name are refused (protects against DNS rebinding), and
  so are requests with an `Origin` of another site (protects against cross-site requests from other
  pages open in the same browser). The telemetry WebSocket applies the same checks.
* The API accepts no file paths and runs no commands. Telemetry is computed on request from copies, so a
  slow browser cannot slow down the audio path.

## Not yet in the GUI

Offline WAV page, test lab, presets, diagnostics and help pages from the specification follow in the
next steps; until then use `ionos render`, `ionos sweep` and the documentation.

## Test lab page

`/lab` runs modem test plans (ARDOP over its TCP host interface) and shows bytes per minute versus SNR
while they run, with a PDF report at the end. See `docs/modem-test.md`.
