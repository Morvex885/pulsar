import { editor, updateEditorStates } from "./editors.js";
import { MusicSetup } from "./music-setup.js";
import { SpeakerSetup } from "./speakers.js";
import { VoiceSetup } from "./voice.js";
import { button, el, icon, row } from "./elements.js";

const domain = "pulsar";
const panelPath = `/${domain}`;
const integration = `/config/integrations/integration/${domain}`;
const skills = ["weather", "currency"];
// HA может размонтировать панель при переходе из бокового меню без beforeunload.
// Черновики живут только в текущем подключении и не попадают в хранилище браузера.
const drafts = new WeakMap();
const icons = {
  assistant_profile: "message-text-outline",
  music_setup: "music",
  speakers: "account-multiple-outline",
  weather: "weather-partly-cloudy",
  currency: "currency-usd",
  voice: "account-voice",
};
const groups = {
  assistants: ["assistant_profile", "music_setup", "speakers"],
  skills,
  synthesis: ["voice"],
};
const accents = { assistant_profile: "purple", speakers: "pink", weather: "yellow", currency: "green", voice: "purple" };

function beforeUnload(event) {
  event.preventDefault();
  event.returnValue = true;
}

class PulsarPanel extends HTMLElement {
  constructor() {
    super();
    const link = el("link");
    link.rel = "stylesheet";
    link.href = new URL("./panel.css", import.meta.url);
    this.page = el("div", "", "page");
    // Область объявлений должна существовать до смены текста и переживать render().
    this.voiceLive = el("div", "", "voice-live");
    this.musicLive = el("div", "", "voice-live");
    this.speakerLive = el("div", "", "voice-live");
    for (const region of [this.voiceLive, this.musicLive, this.speakerLive]) {
      region.setAttribute("aria-live", "polite");
    }
    this.attachShadow({ mode: "open" }).append(link, this.page, this.voiceLive, this.musicLive, this.speakerLive);
    this.collapsed = new Set();
    this.skillBindings = [];
    this.epoch = 0;
    this.localeEpoch = 0;
  }

