# MechKeys privacy audit

**Audit date:** 2026-11-24  
**Baseline commit:** `8848c3b9acc954c93aea8a0a484388d06bf4706e`  
**Public-history note:** The baseline commit belongs to the pre-public
development history, which is retained in a private archive. The public
repository starts at MechKeys 1.7.1.  
**Scope:** keyboard, mouse, microphone-activity and foreground-application
information across input backends, logging, tracing, diagnostics, config,
control files, temporary files and crash handling.

## Conclusion

MechKeys does not transmit input data off the device. It has no analytics,
telemetry, accounts or background network code. The audit found one real
privacy defect: **debug logs and opt-in trace files recorded physical key names,
which is enough to reconstruct typed text.** That defect is fixed. Current logs
and traces record sound categories or opaque event numbers only. Legacy log
lines and trace files are scrubbed or removed at startup, and diagnostic exports
sanitise any remaining legacy key-name lines.

Residual privacy exposure is limited to user-chosen configuration and
feature-visible metadata: pack/profile names, per-app mute process names, output
device names and input-device paths. These are documented and the user is told
to review a diagnostic bundle before sharing it. They are not keystrokes.

## Data-flow trace

| Source | What is read | Where it goes | Persisted? |
|---|---|---|---|
| Windows Raw Input worker | Device path, W3C key name, down/up/repeat | Pipe to tray process → classifier → audio | No. Device path may appear in `--list-inputs` output and doctor text; key name is not logged. |
| Windows pynput fallback | Key object, virtual-key code, character | Classifier → audio; key-up bookkeeping in memory | No. Character is discarded after classification. |
| Linux evdev | Key code, device path | Classifier → audio; key-up bookkeeping in memory | No. Device path is logged once at startup and in doctor output; key code is not logged. |
| Mouse (pynput/evdev) | Button/wheel event only | Audio; log line with mouse category | No coordinates, window or timing history. Off by default. |
| Microphone activity (Core Audio / PulseAudio / ALSA) | Boolean "capture endpoint/session active" | Runtime mute only | No. Linux parses application names internally but does not log or save them; only the boolean result is used. No audio samples are read. |
| Foreground application (opt-in per-app mute) | Executable base name only | Compare with user's list; tray/status message | User-provided list is in `config.json`; the currently active name is in memory, logged on state change, and shown in status. Window titles and document names are never read. |
| Latency tracing (opt-in) | Hop timestamps and opaque event IDs | Local trace file + summary log line | Yes, local only. No key names. Not included in diagnostics. |
| Diagnostics export | Config, system info, doctor text, pack metadata, log tail | User-selected ZIP | Yes, local only. Redacted and sanitised. No audio/trace. |
| CLI control channel | Action + JSON payload | Local command files under the per-user state directory | Yes, ephemeral. Owner-only permissions where supported; 120 s TTL. |

## Logging

Before this remediation, debug mode wrote:

```text
DEBUG mechkeys.app: Key sound: regular (KeyA)
DEBUG mechkeys.app: Key-up sound: space (Space)
INFO  mechkeys.tracing: TRACE key=KeyA total=12.3ms ...
```

A sequence of those lines reconstructs text. Current code writes:

```text
DEBUG mechkeys.app: Key sound: regular
DEBUG mechkeys.app: Key-up sound: space
INFO  mechkeys.tracing: TRACE event=e42 total=12.3ms ...
```

The physical key name is still used transiently to choose the sample and to
match key-up events, but it is never formatted into a log record. The trace
event ID is an incrementing opaque token; it reveals event count and timing, not
which key was pressed.

### Legacy data

`mechkeys/privacy.py` implements a targeted sanitiser for the two formats old
builds emitted:

- `Key sound: <category> (<key>)` / `Key-up sound: ...`
- `TRACE key=<key> total=...`
- raw trace rows `<millis>\t<point>\t<key>\t<duration>`

At startup, `setup_logging()` scrubs the active log and its three rotated
siblings in place, then deletes only stale legacy-format `mechkeys-trace-*.log`
files in the state log directory. Current-format traces, including earlier
sessions the user chose to keep, are left alone. Scrubbing is best-effort: a
locked or read-only log does not block startup. Diagnostic export applies the
same sanitiser to the log tail again, so a legacy line is not exported even if
in-place scrubbing was impossible.

## Diagnostic bundles

`--export-diagnostics` and the About window produce one ZIP containing
`README.txt`, `manifest.json`, `system.txt`, `config.json`, `doctor.txt`,
`packs.txt` and `log.txt`.

Guarantees:

- No audio files and no trace files.
- No typed characters and no physical key names in `log.txt`.
- Home directory paths and the OS username are redacted.
- The archive is written with owner-only permissions where the OS supports it.
- The temporary file is removed if writing fails.

Not redacted (documented in the bundle's README): device names, per-app mute
process names, pack names, profile names, input-device paths and the local
username if it appears in a context the redactor cannot identify. Users are
told to review the bundle before sharing it. This is a deliberate usability
trade-off; none of it is keystroke content.

## Control interface and status output

The CLI control channel is a directory of JSON files under the per-user state
directory. It does not open a network port. Hardening added in this pass:

- commands and results are capped at 1 MiB;
- command IDs are validated and cannot choose an outbox path;
- inbox symlinks are ignored;
- temporary files are created with unpredictable names and owner-only
  permissions;
- action names are length-limited.

`--status` can show the foreground process name while per-app auto-mute is
active. That is the feature's visible state and is only available to the same
user. It does not include window titles.

## Crash and error handling

Uncaught exceptions are logged through `sys.excepthook` and
`threading.excepthook`. Python tracebacks contain source lines, file paths and
exception messages, not local variable values, so key names held in local
variables are not serialized. Audio and pack errors are messages about devices,
files or sample categories. The privacy sanitiser also runs over rotated logs,
so a future accidental key-name format can be added to the patterns without
touching the exporters.

## Regression tests

`tests/test_privacy.py` contains:

- `test_legacy_key_sound_lines_lose_the_key` — both legacy log formats.
- `test_scrub_rewrites_active_and_rotated_logs` — in-place scrub.
- `test_legacy_trace_files_are_removed` — old trace deletion.
- `test_debug_logs_do_not_record_a_typed_word` — a six-key dummy sequence
  ("secret") through the real `_on_sound`/`_on_key_up` methods; asserts no key
  names or characters appear.
- `test_classified_pynput_characters_do_not_reach_debug_logs` — the same
  guarantee through `classify_key` and `w3c_key_name`.
- `test_exported_log_is_sanitized` — end-to-end ZIP export.

`tests/test_tracing.py` asserts the trace contains the opaque token but not
`KeyA` or the word `key`.

## Manual checks still required

- Verify on Windows that the Raw Input worker path (not just the pynput
  fallback) produces identical log output with a real keyboard.
- Verify on Linux with evdev and a real keyboard.
- Inspect a diagnostic ZIP produced on a machine that has old logs from a
  pre-fix build.
- Confirm microphone auto-mute with a real conferencing application; the
  detector intentionally fails safe (keeps playing) when it cannot tell.

These remain manual verification items for release testing.
