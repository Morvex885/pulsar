import { button, el, icon } from "./elements.js";

const assistants = "/config/voice-assistants/assistants?historyBack=1";
const steps = ["installing", "starting", "connecting", "testing"];

export class VoiceSetup {
  constructor(panel) {
    this.panel = panel;
    this.sequence = 0;
    window.addEventListener("focus", this.resume);
    document.addEventListener("visibilitychange", this.resume);
  }

  t(key, vars = {}) {
    return this.panel.t(`voice_${key}`).replace(/\{(\w+)\}/g, (match, name) => vars[name] ?? match);
  }

  close() {
    ++this.sequence;
    clearTimeout(this.timer);
    window.removeEventListener("focus", this.resume);
    document.removeEventListener("visibilitychange", this.resume);
    this.stopAudio();
  }

  resume = () => {
    if (!document.hidden && !this.loading && !this.panel.dialog) this.load();
  };

  async load(action, target) {
    if (this.busy) return;
    clearTimeout(this.timer);
    const token = ++this.sequence;
    this.loading = true;
    this.failure = null;
    if (action) {
      this.stopAudio();
      this.audioError = false;
      this.busy = action;
      this.panel.render();
    }
    let next;
    try {
      if (action) {
        try {
          next = await this.panel.request(`voice_${action}`, target ? { target } : {});
        } catch (err) {
          if (token !== this.sequence) return;
          this.failure = err.code || "connection";
        }
      }
      // Если ответ потерялся, проверяем состояние, не повторяя установку или удаление.
      next ??= await this.panel.request("voice_status");
    } catch {
      if (token !== this.sequence) return;
      this.failure = "connection";
    }
    if (token !== this.sequence) return;
    this.busy = null;
    this.loading = false;
    if (next && !["idle", "unavailable"].includes(next.stage)) {
      this.failure = null;
      this.timer = setTimeout(() => this.load(), 2000);
      if (!action && this.status?.stage === next.stage) return;
    }
    if (!next?.ready || next.target !== this.status?.target) {
      this.stopAudio();
      this.audioError = false;
    }
    this.status = next;
    // Обновление меню не должно пересоздавать форму другого навыка под курсором.
    if (this.panel.view === "voice") this.panel.render();
    else if (this.panel.voiceBadge) this.panel.voiceBadge.hidden = this.state !== "active";
  }

  async remove() {
    const { target, engine_users: names } = this.status;
    const blocked = names.length > 0;
    const confirmed = await this.panel.confirm(
      this.t(blocked ? "blocked_title" : "remove_title"),
      blocked ? this.t("in_use", { names: names.join(", ") }) : this.t("remove_body"),
      this.t(blocked ? "settings" : "remove"), this.t("cancel"), blocked ? "primary" : "danger",
    );
    if (!confirmed || this.panel.voice !== this || this.panel.view !== "voice") return;
    if (blocked) this.panel.host.navigate(assistants);
    else this.load("remove", target);
  }

  stopAudio() {
    if (!this.audio) return;
    clearTimeout(this.audio.timer);
    this.audio.controller.abort();
    this.audio.context.close();
    this.audio = null;
  }

  async listen() {
    if (this.audio) {
      this.stopAudio();
      this.panel.render();
      return;
    }
    this.audioError = false;
    const status = this.status;
    const controller = new AbortController();
    try {
      // Для мобильных браузеров разблокируем звук прямо в обработчике нажатия.
      const context = new AudioContext();
      const timer = setTimeout(() => {
        this.stopAudio();
        this.audioError = true;
        this.panel.render();
      }, 60000);
      this.audio = { context, controller, timer, playing: false };
      const resumed = context.resume();
      this.panel.render();
      await resumed;
      if (controller.signal.aborted) return;
      const post = await this.panel.hass.callApiRaw("POST", "tts_get_url", {
        engine_id: status.entity_id, language: status.language, options: { voice: status.model },
        message: "Привет! Я Алиса. Вот так звучит мой голос.", cache: false,
      }, undefined, controller.signal);
      if (!post.ok) throw Error();
      const { path } = await post.json();
      const response = await fetch(path, { signal: controller.signal });
      if (!response.ok) throw Error();
      const buffer = await context.decodeAudioData(await response.arrayBuffer());
      if (controller.signal.aborted) return;
      const source = context.createBufferSource();
      source.buffer = buffer;
      source.connect(context.destination);
      source.onended = () => {
        if (controller.signal.aborted) return;
        this.stopAudio();
        this.panel.render();
      };
      source.start();
      clearTimeout(timer);
      this.audio.playing = true;
    } catch {
      if (controller.signal.aborted) return;
      this.stopAudio();
      this.audioError = true;
    }
    this.panel.render();
  }

  settingsLink(label, cls) {
    const link = el("a", this.t(label), cls);
    link.href = assistants;
    link.append(icon("arrow-top-right"));
    link.onclick = (event) => {
      if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      this.panel.host.navigate(assistants);
    };
    return link;
  }