  setProperties(props) {
    Object.assign(this, props);
    if (this.isConnected && this.hass) this.update();
  }
  connectedCallback() {
    window.addEventListener("popstate", this.pop);
    window.addEventListener("location-changed", this.locationChanged);
    if (this.hass) this.update();
  }
  rememberDraft() {
    if (this.dirty && !this.discarded) {
      drafts.set(this.hass.connection, {
        entry: this.entryId, revision: this.revision, user: this.hass.user.id,
        view: this.view, draft: this.draft,
        musicDialog: this.musicSetup?.dialogState(),
        speakerDialog: this.speakers?.dialogState(),
      });
    }
  }
  disconnectedCallback() {
    this.rememberDraft();
    window.removeEventListener("popstate", this.pop);
    window.removeEventListener("location-changed", this.locationChanged);
    window.removeEventListener("beforeunload", beforeUnload);
    this.controller?.abort();
    this.dialog?.close();
    this.musicSetup?.close();
    this.speakers?.close();
    this.voice?.close();
    this.epoch++;
    this.localeEpoch++;
    this.started = false;
    this.page.inert = false;
  }
  update() {
    if (this.hass.themes) this.style.colorScheme = this.hass.themes.darkMode ? "dark" : "light";
    const code = this.hass.locale.language.toLowerCase().split(/[-_]/, 1)[0];
    if (!this.started || this.lang !== code) this.translate(code);
    if (!this.started) {
      this.started = true;
      this.start();
    } else if (this.settings && this.resources) {
      updateEditorStates(this);
      this.updateSkillSummary();
    }
  }
  async translate(language) {
    const token = ++this.localeEpoch;
    // При ошибке перевода render() не вызовется, а диалог живёт вне this.page.
    if (this.dialog?.classList.contains("profile-dialog")) this.dialog.close();
    this.lang = language;
    try {
      const { resources } = await this.hass.callWS({
        type: "frontend/get_translations",
        category: "panel",
        integration: [domain],
        language,
      });
      if (!resources[`component.${domain}.panel.title_music_setup`]) throw Error();
      if (token !== this.localeEpoch) return;
      this.resources = resources;
      this.render();
    } catch {
      if (token !== this.localeEpoch) return;
      this.resources = null;
      const errors = this.panel.config.translation_errors;
      const [failure, retry] = Object.hasOwn(errors, language) ? errors[language] : errors.en;
      this.page.replaceChildren(
        el("p", failure),
        button(retry, () => this.translate(language)),
      );
    }
  }
  get speechLanguage() {
    return this.panel?.config?.languages?.includes(this.lang) ? this.lang : "en";
  }
  t(key) {
    return this.resources?.[`component.${domain}.panel.${key}`] ?? key;
  }
  request(command, values = {}) {
    const msg = { type: `${domain}/${command}`, ...values };
    if (this.entryId != null) msg.entry_id = this.entryId;
    return this.hass.callWS(msg);
  }
  get host() {
    return this.closest("ha-panel-custom");
  }
  get view() {
    return this.frame?.view ?? "home";
  }
  get dirty() {
    return this.speakers?.dirty ?? (this.draft != null && this.baseline !== JSON.stringify(this.draft));
  }
  changed() {
    this.discarded = false;
    if (this.dirty) window.addEventListener("beforeunload", beforeUnload);
    else window.removeEventListener("beforeunload", beforeUnload);
  }
  reset(keepMusicSetup = false) {
    this.voice?.stopAudio();
    this.voiceLive.textContent = "";
    this.speakers?.close();
    this.speakers = null;
    this.speakerLive.textContent = "";
    if (!keepMusicSetup) {
      this.musicSetup?.close();
      this.musicSetup = null;
      this.musicLive.textContent = "";
    }
    this.draft = null;
    this.changed();
    this.errors = {};
    this.failure = null;
    this.notice = null;
  }
  path(view) {
    const params = new URLSearchParams();
    if (this.queryEntry) params.set("config_entry", this.queryEntry);
    if (view !== "home") params.set("view", view);
    return panelPath + (params.size ? `?${params}` : "");
  }
  historyFrame(params) {
    if (params.get("config_entry") !== this.queryEntry) return;
    const frame = history.state?.pulsarScreen;
    if (frame?.view === (params.get("view") || "home") &&
        (frame.view === "home" || Object.hasOwn(icons, frame.view))) return frame;
  }
  start() {
    const params = new URLSearchParams(location.search);
    this.queryEntry = params.get("config_entry");
    this.entryId = this.queryEntry;
    const view = params.get("view");
    this.frame = this.historyFrame(params);
    if (!this.frame) {
      const direct = Object.hasOwn(icons, view);
      const frame = { view: direct ? view : "home", index: 0, branch: Math.random() };
      this.frame = frame;
      if (view && !direct) {
        this.host.navigate(this.path("home"), { replace: true, data: { pulsarScreen: frame } });
      } else {
        history.replaceState({ ...history.state, pulsarScreen: frame }, "");
      }
    }
    this.positions = [];
    this.dialog?.close();
    this.popPrompt = null;
    this.saving = this.returning = false;
    this.expanded = null;
    this.settings = null;
    this.voice?.close();
    this.voice = null;
    this.reset();
    this.render();
    this.refresh();
  }
  locationChanged = () => {
    if (location.pathname !== panelPath || history.state?.dialog || !this.frame) return;
    const frame = this.historyFrame(new URLSearchParams(location.search));
    if (frame?.branch === this.frame.branch) return;
    if (this.saving) {
      // Боковое меню HA уже сменило запись истории. Оставляем редактор до
      // ответа сервера: при ошибке пользователь увидит её рядом со своей формой.
      this.frame = { ...this.frame, branch: Math.random(), index: 0 };
      this.returning = false;
      this.positions = [];
      history.replaceState({ ...history.state, pulsarScreen: this.frame }, "", this.path(this.view));
      return;
    }
    this.rememberDraft();
    this.start();
  };
  install(data) {
    this.entryId = data.entry_id;
    if (this.musicSetup && this.revision !== data.revision) this.musicSetup.report = null;
    this.revision = data.revision;
    this.settings = data.settings;
    this.choices = data.choices;
  }
  async refresh() {
    const token = ++this.epoch;
    try {
      const data = await this.request("get");
      if (token !== this.epoch) return;
      if (this.draft && data.revision !== this.revision) {
        this.failure = "conflict";
      } else {
        const initial = !this.settings;
        this.install(data);
        this.failure = null;
        if (!this.voice) {
          this.voice = new VoiceSetup(this);
          this.voice.load();
        }
        if (initial) this.enter(false);
      }
    } catch (err) {
      if (token !== this.epoch) return;
      this.failure = err.code || "connection";
    }
    // Фоновое обновление при входе не должно закрывать уже открытый выбор режима.
    if (this.dialog?.open && this.dialog.classList.contains("profile-dialog")) {
      this.dialog.addEventListener("close", () => {
        if (token === this.epoch && this.isConnected) this.render();
      }, { once: true, signal: this.signal });
      return;
    }
    this.render();
  }
  async confirm(title, body, actionLabel, cancelLabel = this.t("keep_editing"), style = "danger") {
    if (this.dialog) return false;
    const dialog = (this.dialog = el("dialog", "", "ui-dialog"));
    const cancel = button(cancelLabel, () => dialog.close());
    cancel.autofocus = true;
    dialog.setAttribute("aria-label", title);
    const header = el("div", "", "ui-title");
    const content = el("div", "", "ui-body");
    const footer = el("div", "", "ui-foot");
    header.append(el("h2", title));
    content.append(el("p", body));
    footer.append(cancel, button(actionLabel, () => dialog.close("yes"), style));
    dialog.append(header, content, footer);
    this.shadowRoot.append(dialog);
    const result = new Promise((resolve) => {
      dialog.onclose = () => {
        dialog.remove();
        this.dialog = null;
        resolve(dialog.returnValue === "yes");
      };
    });
    dialog.showModal();
    return result;
  }
  async confirmDiscard() {
    const confirmed = await this.confirm(this.t("discard_title"), this.t("discard_body"), this.t("discard"));
    // Опрос мог обновить профили, пока подтверждение закрывало редактор.
    if (!confirmed && this.isConnected && this.speakers) this.render();
    return confirmed;
  }
  async leave() {
    if (this.saving || this.returning || this.popPrompt) return false;
    if (!this.dirty) return true;
    const frame = this.frame;
    if (!(await this.confirmDiscard()) || !this.isConnected || this.frame !== frame) return false;
    // Внешние ссылки вызывают leave() до того, как HA размонтирует редактор.
    this.discarded = true;
    return true;
  }
  async back() {
    if (!(await this.leave())) return;
    if (this.view === "home") {
      this.host.navigate(integration);
    } else if (!this.frame.index) {
      this.host.navigate(this.path("home"), { replace: true });
    } else {
      history.back();
    }
  }
  rememberPosition() {
    const buttons = this.page.querySelectorAll("button");
    this.positions[this.frame.index] = {
      scroll: this.page.scrollTop,
      focus: Array.prototype.indexOf.call(buttons, this.shadowRoot.activeElement),
    };
  }
  returnToEditor() {
    this.returning = true;
    // Несколько Back могут прийти раньше компенсирующего перехода.
    // Считаем расстояние по последней записи, а не по первому popstate.
    cancelAnimationFrame(this.returnFrame);
    this.returnFrame = requestAnimationFrame(() => {
      if (!this.isConnected || !this.returning || location.pathname !== panelPath) return;
      const frame = this.historyFrame(new URLSearchParams(location.search));
      if (frame?.branch !== this.frame.branch) return;
      const delta = this.frame.index - frame.index;
      if (delta) history.go(delta);
      else {
        this.returning = false;
      }
    });
  }
  pop = async () => {
    if (location.pathname !== panelPath || history.state?.dialog || !this.frame) return;
    const origin = this.frame;
    let frame = this.historyFrame(new URLSearchParams(location.search));
    if (frame?.branch !== origin.branch) {
      this.locationChanged();
      return;
    }
    if (this.returning || this.saving) {
      this.returnToEditor();
      return;
    }
    if (frame.index === origin.index || this.popPrompt) return;
    if (this.dirty && !this.discarded) {
      this.popPrompt = origin;
      const confirmed = await this.confirmDiscard();
      if (this.popPrompt !== origin) return;
      this.popPrompt = null;
      if (!this.isConnected || location.pathname !== panelPath) return;
      // Пока открыт диалог, Back/Forward может изменить выбранную запись.
      frame = this.historyFrame(new URLSearchParams(location.search));
      if (frame?.branch !== origin.branch || frame.index === origin.index) return;
      if (!confirmed) {
        this.returnToEditor();
        return;
      }
    }
    this.rememberPosition();
    this.frame = frame;
    this.expanded = null;
    if (this.settings) this.enter();
    this.render();
    const position = this.positions[frame.index];
    this.page.scrollTop = position?.scroll ?? 0;
    this.page.querySelectorAll("button")[position?.focus]?.focus({ preventScroll: true });
  };
  async open(view) {
    if (!(await this.leave())) return;
    this.rememberPosition();
    const origin = this.frame;
    const frame = { view, branch: origin.branch, index: origin.index + 1 };
    if (!(await this.host.navigate(this.path(view), { data: { pulsarScreen: frame } }))) return;
    if (!this.isConnected || this.frame !== origin) return;
    this.positions.length = frame.index;
    this.frame = frame;
    this.expanded = null;
    this.enter();
    this.render();
    this.page.scrollTop = 0;
    this.page.querySelector("h1")?.focus();
  }
  restoreDraft() {
    const saved = drafts.get(this.hass.connection);
    if (!saved || saved.entry !== this.entryId || saved.user !== this.hass.user.id) return;
    if (saved.revision !== this.revision) {
      drafts.delete(this.hass.connection);
      return;
    }
    if (saved.view !== this.view) return;
    drafts.delete(this.hass.connection);
    this.draft = saved.draft;
    if (this.musicSetup && saved.musicDialog) Object.assign(this.musicSetup, saved.musicDialog);
    if (this.speakers) this.speakers.pendingDraft = saved.speakerDialog;
    this.changed();
  }
  profileAgents(agents) {
    // Порядок правок не должен влиять на сравнение с исходным черновиком.
    return Object.fromEntries(Object.keys(agents).sort().map((id) => [id, agents[id]]));
  }
  enter(refreshEditor = true) {
    this.epoch++;
    this.reset();
    const { view } = this.frame;
    const s = this.settings;
    switch (view) {
      case "assistant_profile":
        this.draft = {
          default_mode: s.assistant_profile.default_mode,
          agents: this.profileAgents(s.assistant_profile.agents),
        };
        break;
      case "music_setup":
        this.musicSetup = new MusicSetup(this);
        this.musicSetup.edit();
        this.restoreDraft();
        if (refreshEditor) this.refresh();
        this.musicSetup.load();
        return;
      case "speakers":
        this.speakers = new SpeakerSetup(this);
        this.restoreDraft();
        this.speakers.load();
        return;
      case "voice":
        if (!this.voice.loading) this.voice.load();
        return;
      case "weather":
        this.draft = {
          weather_entity: s.weather_entity,
          weather_cities: s.weather_cities ?? false,
          temperature_unit: s.temperature_unit ?? null,
          wind_speed_unit: s.wind_speed_unit ?? null,
          pressure_unit: s.pressure_unit ?? null,
          precipitation_unit: s.precipitation_unit ?? null,
        };
        break;
      case "currency":
        this.draft = {
          rates_source: s.rates_builtin ? "builtin" : s.rates_sensor ? "sensor" : null,
          rates_sensor: s.rates_sensor,
          rates_quote: s.rates_quote ?? null,
          llm_agent: s.llm_agent,
        };
        break;
      default:
        return;
    }
    if (skills.includes(view)) this.draft.source = s.responses[view] ?? "";
    this.baseline = JSON.stringify(this.draft);
    this.restoreDraft();
    if (refreshEditor) this.refresh();
  }
  async save(action, values) {
    if (this.saving || this.failure === "not_applied") return;
    this.notice = null;
    this.saving = true;
    this.page.inert = true;
    const token = ++this.epoch;
    try {
      const result = await this.request("save", { revision: this.revision, action, values });
      if (token !== this.epoch) return;
      this.failure = null;
      this.errors = result.errors ?? {};
      const musicSetup = action === "music_setup" && this.musicSetup;
      if (musicSetup && result.errors) {
        musicSetup.saveErrors();
      } else if (!result.errors) {
        this.install(result.snapshot);
        if (!result.applied) {
          this.reset();
          this.failure = "not_applied";
        } else {
          if (musicSetup) {
            this.reset(true);
            musicSetup.edit();
          } else this.enter(false);
          this.notice = "saved";
        }
      }
    } catch (err) {
      if (token !== this.epoch) return;
      this.failure = ["conflict", "not_found", "not_ready"].includes(err.code) ? err.code : "save_unknown";
    } finally {
      this.saving = false;
      this.page.inert = false;
    }
    this.render();
    const invalid = this.shadowRoot.querySelector('[aria-invalid="true"]');
    if (invalid) {
      for (let parent = invalid.parentElement; parent; parent = parent.parentElement) {
        if (parent.tagName === "DETAILS") parent.open = true;
      }
      invalid.focus();
      invalid.scrollIntoView({ block: "center" });
    } else {
      this.page.scrollTop = 0;
      this.page.querySelector("h1")?.focus({ preventScroll: true });
    }
  }

