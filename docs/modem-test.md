# Modem test lab: `ionos modemtest`

`ionos modemtest` measures the ARQ throughput of HF data modems through the simulator, run after run,
for a grid of channels, SNR values and channel seeds. The results (one JSON line per run) are the input
for the comparison report (`ionos report`, see below). Supported: ARDOP and VARA HF, both over their
TCP host interfaces.

## What one run does

1. Both one-way channels get the run's channel (WGN, MPG, ...), SNR and seed. The B→A channel uses
   seed + `reverse_seed_offset` (default 1000), so the two directions fade independently. Both engines
   restart from their seed, so a run can be repeated exactly.
2. Both TNCs are reset (`ABORT`, `PURGEBUFFER`); B listens, A calls B (`ARQCALL TEST2 5`).
3. After `CONNECTED`, A sends the payload. Its size grows with the SNR (default 256 B at −10/−5 dB up
   to 64 KB at 30 dB), so that runs at high SNR are long enough to measure and runs at low SNR still end.
4. The run ends when B has received the whole payload, the link drops, or the run time limit is
   reached (`run_timeout_base_s + payload / run_timeout_min_rate_bps`, default 120 s + payload / 40 B/s).
   A then disconnects.
5. The session time runs from `ARQCALL` to `DISCONNECTED`. Bytes per minute = payload × 60 / session
   time for complete runs. Runs that fail to connect, lose the link or time out are recorded with their
   time and 0 B/min, so they count against the modem.

While a transfer runs (the calibration too), a status line shows the phase (connecting / transfer), a
progress bar (time against the connect limit, then bytes received against the payload), how often each
TNC has transmitted (PTT) and the RMS levels at the input and output of both simulator channels:

```
connecting [######--------------] 38/120 s 38 s | tx A 3x B 0x | A->B in  -14.2 out  -26.9 dBFS | B->A in   ---  out   ---  dBFS
```

On a terminal the line is redrawn in place; otherwise (log file) it is printed every 15 s. The Test lab
page shows the same line. "tx A 3x B 0x" with a level on A->B and none on B->A means that B does not
hear A: check the A->B audio route and the levels. A failed connect names the same counts in its result
message, and each result line has them as `ptt`.

`results.jsonl` gets one line per run (outcome, connect/transfer/session time, bytes delivered, SNR set
and measured per direction, peak levels used, modem version, UTC start time). Start the same command
again with the same `--out` directory to continue after an interruption (Ctrl+C) or a `--limit`.
If the directory holds results of a modem with the same name but another type or bandwidth (for example
fake TNC results named "ARDOP" from a trial on the Test lab page), the test stops with an error instead
of counting them as done; use a new directory.

## SNR reference: equal peak power