  header(root, state) {
    const head = el("div", "", "voice-head");
    const name = el("div");
    name.append(el("h2", this.t("name")), el("small", this.t("local")));
    head.append(icon("waveform"), name);
    if (state) head.append(el("span", this.t(state), `voice-badge ${state}`));
    root.append(head);
  }

  progress(root, stage) {
    const message = this.t(`stage_${stage}`);
    this.panel.voiceLive.textContent = message;
    root.append(el("strong", message));
    if (stage === "removing") return;
    const current = stage === "repository" ? 0 : steps.indexOf(stage);
    const list = el("ol", "", "voice-steps");
    for (const [i, step] of steps.entries()) {
      const item = el("li", this.t(`step_${step}`), i < current ? "complete" : "");
      if (i === current) item.setAttribute("aria-current", "step");
      item.prepend(i < current ? icon("check") : el("span", String(i + 1)));
      list.append(item);
    }
    root.append(list);
  }

  player(root) {
    const label = this.audio ? (this.audio.playing ? "stop" : "preparing") : "listen";
    const play = button(this.t(label), () => this.listen(), "voice-play");
    play.id = "voice-listen";
    play.prepend(icon(this.audio ? "stop" : "play"));
    const block = el("div", "", "voice-player");
    block.append(play, el("small", this.t("browser")));
    if (this.audioError) block.append(el("p", this.t("error_audio"), "editor-error"));
    root.append(block);
  }

  usage(root, ready) {
    const { in_use: names, model, entity_id: id } = this.status;
    const section = el("div", "", "voice-usage");
    if (names.length) {
      section.append(el("h3", this.t("assistants")));
      for (const name of names) {
        const row = el("details", "", "voice-assistant");
        const summary = el("summary");
        summary.append(icon("account-voice"), el("span", name), el("span", this.t("configure")), icon("chevron-down"));
        row.append(summary, el("p", this.t("edit_help", { name })), this.settingsLink("settings"));
        section.append(row);
      }
      section.append(this.settingsLink("all"));
    } else if (ready) {
      const engine = this.panel.hass.states[id]?.attributes.friendly_name || id;
      section.append(el("h3", this.t("last_step")), el("p", this.t("unassigned")),
        el("p", this.t("choose_help", { engine, model })), this.settingsLink("setup", "voice-primary"));
    } else return;
    root.append(section);
  }

  footer(root) {
    const { version, model, entity_id: id } = this.status;
    const footer = el("div", "", "voice-footer");
    const details = el("details");
    details.open = !!this.expanded;
    details.ontoggle = () => { this.expanded = details.open; };
    const list = el("dl");
    for (const [key, value] of [["app", version ? `Pulsar Alisa ${version}` : "Pulsar Alisa"],
      ["model", model], ["engine", "Piper · Wyoming"], ["entity", id]]) {
      if (value) list.append(el("dt", this.t(key)), el("dd", value));
    }
    const github = el("a", "Pulsar Voices · GitHub");
    github.href = "https://github.com/Morvex885/pulsar-voices";
    github.target = "_blank";
    github.rel = "noopener";
    github.append(icon("open-in-new"));
    details.append(el("summary", this.t("details")), list, github);
    footer.append(details, button(this.t("remove"), () => this.remove(), "danger"));
    root.append(footer);
  }

  get state() {
    const s = this.status;
    if (this.busy || s?.stage !== "idle") return null;
    if (!s.target) return "absent";
    if (!s.ready || ["testing", "missing_voice", "connecting"].includes(this.failure || s.error)) {
      return "offline";
    }
    return s.in_use.length ? "active" : "installed";
  }

  render(root) {
    root.classList.add("voice-setup");
    const s = this.status;
    const error = this.failure || s?.error;
    const state = this.state;
    const ready = state === "active" || state === "installed";
    const stage = this.busy ? (this.busy === "remove" ? "removing" : "repository") : s?.stage;
    this.header(root, state);
    if (stage && !["idle", "unavailable"].includes(stage)) {
      this.progress(root, stage);
      return;
    }
    let message = state ? this.t(state) : this.t("loading");
    if (error) {
      const key = `error_${error}`;
      message = this.t(key) === `voice_${key}` ? this.t("error_connection") : this.t(key);
      root.append(el("p", message, "editor-error"));
    } else if (this.audioError) message = this.t("error_audio");
    if (this.panel.voiceLive.textContent !== message) this.panel.voiceLive.textContent = message;
    if (!s || stage === "unavailable") {
      root.append(error ? button(this.panel.t("retry"), () => this.load()) : el("p", message));
    } else if (!s.target) {
      root.append(el("div", this.t("description")), el("p", this.t("scope")),
        button(this.t("install"), () => this.load("install"), "primary"));
    } else {
      if (ready) this.player(root);
      else root.append(button(this.t("repair"), () => this.load("install"), "primary"));
      this.usage(root, ready);
      this.footer(root);
    }
  }
}