  profileStatus() {
    const { default_mode, agents } = this.settings.assistant_profile;
    const count = Object.keys(agents).length;
    const status = this.t(`profile_mode_${default_mode}`);
    return count ? `${status} · ${this.t("profile_exceptions").replace("{count}", count)}` : status;
  }
  sourceUnavailable(entityId) {
    const state = this.hass.states[entityId]?.state;
    return !state || state === "unavailable" || state === "unknown";
  }
  updateSkillSummary() {
    // Обновление состояния HA не должно сбивать фокус и черновик редактора.
    let sections;
    for (const binding of this.skillBindings) {
      const unavailable = this.sourceUnavailable(binding.entityId);
      if (binding.unavailable === unavailable) continue;
      binding.unavailable = unavailable;
      if (binding.key === "currency" && !unavailable) this.refreshRatesChoice(binding);
      if (!this.settings[binding.key]) continue;
      sections ??= this.sections();
      this.updateSkillLink(binding, sections);
    }
    if (sections && this.view === "home") this.updateOverview(sections);
  }
  updateSkillLink({ link, key }, sections) {
    const { text, issue } = sections[key];
    link.classList.toggle("warning", !!issue);
    link.querySelector("small").textContent = issue ? this.t("home_attention") : text;
  }
  async refreshRatesChoice(binding) {
    // Только сервер проверяет формат таблицы. Пока сенсор недоступен, формат неизвестен.
    const token = binding.request = Symbol();
    let data;
    try {
      data = await this.request("get");
    } catch {
      return; // При обрыве связи остаётся ручное обновление списка.
    }
    if (!this.isConnected || !this.resources || token !== binding.request || binding.unavailable ||
        !this.skillBindings.includes(binding) || data.revision !== this.revision) return;
    const choice = this.choices.rates_sensor.find(item => item.entity_id === binding.entityId);
    const fresh = data.choices.rates_sensor.find(item => item.id === choice.id);
    if (!fresh) return;
    choice.format = fresh.format;
    choice.codes = fresh.codes;
    updateEditorStates(this);
    if (!this.settings.currency) return;
    const sections = this.sections();
    this.updateSkillLink(binding, sections);
    if (this.view === "home") this.updateOverview(sections);
  }
  sections() {
    const s = this.settings;
    const profile = s.assistant_profile;
    const agents = this.choices.llm_agent;
    const unavailable = Object.keys(profile.agents).some(id => !agents.some(a => a.id === id));
    const disabled = agents.some(a => a.assist === false && (profile.agents[a.id] ?? profile.default_mode) !== "off");
    const result = {
      assistant_profile: { text: this.profileStatus(), issue: unavailable ? this.t("profile_unavailable") :
        disabled ? this.t("profile_assist_off") : null },
      music_setup: { text: this.t(!s.music_setup ? "music_not_configured" : s.music_setup.enabled ? "on" : "off") },
      speakers: { text: this.t("home_speakers") },
    };
    for (const key of skills) {
      const field = key === "weather" ? "weather_entity" : "rates_sensor";
      const choice = this.choices[field].find(item => item.id === s[field]);
      const builtin = key === "currency" && s.rates_builtin;
      // Сохранённый сенсор нужен редактору и при выключенном навыке.
      const entityId = !builtin && choice?.entity_id;
      const unavailable = entityId && this.sourceUnavailable(entityId);
      const issue = !s[key] || builtin ? null : !choice ? "editor_binding_missing" :
        unavailable ? "editor_binding_unavailable" :
        key === "currency" && !choice.format ? "error_invalid_rates" : null;
      result[key] = {
        entityId, unavailable,
        text: !s[key] ? this.t("off") : builtin ? this.t("currency_builtin") : choice?.label || this.t("on"),
        issue: issue && this.t(issue),
      };
    }
    const { text, tone } = this.voice.summary;
    result.voice = { text, issue: tone === "warn" ? text : null };
    return result;
  }
  link(key, text) {
    return row(icons[key], this.t(`title_${key}`), text, () => this.open(key), accents[key]);
  }
  cards(sections) {
    const nav = el("nav");
    for (const [name, keys] of Object.entries(groups)) {
      const group = el("details", "", "nav-group");
      group.open = !this.collapsed.has(name);
      group.ontoggle = () => {
        if (!group.isConnected) return;
        if (group.open) this.collapsed.delete(name);
        else this.collapsed.add(name);
      };
      const title = el("summary", this.t(`home_${name}`));
      title.append(icon("chevron-down"));
      const list = el("div", "", "ui-rows");
      for (const key of keys) {
        const { text, issue } = sections[key];
        const link = this.link(key, issue ? this.t("home_attention") : text);
        link.dataset.section = key;
        const { entityId, unavailable } = sections[key];
        if (entityId) this.skillBindings.push({ key, entityId, unavailable, link });
        if (issue) link.classList.add("warning");
        if (key === this.view) link.setAttribute("aria-current", "page");
        list.append(link);
      }
      group.append(title, list);
      nav.append(group);
    }
    return nav;
  }
  overview(sections) {
    const root = el("section", "", "detail");
    const title = el("h1", this.t("title_home"));
    title.tabIndex = -1;
    const issues = Object.keys(icons).filter(key => sections[key].issue);
    const status = el("div", "", `ui-box overview ${issues.length ? "warning" : "green"}`);
    const text = el("div");
    text.append(el("strong", this.t(issues.length ? "home_attention" : "home_ok")),
      el("small", issues.length ? this.t("home_fix") : this.t("home_summary")));
    status.append(icon(issues.length ? "alert-circle-outline" : "check-circle-outline"), text);
    root.append(title, status);
    if (issues.length) {
      const list = el("div", "", "ui-rows");
      for (const key of issues) {
        const link = this.link(key, sections[key].issue);
        link.dataset.issue = key;
        list.append(link);
      }
      root.append(list);
    }
    return root;
  }
  updateOverview(sections) {
    const active = this.shadowRoot.activeElement;
    const focused = active?.dataset.issue;
    const next = this.overview(sections);
    this.page.querySelector(".detail").replaceWith(next);
    if (focused || active?.tagName === "H1") {
      const target = focused && next.querySelector(`[data-issue="${focused}"]`);
      (target || next.querySelector("h1")).focus({ preventScroll: true });
    }
  }
  updateVoiceSummary() {
    if (!this.settings || !this.resources) return;
    const link = this.page.querySelector('[data-section="voice"]');
    if (!link) return;
    const { text, tone } = this.voice.summary;
    link.classList.toggle("warning", tone === "warn");
    link.querySelector("small").textContent = tone === "warn" ? this.t("home_attention") : text;
    if (this.view === "home") this.updateOverview(this.sections());
  }
  problem() {
    const box = el("div", "", "problem");
    box.setAttribute("role", "alert");
    const key = this.failure;
    const caption = this.t(`problem_${key}`);
    box.append(el("p", caption === `problem_${key}` ? this.t("problem_connection") : caption));
    if (key === "conflict" || key === "save_unknown") {
      box.append(
        button(this.t("reload"), async () => {
          if (await this.leave()) this.start();
        }),
      );
    } else if (!["not_found", "not_applied"].includes(key))
      box.append(button(this.t("retry"), () => this.refresh()));
    box.append(
      button(this.t("integration"), async () => {
        if (await this.leave()) this.host.navigate(integration);
      }),
    );
    return box;
  }
  render() {
    if (!this.resources) return;
    this.controller?.abort();
    this.controller = new AbortController();
    this.signal = this.controller.signal;
    const header = el("header");
    const back = button("", () => this.back(), "back");
    back.setAttribute("aria-label", this.t("go_back"));
    back.append(icon("arrow-left"));
    const brand = button("Pulsar", () => this.view !== "home" && this.open("home"), "wordmark");
    brand.prepend(icon("waveform"));
    brand.disabled = this.view === "home";
    header.append(back, brand);
    const focused = this.shadowRoot.activeElement;
    const restore = focused?.id && (this.page.contains(focused) || this.musicSetup?.dialog?.contains(focused));
    const selection =
      restore && focused.selectionStart != null ? [focused.selectionStart, focused.selectionEnd] : null;
    this.skillBindings.length = 0;
    this.page.replaceChildren(header);
    if (this.failure) this.page.append(this.problem());
    if (!this.settings || ["not_found", "not_applied"].includes(this.failure)) return;
    const status = el("div", this.notice ? this.t(this.notice) : "", "notice");
    status.setAttribute("aria-live", "polite");
    const main = el("main", "", this.view === "home" ? "home" : "child");
    const sections = this.sections();
    const root = this.view === "home" ? this.overview(sections) : el("section", "", "detail");
    if (this.musicSetup) this.musicSetup.render(root);
    else if (this.speakers) this.speakers.render(root);
    else if (this.draft) editor(this, root);
    else if (this.view === "voice") this.voice.render(root);
    main.append(this.cards(sections), root);
    this.page.append(status, main);
    if (restore) {
      const field = this.shadowRoot.getElementById(focused.id);
      field?.focus({ preventScroll: true });
      if (selection) field?.setSelectionRange(...selection);
    } else if (focused?.tagName === "H1") root.querySelector("h1")?.focus({ preventScroll: true });
  }
}

customElements.define("pulsar-panel", PulsarPanel);