The default plan uses the Scientific profile with `snr_reference = "peak"`: the SNR refers to the power
of a sine with the modem's peak amplitude (A²/2), not to the modem's average power. Modems with a high
crest factor are not favoured; this is the "equal peak power" convention of common modem comparisons.
The SNR is set in the simulator bandwidth (default 3000 Hz, which is also the report's reference).

Before the first run, a short calibration transfer at the highest SNR measures the peak level of both
modems; the levels are stored in `calibration.json` and fixed for all runs. Keep the modem drive levels
unchanged during a test.

Leave headroom: the simulator adds noise and fading to the modem signal, so a modem that sends near full
scale clips at the simulator output, and the far modem then fails to decode (ardopcf reports "input
signal is probably clipping"). Set the modem TX level to a peak of about -12 dBFS. The calibration warns
above -6 dBFS or when the simulator output clipped; the status line shows `CLIP n` and every result line
has the clipped samples per direction as `clipped_samples`. After changing the level, start with a new
output directory (or delete `calibration.json`). The calibration also stops with an error if its
transfer at the highest SNR does not complete: then the set-up is broken (routing, dropouts, TNC) and
every run would fail too, so nothing is saved. To give the levels yourself, set `signal_peak_dbfs` in the plan
(`{"a_to_b": -6.0, "b_to_a": -6.0}`) or edit `calibration.json`.

## Set-up

Do not connect the modems to a radio during a test.

```
ARDOP A --TX--> cable 1 --> simulator A->B --> cable 2 --RX--> ARDOP B
ARDOP A <--RX-- cable 4 <-- simulator B->A <-- cable 3 <--TX-- ARDOP B
```

You need four virtual audio cables (for example VB-Audio Virtual Cable A+B and C+D on Windows,
PipeWire/PulseAudio null sinks on Linux, BlackHole on macOS), all at 44100 Hz, so that nothing is
resampled. Then:

1. Start two ARDOP TNCs with their host interfaces on different ports, e.g. A on 8515 (data 8516) and
   B on 8517 (data 8518), A with capture = cable 4 and playback = cable 1, B with capture = cable 2 and
   playback = cable 3. The command line differs between ardopc, ardopcf and ARDOP_Win; see their
   documentation. No other program (Winlink Express, Pat, ...) may be connected to these TNCs.
2. Start two simulator instances, one per direction, and in each web GUI choose the devices, routing
   "L" and press Start:
   ```bash
   ionos serve --port 8765        # A->B: input cable 1, output cable 2
   ionos serve --port 8766        # B->A: input cable 3, output cable 4
   ```
   The test unmutes the outputs and sets channel, SNR and seed through the local API.
   Alternatively the test process can run both channels itself (`"control": {"type": "local", ...}`,
   below); then no `ionos serve` is needed.
3. Write a plan and check it:
   ```bash
   ionos modemtest --init plan.json          # example plan with all fields
   ionos modemtest plan.json --dry-run       # lists the runs and a rough duration
   ionos modemtest plan.json --out results/  # runs (resumable)
   ionos modemtest plan.json --out results/ --limit 5   # a short trial first
   ```

The full default plan (4 channels × 9 SNR values × 6 seeds = 216 runs) takes many hours in real time.
Start with fewer seeds and channels.

### Audio dropouts

Lost audio makes a modem fail at any SNR, so the tool watches the simulator's dropout counters
(PortAudio xruns, input overflow, output underflow, drift corrections) and stores how much each rose
during a run as `audio_glitches` in the result line; the status line shows `DROP n` and the log warns
that the run is suspect. With `"control": {"type": "local"}` both directions run in one Python
process. In a VM, block size 256 with latency "low" lost up to half the samples; the defaults are
therefore `"block_size": 1024` and `"latency": "high"` (both can be set in `control`, latency also in
seconds). With `ionos serve`, choose block 1024 in the web GUI for the same reason.

### Linux: ALSA loopback instead of virtual cables

Modems that exist only for Linux (for example Signum or opennmsmodem) can run in a Linux VM on a
Windows PC, together with the simulator, so that the audio never leaves the VM. Four ALSA loopback cards
take the place of the four cables:

```bash
sudo modprobe snd-aloop enable=1,1,1,1 index=4,5,6,7 id=Kabel1,Kabel2,Kabel3,Kabel4 pcm_substreams=1,1,1,1
```

On each card, what is played to device 0 comes out of device 1 (`hw:4,0` -> `hw:4,1`). A loopback card
takes the rate and channel count of the program that opens it first, so give the modems fixed ALSA
devices in `~/.asoundrc` (modem TX mono, modem RX stereo, both 44100 Hz; the simulator reads mono and
writes stereo):

```
pcm.a_tx { type plug; slave { pcm "hw:4,0"; rate 44100; channels 1 } ttable.0.0 0.25 }
pcm.a_rx { type plug; slave { pcm "hw:7,1"; rate 44100; channels 2 } }
pcm.b_tx { type plug; slave { pcm "hw:6,0"; rate 44100; channels 1 } ttable.0.0 0.25 }
pcm.b_rx { type plug; slave { pcm "hw:5,1"; rate 44100; channels 2 } }
```

`ttable.0.0 0.25` takes the left channel of the modem at -12 dB; ardopcf sends near full scale otherwise.

To see what a modem actually receives, insert a file plugin in front of its RX device, e.g.
`pcm.b_rx_tap { type file; slave.pcm "b_rx"; file "/tmp/b_input.wav"; format "wav" }` and give the modem
`b_rx_tap`. The file has the modem's own format (ardopcf: mono, 12 kHz) and its WAV header is only
completed when the modem closes the device; read the raw data after the 44-byte header until then.

Modem A then uses `a_rx`/`a_tx`, modem B `b_rx`/`b_tx` (ardopcf: `ardopcf 8515 a_rx a_tx`), and the plan
uses `"control": {"type": "local", "devices": {"a_to_b": {"input": "hw:4,1", "output": "hw:5,0"},
"b_to_a": {"input": "hw:6,1", "output": "hw:7,0"}}}`. The modems' own rate (12 kHz for ARDOP) is
converted by ALSA on the modem side, as the Windows mixer does with virtual cables.

Some newer distributions build PortAudio with a PulseAudio host API that fails to initialise when no
PulseAudio server runs (`PulseAudio_Initialize: Can't connect to server`). An empty server that does not
open any sound card is enough:
`pulseaudio -n --daemonize=yes --exit-idle-time=-1 --load=module-native-protocol-unix`.

## Plan file

```json
{
  "title": "ARDOP 2000 Hz, equal peak power",
  "modems": [{"name": "ARDOP", "type": "ardop",
              "a": {"host": "127.0.0.1", "port": 8515}, "b": {"host": "127.0.0.1", "port": 8517},
              "call_a": "TEST1", "call_b": "TEST2", "arqbw": "2000MAX", "call_repeats": 5,
              "arq_timeout_s": 120}],
  "control": {"type": "http", "a_to_b": "http://127.0.0.1:8765", "b_to_a": "http://127.0.0.1:8766"},
  "channels": ["WGN", "MPG", "MPM", "MPP"],
  "snr_db": [30, 25, 20, 15, 10, 5, 0, -5, -10],
  "seeds": [1, 2, 3, 4, 5, 6],
  "paths": 2, "bandwidth_hz": 3000, "profile": "scientific", "snr_reference": "peak",
  "payload_bytes": {"-10": 256, "-5": 256, "0": 2048, "5": 4096, "10": 8192, "15": 16384,
                    "20": 32768, "25": 49152, "30": 65536},
  "connect_timeout_s": 120, "run_timeout_base_s": 120, "run_timeout_min_rate_bps": 40,
  "settle_s": 3, "reverse_seed_offset": 1000, "signal_peak_dbfs": null
}
```

* `data_port` per endpoint defaults to port + 1.
* VARA HF: `{"name": "VARA 2300", "type": "vara", "vara_bw": 2300, "a": {"port": 8300},
  "b": {"port": 8310}}` (bandwidth 500, 2300 or 2750 Hz). Start two VARA HF instances with different
  TCP ports in their settings, each on its own pair of virtual cables as above. VARA has no repeat count
  in its CONNECT command; set the number of connect attempts in VARA. Unregistered VARA versions are
  speed-limited: the version and registration messages VARA reports are stored with each run
  (`modem_version`, `modem_registration`), check them before comparing.
* To compare modems, list several modems in one plan (they run one after the other) or run separate
  plans and give all result directories to `ionos report`.
* `payload_bytes`: an SNR between two entries uses the lower entry.
* `control`:
  * `{"type": "http", "a_to_b": URL, "b_to_a": URL}`: two running `ionos serve` instances (route 0).
  * `{"type": "local", "devices": {"a_to_b": {"input": "CABLE-A Output", "output": "CABLE-B Input"},
    "b_to_a": {...}}, "rate": 44100}`: two channels inside the test process; device names as listed by
    `ionos devices`. `"allow_resample": true` is needed if the devices do not run at 44100 Hz.
    `"block_size"` (128, 256, 512, 1024; default 1024) and `"latency"` (`"low"`, `"high"` or seconds;
    default `"high"`) set the audio buffers; see "Audio dropouts".
  * `{"type": "fake"}` with a modem `{"type": "fake", "time_scale": 200}`: no audio and no modem
    software; a built-in fake TNC pair speaks the ARDOP host protocol with an invented throughput
    curve, faster than real time. For trying the tool and for the automated tests only; its numbers
    say nothing about ARDOP.

## Test lab page in the web GUI

`ionos serve` has a second page, **Test lab** (`http://127.0.0.1:8765/lab`), that does the same as the
two commands without a terminal:

* plan form: modem (ARDOP host:port of both stations, callsigns, ARQBW), channel control, channels,
  paths, SNR reference, SNR values, seeds, payload per SNR and time limits; "Check plan" shows the number
  of runs and a rough duration; the complete plan is also editable as JSON (several modems);
* start / stop (stops after the current run; starting again with the same name resumes), progress,
  remaining time and the run log;
* results while the test runs: bytes per minute versus SNR per channel as chart and table (B/min,
  ratios, runs done), and "Create PDF report" for the report below.

Results go to `~/ionos-lab/<name>/` (`ionos serve --lab-dir DIR` to change). The API under
`/api/v1/lab/` (`plan/default`, `plan/check`, `start`, `stop`, `status`, `runs`, `results`, `report`,
`report.pdf`) accepts only names of letters, digits, `.`, `_` and `-`, so it cannot write elsewhere.
With channel control "http" the server that shows the page can also be one of the two channel
instances (route 0); with "local" the lab opens its own two channels, so do not use the same devices
on the Live page at the same time.

## Report: `ionos report`

```bash
pip install -e ".[report]"        # matplotlib
ionos report results/ --out report/ --title "ARDOP 2000 Hz" \
    --label "ARDOP=ARDOP 2000MAX" --note "ARDOP drive level -6 dBFS peak"
ionos report ardop-results/ vara-results/ --out compare/      # several result directories
```

One page per channel (A4 landscape) in `report.pdf`, the same pages as PNG and all points in
`summary.csv`. Each page has:

* a plot of bytes per minute versus SNR in 3 kHz, one line per modem (up to four, each with its own
  colour, line style and marker), high SNR on the left;
* a table with B/min per SNR, the ratio of the first modem to each other modem, and "runs done"
  (complete transfers / runs);
* a footnote with the conditions: modem versions and channel seeds, profile, number of paths and the
  ITU-R F.1487 match (MPD and the 4-path variants are marked as IONOS-specific), simulator bandwidth,
  SNR reference (equal peak or average power), the B/min definition and the payload table.

Bytes per minute at a point = all bytes delivered / all session time of the runs at that point, so
failed runs count against the modem. If the same run (modem, channel, paths, SNR, seed) appears in
several result files, the later file wins, so a repeated run can replace an earlier one.

## VARA HF host interface (what the tool uses)

Command port (default 8300): `VERSION`, `MYCALL`, `BW500|BW2300|BW2750`, `COMPRESSION OFF`,
`LISTEN ON|OFF`, `CONNECT <mycall> <target>`, `DISCONNECT`, `ABORT`, each ending in CR; asynchronous
messages `CONNECTED <src> <dst> [<bw>]`, `DISCONNECTED`, `BUFFER <n>`, `PTT`, `BUSY`, `REGISTERED`,
`OK`, `WRONG`. Data port (command port + 1): a plain byte stream in both directions. Not yet tested
against a real VARA installation; please report differences.

## ARDOP host interface (what the tool uses)

Command port: ASCII commands ending in CR (`INITIALIZE`, `MYCALL`, `PROTOCOLMODE ARQ`, `ARQBW`,
`ARQTIMEOUT`, `LISTEN`, `ARQCALL`, `DISCONNECT`, `ABORT`, `PURGEBUFFER`, `VERSION`) and asynchronous
messages (`CONNECTED <call> <bw>`, `DISCONNECTED`, `BUFFER <n>`, `NEWSTATE`, `STATUS ...`). Data port:
host → TNC frames are a 2-byte big-endian length and the data; TNC → host frames are a 2-byte length,
a 3-character type (`ARQ`, `FEC`, `IDF`, `ERR`) and the data. The tool sends data in frames of at
most 4096 bytes: ardopcf reads host frames into an 8192-byte buffer and drops the data connection on a
larger one, after which the TNC must be restarted. Reference: the ARDOP TNC Host Mode Interface
Specification (Winlink) and the wl2k-go implementation. Tested with ardopcf on Linux (ALSA loopback).
