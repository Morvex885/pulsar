<a name="pulsar"></a>

![pulsar](docs/assets/pulsar.svg)

<h1 align="center">Yandex Station for Home Assistant</h1>

<p align="center"><a href="README.md">Русский</a> · <a href="README.en.md">English</a></p>

<p align="center">Say «Алиса» and Assist answers. No Yandex cloud required.</p>

<p align="center">
  <a href="https://github.com/Morvex885/pulsar/releases/latest">Download</a> ·
  <a href="#installation">Installation</a> ·
  <a href="#model-specific-notes">Models</a> ·
  <a href="#pulsar-integration">Pulsar integration</a> ·
  <a href="#updating-and-rolling-back">Updates &amp; rollback</a>
</p>

<div align="center">
<table>
  <tr>
    <td width="33%" valign="top" align="center">
      <img src="docs/assets/voice.svg" width="44" alt=""><br>
      <a href="#local-voice-commands"><strong>Voice</strong></a><br>
      Built-in wake words and local commands
    </td>
    <td width="33%" valign="top" align="center">
      <img src="docs/assets/music.svg" width="44" alt=""><br>
      <a href="#music-assistant"><strong>Music</strong></a><br>
      Sendspin, FLAC and Bluetooth from your phone
    </td>
    <td width="33%" valign="top" align="center">
      <img src="docs/assets/home.svg" width="44" alt=""><br>
      <a href="#what-appears-in-home-assistant"><strong>Smart home</strong></a><br>
      Lighting, clocks, sensors and Zigbee on Midi
    </td>
  </tr>
</table>
</div>

## Requirements

