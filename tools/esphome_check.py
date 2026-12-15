#!/usr/bin/env python3

import argparse
import asyncio
import dataclasses
import enum
import sys
import time

from aioesphomeapi import (
    APIClient,
    MediaPlayerCommand,
    MediaPlayerState,
    UpdateCommand,
    VoiceAssistantEventType,
    VoiceAssistantTimerEventType,
)
from aioesphomeapi.core import TimeoutAPIError

from i18n import tr

MASKED_DEVICE_INFO = {"project_version", "compilation_time", "mac_address"}
# object_id -> masked fields of its state
MASKED_STATES = {
    "ip_address": {"state", "missing_state"},
    "wifi_signal": {"state", "missing_state"},
    "version": {"state"},
    "uptime": {"state"},
    "illuminance": {"state"},
}
FAILURES = []


def fmt(v):
    if isinstance(v, float):
        return f"{v:.6g}"
    if isinstance(v, enum.Enum):
        return f"{type(v).__name__}.{v.name}"
    if dataclasses.is_dataclass(v) and not isinstance(v, type):
        return "{" + ", ".join(f"{k}={fmt(x)}" for k, x in sorted(vars_of(v).items())) + "}"
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(fmt(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{" + ", ".join(f"{k}={fmt(x)}" for k, x in sorted(v.items())) + "}"
    return repr(v)


def vars_of(obj):
    return {f.name: getattr(obj, f.name) for f in dataclasses.fields(obj)}


def line(obj, mask=()):
    fields = vars_of(obj)
    return type(obj).__name__ + " " + " ".join(
        f"{k}={'*' if k in mask else fmt(v)}" for k, v in sorted(fields.items())
    )


async def connect(args):
    client = APIClient(args.host, args.port, None, noise_psk=args.psk or None, client_info="esphome_check")
    await client.connect(login=True)
    return client


async def collect_states(client, keys, settle=0.5, limit=5.0):
    """First state of every key, in arrival order (initial states of SubscribeStates)."""
    states = {}
    changed = asyncio.Event()

    def on_state(s):
        if s.key not in states:
            states[s.key] = s
            changed.set()

    client.subscribe_states(on_state)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + limit
    while loop.time() < deadline and not keys <= set(states):
        changed.clear()
        try:
            await asyncio.wait_for(changed.wait(), settle)
        except asyncio.TimeoutError:
            break
    return list(states.values())


async def cmd_dump(client, args):
    info = await client.device_info()
    print(line(info, MASKED_DEVICE_INFO if args.mask else ()))
    entities, services = await client.list_entities_services()
    by_key = {}
    for e in entities:
        print(line(e))
        by_key[e.key] = e
    for s in services:
        print(line(s))
    # Events (button) have no initial state.
    keys = {e.key for e in entities if type(e).__name__ != "EventInfo"}
    for s in await collect_states(client, keys):
        oid = by_key[s.key].object_id if s.key in by_key else "?"
        masked = MASKED_STATES.get(oid, set()) if args.mask else ()
        print(f"{oid}: " + line(s, masked))


async def cmd_commands(client, args):
    # Строки успешного прогона используются для сравнения с эталоном.
    entities, services = await client.list_entities_services()
    ents = {e.object_id: e for e in entities}
    queue = asyncio.Queue()
    client.subscribe_states(queue.put_nowait)
    await asyncio.sleep(0.5)
    while not queue.empty():
        queue.get_nowait()

    async def echo(name, oid, send, timeout=2.0, expect=True):
        key = ents[oid].key
        send(key)
        try:
            while True:
                s = await asyncio.wait_for(queue.get(), timeout)
                if s.key == key:
                    print(f"{name}: {line(s)}")
                    if not expect:
                        FAILURES.append(tr("esphome_unexpected_echo", name=name))
                    return
        except asyncio.TimeoutError:
            if expect:
                note = tr("esphome_no_echo", name=name)
                print(note)
                FAILURES.append(note)
            else:
                print(f"{name}: no echo")

    await echo("switch", "microphones", lambda k: client.switch_command(k, False))
    await echo("switch", "microphones", lambda k: client.switch_command(k, True))
    # Models without a clock (Mini 2 on current firmware, Mini) have no clock entities.
    if "clock_brightness" in ents:
        await echo("number", "clock_brightness", lambda k: client.number_command(k, 150))
    await echo("number", "led_speed", lambda k: client.number_command(k, 1.5))
    if "clock_face" in ents:
        await echo("select", "clock_face", lambda k: client.select_command(k, ents["clock_face"].options[-1]))
    # Not an option of the select: refused, no echo expected.
    await echo(
        "select", "music_visualization", lambda k: client.select_command(k, "no such style"), 1.0, expect=False
    )
    if "clock_text" in ents:
        await echo("text", "clock_text", lambda k: client.text_command(k, "Привет"))
    await echo("media", "media_player", lambda k: client.media_player_command(k, volume=0.2))
    await echo("media", "media_player", lambda k: client.media_player_command(k, command=MediaPlayerCommand.PAUSE))
    # Станция 2 публикует лампу как «panel», остальные модели — как «ring».
    light = "ring" if "ring" in ents else "panel"
    await echo("light", light, lambda k: client.light_command(k, state=True, brightness=0.5, rgb=(1.0, 0.5, 0.0)))
    await echo("light", light, lambda k: client.light_command(k, effect=ents[light].effects[-1]))
    # Joins whatever Zigbee network permits joining when the daemon runs the router role.
    if "zigbee_join" in ents and args.zigbee_join:
        await echo("button", "zigbee", lambda k: client.button_command(ents["zigbee_join"].key))
    client.update_command(ents["firmware"].key, UpdateCommand.CHECK)
    print("update: check sent")
    svc = {s.name: s for s in services}
    if "clock_show_text" in svc:
        await client.execute_service(svc["clock_show_text"], {"text": "Hi", "seconds": 5})
        print("action: clock_show_text sent")
    if "led_show" in svc:
        await client.execute_service(svc["led_show"], {"effect": "None", "color": "#00ff00", "seconds": 3})
        print("action: led_show sent")
    cfg = await client.get_voice_assistant_configuration(5.0)
    print("voice config: " + line(cfg))
    await asyncio.sleep(0.5)


async def cmd_voice_fake(client, args):
    done = asyncio.Event()
    audio = {"chunks": 0, "bytes": 0}

    async def start(conversation_id, flags, settings, wake_word_phrase):
        print(tr("esphome_start_settings", phrase=wake_word_phrase, flags=flags, settings=fmt(settings)))
        E = VoiceAssistantEventType

        async def pipeline():
            await asyncio.sleep(0.2)
            client.send_voice_assistant_event(E.VOICE_ASSISTANT_RUN_START, None)
            await asyncio.sleep(0.8)
            client.send_voice_assistant_event(E.VOICE_ASSISTANT_STT_END, {"text": "test"})
            client.send_voice_assistant_event(E.VOICE_ASSISTANT_INTENT_END, {"conversation_id": "c1"})
            client.send_voice_assistant_event(E.VOICE_ASSISTANT_TTS_END, {"url": args.tts_url})
            client.send_voice_assistant_event(E.VOICE_ASSISTANT_RUN_END, None)
            print(tr("esphome_events_sent"))

        asyncio.get_running_loop().create_task(pipeline())
        return 0  # audio over the API

    async def stop(abort):
        print(tr("esphome_audio_stop", abort=abort, chunks=audio["chunks"], bytes=audio["bytes"]))
        done.set()

    async def handle_audio(data, *_):
        audio["chunks"] += 1
        audio["bytes"] += len(data)

    client.subscribe_voice_assistant(handle_start=start, handle_stop=stop, handle_audio=handle_audio)
    try:
        await asyncio.wait_for(done.wait(), args.seconds)
    except asyncio.TimeoutError:
        print(tr("esphome_audio_no_stop", seconds=args.seconds, chunks=audio["chunks"], bytes=audio["bytes"]))
        FAILURES.append(tr("esphome_voice_no_stop"))
    await asyncio.sleep(1.5)


async def cmd_announce(client, args):
    # AnnounceFinished goes to the voice pipeline owner only: subscribe first, as HA does.
    async def start(*_):
        return 0

    async def stop(*_):
        pass

    async def handle_audio(*_):
        pass

    client.subscribe_voice_assistant(handle_start=start, handle_stop=stop, handle_audio=handle_audio)
    await asyncio.sleep(0.3)
    resp = await client.send_voice_assistant_announcement_await_response(
        args.media_url, args.seconds, text=args.text, start_conversation=args.start_conversation
    )
    print(tr("esphome_announce_finished", data=line(resp)))


async def cmd_timer(client, args):
    ev = VoiceAssistantTimerEventType["VOICE_ASSISTANT_TIMER_" + args.event.upper()]
    client.send_voice_assistant_timer_event(ev, args.id, args.name, args.seconds, args.seconds, args.event != "finished")
    await asyncio.sleep(0.5)
    print(tr("esphome_timer_sent", event=args.event))


async def cmd_set_key(client, args):
    ok = await client.noise_encryption_set_key(args.key.encode())
    print(f"set-key: success={ok}")


async def cmd_wake_word(client, args):
    try:
        before = await client.get_voice_assistant_configuration(5.0)
    except TimeoutAPIError:
        FAILURES.append(tr("esphome_wake_no_initial_config"))
        return
    if args.wake_id in before.active_wake_words:
        FAILURES.append(
            tr("esphome_wake_already_active", id=args.wake_id)
        )
        return
    await client.set_voice_assistant_configuration([args.wake_id])
    try:
        cfg = await client.get_voice_assistant_configuration(5.0)
    except TimeoutAPIError:
        FAILURES.append(tr("esphome_wake_no_config", id=args.wake_id))
        return
    active = list(cfg.active_wake_words)
    print(f"voice config: active={','.join(active)}")
    if active != [args.wake_id]:
        FAILURES.append(tr("esphome_wake_active", id=args.wake_id, active=active))


class Watch:
    """Every state the device sends, per key, with a counter to wait for a new one."""

    def __init__(self, client):
        self.latest = {}
        self.history = {}
        self.seq = {}
        self.event = asyncio.Event()
        client.subscribe_states(self._on_state)

    def _on_state(self, s):
        self.latest[s.key] = s
        self.history.setdefault(s.key, []).append(s)
        self.seq[s.key] = self.seq.get(s.key, 0) + 1
        self.event.set()

    async def until(self, key, pred, timeout, after=None):
        """First state of `key` matching `pred` (only states after the `after` count if given)."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            s = self.latest.get(key)
            if s is not None and (after is None or self.seq.get(key, 0) > after) and pred(s):
                return s
            left = deadline - loop.time()
            if left <= 0:
                return None
            self.event.clear()
            try:
                await asyncio.wait_for(self.event.wait(), left)
            except asyncio.TimeoutError:
                return None


async def entities_of(client):
    entities, services = await client.list_entities_services()
    return {e.object_id: e for e in entities}, {s.name: s for s in services}


async def expect(w, name, key, send, pred, timeout=3.0):
    """Sends, then waits for a new state of `key` matching `pred`."""
    before = w.seq.get(key, 0)
    send()
    s = await w.until(key, pred, timeout, after=before)
    if s is None:
        last = w.latest.get(key)
        print(tr("esphome_expect_fail", name=name, last=line(last) if last else tr("esphome_state_none")))
        FAILURES.append(name)
    else:
        print(f"{name}: {line(s)}")
    return s


async def clock_switches_on(client, w, ents):
    """Включает clock_display и clock_spoken_numbers; возвращает (oid, key, состояние до), None — сущности нет."""
    oids = ("clock_display", "clock_spoken_numbers")
    missing = [oid for oid in oids if oid not in ents]
    if missing:
        FAILURES.append(tr("esphome_spoken_numbers_missing", entities=", ".join(missing)))
        return None
    saved = []
    for oid in oids:
        key = ents[oid].key
        saved.append((oid, key, w.latest.get(key)))
        await expect(w, tr("esphome_switch_set", entity=oid, value=True), key, lambda: client.switch_command(key, True), lambda s: s.state)
    return saved


async def clock_switches_restore(client, w, saved):
    for oid, key, orig in saved:
        if orig is not None:
            v = orig.state
            await expect(w, tr("esphome_switch_restore", entity=oid, value=v), key, lambda: client.switch_command(key, v), lambda s: s.state == v)


async def cmd_scenario_voice(client, args):
    w = Watch(client)
    ents, _ = await entities_of(client)
    saved = []
    if args.spoken_numbers:
        await asyncio.sleep(0.8)
        saved = await clock_switches_on(client, w, ents)
        if saved is None:
            return
    try:
        await voice_case(client, w, ents, args)
    finally:
        await clock_switches_restore(client, w, saved)


async def voice_case(client, w, ents, args):
    media = ents["media_player"].key
    E = VoiceAssistantEventType
    starts = []
    stops = []
    audio = {"chunks": 0}
    run_done = asyncio.Event()

    async def pipeline():
        await asyncio.sleep(0.3)
        client.send_voice_assistant_event(E.VOICE_ASSISTANT_RUN_START, None)
        print(tr("esphome_listen", seconds=args.listen_s))
        await asyncio.sleep(args.listen_s)
        client.send_voice_assistant_event(E.VOICE_ASSISTANT_STT_END, {"text": "test"})
        client.send_voice_assistant_event(E.VOICE_ASSISTANT_INTENT_START, None)
        print(tr("esphome_think", seconds=args.think_s, chunks=audio["chunks"]))
        await asyncio.sleep(args.think_s)
        client.send_voice_assistant_event(
            E.VOICE_ASSISTANT_INTENT_END,
            {"conversation_id": "c1", "continue_conversation": "0", "speech": args.speech_text},
        )
        client.send_voice_assistant_event(E.VOICE_ASSISTANT_TTS_START, {"text": args.speech_text})
        client.send_voice_assistant_event(E.VOICE_ASSISTANT_TTS_END, {"url": args.tts_url})
        client.send_voice_assistant_event(E.VOICE_ASSISTANT_RUN_END, None)
        print(tr("esphome_speak"))
        run_done.set()

    async def start(conversation_id, flags, settings, wake_word_phrase):
        starts.append(wake_word_phrase)
        print(tr("esphome_voice_start", count=len(starts), phrase=wake_word_phrase, flags=flags))
        if len(starts) == 1:
            asyncio.get_running_loop().create_task(pipeline())
        return 0

    async def stop(abort):
        stops.append(abort)
        print(tr("esphome_voice_stop", abort=abort))

    async def handle_audio(data, *_):
        audio["chunks"] += 1

    client.subscribe_voice_assistant(handle_start=start, handle_stop=stop, handle_audio=handle_audio)
    await asyncio.sleep(0.5)
    print(tr("esphome_announce_continue", url=args.media_url))
    resp = await client.send_voice_assistant_announcement_await_response(
        args.media_url, args.seconds, text="scenario-voice", start_conversation=True
    )
    print(tr("esphome_announce_finished", data=line(resp)))
    if not resp.success:
        FAILURES.append(tr("esphome_announce_incomplete"))
    seen = [s.state for s in w.history.get(media, [])]
    if MediaPlayerState.ANNOUNCING not in seen:
        FAILURES.append(tr("esphome_announce_no_state"))
    try:
        await asyncio.wait_for(run_done.wait(), 5.0 + args.listen_s + args.think_s)
    except asyncio.TimeoutError:
        FAILURES.append(tr("esphome_voice_no_start"))
        return
    await asyncio.sleep(args.speak_s)
    print(tr("esphome_after_answer", starts=len(starts), stops=stops, chunks=audio["chunks"]))
    if starts and starts[0]:
        FAILURES.append(tr("esphome_voice_unexpected_phrase", phrase=starts[0]))
    if len(starts) != 1:
        FAILURES.append(tr("esphome_voice_start_count", count=len(starts)))
    if audio["chunks"] == 0:
        FAILURES.append(tr("esphome_voice_no_audio"))
    s = w.latest.get(media)
    print(tr("esphome_media_readback", data=line(s) if s else tr("esphome_state_none")))
    if s is None or s.state != MediaPlayerState.IDLE:
        FAILURES.append(tr("esphome_voice_media_not_idle"))


async def cmd_scenario_timer(client, args):
    T = VoiceAssistantTimerEventType
    total = args.seconds
    client.send_voice_assistant_timer_event(T.VOICE_ASSISTANT_TIMER_STARTED, args.id, args.name, total, total, True)
    print(tr("esphome_timer_started", total=total, hold=args.hold_s))
    await asyncio.sleep(args.hold_s)
    left = max(total - int(args.hold_s), 1)
    client.send_voice_assistant_timer_event(T.VOICE_ASSISTANT_TIMER_UPDATED, args.id, args.name, total, left, True)
    await asyncio.sleep(1.0)
    client.send_voice_assistant_timer_event(T.VOICE_ASSISTANT_TIMER_FINISHED, args.id, args.name, total, 0, False)
    print(tr("esphome_timer_finished", seconds=args.ring_s))
    await asyncio.sleep(args.ring_s)


async def cmd_scenario_media(client, args):
    w = Watch(client)
    ents, _ = await entities_of(client)
    key = ents["media_player"].key
    await asyncio.sleep(0.5)
    start = w.latest.get(key)
    restore = min(start.volume if start else 0.2, 0.2)
    S = MediaPlayerState
    C = MediaPlayerCommand
    target = args.media_volume

    def cmd(**kw):
        return lambda: client.media_player_command(key, **kw)

    await expect(w, tr("esphome_media_play"), key, cmd(media_url=args.media_url), lambda s: s.state == S.PLAYING, 15)
    await asyncio.sleep(args.hold_s)
    await expect(w, tr("esphome_media_pause"), key, cmd(command=C.PAUSE), lambda s: s.state == S.PAUSED, 5)
    await expect(w, tr("esphome_media_resume"), key, cmd(command=C.PLAY), lambda s: s.state == S.PLAYING, 5)
    await expect(w, tr("esphome_media_volume", volume=f"{target:g}"), key, cmd(volume=target), lambda s: abs(s.volume - target) < 0.01)
    await expect(w, tr("esphome_media_mute"), key, cmd(command=C.MUTE), lambda s: s.muted)
    await expect(w, tr("esphome_media_unmute"), key, cmd(command=C.UNMUTE), lambda s: not s.muted)
    await expect(w, tr("esphome_media_volume", volume=f"{restore:.2f}"), key, cmd(volume=restore), lambda s: abs(s.volume - restore) < 0.01)
    await expect(w, tr("esphome_media_stop"), key, cmd(command=C.STOP), lambda s: s.state == S.IDLE, 5)


async def cmd_scenario_entities(client, args):
    w = Watch(client)
    ents, svcs = await entities_of(client)
    await asyncio.sleep(0.8)
    k = {oid: e.key for oid, e in ents.items()}
    orig = {oid: w.latest.get(key) for oid, key in k.items()}
    restore = []

    def st(oid):
        return orig[oid].state if orig.get(oid) is not None else None

    switches = ["microphones", "clock_display", "clock_spoken_numbers", "nearest_station_answers", "voice_indication"]
    if "hardware_mic_mute" in k and st("hardware_mic_mute"):
        # Under the mute button's mute "on" is refused: the switch comes back off.
        await expect(w, tr("esphome_mic_muted"), k["microphones"], lambda: client.switch_command(k["microphones"], True), lambda s: not s.state)
        switches.remove("microphones")
    if "clock_auto_brightness" in k:  # only when the light sensor opened at start
        switches.append("clock_auto_brightness")
    for oid in switches:
        if oid not in k:
            continue
        cur = bool(st(oid))
        await expect(w, tr("esphome_switch_set", entity=oid, value=not cur), k[oid], lambda o=oid, v=not cur: client.switch_command(k[o], v), lambda s, v=not cur: s.state == v)
        restore.append((tr("esphome_switch_restore", entity=oid, value=cur), k[oid], lambda o=oid, v=cur: client.switch_command(k[o], v), lambda s, v=cur: s.state == v))
    cur = bool(st("auto_update"))
    await expect(w, tr("esphome_auto_update_unchanged", value=cur), k["auto_update"], lambda: client.switch_command(k["auto_update"], cur), lambda s: s.state == cur)

    for oid, value, want in [
        ("clock_brightness", 150, 100.0),
        ("clock_brightness", 42.0, 42.0),
        ("clock_text_speed", 333, 350.0),
        ("led_speed", 9.0, 4.0),
        ("led_speed", 1.5, 1.5),
        ("followup_duration", 50.0, 10.0),
        ("followup_duration", 7.6, 8.0),
        ("command_start_offset", 500.0, 200.0),
        ("command_start_offset", -30.0, -30.0),
        ("microphone_gain", 99.0, 40.0),
        ("microphone_gain", 33.6, 34.0),
    ]:
        if oid not in k:
            continue
        await expect(w, tr("esphome_number_clamp", entity=oid, sent=value, expected=want), k[oid], lambda o=oid, v=value: client.number_command(k[o], v), lambda s, x=want: abs(s.state - x) < 1e-3)
    for oid in ["clock_brightness", "clock_text_speed", "led_speed", "followup_duration", "command_start_offset", "microphone_gain"]:
        if st(oid) is not None:
            v = st(oid)
            restore.append((tr("esphome_number_restore", entity=oid, value=v), k[oid], lambda o=oid, x=v: client.number_command(k[o], x), lambda s, x=v: abs(s.state - x) < 1e-3))

    for oid in ["clock_face", "music_visualization", "case_color", "clock_music", "clock_format"]:
        if oid not in k:
            continue
        opts = ents[oid].options
        cur = st(oid)
        other = next((o for o in reversed(opts) if o != cur), cur)
        await expect(w, tr("esphome_select_set", entity=oid, value=other), k[oid], lambda o=oid, v=other: client.select_command(k[o], v), lambda s, v=other: s.state == v)
        if cur is not None:
            restore.append((tr("esphome_select_restore", entity=oid, value=cur), k[oid], lambda o=oid, v=cur: client.select_command(k[o], v), lambda s, v=cur: s.state == v))
    if "zigbee_role" in k:
        cur = st("zigbee_role")
        await expect(w, tr("esphome_zigbee_role_unchanged", value=cur), k["zigbee_role"], lambda: client.select_command(k["zigbee_role"], cur), lambda s: s.state == cur)
        z = w.latest.get(k.get("zigbee"))
        print(tr("esphome_zigbee_readback", data=line(z) if z else tr("esphome_state_none")))

    if "clock_text" in k:
        text = st("clock_text") or ""
        await expect(w, tr("esphome_clock_text_set"), k["clock_text"], lambda: client.text_command(k["clock_text"], "Тест"), lambda s: s.state == "Тест")
        restore.append((tr("esphome_clock_text_restore", text=text), k["clock_text"], lambda: client.text_command(k["clock_text"], text), lambda s: s.state == text))

    # Станция 2 публикует лампу как «panel», остальные модели — как «ring».
    light = "ring" if "ring" in k else "panel"
    ring = orig.get(light)
    await expect(w, tr("esphome_light_on", light=light), k[light], lambda: client.light_command(k[light], state=True, brightness=0.4, rgb=(0.0, 0.5, 1.0)), lambda s: s.state and abs(s.brightness - 0.4) < 0.01)
    await expect(w, tr("esphome_light_effect", light=light), k[light], lambda: client.light_command(k[light], effect=ents[light].effects[-1]), lambda s: s.effect == ents[light].effects[-1])
    if ring is not None:
        restore.append((
            tr("esphome_light_restored", light=light),
            k[light],
            lambda: client.light_command(k[light], state=ring.state, brightness=ring.brightness, rgb=(ring.red, ring.green, ring.blue), effect=ring.effect or "None"),
            lambda s: s.state == ring.state,
        ))

    for name, data, needs in [
        ("clock_show_text", {"text": "Hi", "seconds": 3}, "clock_text"),
        ("clock_show_face", {"face": ents["clock_face"].options[-1], "seconds": 3} if "clock_face" in ents else None, "clock_face"),
        ("led_show", {"effect": "", "color": "#00ff00", "seconds": 3}, None),
        ("led_show", {"effect": "", "color": "", "seconds": 0}, None),
    ]:
        if needs is not None and needs not in k:
            continue
        if name in svcs:
            await client.execute_service(svcs[name], data)
            print(tr("esphome_action_sent", name=name, data=data))
            await asyncio.sleep(0.5)
        else:
            FAILURES.append(tr("esphome_action_missing", name=name))

    for name, key, send, pred in restore:
        await expect(w, name, key, send, pred)

    if "language" in ents:
        await check_language(client, w, ents["language"])


async def check_language(client, w, entity):
    key = entity.key
    initial = await w.until(key, lambda s: not s.missing_state, 3.0)
    if initial is None:
        FAILURES.append(tr("esphome_language_no_initial_state"))
        return
    other = next((option for option in entity.options if option != initial.state), None)
    if other is None:
        FAILURES.append(tr("esphome_language_no_alternate", value=initial.state))
        return
    try:
        await expect(
            w, tr("esphome_select_set", entity="language", value=other), key,
            lambda: client.select_command(key, other), lambda s: s.state == other,
        )
    finally:
        await expect(
            w, tr("esphome_select_restore", entity="language", value=initial.state), key,
            lambda: client.select_command(key, initial.state), lambda s: s.state == initial.state,
        )


async def cmd_scenario_followup(client, args):
    w = Watch(client)
    ents, _ = await entities_of(client)
    await asyncio.sleep(0.8)
    if "followup_duration" not in ents:
        FAILURES.append(tr("esphome_followup_no_entity"))
        return
    key = ents["followup_duration"].key
    orig = w.latest.get(key)
    n = 0 if args.case == "off" else args.followup_s
    saved = []
    if args.spoken_numbers:
        saved = await clock_switches_on(client, w, ents)
        if saved is None:
            return
    await expect(w, tr("esphome_number_set", entity="followup_duration", value=n), key, lambda: client.number_command(key, n), lambda s: abs(s.state - n) < 1e-3)
    try:
        await followup_case(client, w, key, args, n)
    finally:
        if orig is not None:
            v = orig.state
            await expect(w, tr("esphome_number_restore", entity="followup_duration", value=v), key, lambda: client.number_command(key, v), lambda s: abs(s.state - v) < 1e-3)
        await clock_switches_restore(client, w, saved)


async def followup_case(client, w, key, args, n):
    loop = asyncio.get_running_loop()
    E = VoiceAssistantEventType
    starts = []
    stops = []
    t0 = None

    def rel(t):
        return f"{t - t0:+.2f} s" if t0 is not None else tr("esphome_followup_before_t0")

    def send(ev, data=None):
        client.send_voice_assistant_event(ev, data)

    async def until(pred, timeout):
        deadline = loop.time() + timeout
        while not pred():
            if loop.time() >= deadline:
                return False
            await asyncio.sleep(0.05)
        return True

    async def sleep_until(t):
        await asyncio.sleep(max(0.0, t - loop.time()))

    async def start(conversation_id, flags, settings, wake_word_phrase):
        starts.append(loop.time())
        print(tr("esphome_followup_start", count=len(starts), phrase=wake_word_phrase, time=rel(starts[-1])))
        if len(starts) == 2 and wake_word_phrase:
            FAILURES.append(tr("esphome_followup_unexpected_phrase", phrase=wake_word_phrase))
        return 0

    async def stop(abort):
        stops.append(loop.time())
        print(tr("esphome_followup_stop", abort=abort, time=rel(stops[-1])))

    async def handle_audio(data, *_):
        pass

    client.subscribe_voice_assistant(handle_start=start, handle_stop=stop, handle_audio=handle_audio)
    await asyncio.sleep(0.5)
    print(tr("esphome_announce_continue", url=args.media_url))
    resp = await client.send_voice_assistant_announcement_await_response(
        args.media_url, args.seconds, text="scenario-followup", start_conversation=True
    )
    print(tr("esphome_announce_finished", data=line(resp)))
    if not await until(lambda: len(starts) >= 1, 5.0):
        FAILURES.append(tr("esphome_followup_no_start"))
        return

    # Первый run: HA просит продолжить разговор.
    await asyncio.sleep(0.3)
    send(E.VOICE_ASSISTANT_RUN_START)
    send(E.VOICE_ASSISTANT_STT_START)
    await asyncio.sleep(0.5)
    if args.case != "no-vad":
        send(E.VOICE_ASSISTANT_STT_VAD_START)
    await asyncio.sleep(0.5)
    send(E.VOICE_ASSISTANT_STT_VAD_END)
    send(E.VOICE_ASSISTANT_STT_END, {"text": "test"})
    send(E.VOICE_ASSISTANT_INTENT_START)
    await asyncio.sleep(0.3)
    send(E.VOICE_ASSISTANT_INTENT_END, {"conversation_id": "c1", "continue_conversation": "1", "speech": args.speech_text})
    send(E.VOICE_ASSISTANT_TTS_START, {"text": args.speech_text})
    send(E.VOICE_ASSISTANT_TTS_END, {"url": args.tts_url})
    send(E.VOICE_ASSISTANT_RUN_END)
    print(tr("esphome_followup_first_run"))

    if args.case == "off":
        await asyncio.sleep(5.0)
        if len(starts) != 1:
            FAILURES.append(tr("esphome_followup_start_count", case=args.case, count=len(starts), expected=1))
        return
    if not await until(lambda: len(starts) >= 2, 10.0):
        FAILURES.append(tr("esphome_followup_no_second_start"))
        return

    # Follow-up-реплика: окно отсчитывается от STT_START.
    await asyncio.sleep(0.3)
    send(E.VOICE_ASSISTANT_RUN_START)
    send(E.VOICE_ASSISTANT_STT_START)
    t0 = loop.time()
    print(tr("esphome_followup_second_run"))
    no_text = {"code": "stt-no-text-recognized", "message": "No text recognized"}

    if args.case == "speech":
        await sleep_until(t0 + n - 0.5)
        send(E.VOICE_ASSISTANT_STT_VAD_START)
        print(tr("esphome_followup_vad_start", time=rel(loop.time())))
        await sleep_until(t0 + n + 3)
        if stops:
            FAILURES.append(tr("esphome_followup_stop_after_speech", time=rel(stops[0])))
        send(E.VOICE_ASSISTANT_STT_VAD_END)
        send(E.VOICE_ASSISTANT_STT_END, {"text": "test"})
        send(E.VOICE_ASSISTANT_INTENT_START)
        send(E.VOICE_ASSISTANT_INTENT_END, {"conversation_id": "c1", "continue_conversation": "0"})
        send(E.VOICE_ASSISTANT_TTS_START, {"text": "ok"})
        send(E.VOICE_ASSISTANT_TTS_END, {"url": args.tts_url})
        send(E.VOICE_ASSISTANT_RUN_END)
        await asyncio.sleep(5.0)
        if len(starts) != 2:
            FAILURES.append(tr("esphome_followup_start_count", case=args.case, count=len(starts), expected=2))
    elif args.case == "silence":
        await until(lambda: stops, n + 4)
        if not stops:
            FAILURES.append(tr("esphome_followup_no_stop", case=args.case))
        elif not n + 0.5 <= stops[0] - t0 <= n + 2:
            FAILURES.append(tr("esphome_followup_wrong_stop_time", time=rel(stops[0]), min=n + 0.5, max=n + 2))
        send(E.VOICE_ASSISTANT_ERROR, no_text)
        send(E.VOICE_ASSISTANT_RUN_END)
    elif args.case == "no-text":
        await sleep_until(t0 + 1.5)
        send(E.VOICE_ASSISTANT_STT_VAD_END)
        send(E.VOICE_ASSISTANT_ERROR, no_text)
        send(E.VOICE_ASSISTANT_RUN_END)
        await asyncio.sleep(n + 2)
        if stops:
            FAILURES.append(tr("esphome_followup_unexpected_stop", time=rel(stops[0])))
    elif args.case == "no-vad":
        await sleep_until(t0 + n + 3)
        if stops:
            FAILURES.append(tr("esphome_followup_no_vad_stop", time=rel(stops[0])))
        send(E.VOICE_ASSISTANT_STT_VAD_END)
        send(E.VOICE_ASSISTANT_ERROR, no_text)
        send(E.VOICE_ASSISTANT_RUN_END)
        await asyncio.sleep(1.0)
    elif args.case == "set-zero":
        await sleep_until(t0 + 1)
        t_set = loop.time()
        await expect(w, tr("esphome_number_during_wait"), key, lambda: client.number_command(key, 0), lambda s: s.state == 0)
        await until(lambda: stops, 3.0)
        if not stops:
            FAILURES.append(tr("esphome_followup_no_stop", case=args.case))
        elif stops[0] - t_set > 1.5:
            FAILURES.append(tr("esphome_followup_zero_stop", delay=stops[0] - t_set))
        send(E.VOICE_ASSISTANT_RUN_END)
    print(f"starts={len(starts)} stops={[rel(t) for t in stops]}")


# Values the daemon keeps as sent (inside its clamp, clock_text_speed in steps of 50).
PERSIST_VALUES = {
    "led_speed": [round(0.5 + 0.1 * i, 1) for i in range(36)],
    "clock_text_speed": [100.0 + 50 * i for i in range(39)],
}


async def cmd_scenario_persist(client, args):
    w = Watch(client)
    ents, _ = await entities_of(client)
    await asyncio.sleep(0.8)
    key = ents[args.entity].key
    values = PERSIST_VALUES[args.entity]
    v = None
    for i in range(args.count):
        v = values[i % len(values)]
        await expect(
            w,
            tr("esphome_persist_number", entity=args.entity, index=i + 1, value=v),
            key,
            lambda x=v: client.number_command(key, x),
            lambda s, x=v: abs(s.state - x) < 1e-3,
        )
        await asyncio.sleep(args.interval_ms / 1000)
    if v is not None:
        print(tr("esphome_persist_last", entity=args.entity, value=v, time=time.strftime("%H:%M:%S")))
    if not args.install:
        return
    # update_attempt=<tag> is written at once when the install starts; the install ends with the
    # daemon's exit (a test instance is not restarted: no supervisor).
    fw = ents["firmware"].key
    offer = await expect(
        w,
        tr("esphome_update_check"),
        fw,
        lambda: client.update_command(fw, UpdateCommand.CHECK),
        lambda s: s.latest_version and s.latest_version != s.current_version,
        30,
    )
    if offer is None:
        return
    started = await expect(
        w,
        tr("esphome_update_install", version=offer.latest_version, time=time.strftime("%H:%M:%S")),
        fw,
        lambda: client.update_command(fw, UpdateCommand.INSTALL),
        lambda s: s.in_progress,
        10,
    )
    if started is None:
        return
    done = await w.until(fw, lambda s: not s.in_progress or s.progress >= 100, args.install_s, after=w.seq[fw])
    print(tr("esphome_update_end", status=line(done) if done else tr("esphome_update_no_end", seconds=args.install_s), time=time.strftime("%H:%M:%S")))
    if done is None or not done.in_progress:
        FAILURES.append(tr("esphome_update_install_failed"))


COMMANDS = {
    "dump": cmd_dump,
    "commands": cmd_commands,
    "voice-fake": cmd_voice_fake,
    "announce": cmd_announce,
    "timer": cmd_timer,
    "set-key": cmd_set_key,
    "wake-word": cmd_wake_word,
    "scenario-voice": cmd_scenario_voice,
    "scenario-timer": cmd_scenario_timer,
    "scenario-media": cmd_scenario_media,
    "scenario-entities": cmd_scenario_entities,
    "scenario-persist": cmd_scenario_persist,
    "scenario-followup": cmd_scenario_followup,
}


# The running daemon's ESPHome API port (a test instance listens at PULSAR_PORT_OFFSET + 6053).
LIVE_API_PORT = 6053


async def main():
    p = argparse.ArgumentParser(description=tr("esphome_help"), formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--host", required=True)
    p.add_argument("--port", type=int, default=6053)
    p.add_argument("--psk", help=tr("esphome_help_psk"))
    p.add_argument("command", choices=COMMANDS)
    p.add_argument("--mask", action="store_true")
    p.add_argument("--tts-url", default="http://192.168.1.50:8123/api/tts_proxy/test.mp3")
    p.add_argument("--media-url", default="http://192.168.1.50:8123/local/test.mp3")
    p.add_argument("--media-volume", type=float, default=0.1, help=tr("esphome_help_media_volume"))
    p.add_argument("--text", default="")
    p.add_argument("--start-conversation", action="store_true")
    p.add_argument("--event", default="started", choices=["started", "updated", "cancelled", "finished"])
    p.add_argument("--seconds", type=int, help=tr("esphome_help_seconds"))
    p.add_argument("--id", default="t1")
    p.add_argument("--wake-id", help=tr("esphome_help_wake_id"))
    p.add_argument("--name", default="test")
    p.add_argument("--key", default="")
    p.add_argument("--zigbee-join", action="store_true", help=tr("esphome_help_zigbee_join"))
    p.add_argument("--listen-s", type=float, default=3.0)
    p.add_argument("--think-s", type=float, default=3.0)
    p.add_argument("--speak-s", type=float, default=8.0)
    p.add_argument("--hold-s", type=float, default=5.0)
    p.add_argument("--ring-s", type=float, default=5.0)
    p.add_argument("--entity", default="led_speed", choices=sorted(PERSIST_VALUES))
    p.add_argument("--count", type=int, default=20)
    p.add_argument("--interval-ms", type=int, default=50)
    p.add_argument("--install", action="store_true", help=tr("esphome_help_install"))
    p.add_argument("--install-s", type=float, default=300.0)
    p.add_argument("--allow-live-port", action="store_true", help=tr("esphome_help_live_port"))
    p.add_argument("--case", default="silence", choices=["speech", "silence", "no-text", "no-vad", "off", "set-zero"],
                   help=tr("esphome_help_case"))
    p.add_argument("--followup-s", type=int, default=3, help=tr("esphome_help_followup"))
    p.add_argument("--speech-text", default="ok",
                   help=tr("esphome_help_speech_text"))
    p.add_argument("--spoken-numbers", action="store_true",
                   help=tr("esphome_help_spoken_numbers"))
    args = p.parse_args()
    if not 0.0 <= args.media_volume <= 0.2:
        p.error(tr("esphome_invalid_media_volume"))
    if args.command == "wake-word":
        if not args.wake_id:
            p.error(tr("esphome_wake_requires_id"))
        if not 1 <= args.port <= 65535:
            p.error(tr("esphome_wake_invalid_port"))
        if args.port == LIVE_API_PORT:
            p.error(tr("esphome_wake_live_port", port=LIVE_API_PORT))
    if not 1 <= args.followup_s <= 10:
        p.error(tr("esphome_invalid_followup"))
    if args.command == "scenario-persist" and args.install and args.port == LIVE_API_PORT and not args.allow_live_port:
        p.error(tr("esphome_install_live_port", port=LIVE_API_PORT))
    if args.seconds is None:
        args.seconds = {"scenario-timer": 70, "scenario-voice": 30}.get(args.command, 10)
    client = await connect(args)
    try:
        await COMMANDS[args.command](client, args)
    finally:
        await client.disconnect()
    for f in FAILURES:
        print(f"FAIL {f}", file=sys.stderr)
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
