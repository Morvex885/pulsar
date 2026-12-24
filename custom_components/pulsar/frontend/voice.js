import { badge, button, el, fold, group, heading, icon } from "./elements.js";

const assistants = "/config/voice-assistants/assistants?historyBack=1";
const steps = ["repository", "installing", "starting", "connecting", "testing"];

function valueRow(label, value) {
  const row = el("div", "", "ui-kv");
  row.append(el("span", label), el("b", value));
  return row;
}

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

  update() {
    if (this.panel.view === "voice" && !this.panel.dialog) this.panel.render();
    else this.panel.updateVoiceSummary();
  }

  async load(action, target, checkUsage = false) {
    if (this.busy || (!action && this.loading)) return;
    clearTimeout(this.timer);
    const token = ++this.sequence;
    const previousStage = this.stage;
    const previousFailure = this.failure;
    this.loading = true;
    this.failure = null;
    if (action) {
      this.stopAudio();
      this.audioError = false;
      this.usageCheck = null;
      this.busy = action;
      this.update();
    } else if (checkUsage) {
      this.usageCheck = "checking";
      this.update();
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
    if (checkUsage) this.usageCheck = next?.stage === "idle" ? "checked" : null;
    if (!next?.ready || next.target !== this.status?.target || next.entity_id !== this.status?.entity_id) {
      this.stopAudio();
      this.audioError = false;
    }
    this.status = next;
    if (this.stage) {
      this.failure = null;
      this.timer = setTimeout(() => this.load(), 2000);
      if (!action && !checkUsage && !previousFailure && this.stage === previousStage) return;
    }
    this.update();
  }

  async remove() {
    const { target } = this.status;
    if (this.stage || !target || this.status.engine_users.length) return;
    const confirmed = await this.panel.confirm(
      this.t("remove_title"), this.t("remove_body"),
      this.t("remove"), this.t("cancel"), "danger",
    );
    if (this.panel.voice !== this || this.panel.view !== "voice") return;
    if (confirmed && !this.stage && this.status?.target === target && !this.status.engine_users.length) {
      this.load("remove", target);
    } else {
      this.update();
    }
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
      this.update();
      return;
    }
    if (!this.ready || this.panel.view !== "voice") return;
    this.audioError = false;
    const status = this.status;
    const controller = new AbortController();
    try {
      // Для мобильных браузеров разблокируем звук прямо в обработчике нажатия.
      const context = new AudioContext();
      const timer = setTimeout(() => {
        this.stopAudio();
        this.audioError = true;
        this.update();
      }, 60000);
      this.audio = { context, controller, timer, playing: false };
      const resumed = context.resume();
      this.update();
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
        this.update();
      };
      source.start();
      clearTimeout(timer);
      this.audio.playing = true;
    } catch {
      if (controller.signal.aborted) return;
      this.stopAudio();
      this.audioError = true;
    }
    this.update();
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

  progress(stage) {
    if (stage === "removing") return null;
    const current = steps.indexOf(stage);
    const list = el("ol", "", "voice-steps");
    for (const [i, step] of steps.entries()) {
      const item = el("li", this.t(`step_${step}`), i < current ? "complete" : "");
      if (i === current) item.setAttribute("aria-current", "step");
      item.prepend(i < current ? icon("check") : el("span", String(i + 1)));
      list.append(item);
    }
    return list;
  }

  sampleAction(cls) {
    const label = this.audio ? (this.audio.playing ? "stop" : "preparing") : "listen";
    const play = button(this.t(label), () => this.listen(), cls);
    play.prepend(icon(this.audio ? "stop" : "play"));
    return play;
  }

  mainAction() {
    let action;
    switch (this.state) {
      case "absent":
        action = button(this.t("install"), () => this.load("install"), "primary");
        break;
      case "offline":
        action = button(this.t("repair"), () => this.load("install"), "primary");
        break;
      case "installed":
        action = this.settingsLink("setup", "primary");
        break;
      case "active":
        action = this.sampleAction("primary");
        break;
      default:
        if (!this.stage && (this.failure || this.status?.error)) {
          action = button(this.panel.t("retry"), () => this.load(), "primary");
        }
    }
    if (action) action.id = "voice-action";
    return action ?? null;
  }

  assignments(status) {
    const section = el("div", "", "ui-stack");
    if (!status?.target) {
      section.append(el("p", this.t(status ? "install_first" : "assignments_unknown"), "ui-hint"));
      return section;
    }
    const { in_use: names, model, entity_id: id } = status;
    const engine = this.panel.hass.states[id]?.attributes.friendly_name || id || "Pulsar Alisa";
    if (names.length) {
      for (const name of names) {
        section.append(valueRow(name, engine), el("p", this.t("edit_help", { name }), "ui-hint"));
      }
    } else {
      if (this.ready) section.append(el("strong", this.t("last_step")));
      section.append(el("p", this.t("unassigned"), "ui-hint"));
      if (this.ready) section.append(el("p", this.t("choose_help", { engine, model }), "ui-hint"));
    }

    const actions = el("div", "", "ui-actions");
    const check = button(this.t("usage_refresh"), () => this.load(null, null, true));
    check.id = "voice-usage-check";
    if (this.usageCheck === "checking") check.setAttribute("aria-disabled", "true");
    actions.append(this.settingsLink("settings"), check);
    section.append(actions);
    if (this.usageCheck) section.append(el("p", this.t(`usage_${this.usageCheck}`), "ui-hint"));
    return section;
  }

  technical(status) {
    const section = el("div", "", "ui-stack");
    if (status?.target) {
      const { version, model, entity_id: id, engine_users: users } = status;
      section.append(
        valueRow(this.t("app"), version ? `Pulsar Alisa ${version}` : "Pulsar Alisa"),
        valueRow(this.t("model"), model),
        valueRow(this.t("engine"), this.ready ? "Piper · Wyoming" : `Piper · Wyoming · ${this.t("offline")}`),
      );
      if (id) section.append(valueRow(this.t("entity"), id));
      if (users.length) {
        section.append(
          el("strong", this.t("blocked_title")),
          el("p", this.t("in_use", { names: users.join(", ") }), "ui-hint"),
        );
      }
      const actions = el("div", "", "ui-actions");
      if (users.length) actions.append(this.settingsLink("settings"));
      else {
        const remove = button(this.t("remove"), () => this.remove(), "danger");
        remove.id = "voice-remove";
        actions.append(remove);
      }
      section.append(actions);
    }
    section.append(valueRow(this.t("language_label"), this.t("russian")));
    const github = el("a", "Pulsar Voices · GitHub");
    github.href = "https://github.com/Morvex885/pulsar-voices";
    github.target = "_blank";
    github.rel = "noopener";
    github.append(icon("open-in-new"));
    section.append(github);
    return section;
  }

  get stage() {
    if (this.busy) return this.busy === "remove" ? "removing" : "repository";
    const stage = this.status?.stage;
    return stage === "idle" || stage === "unavailable" ? null : stage;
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

  get ready() {
    const state = this.state;
    return state === "active" || state === "installed";
  }

  get summary() {
    if (this.stage) return { text: this.t(`stage_${this.stage}`), tone: "muted" };
    switch (this.state) {
      case "active":
        return { text: this.t("active"), tone: "" };
      case "installed":
        return { text: this.t("installed"), tone: "" };
      case "offline":
        return { text: this.t("offline"), tone: "warn" };
      case "absent":
        return { text: this.t("absent"), tone: "muted" };
      default:
        return this.failure || this.status?.error
          ? { text: this.panel.t("offline"), tone: "warn" }
          : { text: this.t("loading"), tone: "muted" };
    }
  }

  render(root) {
    const stage = this.stage;
    const state = this.state;
    const status = state ? this.status : null;
    const error = this.failure || this.status?.error;
    const { text, tone } = this.summary;
    const box = el("div", "", "ui-box ui-stack");
    const indicator = el("div");
    indicator.append(badge(text, tone));
    box.append(indicator);
    let message = text;
    if (stage) {
      const progress = this.progress(stage);
      if (progress) box.append(progress);
    } else {
      if (error) {
        const key = `error_${error}`;
        message = this.t(key);
        if (message === `voice_${key}`) message = this.t("error_connection");
        box.append(el("p", message, "editor-error"));
      }
      if (state === "absent") {
        box.append(el("p", this.t("description")), el("p", this.t("scope"), "ui-hint"));
      } else if (state === "offline" && !error) {
        box.append(el("p", this.t("offline_help"), "ui-hint"));
      } else if (this.ready) {
        box.append(el("p", this.t("browser"), "ui-hint"));
        if (state === "installed") {
          const actions = el("div", "", "ui-actions");
          const play = this.sampleAction();
          play.id = "voice-listen";
          actions.append(play);
          box.append(actions);
        }
        if (this.audioError) {
          message = this.t("error_audio");
          box.append(el("p", message, "editor-error"));
        } else if (this.audio) {
          message = this.t(this.audio.playing ? "playing" : "preparing");
        }
      }
    }
    const assignments = this.assignments(status);
    if (status?.target && this.usageCheck && this.panel.expanded === "voice-assignments" && message === text) {
      message = this.t(`usage_${this.usageCheck}`);
    }
    if (this.panel.voiceLive.textContent !== message) this.panel.voiceLive.textContent = message;
    root.classList.add("ui-stack");
    root.append(
      heading("waveform", this.panel.t("title_voice"), this.t("local"), this.mainAction()),
      box,
      group(this.t("group"),
        fold(this.panel, "voice-assignments", "account-voice", this.t("assistants"),
          status?.target ? status.in_use.join(", ") || this.t("assignment_empty") : text, assignments),
        fold(this.panel, "voice-technical", "cog-outline", this.t("details"),
          status?.target ? "Piper · Wyoming" : text, this.technical(status)),
      ),
    );
  }
}