- **A Station with root access over adb** (network or USB). The installer does not root the device.
  The maintainer tested **Midi** and **Lite 2** (`plum`). For Station 2, Lite, Lite 2 (`prune`)
  and Mini (1, 2, 3 and 3 Pro), check the [model table](#model-specific-notes).
- **A computer** on the same network running Windows, macOS or Linux. The installer downloads `adb`
  if needed, except on Linux ARM64 where you must install it first (`sudo apt install adb`).
- **[Home Assistant](https://www.home-assistant.io/) 2025.x or later** with ESPHome and a configured Assist pipeline. Choose speech-to-text
  (STT) and text-to-speech (TTS) engines for the pipeline language.

> [!IMPORTANT]
> pulsar replaces the stock Yandex services on the speaker. This project is not affiliated with Yandex.
> Install at your own risk and only on a trusted network: the API is unencrypted until a key is set on the speaker.
> [Limitations and risks](#limitations-and-risks) · [Restore stock services](#managing-the-speaker)

## Installation

| Windows | macOS | Linux |
|:---|:---|:---|
| [x64 · ZIP](https://github.com/Morvex885/pulsar/releases/latest/download/pulsar-windows-amd64.zip) | [Apple Silicon](https://github.com/Morvex885/pulsar/releases/latest/download/pulsar-macos-arm64.tar.gz) · [Intel](https://github.com/Morvex885/pulsar/releases/latest/download/pulsar-macos-amd64.tar.gz) | [x86-64](https://github.com/Morvex885/pulsar/releases/latest/download/pulsar-linux-amd64.tar.gz) · [ARM64](https://github.com/Morvex885/pulsar/releases/latest/download/pulsar-linux-arm64.tar.gz) |

1. **Extract the archive** for your computer. Run `pulsar-install.exe` on Windows or
   `./pulsar-install` from the `pulsar` directory on macOS and Linux. Add `--lang en` for English.
2. **Select the speaker** by number and wait for the startup checks. If discovery fails,
   pass its IP address at launch, for example `./pulsar-install 192.168.1.50`.
3. **Add the speaker immediately** in Home Assistant → **Settings → Devices & services → ESPHome**.
   If discovery fails, enter the speaker IP and port `6053`. Choose the Assist pipeline and wake word
   in the device settings. Run `/data/pulsar/ctl.sh api-key` on the speaker. If HA did not set a key,
   [set one manually](#api-encryption).

**Try it:** with «Алиса» selected, say “Алиса, what time is it?” in the language of your pipeline.
If the ring flashes red, check the HA connection and the selected assistant.

ESPHome is enough for basic Assist commands. [Set up the Pulsar integration](#pulsar-integration)
to configure Alisa’s Russian voice, control Music Assistant, and ask about the weather and
exchange rates. You can also record voice profiles on compatible speakers. Add the integration
once for all speakers in your home. It requires Home Assistant 2026.12.2 or later.

<details>
<summary>Terminal commands and Windows/macOS notes</summary>

Linux and macOS (substitute your archive name):

```sh
curl -fLO https://github.com/Morvex885/pulsar/releases/latest/download/pulsar-linux-amd64.tar.gz
tar -xzf pulsar-linux-amd64.tar.gz && cd pulsar
./pulsar-install                 # discover speakers and choose where to install
./pulsar-install 192.168.1.50    # or specify the address directly
./pulsar-install --list          # only list discovered devices
```

Windows (PowerShell or Command Prompt):

```bat
curl.exe -fLO https://github.com/Morvex885/pulsar/releases/latest/download/pulsar-windows-amd64.zip
tar -xf pulsar-windows-amd64.zip
cd pulsar
.\pulsar-install.exe
```

You can also extract the archive in File Explorer and double-click `pulsar-install.exe`; see [Windows and macOS](#windows-and-macos).

### Windows and macOS

- **Windows.** `pulsar-install.exe` is a console program. If started by double-clicking, it waits for Enter before closing so you can read the output. A browser download extracted with File Explorer may trigger SmartScreen: “Windows protected your PC” → “More info” → “Run anyway”. The archive downloaded with `curl.exe` and extracted with `tar` as shown under [Installation](#installation) does not get that mark. If `adb` is already in `PATH` (for example, from Android Studio), it is used. USB setup is not covered; use adb over the network.
- **macOS.** Download with `curl` as shown under [Installation](#installation). For an archive already downloaded in a browser, run `xattr -dr com.apple.quarantine pulsar`. If discovery finds nothing or adb says “No route to host”, allow your terminal to access the local network: **System Settings → Privacy & Security → Local Network**. Building the daemon on macOS is not supported; use the archive.

</details>

<details>
<summary>Discovery, multiple speakers and installer language</summary>

With no address, the installer discovers Stations over mDNS (both stock and already running pulsar). It connects via adb, identifies the models, and shows a list. Supported speakers with root access are numbered. Other devices (unsupported models or no adb root) are listed with the reason they were skipped.

Enter numbers separated by spaces, or choose all with `a`, `all`, «все», or «всё». An empty Enter cancels selection. When asked to roll back, Enter, `y`/`yes`, or `д`/`да` accept; `n`/`no` or `н`/`нет` decline. Case does not matter. An unrecognized answer prompts again. If input closes without an answer, the installer does not roll back.

If discovery misses a speaker, `--scan` looks for an open adb port (5555) across the entire /24 subnet. Other Android devices may then show an “Allow debugging?” prompt; you can dismiss it.

ESPHome device names: `yandex-midi-xxxxxx`, `yandex-station2-xxxxxx`, `yandex-lite-xxxxxx`, `yandex-lite2-xxxxxx`, `yandex-mini2-xxxxxx`, `yandex-mini3-xxxxxx`, `yandex-mini3pro-xxxxxx`, or `yandex-mini-xxxxxx`.

The installer defaults to Russian. For English help, run `pulsar-install --lang en --help` (on Linux and macOS, use `./pulsar-install --lang en --help` from the extracted directory). `--lang en` (or `--lang=en`) can go anywhere on the command line and takes precedence over the `PULSAR_LANG` environment variable. Supported codes are `ru` and `en`; case and region suffixes (`en-GB`, `ru_RU`) do not matter. Unsupported environment values are ignored, and the OS language is not used. This setting does not change the speaker's language.

The installer uses `adb`. If it is not in `PATH`, on first run the installer downloads Android SDK Platform-Tools from dl.google.com (Google's terms apply) into a `platform-tools` directory beside the installer. Google does not build Platform-Tools for Linux ARM64: install `adb` yourself (`sudo apt install adb`).

</details>

<details>
<summary>What the installer changes and how to enable SSH</summary>

The archive contains builds for all supported models, dropbear, and the helper scripts.

When run from a repository checkout, the installer builds the program first. You will need the build tools; see [docs/development.md, “Build”](https://github.com/Morvex885/pulsar/blob/main/docs/development.md#сборка) (in Russian). It then does the following for each selected speaker:

1. Copies the daemon and helper scripts into `/data/pulsar`. If the binary changed, the old one is kept as `.prev`. If it is identical, the installer does not copy it or touch `.prev`.
2. Writes the startup script `/etc/init.d/S99zpulsar`. At boot the system runs it after the Yandex script; it starts `/data/pulsar/boot.sh` and dropbear if installed. To write it, the installer briefly remounts the root filesystem read-write, then returns it to read-only immediately. If the file is current, it does not remount. If the root filesystem is protected (dm-verity, device-mapper) or `/etc` is not on it, the installer skips the script, explains why, and notes that pulsar will not start automatically after reboot.
3. If an older version added startup lines to `/data/quasar/rootkeeper.sh`, removes exactly those lines (backup: `rootkeeper.sh.bak-<time>`). Nothing else in the file changes.
4. Stops the Yandex stack and starts the daemon, then checks the log twice to verify it started and stayed up. The checks usually happen after about 10 and 30 s. If startup is deferred and not yet logged, the installer reports an unknown result and does not roll back. If it confirms a failure, it offers to restore the previous binary.

Outside `/data`, the installer writes only `/etc/init.d/S99zpulsar`; it does not touch the rest of the system partition. Run it again to upgrade the installed version. `--yes` installs on every discovered eligible speaker without questions, and `--no-enable` leaves the Yandex stack running and does not start the daemon (step 4).

### SSH (optional)

```sh
./pulsar-install --ssh            # also install dropbear
```

Installs dropbear in `/data/dropbear` on port 22. **Root login with an empty password** (`-B`). Install only on a trusted network, or change the flags in `ssh/start.sh`.

</details>

## What appears in Home Assistant

The speaker appears in HA as a regular ESPHome device. **Assist satellite** handles voice requests,
timers and announcements. **Media player** controls playback and volume. Other controls depend on
the [model](#model-specific-notes).

<details>
<summary>Assist, microphones and conversation follow-up</summary>

| Entity | What it does |
|---|---|
| Assist satellite | Voice assistant: wake word selection, timers, announcements (`assist_satellite.announce`), and conversation follow-up |
| Sensor “Speaker” | The name from the last utterance or `unknown`. Use the integration, not a stored sensor value, for the current command |
| Switch “Microphones” | On means the speaker listens; off means it does not (muted in HA or with the button). Previously named “Mute microphones” with the opposite polarity. Turning it off sets the HA mute; turning it on clears it if the button mute is not active. If muted only in HA, press the mute button twice: the first press sets the button mute; the second clears both mutes. See [Mini](#mini) and [Lite](#lite) for those models |
| Number “Follow-up duration” | How long to wait for the next utterance when HA continues the conversation after a reply: 0–10 s, default 10; 0 disables follow-up listening |
| Number “Command start offset” | Keeps the beginning of a command spoken without pausing after the wake word («Алиса который час», “Alisa, what time is it?”). The request includes audio from the wake word detection point, adjusted by this offset in milliseconds: −100…200, default 0. If the transcript includes the tail of the wake word, increase it by 10–20; if the start of the command gets cut off, decrease it. Increasing it beyond the time the speaker takes to confirm the wake word (usually 150–250 ms) has no further effect: the request starts at confirmation. Persists across restarts. Replaces “Command right after wake word”; after updating, you can delete that switch if HA still shows it as unavailable |
| Number “Microphone gain” | Gain applied before sending speech to Home Assistant: 0–40 dB, default 0 (no gain; recognition uses the same channel as stock firmware). Increase if your recognizer has trouble with quiet speech; too much gain clips audio and worsens recognition. Does not affect wake word detection. Persists across restarts |
| Number “Assist response gain” | Volume of Assist replies relative to the speaker volume: −12 to +12 dB in 1 dB steps, default 0. Turning down the speaker also turns down the voice without changing the offset. Changes take effect during the current reply and persist across restarts. Peaks are softly limited when boosting. Does not affect cues, timers, announcements or music |
| Switch “Voice indication” | Show listening, processing, and replying on the ring (or panel) and clock. Errors and timer alarms are always indicated |
| Switch “Wake sound” | On by default. Plays a sound when listening begins after a wake word, action button, conversation follow-up, or HA announcement with `start_conversation`. An empty transcript or follow-up timeout plays the cancellation sound without interrupting an announcement, reply, timer alarm, or end sound already playing. This switch does not affect the sound for explicit cancellation. If both this and “Voice indication” are off, the speaker starts listening without a sound or visual indication |
| Select “Thinking sound” | While Assist prepares a reply, a quiet cue plays after 3 seconds and every 3 seconds thereafter. Choose Triplet, Knock, Bamboo, Radar, Pixel or Rise. Default: `Off`. Outside a conversation, changing the sound plays a single preview and lowers music volume briefly. The speaker skips both previews and scheduled cues when muted or while playing an announcement, timer alarm or end sound. `Off` stops the cue immediately; enabling it takes effect on the next request |
| Binary sensor “Hardware mic mute” | Hardware microphone lockout (absent on Mini and Lite). While the switch position is unknown, the microphones are blocked and the sensor is on; the saved HA mute setting is unchanged |
| Switch “Nearest station answers” | Let the nearest speaker answer (on by default); see [Multiple speakers](#multiple-speakers) |

“Follow-up duration” persists across restarts. Timing starts when HA begins listening for a follow-up. Once you start speaking, the wait ends and your utterance is not cut off. If no one speaks, the conversation ends without an error on the ring. The time limit applies when HA detects the start of speech; with a recognizer that detects the end itself (such as HA Cloud STT v2 from Labs), the setting only enables or disables follow-up. Setting it to 0 also closes an active follow-up window.

</details>

<details>
<summary>Playback, Bluetooth and automation events</summary>

| Entity | What it does |
|---|---|
| Media player | Media and TTS playback, volume, and mute (silences music, replies, announcements, and speaker sounds). On network interruption, the stream retries three times from the same point. Available in Music Assistant through the “Home Assistant” provider |
| Switch “Bluetooth speaker” | Allow incoming Bluetooth audio. New pairing opens for two minutes; see [Bluetooth speaker mode](#bluetooth-speaker-mode) |
| Action `bt` | `esphome.<device>_bt` (`action`): `on` / `off` work like “Bluetooth speaker”; `play`, `pause`, `stop`, `next`, `prev` send AVRCP commands to the connected phone |
| Event “Button” | For automations: `volume_up`, `volume_down`, `action`, `action_long` (not available on Mini) |
| Event “Voice command” | `like` and `dislike` without «Алиса» during Sendspin playback; available in automations and in the [Pulsar integration](#pulsar-integration) |

</details>

<details>
<summary>Clock, timers, text and numbers in Assist replies</summary>

| Entity | What it does |
|---|---|
| Switch “Clock display” | Front-panel clock |
| Switch “Clock colon blink” | Blink the colon while showing the time. On by default; when off, the colon stays lit |
| Switch “Clock auto brightness” | Adjust the clock using the light sensor: nearly dark in darkness and full brightness in light. When off, the clock uses “Clock brightness” regardless of ambient light |
| Switch “Clock spoken numbers” | Show numbers from the voice assistant's reply on the clock. Off by default. See the description after timers below |
| Number “Clock brightness” | Clock brightness. With auto brightness on, this is the maximum and the sensor lowers it in the dark; with auto brightness off, this is the fixed level |
| Text “Clock text” | Custom clock text (up to 64 characters): Latin letters, digits, and approximate Cyrillic; `:` lights the colon. Up to four characters are centered; longer text loops until cleared |
| Select “Clock face” | Clock faces (Smiley, Sad, OwO, >w<, and others) and Blink / All faces animations. Setting text replaces the face and vice versa |
| Number “Clock text speed” | Scrolling text speed in milliseconds per step (100–2000) |
| Select “Clock music” | Music visualization on the clock during playback: Off (default) / Levels. Each digit shows its own level (bottom, middle, or top segment) from two neighboring frequency bands, relative to their range over the last few seconds. This shows changes rather than the overall tone of a song. The time still appears periodically. “Clock text” and “Clock face” take priority. Uses the same source as “Music visualization” |
| Select “Clock format” | 24h (default) / 12h. In 12h mode, hours 1–12 have no leading zero, and noon and midnight both show `12:00`. No model shows AM/PM: there is no suitable indicator LED common to all panels |
| Actions `clock_show_text` / `clock_show_face` | `esphome.<device>_clock_show_text` (`text`, `seconds`) and `…_clock_show_face` (`face`, `seconds`): temporarily show text or a face over “Clock text” / “Clock face”. If `seconds` ≤ 0, scroll once or show for 5 s; maximum 3600. An empty value clears the display |

Timers: the clock counts down the running timer that will finish first. If all timers are paused, it shows the one with the least time remaining. The countdown takes priority over `clock_show_*`, “Clock text”, and “Clock face”; short animations (pause, track changes) briefly take priority over the countdown. If HA stops advancing the conversation (30 s of listening or 120 s of processing without events), the speaker ends it and shows an error on the ring.

Clock priority: pairing code > volume from button presses > timer alarm > numbers from a reply > voice assistant > update installation (display goes dark) > play, pause, or track change animations > timer > `clock_show_*` > “Clock text” / “Clock face” > “Clock music” > time.

Numbers from the assistant's reply appear only when “Clock spoken numbers” is on (off by default). Two-digit numbers alternate: first on the left, second on the right, third on the left, and so on. Each stays visible for at least 3 s; longer numbers finish scrolling. Numbers appear in order once the reply starts playing; if the text arrives late, display still starts with the first number. The display is not precisely synchronized with speech. After the reply ends, the remaining numbers continue to display, even if follow-up ends with no new utterance. Cancellation and a new conversation clear the display; a new reply replaces it. Without reply text, there are no numbers. The clock recognizes digits, Russian and English number words through 99, and times (`HH:MM`, using “Clock format”). For instance, `It is nine oh five PM` shows `21:05` in 24h mode; not all spoken time forms are recognized. Recognition does not depend on “Language”. The text comes from the [HA voice assistant](https://github.com/Morvex885/pulsar/blob/main/docs/voice.md#голосовой-ассистент-ha-esphome) (in Russian).

Clock text and faces do not persist across restarts (the clock goes back to showing the time). Scroll speed, “Clock music”, “Clock format”, and “Clock spoken numbers” do persist. Turning off “Clock display” hides everything except the Sendspin pairing code.

</details>

<details>
<summary>Lighting, music visualization and ambient light</summary>

| Entity | What it does |
|---|---|
| Light “Ring” / “Panel” | Use the ring like a regular light: color, brightness, smooth transitions (up to 60 s), and the same effects on all models with a ring: Rainbow, Breathe, Color loop, Comet, Twinkle, Fire, Aurora, Lava lamp, Candle, Night light. Midi has 24 LEDs, Mini 3 Pro 16, Lite and Lite 2 3, and Mini 2, Mini 3, and Mini 6. If a light sensor is present, the ring and logo dim in darkness. Station 2 has a “Panel” entity instead, with its own effects: `Radar`, `Ripple`, `Rain`, `Matrix`, `Plasma`, `Waves`, `Spiral`, `Heartbeat` |
| Select “Music visualization” | Audio visualization during playback: Off / All styles (default: Spectrum → Pulse → Disco → Polar on a loop) / Spectrum / Pulse / Disco / Polar. Uses Sendspin visualization data from Music Assistant if the server provides it; otherwise uses the speaker's own audio spectrum. Turning on “Ring” or “Panel” overrides music visualization |
| Number “LED speed” | Effect and music visualization speed, 0.25–4× |
| Select “Case color” | Color correction for the case fabric, using stock firmware matrices in `/system/vendor/quasar/ledconfigs`. None disables correction. If there are no matrices, the entity is not published on any model: Mini and Station 2 lack them, and some Mini 2 firmware has an empty directory |
| Action `led_show` | `esphome.<device>_led_show` (`effect`, `color`, `seconds`): temporarily show an effect (or a solid color if `effect` is empty) in `#RRGGBB` (empty means white) at full brightness over the light and music visualization. Temporary volume, assistant, timer, and mic-toggle indications take priority. If `seconds` ≤ 0, show for 5 s; maximum 3600. Empty `effect` and `color` clear the display |
| Sensor “Illuminance” | Light sensor, in lux |

</details>

<details>
<summary>Language, updates, logs and diagnostics</summary>

| Entity | What it does |
|---|---|
| Select “Language” | Language of the speaker log and explanations for errors: “Русский” (default) / “English”. Persists across restarts without changing Assist's language, wake words, or entity names |
| Button “Restart” | Restart the speaker daemon |
| Update “Firmware” | New pulsar version from GitHub Releases. Select “Install” in HA; see [Updating from Home Assistant](#updating-from-home-assistant) |
| Switch “Auto update” | Install new versions automatically (off by default) |
| Diagnostics | “Wi-Fi signal” (dBm), “Uptime”, “IP address”, “Version”, “Bluetooth” (incoming Bluetooth audio status) |

The clock gets its time zone from Home Assistant. The daemon log is visible in the ESPHome device logs in HA. Up to four clients (for instance, HA and ESPHome Dashboard) can connect at once. The last client to subscribe to the voice pipeline handles it; if it disconnects or unsubscribes, control goes back to the previous client (usually HA).

</details>

<details>
<summary>Button controls, indicator colors and model differences</summary>

### Buttons and indicators

- **Action button:** press to start a conversation without a wake word. While listening or waiting for a reply, press to cancel; during a reply, press to interrupt it; during a timer alarm, press to silence it. A long press only sends an event to HA.
- **Volume +/−:** 5% per step (from an intermediate level, to the nearest step). The ring and clock (if present) show the level and the speaker plays the stock click sound. «Громче» (louder) and «тише» (quieter) play the same click. It is silent if the level does not change (0% or 100%), while listening or replying, during an announcement or timer alarm, and when HA or Music Assistant changes the volume. On Midi, Lite, Lite 2 with the `plum` board, Mini 2, Mini 3, and Station 2 the scale matches stock firmware: 5% is one step, and 10% in HA corresponds to “1” in Alisa. See [Mini](#mini) for the first-generation model.
- **Ring (panel on Station 2):** stock Alisa-style animations for listening, processing, replying, errors, timer alarms, timer start (green dots fade over 15 s; on Station 2 the outline contracts toward the top center), and volume. On microphone mute, Midi and Mini 3 Pro show a red wave on the strip and a red logo, Lite, Lite 2, Mini 2, and Mini 3 flash and then glow dim red, and Mini shows a red ring. On Lite, Lite 2, Mini 2, Mini 3, and Mini, the constant red overrides the “Ring” light and music visualization, but temporary speaker indicators (volume, assistant, timer, `led_show`) take priority. For the panel, see [Station 2](#station-2). A red flash after «Алиса» means the HA voice assistant is not subscribed (HA is disconnected or no assistant has been selected).
- **Clock (Midi, Lite 2 with the `plum` board, Mini 3 Pro, and Mini 2 and Mini 3 if the panel is found at startup):** animations recreated from Lite 2 stock firmware and shared across those models. Eyes at daemon startup, listening / processing / replying with “Voice indication”, timer alarm, `||` on pause (from voice or HA), and moving bars for «дальше» (next) and «назад» (previous). Lite 2 with the `plum` board, Mini 3, and Mini 3 Pro have a third dot between the two colon dots.

Unless noted, entities are available on every model. The clock (all clock entities and `clock_show_*` actions) is available on Midi, Lite 2 with the `plum` board, and Mini 3 Pro, and on Mini 2 and Mini 3 if a display is detected at startup. Mini, Lite, Lite 2 with the `prune` board, and Station 2 have no clock. Midi, Lite 2 with the `plum` board, Mini 3, Mini 3 Pro, and Station 2 have an illuminance sensor; Mini 2 has one if detected at startup. “Clock auto brightness” requires both a clock and a working sensor. Midi, Station 2, Lite 2, Mini 2, Mini 3, and Mini 3 Pro have a hardware microphone switch. See [Mini](#mini) and [Lite](#lite) for their hardware differences. Bluetooth entities appear only if the incoming A2DP audio path is available.

</details>

### Local voice commands

The stock command model recognizes these Russian phrases without «Алиса» or a connection to HA.
When several speakers hear «Алиса», the nearest one usually answers.

| Spoken phrase | Action |
|---|---|
| стоп / хватит (stop / enough) | Silence the timer alarm, otherwise cancel the conversation or interrupt a reply, otherwise pause music. «Алиса, стоп» cancels the request and pauses music |
| пауза (pause) | Pause |
| продолжи / играй (resume / play) | Resume playback |
| лайк / дизлайк (like / dislike) | Send HA a `like` / `dislike` event, only during Sendspin playback when Bluetooth is not playing |
| громче / тише (louder / quieter) | Raise or lower the volume by one Alisa step (10%); from an intermediate volume, go to the nearest step |
| дальше / следующий, назад (next / previous) | Next or previous track on the selected Bluetooth or Sendspin source |

<details>
<summary>When commands apply and how to stop a conversation</summary>

The command model always listens, as with stock firmware: in silence, on pause, during playback, assistant replies, announcements, and timer alarms. While you are speaking to HA or it is processing, commands all work for the first 2.5 s after «Алиса» (e.g. «Алиса, громче», “Alisa, louder”), except «играй» (play), «продолжи» (resume), «лайк» (like), and «дизлайк» (dislike): after «Алиса» those always go to Assist. After that window, and in conversations started by the button, HA, or a follow-up, only «стоп» and «хватит» (stop / enough) work: they cancel the conversation like a short button press (no reply; music continues). If a timer is ringing, the word only silences the timer: a request containing other words goes to HA, and a phrase consisting only of stop words is then canceled by the text check below. If HA already recognized a request and started acting on it, cancellation does not undo those actions. These words can also cancel the request when spoken within it, e.g. «хватит ли бензина» (“is there enough fuel?”).

Without «Алиса», speakers do not coordinate who acts on the command. «Стоп» and «хватит» work everywhere; «громче» and «тише» work if the speaker is making sound (music, reply, announcement, or timer) or its music is paused. «Пауза» (pause), «продолжи», «дальше», and «назад» affect only the speaker's own music. Paused music (or playback stopped in Music Assistant) remains associated with that speaker for two hours.

During a conversation, pulsar also checks HA's completed speech transcript even if the command model missed the words. It accepts only «стоп», «хватит», or `stop`, including repeats, after at most one optional name at the start («Алиса», «Яндекс», `Alisa`, `Alice`, `Yandex`, `Yasmina`, or «Ясмина»). `Alice, stop!` works, but `stop the music` and «хватит ли времени» (“is there enough time?”) do not. This check silences the timer alarm and cancels the conversation, but does not pause music or undo HA actions. English `stop` works only in the transcript: it is not a new local voice command in the stock model.

</details>

<details>
<summary>Which speaker answers when several hear you</summary>

### Multiple speakers

pulsar speakers on the same network choose which one answers. On detecting a wake word, each tells its peers how loudly it heard it and waits briefly for their responses. The speaker that heard it loudest (usually the closest) answers, but a speaker that is currently replying, making an announcement, or ringing a timer does not yield. Other speakers briefly flash their rings and stay silent. «Алиса, громче» changes the volume only on the speaker that answers. The wake sound is delayed by a fraction of a second while the speakers coordinate; words spoken right after «Алиса» are not lost.

If “Nearest station answers” is off, or packets cannot get through (for example, the access point blocks broadcasts or the speakers are on different subnets), HA answers the first request it receives, rejects the other requests as duplicates, and those speakers silently turn off their indicators. Other satellites such as Voice PE do not participate in pulsar's coordination.

</details>

## Pulsar integration

The integration requires **Home Assistant 2026.12.2 or later**. Set it up once for all the
speakers in your home.

| Feature | Example | Requirements |
|---|---|---|
| <img src="docs/assets/assist-music.svg" width="18" align="absmiddle" alt="">&nbsp; **Music** | “Play music” | Music Assistant |
| <img src="docs/assets/assist-weather.svg" width="18" align="absmiddle" alt="">&nbsp; **Weather** | “Do I need an umbrella tomorrow?” | Weather in HA |
| <img src="docs/assets/assist-rates.svg" width="18" align="absmiddle" alt="">&nbsp; **Exchange rates** | “What's the exchange rate for dollars?” | Central bank or your sensor |
| **Voice profiles** | “Remember my voice” | Compatible speaker, ESPHome encryption key, and Assist STT and TTS |
| <img src="docs/assets/assist-voice.svg" width="18" align="absmiddle" alt="">&nbsp; **Alisa voice** | Spoken replies in Russian | [Pulsar Voices](https://github.com/Morvex885/pulsar-voices) and Supervisor |

### Set up Pulsar from Marketplace

1. In **Settings → Marketplace → Add by link**, enter `https://github.com/Morvex885/pulsar`. Connect GitHub if prompted. If the type is not detected, select **Integration**. HACS is not required. Download the release with the Pulsar integration and restart Home Assistant.
2. In **Settings → Devices & services → Discovered**, select **Configure** on Pulsar. If the card is absent, select **Add integration**, search for Pulsar and confirm.
3. As an HA administrator, open **Pulsar → Configure** or `/pulsar` and enable the skills you want.
   All skills are initially disabled. Disable old automations with the same phrases.

<details>
<summary>Data sources and integration updates</summary>

- **Music.** Check which player each microphone controls. Pulsar searches the providers you set up
  in Music Assistant (Spotify, YouTube Music, Yandex Music and others). You don't need to sign in again.
- **Weather.** Select a `weather` entity with daily and hourly forecasts.
- **Exchange rates.** Select the Russian central bank or your own sensor.

Marketplace may offer an update even for a firmware-only release. If you already have the latest version of the integration, you can skip that update. If you missed integration changes in earlier releases, install the update. When you install a newer version of the integration itself, Pulsar shows one notification in Home Assistant with the version and links to the changes and settings. The “Firmware” button on the speaker does not install the integration. Marketplace does not change the binary, scripts, or modules on the speaker.

</details>

<details>
<summary>Alisa voice: install, select and remove</summary>

**Alisa voice** is a separate app for Home Assistant with Supervisor on amd64 or aarch64. The model speaks **Russian text only**. Keep a different voice for English. In **Pulsar → Alisa voice**, select **Install Alisa**. Supervisor adds the Pulsar app repository and pulls the [Pulsar Voices](https://github.com/Morvex885/pulsar-voices) image with the model from GHCR. The integration connects to the engine through Wyoming and verifies synthesis without playing sound. The model is not bundled with the integration.

After installation, select **Listen to voice** to play a sample in your browser, not on the speakers. Voices are not switched automatically. In **Settings → Voice assistants**, open the assistant and choose **Pulsar Alisa** and `ru_RU-alisa-medium` under **Text-to-speech**. When you return to **Alisa voice**, the tab lists the assistants using Pulsar Alisa. To uninstall, first choose a different engine for those assistants. Then in **Pulsar → Alisa voice → Technical information**, select **Remove Alisa** and confirm removal of the app and its Wyoming connection. Other engines and connections stay in place.

</details>

<details>
<summary>Language settings for the menu, logs and replies</summary>

You can set each language independently:

- **Home Assistant profile language** controls the Pulsar menu. If there is no interface translation, the menu uses English.
- **Home Assistant's default language** controls the integration's own messages and logs, including new-version notifications. If there is no translation, they use English.
- **Assist pipeline language** controls replies. If there is no speech pack for that language, the built-in skills use the language of the matched phrase, or English if that language is unavailable. Russian and English are supported: «Включи музыку» / “Play music”, «Нужен ли зонт завтра?» / “Do I need an umbrella tomorrow?”, and «Курс доллара» / “What's the exchange rate for dollars?”.
- **“Language” on the speaker** controls the daemon log and explanations for errors, without changing Assist's language, the stock wake word and command models, or firmware sounds.

</details>

<details>
<summary>Commands and speech</summary>

The default **All voice devices** mode adds command rules and speech style on all available Assist satellites, including Pulsar speakers, Kiosk Satellite via ESPHome, Home Assistant Voice and Wyoming Satellite. Enable **Device control (Assist)** in the AI agent settings. You do not need a separate agent. Keep your personal instructions and personality settings in the agent.

Home Assistant must identify a device with an available `assist_satellite` entity. This mode does not cover chat, browser microphones or apps without a satellite entity. Kiosk Satellite conversations that connect directly to a realtime provider bypass Assist and do not use Pulsar settings.

For example, searching the general catalog is not enough to “Play a song from my favorites”. If the agent cannot check favorites, it is instructed to ask “Search all music instead?” and to say “Done.” only after a successful command. These are instructions for the model, not verification of playback. They do not change local commands or the TTS voice.

Open **Pulsar → Commands and speech → Default mode** to choose a mode and see which voice devices currently match. Select **Pulsar speakers only** to limit the instructions to Pulsar. You can also enable command rules in all conversations and apply speech style on satellites only, everywhere or nowhere, or turn the instructions off.

Select an agent to override the default. Choose **Use default mode** to follow the default again. Select **Apply** after choosing a default or individual mode. In **Preview**, compare instructions for different agents and conversation sources. Select **Save** and start a new conversation.

</details>

<details>
<summary>Voice profiles</summary>

The speaker may confuse similar voices or recognize your voice in a recording. **Do not rely on voice recognition for access control**, such as unlocking a door. Voice profiles do not change Home Assistant permissions.

The speaker checks the recognition model in its firmware before enabling profiles. Support is experimental on devices we haven’t tested. If the speaker doesn’t recognize you, reduce background noise and try a longer question.

All voice profile features require an [ESPHome encryption key (Noise)](#api-encryption) configured in HA and on the speaker. Regular Assist still works without a key. Recording requires the [Pulsar integration](#pulsar-integration) and Assist speech recognition and synthesis. Without the integration, the regular HA agent handles “Remember my voice” and no profile is created on the speaker.

If the speech recognizer does not report speech start to Assist (for example, HA Cloud STT v2 from Labs), recording can still work, but the speaker cannot identify you from a regular utterance, even if Assist transcribes it correctly. To use voice recognition, choose a speech recognizer that lets Assist send the speech-start event (`STT_VAD_START`) to the speaker.

- Say “Remember my voice”. Wait for the tone before saying your name, then for the next tone before answering yes or no. If the answer is unclear, the speaker asks once more.
- Or open **Pulsar → Voice profiles → Add voice**, choose a speaker and select **Start voice recording**. Leave the name blank to answer the same questions by voice, or enter a name to start with the first phrase. Use this panel to re-record or delete a profile.
- Repeat each phrase **after the tone**, without a wake word. The tone plays even if **Wake sound** is off. Say “Stop” or “Enough”, or cancel in the panel. The original remains in use until the replacement is saved. To check recognition, ask “Who am I?”.
- One person should say five phrases without music. You have **12 attempts**, including retries. Recording stops after two consecutive silent or too-short answers. After each tone, Assist waits at most **30 seconds** for an answer before canceling the recording.
- When you start recording from the panel, the name and confirmation prompts use Home Assistant's default language. When you start by voice, they use the Assist reply language. The phrases you repeat use the speaker's **Language** setting; the panel shows them without translation.
- To delete your own profile, say “Forget my voice”, “Delete my voice” or “Forget me”. Check the name the speaker reads out. After the tone, say **“Yes, delete my voice”** or “No”. “Yes” alone may be too short for the second voice check. Both utterances must match the same profile. You can’t select someone else’s profile by name.
- Deletion removes the original, all copies, personal music settings and the Music Assistant token stored in Pulsar. The original speaker must be online for voice deletion. Offline speakers remove their copies when they reconnect. If voice verification fails, open the profile in the panel and select **Delete everywhere**.
- Assist sends your spoken name, confirmation and every phrase you repeat to the speech recognition service you selected. If you use a cloud service, it receives the audio. Assist does not run these answers as commands. The text-to-speech service receives the profile name in recording confirmation and deletion prompts, even if you have not granted the Assist agent access to the name. To keep the name and audio out of the cloud, choose local text-to-speech and speech recognition. The speaker creates and compares voiceprints locally. It saves only profile data and voiceprints in `speakers.conf`. The name from the **Speaker** sensor may appear in HA history.
- By default, Pulsar syncs new and existing voice profiles across speakers with matching recognition models. The household switch in **Voice profiles** applies only to profiles that follow the household setting. A profile set to **Always share** keeps syncing after you turn off the household switch. To remove its copies, select **Never share**. Updates preserve your settings. The original stays on the speaker where you recorded it; offline speakers delete copies when they reconnect.
- HA stores shared voiceprints and linked Music Assistant tokens in private files without encryption. Backups may include these files.
- A separate opt-in allows the Assist agent, including cloud agents, to request the current speaker’s name. It is off by default. Conversation history is shared and MCP accounts do not switch.

</details>

<details>
<summary>Rooms, playlists, likes and AI music control</summary>

In **Pulsar → Music**, open **Speakers**, **AI agent**, **Quick commands** or **Voice likes**. In Speakers, select an area to check which player is matched. In Quick commands, choose a phrase, set its action and select **Done**. Select **Apply** after editing, then **Save settings** below the list. **Voice check** suggests what to say to the speaker without starting playback.

**Speakers.** Assign the Assist microphone and its Music Assistant player to the same HA area. If the area has several players, check that the original device names match. Changing only the entity's display name is not enough. You do not need to link every speaker manually.

- Without AI, you can configure «Включи мою волну» (“Play my wave”), «Включи избранное» (“Play my favorites”), and «Включи музыку» (“Play music”). Choose a playlist from the library or paste its URI. For “Play music”, you can resume the queue instead. «Включи музыку везде» (“Play music everywhere”) applies the same choice to an existing Music Assistant group. “Play my music” starts the playlist assigned to “Play my favorites”, if configured. If you switch servers, select your playlists again.
- “Restart this song” seeks to the beginning without replacing the queue. The player must be exposed to Assist, have an active queue and support seeking. If playback has stopped, this may replay the last track. Seeking affects the whole synchronized group. With several servers you can resume and seek, but not start playlists by URI.
- Name a player exposed to Assist or its area: “Play my music in the office”. Add the spoken form as an area alias in HA if needed. If several players match, name the specific speaker. After the AI asks a follow-up question, Assist may send it your next reply directly. In that case, start a new conversation for a local command.
- On compatible speakers you can enable local likes and a light response. A like adds the track to the Music Assistant library, not to the playlist selected for “Play my favorites”.
- For AI requests, connect the **built-in** Music Assistant MCP server using [MCP Client](https://www.home-assistant.io/integrations/mcp/) in HA. In the agent settings, select **Device control (Assist)** and separately **Music Assistant** for the right server. Installing MCP does not select it. Save and click **Check again** in **Pulsar → Music**. If the set is selected but tools are missing, check them on the MCP server. Expose the player to Assist. If you enable the hint in **Music**, agents with that tool set (including cloud agents) can receive the player name and ID when the player is unambiguously identified. The hint requires one Music Assistant server and one available MCP connection to it. Try “What's playing on this speaker?” from the speaker, then explicitly name another room. The original Extended OpenAI Conversation with Functions does not receive HA tool sets.

**Personal music.** Override any of the three sources above in a voice profile, even without a personal account. Empty fields and unknown voices use household settings. To browse and play as a user, set the MA server and username; HA needs `users.impersonate`. Personal likes require **Music** and **Like without a wake word** under **Voice likes** to be enabled, as well as the user’s long-lived token and MA 2.11 or later.

**Prefer HTTPS for Music Assistant.** With HTTP, the long-lived token is sent unencrypted when checking the link and recording likes. Use HTTP with this token only on a trusted local network.

A short «лайк» goes to the track owner. If no owner is set or the owner is the HA connection account, it uses that account. For another owner, the speaker requires both a linked, verified token and a known queue position at the time of the command. “Like this track” and “Add this to my playlist” add the track to **your favorites** if the speaker recognizes you and your profile has personal likes linked. If your voice is not recognized, you have no profile or you haven’t linked personal likes, the same rules as for «лайк» apply. Neither command edits playlists. An HA user needs permission to view the Assist satellite and control the player. Pulsar won’t switch accounts if the token fails, access is revoked during the command, or the write fails.

Local likes require the ESPHome “Voice command” event and matching track URIs in the player and the Music Assistant queue. They are not confirmation that the provider account was updated. With `library_sync_back`, Music Assistant writes changes back in the background; for example, this may like a track in Yandex Music. Write-back is not guaranteed for a track already in the library. You can use the `dislike` event in your own automations.

</details>

<details>
<summary>Weather, exchange rates and voice response templates</summary>

**Weather → Measurement units.** By default, home forecasts use the selected entity's units and forecasts for other cities use HA system units. Set temperature, wind speed, pressure, and precipitation units separately for the entire home. Reply language does not affect units.

**Exchange rates.** Select the built-in Central Bank of Russia source, a sensor with `Valute` and `Date` attributes, or your own rates-table sensor. For example, `base: EUR` and `rates: {USD: 1.25, GBP: 0.8}` mean one euro buys 1.25 dollars or 0.8 pounds. The `date` is optional. See “How to prepare a sensor” for an HA template. For AI, expose the resulting sensor to Assist. By default, the central bank source quotes rates in rubles and the table uses HA's currency. Override this in “Default currency”. In Russian, name one or more currencies: «Курс евро», «Курс доллара и юаня». For conversions, name both currencies: «Сто долларов сколько в рублях?». «Какие курсы сегодня?» and «Сто долларов это сколько?» go to the Assist agent. «Доллар в рублях» means one dollar. A reverse question needs an amount: for «Сколько рублей в долларах?» the skill itself replies that it couldn't identify the currency.
For Extended OpenAI Conversation, save the skill settings and open **Assist check → Extended OpenAI → Functions**. This section appears when the tool is available. Copy the `pulsar__exchange_rate` block to the agent's Functions list and the prompt fragment to its prompt. When updating, replace the previous exchange-rate function and fragment and keep all other instructions.

In **Weather** or **Exchange rates**, expand **Voice response** to set text or a template. It is saved with the selected skill’s settings. The template applies to built-in phrases, including answers from the currency clarification agent, but not to replies outside this skill. Without `{{ answer }}`, the text replaces both the usual reply and any error. For example, `According to my data, {{ answer }}` prefixes the usual reply, and `{{ sentence }}` inserts the original phrase. To vary by language, use `{% if language == 'en' %}Listen: {% else %}Слушай: {% endif %}{{ answer }}`. The template runs without access to HA states. Clear the field to restore the normal reply. Use HA automations with a Sentence trigger for your own commands and actions, and disable an overlapping skill to avoid duplicate replies.

</details>

### Custom wake phrases (experimental)

Requires a firmware library exporting `spotter_conf_set_custom_phrase` and a
compatible CUSTOM_ACTIVATION model (mono, 16 kHz). Neither is bundled.
Use only trusted model files from your firmware. Up to 32 phrases can be saved. Only the selected detectors run. Low-memory devices have not been tested.

1. Place `flags.txt`, `background.ckwsbg`, `ctc_head_fp32.tflite`, `lexicon.txt`,
   `model.tflite`, `text_embedder_fp32.tflite` and `words.txt` in
   `/data/pulsar/custom_wake`. Restrict write access to trusted users.
   Restart Pulsar after copying: the files are read when the detector loads.
   Custom phrases have no pre-trigger preroll: pause after the phrase, and
   **Command start offset** does not apply to them.
2. In ESPHome device settings, open **Wake word · Choose phrase**.
   Choose **＋ New phrase**, type 4–18 characters (up to four Russian words) in
   **Enter new phrase**, press Enter and then **Add**. To delete a saved phrase,
   select it and press **Delete**. Pulsar switches to the other active phrase, the first remaining phrase or, for an empty list, the stock Alisa model. If switching fails, the phrase is kept. Before deleting an active phrase, first change its assistant binding in HA to another phrase or a stock model. The names «алиса» and «яндекс» are reserved: adding them is rejected, and older saved entries display as “Алиса (custom)” and “Яндекс (custom)”. Edit while idle. Pulsar creates `phrases.txt` on first use and briefly
   reconnects the voice client after changes.
3. Choose **Wake word** and **Assistant**. For a second local phrase use **Wake word 2**
   and **Assistant 2**. Select distinct phrases. Home Assistant owns these bindings.
   Pulsar stores the selected detectors in `active.txt`. A stock model runs alone.
   On migration from `custom_wake`, reselect the phrases in HA. Until then only
   the first saved phrase is active if no selection file exists — and only when
   the custom model loads; a stock model is unaffected.

To roll back, select a stock wake word **before** removing the directory.
If the local detector fails to load at startup, Pulsar tries the firmware models.
The speaker then responds to the fallback model’s phrase. Check the active phrase in Assist.

## Music Assistant

[Music Assistant](https://music-assistant.io/) automatically discovers the speaker as a [Sendspin](https://www.sendspin-audio.com/) player.
The speaker plays lossless FLAC audio. Pairing is not required by default.

<details>
<summary>Player names, audio delay and pairing codes</summary>

Music Assistant with Sendspin support discovers the speaker automatically as a **Sendspin** player named «Яндекс Станция Миди» (Yandex Station Midi), «Яндекс Станция 2», «Яндекс Станция Лайт», «Яндекс Станция Лайт 2», «Яндекс Станция Мини 2», «Яндекс Станция Мини 3», «Яндекс Станция Мини 3 Про», or «Яндекс Станция Мини». Playback is lossless (FLAC), and the speaker's volume and voice commands control the MA player.
The Sendspin protocol supports synchronized group playback. Set the output delay in the player settings in Music Assistant. MA stores it and sends it at every connection. For Midi, try 22 ms as a starting point.

By default, the speaker accepts Sendspin connections without pairing. To require pairing:

```sh
adb shell 'echo 0 > /data/pulsar/sendspin/unpaired_access'
adb shell /data/pulsar/ctl.sh restart
```

When pairing is requested, the speaker shows the code immediately without confirmation. Models with a clock display it there; on models without one (e.g. Lite and Mini), find `PAIRING CODE` or `КОД СОПРЯЖЕНИЯ` in `/data/pulsar/ctl.sh log`.

If you reach the limit for failed pairing attempts and the clock shows “----” or the log asks you to `press the action button`, press it to show the code as usual. Mini has no action button; restart it to reset the limit (`/data/pulsar/ctl.sh restart`).

</details>

## Bluetooth speaker mode

This mode is experimental. Support depends on the audio path and firmware services available at startup, not just on the presence of a Bluetooth adapter. Returning Bluetooth to the stock stack on rollback requires current scripts: update with the installer rather than replacing only the binary.

For A2DP audio, turn on **Bluetooth speaker** in HA and connect your phone within two minutes.

<details>
<summary>Pairing, phone controls and switching sources</summary>

- To enable, use “Bluetooth speaker” in HA, say «Алиса, включи блютуз» (“Alisa, turn on Bluetooth”; no HA needed if this phrase is in the stock command model), or quickly press a physical mute button that reports press events four times. Each press still toggles mute as usual.
- A moving blue light shows the two-minute window for new pairings. When a phone connects, the window closes, the ring flashes blue briefly, and an enabled clock shows `bt` for one second. A jingle plays if present in firmware, sound is not muted, and the speaker is not busy with a conversation, announcement, or timer. A second phone cannot take over from the first. After timeout or restart, Bluetooth stays enabled but only known phones can connect to play. To reopen pairing by voice, disconnect the first phone if it is still connected and repeat «Алиса, включи блютуз». In HA, turn the switch off and on again.
- When the phone disconnects, a blue flash fades out, the clock animates `bt` disappearing, and under the same conditions another jingle plays. Pausing a track is not a disconnect and does not open a new pairing window.
- Turning the switch off in HA or saying «Алиса, выключи блютуз» (“Alisa, turn off Bluetooth”) blocks incoming audio without deleting the pairing. The mode is off on first startup.
- Phone volume adjusts only its audio. The speaker buttons and HA's “Media player” set the overall level; the sliders do not need to match.
- Starting playback from the phone interrupts Music Assistant playback and vice versa. If the speaker is playing in a Sendspin group, Pulsar sends a pause command to the entire group. If the command fails, only this speaker leaves the group. Connecting without playing does not interrupt music, and the interrupted source does not resume automatically. The phone audio becomes quieter during conversations, announcements, and timers without changing tracks.
- The `bt` action controls the phone if it offers AVRCP. See [docs/bluetooth.md](https://github.com/Morvex885/pulsar/blob/main/docs/bluetooth.md) (in Russian) for sensor values and the firmware contract.

</details>

## Zigbee (Midi)

Experimental, Midi only. By default (**Off**), pulsar leaves the module untouched.
Changing roles restarts pulsar and **flashes the Zigbee module** if needed (20–30 seconds).
In coordinator mode, **port 6638 has no authentication**.

Set **Zigbee role** to **Coordinator** for Zigbee2MQTT or ZHA, or **Router** to extend an existing network.

<details>
<summary>Radio firmware and network storage</summary>

Midi has a Zigbee module that runs the entire Zigbee stack. The network (PAN ID, keys, paired devices) lives in the module's own flash. pulsar puts its own firmware on the module, built from `radio/` with the open Telink Zigbee SDK and installed alongside the daemon. Select the role in HA using “Zigbee role”:

- **Off** (default) — pulsar leaves the module alone.
- **Coordinator** — a network coordinator for Zigbee2MQTT and ZHA, like a ConBee USB stick. Specify the speaker in their setup; then use their interface for pairing, devices, groups, and backups. Zigbee2MQTT or ZHA sets the network parameters (PAN ID, extended PAN ID, key, channel, and coordinator IEEE address).
- **Router** — the speaker acts as a router (repeater) in an existing network, like any mains-powered Zigbee device, for example on a Zigbee2MQTT network with a USB stick. Port 6638 is closed in this role.

Changing roles restarts pulsar. If the module firmware does not match, pulsar flashes the right one through the module bootloader (20–30 seconds; “Zigbee” shows progress, and restart and update requests from HA are not carried out during flashing). Each firmware stores its network in a separate flash area, so both roles retain their networks when switching back and forth. The Yandex network also stays in the module; the stock firmware returns automatically if you enable the stock stack (`ctl.sh disable`). If an update brings new firmware for the current role, pulsar flashes it on the next startup without losing the network. After an interrupted flash (e.g. a power loss), pulsar flashes again on the next startup. Firmware rejected by the module is not retried until the role changes or pulsar is updated.

</details>

<details>
<summary>Connecting to Zigbee2MQTT or ZHA, network migration and limitations</summary>

### Coordinator

pulsar exposes the module over the deCONZ protocol (ConBee/RaspBee) on TCP port **6638**:

- **Zigbee2MQTT**:
  ```yaml
  serial:
    port: tcp://<speaker IP>:6638
    adapter: deconz
  ```
  At first launch, Zigbee2MQTT sets up the network on the module with its `pan_id`, `ext_pan_id`, `network_key`, and channel. Later restarts leave the network alone. To migrate from another adapter (such as a USB stick), keep the same `pan_id`, `ext_pan_id`, `network_key`, and channel in the configuration, and keep `coordinator_backup.json`. Zigbee2MQTT writes the IEEE address and frame counter from the backup to the module. After migration, check that your devices respond. Per-device Zigbee 3.0 keys issued by the old adapter do not transfer. Devices will continue working, but if they lose the network (channel change or extended disconnection), they will need to rejoin. Disconnect the old adapter after migration: two coordinators on one network interfere with each other.
- **ZHA** discovers it over mDNS (`_zigbee-coordinator._tcp`): **Settings → Devices & services** shows the discovered Zigbee coordinator «Яндекс Станция Миди». For manual setup, choose ZHA → **deCONZ** radio type, path `socket://<speaker IP>:6638`.

Only one client can connect at a time; a new connection replaces the previous one. Port 6638 has no authentication (as with network coordinators generally). Anyone on the local network can connect, displace HA, open the network for joining, control devices, or erase the network.

Limitations: devices join using the shared ZigBeeAlliance09 key only (no install code). The coordinator's own neighbor and route tables are not exposed (the network map is built from routers). Green Power (battery-free buttons) is not supported.

</details>

<details>
<summary>Joining an existing network as a router</summary>

### Router

To join a network in Router mode:

1. Enable “Permit join” in Zigbee2MQTT or ZHA.
2. In HA, press the speaker's “Zigbee join network” button. The module scans all channels for an open network. After a few seconds the speaker appears in Zigbee2MQTT as a router and the “Zigbee” sensor shows `router: in network …`.
3. “Zigbee leave network” removes the speaker from the network (the coordinator receives Leave).

In Router mode the speaker joins the first open network it finds. Only enable joining on your own network.

</details>

## Updating and rolling back

### Updating from Home Assistant

In HA, open **Firmware** and read the release notes. If reinstallation is required, run the latest
`pulsar-install`: the **Install** button remains available but does not update the device scripts.
Otherwise, select **Install**. Update the Pulsar integration separately in Marketplace.

<details>
<summary>Release checks, automatic updates and restarts</summary>

The speaker checks [releases](https://github.com/Morvex885/pulsar/releases) a minute after startup and then every 6 hours. To check now, use “Check for updates” in HA (`homeassistant.update_entity`). Only stable releases count, not prereleases. When a new release is available, “Firmware” in HA shows a release link and release notes if available. Stations running pulsar 0.7.2 or newer forward the notes. When you upgrade from 0.7.1, the notes first appear for the update after that. HA before 2025.6 shows only the first 255 characters; follow the release link for the full list.

If the release requires reinstalling with `pulsar-install`, a warning appears at the start of the notes. It does not block the Install button or automatic updates. If the version changes during the check and installation does not start, review the new offer and select Install again. The speaker downloads `pulsar-<arch>.bin` over HTTPS with certificate validation, checks it against the release's `SHA256SUMS`, and verifies that the binary runs on this speaker and reports the expected version. Only then does it replace the binary (keeping the old one as `.prev`) and restart, interrupting any conversation or music. During installation the display normally goes dark, but the voice animation remains visible. If installation fails, normal display resumes (for example, an active timer instead of the time). Clocks that are off stay off.

With “Auto update” on, the speaker installs new versions once idle (no conversation, music, announcement, or timer alarm). If the new version fails to start, automatic rollback restores the old one (see below). Auto update will not try that failed version again, but you can still install it manually.

Development builds (with a commit hash version such as `1fa4934`) also see available releases, but can update only via the button. Updates replace the daemon and, on Midi, the Zigbee radio images. The installer updates `boot.sh`, `supervise.sh`, and `ctl.sh`. Those scripts follow “Language” only after you install their new versions with the installer.

</details>

<details>
<summary>Restore the previous version of pulsar</summary>

### Automatic and manual rollback

If the daemon crashes five times in a row before running for five minutes, `.prev` replaces it and the bad binary is saved as `.bad`. If `.prev` also fails, the speaker returns to the Yandex stack as with `ctl.sh disable`. Restarting using “Restart” in HA or `ctl.sh restart` does not count as a crash if the daemon has been running for at least 5 s.

To restore the previous version manually:

```sh
cd /data/pulsar && ./ctl.sh rollback
```

After rollback, Bluetooth returns to the stock stack. Pulsar's Bluetooth entities do not return until a different binary with Bluetooth support is installed. A regular restart does not remove this restriction.

In installations with old scripts (before Bluetooth support), the old method is allowed only if there is no Bluetooth ownership snapshot:

```sh
cd /data/pulsar && read -r boot < /proc/sys/kernel/random/boot_id &&
  test ! -e ".pulsar-bt-owner.$boot" && test ! -L ".pulsar-bt-owner.$boot" &&
  test ! -e /tmp/pulsar-bt-owner && test ! -L /tmp/pulsar-bt-owner &&
  mv -f pulsar.prev pulsar && ./ctl.sh restart
```

</details>

<details>
<summary>Restore stock services and uninstall pulsar</summary>

### Uninstalling

Restore the Yandex stack, remove the startup script, and only then delete `/data/pulsar`. Briefly remount the root filesystem read-write to remove the script:

```sh
/data/pulsar/ctl.sh disable && mount -o remount,rw / &&
  (
    removed=0
    rm -f /etc/init.d/S99zpulsar || removed=$?
    mount -o remount,ro / && [ "$removed" -eq 0 ]
  ) &&
  rm -rf /data/pulsar
```

If `disable` reports a Bluetooth restoration error, or removing the startup script or remounting read-only fails, `/data/pulsar` stays in place. Resolve the cause and retry the uninstall.

</details>

<details>
<summary>Startup errors and wake words after upgrading from older versions</summary>

If after installing the scripts from `v0.7.0` on firmware without `stat` the supervisor logs `could not identify /data/pulsar/pulsar`, run `pulsar-install` again from a fixed release (not the `v0.7.0` archive) or [a fixed checkout](https://github.com/Morvex885/pulsar/blob/main/docs/development.md#установка-и-станция) (in Russian). Updates from Home Assistant do not replace scripts. YSE and Entware are not needed.

If the startup preflight fails, check `/data/pulsar/ctl.sh log`. If `ctl.sh` does not run, read `/data/pulsar/boot-error`. The message `pulsar-meta unavailable` (`pulsar-meta недоступен` in Russian logs) means you need to run the fixed installer again.

When updating from `v0.6.2`, the «Алиса» and «Яндекс» labels in the Assist selector are unchanged. If you installed an intermediate build with Latin-script or bilingual labels, select the wake word in Assist again and check both slots. If that wake word is set in both slots, HA uses the first; assign the desired pipeline to that slot.

In automations that compare or choose a wake word by label, migrate the values as follows: `Alisa` or `Алиса / Alisa` → `Алиса`; `Yandex` or `Яндекс / Yandex` → `Яндекс`; `Ясмина / Yasmina` → `Yasmina`.

If the saved firmware model is unavailable, the speaker does not substitute another. Start conversations manually or select an available wake word in Assist. If the old model becomes available again, restart the daemon to refresh the Assist list. If you already switched wake words, restarting does not undo the switch: select the old wake word yourself in Assist.

</details>

## Managing the speaker

To restore the stock Yandex services without removing pulsar, run `/data/pulsar/ctl.sh disable`
on the speaker. To switch back to pulsar, run `/data/pulsar/ctl.sh enable`.

<details>
<summary>Status, logs, restart and stored settings</summary>

On the speaker (`adb shell` or SSH):

```sh
/data/pulsar/ctl.sh status    # which is running: pulsar or the Yandex stack
/data/pulsar/ctl.sh log 100   # log (/tmp/pulsar.log)
/data/pulsar/ctl.sh restart
/data/pulsar/ctl.sh reload    # also restart the supervisor (after replacing supervise.sh)
/data/pulsar/ctl.sh api-key   # whether an API key is set (does not print the key); see below
/data/pulsar/ctl.sh disable   # restore the Yandex stack, including after reboot
/data/pulsar/ctl.sh enable
/data/pulsar/pulsar --version
```

If startup is not yet confirmed after `enable`, check `ctl.sh status` and `ctl.sh log`.

The log is in `/tmp` (cleared at reboot) and rotates at 1 MB. Changing “Language” affects new messages; old logs are not rewritten, and `ctl.sh log` shows the original log. In automations, match the `error:` prefix for Bluetooth and Zigbee errors rather than the translated explanation after it.

Settings (volume, light, clock, wake word, time zone, automatic updates, and language) live in `/data/pulsar/state.conf`. Rolling back to `.prev` preserves the speaker volume. Versions without “Assist response gain” play replies without the offset and may discard it when saving settings.

</details>

### API encryption

<details>
<summary>Set, replace or clear the ESPHome key</summary>

The speaker supports ESPHome API encryption (Noise), like ordinary ESPHome devices. Without a key, the API is unencrypted. A recent Home Assistant generates a key for the device when connecting and writes it to `/data/pulsar/api_key`; further connections are encrypted. To set a key manually (base64 for 32 bytes, as in ESPHome) or clear it:

```sh
/data/pulsar/ctl.sh api-key <base64>   # set the key and restart the daemon, then enter it in HA
/data/pulsar/ctl.sh api-key clear      # remove the key and restart the daemon
```

After manually changing or removing the key, HA asks you to reauthenticate the device. **Warning:** daemon versions without encryption support (including a rollback to one via `.prev`) cannot talk to HA if it already has a key saved. Remove the key in HA device settings or remove and re-add the device.

</details>

## Model-specific notes

| Station and codename | Support |
|---|---|
| Midi `cucumber` | Maintainer-tested |
| Lite 2 `plum` | Maintainer-tested |
| [Lite 2](#lite-2-with-the-prune-board) `prune` | Experimental · [#57](https://github.com/Morvex885/pulsar/issues/57) |
| [Lite](#lite) `station-micro` | Experimental · [#84](https://github.com/Morvex885/pulsar/pull/84) |
| [Station 2](#station-2) `station-midi` | Experimental · [#58](https://github.com/Morvex885/pulsar/pull/58) |
| [Mini 2](#mini-2) `station-mini2` | Experimental · [#9](https://github.com/Morvex885/pulsar/pull/9), [#38](https://github.com/Morvex885/pulsar/issues/38) |
| [Mini 3](#mini-3) `bergamot` | Experimental · [#30](https://github.com/Morvex885/pulsar/pull/30) |
| [Mini 3 Pro](#mini-3-pro) `pickle` | Experimental · [#52](https://github.com/Morvex885/pulsar/pull/52) |
| [Mini](#mini) `yandexmini` | Contributor data · [#35](https://github.com/Morvex885/pulsar/pull/35) |

<details>
<summary>Firmware versions reported by the maintainer and contributors</summary>

| Model | Yandex firmware version |
|---|---|
| `cucumber` | `0.351.1.6.4197281754.20260528.142` |
| `plum` | `0.369.1.46.4778258659.20261013.133` |
| `prune` | `0.369.1.50.4794654278.20261021.133` |
| `station-micro` | `0.369.1.46.4778262442.20261013.297` |
| `station-midi` | `0.369.1.46.4793639783.20261020.295` |
| `station-mini2` | `0.369.1.46.4778262943.20261013.299` |
| `bergamot` | `0.369.1.50.4794652521.20261021.117` |
| `pickle` | Not reported |
| `yandexmini` (`axg_s420_v03` board) | `1.369.4.24.4711907614.20260928` |

</details>

<details>
<summary>Lite and Lite 2 with the prune board</summary>

### Lite 2 with the prune board

According to [contributor data](https://github.com/Morvex885/pulsar/issues/57), the firmware (`deviceType` `plum`), audio path, and ring are the same as Lite 2 with the `plum` board. There is no clock or light sensor, so there are no clock entities or “Illuminance” entity. The installer identifies this model as `Yandex Station Lite 2 (prune)`, and its HA name is `yandex-lite2-xxxxxx`. See [docs/lite2.md](https://github.com/Morvex885/pulsar/blob/main/docs/lite2.md) (in Russian).

### Lite

First-generation Station Lite (`station-micro`), based on contributor data. It has four microphones, audio and volume hardware like Mini 2, and a three-zone ring like Lite 2. There is no clock or light sensor, so there are no clock entities or “Illuminance” entity. The microphone button is momentary: like on Mini, it toggles software mute (“Microphones”), and there is no “Hardware mic mute” entity. The HA device name is `yandex-lite-xxxxxx`. See [docs/lite.md](https://github.com/Morvex885/pulsar/blob/main/docs/lite.md) (in Russian).

</details>

<details>
<summary>Station 2: panel and buttons</summary>

### Station 2

Contributor data ([#58](https://github.com/Morvex885/pulsar/pull/58)); see [docs/station2.md](https://github.com/Morvex885/pulsar/blob/main/docs/station2.md) (in Russian). The installer uses the armhf build: the speaker has a 64-bit kernel but 32-bit userland.

- The 88-LED panel replaces the ring. The light is named “Panel” and has its own effects; see [What appears in Home Assistant](#what-appears-in-home-assistant).
- Status, volume, timer, and microphone indications follow the outline around the logo. Music visualization uses the panel geometry; see [docs/station2.md, “LEDs and clock”](https://github.com/Morvex885/pulsar/blob/main/docs/station2.md#светодиоды-и-часы) (in Russian). The logo (the four center LEDs) is not part of those animations, but both “Panel” and `led_show` draw on it. When microphones are muted, a red wave around the outline replaces the light and music visualization for up to 600 ms, unless overridden by volume, assistant, error, or timer alarm indicators. The background then fades back in. While microphones are muted, the four logo LEDs glow dim red above any layer without obscuring the rest of the panel.
- No clock. The light sensor, hardware microphone switch, action button, and volume buttons are present.
- The device-tree codename `station-midi` is Station 2's internal name. The retail Station Midi uses `cucumber`.
- Zigbee is not supported: this model's radio differs from Midi's.

</details>

<details>
<summary>Mini, Mini 2, Mini 3 and Mini 3 Pro</summary>

### Mini 2

The installer uses the armhf build: 64-bit kernel, 32-bit userland.

- The HA voice flow, playback (including Sendspin), six-LED ring, buttons, and microphone mute were tested on an early daemon version ([#9](https://github.com/Morvex885/pulsar/pull/9)). No logo or Zigbee.
- Mini 2 uses the Lite 2 models for wake word detection.
- Some units lack the clock and light sensor. The unit from #9 (firmware 0.369) has neither, likely because it is the no-clock variant. The [wiki](https://hackalice.me/devices/station-mini2/) (in Russian) lists versions with and without a clock. The unit from [#38](https://github.com/Morvex885/pulsar/issues/38) (0.372) has both.

### Mini 3

Experimental profile: see [docs/mini3.md](https://github.com/Morvex885/pulsar/blob/main/docs/mini3.md) (in Russian). The light sensor is present; the clock is available if a display is detected at startup.

### Mini 3 Pro

Experimental profile based on contributor data ([#52](https://github.com/Morvex885/pulsar/pull/52)); see [docs/mini3pro.md](https://github.com/Morvex885/pulsar/blob/main/docs/mini3pro.md) (in Russian). The installer uses the aarch64 build. This model has a 16-LED ring, a logo, a clock, and a light sensor. A Zigbee module is present but pulsar does not use it. Automatic startup after reboot does not persist on all firmware versions; see [docs/mini3pro.md, “Userland and storage”](https://github.com/Morvex885/pulsar/blob/main/docs/mini3pro.md#userland-и-хранилище) (in Russian).

### Mini

Contributor data ([#35](https://github.com/Morvex885/pulsar/pull/35)). The installer uses the armhf build.

- No clock, light sensor, hardware MUTE switch, TALK button, volume buttons, logo, or Zigbee. There are no clock entities, “Illuminance” entity, or “Button” event. The ring has six LEDs.
- The microphone button toggles software mute. It is saved to disk immediately and persists across restarts. On the speaker, you can start a conversation only with a wake word.
- Volume is controlled in software (HA, voice, or Sendspin) and follows the same dB curve as softvol on other models. A 5% step is about 2.5 dB, so 6% in HA is as quiet as on Midi.
- The Sendspin pairing code is shown only in the log. USB playback and AirPlay reception are not supported.

</details>

## Limitations and risks

- Until HA writes an encryption key, the unencrypted API is open to anyone on the network. Add the speaker to HA immediately after installation or set a key with `ctl.sh api-key`.
- The speaker still uses the firmware's DNS (`unbound`) and NTP, which are configured with Yandex servers, and remains linked to the Yandex account.
- pulsar does not block or monitor Yandex firmware updates. Protection from OTA updates is up to the device owner and the rooting method. A firmware update may replace the system partition, removing pulsar's startup script (`/etc/init.d/S99zpulsar`) and modifications from rooting. Run the installer again to restore automatic startup if root access survived.

<details>
<summary>Zigbee, SSH and model limitations</summary>

- Zigbee is experimental: no authentication on port 6638, no install code or Green Power, and pulsar does not use the Yandex network or its devices. A router joins any open network; see [Zigbee](#zigbee-midi). Lite, Lite 2, Mini 2, Mini 3, and Mini have no Zigbee. The Mini 3 Pro module is not used, and Station 2 Zigbee is not supported.
- SSH allows root login without a password. Use only on a trusted network; see [SSH](#ssh-optional).
- Support information for Mini, Mini 2, Mini 3, Mini 3 Pro, Lite, Lite 2 with the `prune` board, and Station 2 comes from contributors. For Mini limitations, see [Mini](#mini).
- The reply voice is set in Home Assistant's TTS settings; see the [Pulsar integration](#pulsar-integration).

</details>

## Development

<details>
<summary>Architecture, building and documentation (in Russian)</summary>

A small native daemon replaces the stock Yandex stack (`maind`) on the speaker. It talks to Home Assistant over the ESPHome Native API and appears in HA as a regular ESPHome device. It also acts as a native [Sendspin](https://www.sendspin-audio.com/) player for [Music Assistant](https://music-assistant.io/).

- **Wake words** — Yandex's own firmware models for «Алиса» (Alisa), «Яндекс» (Yandex), and others (including «Ясмина», Yasmina, on Lite 2 and Mini 2). The firmware's noise and echo cancellation (VQE) uses the built-in microphones (4 on Midi, Station 2, Lite, Mini 2, and Mini; 2 on Lite 2; 3 on Mini 3 and Mini 3 Pro) and removes audio from the device's own speakers.
- **Speakers** — HTTP streams play through the firmware's GStreamer, with volume controlled through ALSA.

The repository does not distribute any proprietary Yandex libraries. The daemon loads them from the speaker itself at runtime.

Build from source only on Linux or WSL2. For tools and versions, see [docs/development.md, “Build”](https://github.com/Morvex885/pulsar/blob/main/docs/development.md#сборка) (in Russian). [docs/](https://github.com/Morvex885/pulsar/tree/main/docs) (in Russian) covers daemon internals, Station hardware, Zigbee, and on-device test procedures. Repository rules and procedures for developers and agents are in [AGENTS.md](https://github.com/Morvex885/pulsar/blob/main/AGENTS.md) (in Russian) and [.agents/skills/](https://github.com/Morvex885/pulsar/tree/main/.agents/skills) (in Russian).

</details>

## License

<details>
<summary>GNU AGPL-3.0 and component licenses</summary>

[GNU AGPL-3.0](LICENSE). The Zigbee radio firmware (`radio/`) is based on the Telink Zigbee SDK, and both are distributed under the Apache License 2.0. Third-party libraries downloaded at build time are distributed under their own licenses: sendspin-cpp, ArduinoJson, noise-c, IXWebSocket, micro-flac, micro-opus, dropbear, OpenSSH. The installer is written in Go (standard library and `golang.org/x/net`, BSD license). The archives do not include `adb`: the installer downloads Android SDK Platform-Tools from Google under Google's terms.

</details>

[Back to top ↑](#pulsar)
