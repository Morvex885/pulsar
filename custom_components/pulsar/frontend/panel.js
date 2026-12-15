import { editor, updateEditorStates } from "./editors.js";
import { MusicSetup } from "./music-setup.js";
import { VoiceSetup } from "./voice.js";
import { button, el, icon } from "./elements.js";

const domain = "pulsar";
const panelPath = `/${domain}`;
const integration = `/config/integrations/integration/${domain}`;
const skills = ["weather", "currency"];
// HA может размонтировать панель при переходе из бокового меню без beforeunload.
// Черновики живут только в текущем подключении и не попадают в хранилище браузера.
const drafts = new WeakMap();
const icons = {
  music_setup: "music",
  weather: "weather-partly-cloudy",
  currency: "currency-usd",
  voice: "account-voice",
  responses: "message-text-outline",
};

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
    this.voiceLive.setAttribute("aria-live", "polite");
    this.musicLive.setAttribute("aria-live", "polite");
    this.attachShadow({ mode: "open" }).append(link, this.page, this.voiceLive, this.musicLive);
    this.frames = [];
    this.layout = new ResizeObserver(([entry]) => {
      // Та же граница, что у .home .detail в panel.css.
      const wide = entry.contentRect.width >= 840;
      if (wide === this.wide) return;
      this.wide = wide;
      if (this.settings && this.view === "home") this.render();
    });
    this.sequence = 0;
    this.epoch = 0;
    this.localeEpoch = 0;
  }

  setProperties(props) {
    Object.assign(this, props);
    if (this.isConnected && this.hass) this.update();
  }
  connectedCallback() {
    this.layout.observe(this);
    window.addEventListener("popstate", this.pop);
    window.addEventListener("location-changed", this.locationChanged);
    if (this.hass) this.update();
  }
  disconnectedCallback() {
    if (this.dirty && !this.skip && !this.saving) {
      drafts.set(this.hass.connection, {
        entry: this.entryId, revision: this.revision, user: this.hass.user.id,
        view: this.view, arg: this.frame.arg, draft: this.draft,
        step: this.musicSetup?.step, defaultIsUri: this.musicSetup?.defaultIsUri,
      });
    }
    this.layout.disconnect();
    window.removeEventListener("popstate", this.pop);
    window.removeEventListener("location-changed", this.locationChanged);
    window.removeEventListener("beforeunload", beforeUnload);
    this.controller?.abort();
    this.dialog?.close();
    this.musicSetup?.close();
    this.voice?.close();
    this.epoch++;
    this.localeEpoch++;
    this.started = false;
    this.page.inert = false;
  }
  update() {
    const code = this.hass.locale.language.toLowerCase().split(/[-_]/, 1)[0];
    if (!this.started || this.lang !== code) this.translate(code);
    if (!this.started) {
      this.started = true;
      this.start();
    } else if (this.settings && this.resources) {
      updateEditorStates(this);
    }
  }
  async translate(language) {
    const token = ++this.localeEpoch;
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
      const ru = language === "ru";
      this.page.replaceChildren(
        el("p", ru ? "Не удалось загрузить переводы." : "Could not load translations."),
        button(ru ? "Повторить" : "Retry", () => this.translate(language)),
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
  get frame() {
    return this.frames.at(-1);
  }
  get view() {
    return this.frame?.view ?? "home";
  }
  get activeView() {
    if (this.view !== "home") return this.view;
    if (!this.wide) return "home";
    if (this.settings.music_setup?.enabled) return "music_setup";
    return skills.find((key) => this.settings[key]) ?? "home";
  }
  get dirty() {
    return this.draft != null && this.baseline !== JSON.stringify(this.draft);
  }
  changed() {
    if (this.dirty) window.addEventListener("beforeunload", beforeUnload);
    else window.removeEventListener("beforeunload", beforeUnload);
  }
  reset(keepMusicSetup = false) {
    this.voice?.stopAudio();
    this.voiceLive.textContent = "";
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
  start() {
    this.queryEntry = new URLSearchParams(location.search).get("config_entry");
    this.entryId = this.queryEntry;
    this.frames = [{ view: "home" }];
    this.saving = this.skip = this.restoring = this.saved = false;
    this.settings = null;
    this.voice?.close();
    this.voice = null;
    this.reset();
    const view = new URLSearchParams(location.search).get("view");
    // При возврате из настроек Assist HA может создать панель заново.
    if (view === "voice") {
      this.frames.push({ view, key: history.state?.pulsarScreen });
    } else if (view) {
      this.host.navigate(this.path("home"), { replace: true });
    }
    this.render();
    this.refresh();
  }
  locationChanged = () => {
    if (location.pathname !== panelPath || history.state?.dialog) return;
    const params = new URLSearchParams(location.search);
    if (params.get("config_entry") !== this.queryEntry || (!params.has("view") && this.view !== "home"))
      this.start();
  };
  install(data) {
    this.entryId = data.entry_id;
    if (this.musicSetup && this.revision !== data.revision) this.musicSetup.report = null;
    this.revision = data.revision;
    this.settings = data.settings;
    this.choices = data.choices;
    if (this.musicSetup && !this.settings.music_setup && !this.draft) this.musicSetup.edit(true);
  }
  async refresh() {
    const token = ++this.epoch;
    try {
      const data = await this.request("get");
      if (token !== this.epoch) return;
      if (this.draft && data.revision !== this.revision) {
        this.failure = "conflict";
      } else {
        this.install(data);
        this.failure = null;
        if (!this.voice) {
          this.voice = new VoiceSetup(this);
          this.voice.load();
        }
      }
    } catch (err) {
      if (token !== this.epoch) return;
      this.failure = err.code || "connection";
    }
    this.render();
  }
  async confirm(title, body, actionLabel, cancelLabel = this.t("keep_editing"), style = "danger") {
    if (this.dialog) return false;
    const dialog = (this.dialog = el("dialog"));
    const cancel = button(cancelLabel, () => dialog.close());
    cancel.autofocus = true;
    dialog.setAttribute("aria-label", title);
    dialog.append(
      el("h2", title),
      el("p", body),
      cancel,
      button(actionLabel, () => dialog.close("yes"), style),
    );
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
  async leave() {
    return (
      !this.saving &&
      (!this.dirty ||
        (await this.confirm(this.t("discard_title"), this.t("discard_body"), this.t("discard"))))
    );
  }
  async back() {
    if (!(await this.leave())) return;
    if (this.view === "home") {
      this.host.navigate(integration);
    } else if (!this.frame.key) {
      this.host.navigate(this.path("home"), { replace: true });
    } else {
      this.skip = true;
      history.back();
    }
  }
  pop = () => {
    if (location.pathname !== panelPath || history.state?.dialog || !this.frame) return;
    const key = history.state?.pulsarScreen;
    if (this.restoring && key === this.frame.key) {
      this.restoring = false;
      if (!this.saving) this.back();
      return;
    }
    if (this.view === "home" && !key) return;
    if (key && key === this.frame.key) return;
    const previous = this.frames.findIndex((frame) => frame.key === key);
    if (previous < 0) {
      this.start();
      return;
    }
    if (!this.skip && (this.dirty || this.saving)) {
      this.restoring = true;
      history.forward();
      return;
    }
    this.skip = false;
    this.frames.length = previous + 1;
    this.enter();
    if (this.saved) this.notice = "saved";
    this.saved = false;
    this.render();
    this.page.scrollTop = this.frame.scroll ?? 0;
    this.page.querySelectorAll("button")[this.frame.focus]?.focus({ preventScroll: true });
  };
  async open(view, arg) {
    if (!(await this.leave())) return;
    const frame = this.frame;
    frame.scroll = this.page.scrollTop;
    frame.focus = [...this.page.querySelectorAll("button")].indexOf(this.shadowRoot.activeElement);
    const key = ++this.sequence;
    if (!(await this.host.navigate(this.path(view), { data: { pulsarScreen: key } }))) return;
    this.frames.push({ view, arg, key });
    this.enter();
    this.render();
    this.page.scrollTop = 0;
    (this.page.querySelector("#music-setup-heading") ?? this.page.querySelector("h1"))?.focus();
  }
  restoreDraft() {
    const saved = drafts.get(this.hass.connection);
    if (!saved || saved.entry !== this.entryId || saved.user !== this.hass.user.id) return;
    if (saved.revision !== this.revision) {
      drafts.delete(this.hass.connection);
      return;
    }
    if (saved.view !== this.view || saved.arg !== this.frame.arg) return;
    drafts.delete(this.hass.connection);
    if (this.musicSetup) {
      this.musicSetup.edit(true);
      this.musicSetup.defaultIsUri = saved.defaultIsUri;
      this.musicSetup.go(saved.step, false);
    }
    this.draft = saved.draft;
    this.changed();
  }
  enter() {
    this.epoch++;
    this.reset();
    const { arg, view } = this.frame;
    const s = this.settings;
    switch (view) {
      case "music_setup":
        this.musicSetup = new MusicSetup(this);
        if (!s.music_setup) this.musicSetup.edit(true);
        this.restoreDraft();
        this.refresh();
        this.musicSetup.load();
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
      case "response":
        this.draft = { skill: arg, source: s.responses[arg] ?? "" };
        break;
      default:
        return;
    }
    this.baseline = JSON.stringify(this.draft);
    this.restoreDraft();
    this.refresh();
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
        this.reset(!!musicSetup);
        this.install(result.snapshot);
        if (!result.applied) this.failure = "not_applied";
        else if (musicSetup) {
          musicSetup.savedChanges();
          this.notice = "saved";
        } else {
          this.saved = true;
          this.skip = true;
          history.back();
          return;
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
    const invalid = this.page.querySelector('[aria-invalid="true"]');
    if (invalid) {
      const details = invalid.closest("details");
      if (details) details.open = true;
      invalid.focus();
    } else {
      this.page.scrollTop = 0;
      if (action === "music_setup") this.page.querySelector("#music-setup-heading")?.focus({ preventScroll: true });
    }
  }

  cards(active) {
    const nav = el("nav");
    for (const key of ["music_setup", ...skills, "voice", "responses"]) {
      const card = el("div", "", `card ${key}${key === active ? " active" : ""}`);
      const link = button("", () => this.open(key), "card-link");
      const body = el("span");
      body.append(el("strong", this.t(`title_${key}`)));
      if (key === "voice") {
        this.voiceBadge = el("small", this.t("voice_active"), "on");
        this.voiceBadge.hidden = this.voice.state !== "active";
        body.append(this.voiceBadge, el("small", this.t("voice_language")));
      }
      if (key === "music_setup") {
        const status = !this.settings.music_setup ? "music_not_configured" :
          this.settings.music_setup.enabled ? "on" : "off";
        body.append(el("small", this.t(status), status));
      }
      if (skills.includes(key)) {
        const status = this.settings[key] ? "on" : "off";
        body.append(el("small", this.t(status), status));
      }
      link.append(icon(icons[key]), body, icon("chevron-right"));
      card.append(link);
      if (skills.includes(key)) card.append(el("p", this.t(`example_${key}`), "example"));
      nav.append(card);
    }
    return nav;
  }
  row(view, text, arg, detail) {
    const b = button("", () => this.open(view, arg), "row");
    const label = el("span", text);
    if (detail) label.append(el("small", detail));
    b.append(label, icon("chevron-right"));
    return b;
  }
  content(root, view) {
    const s = this.settings;
    if (view === "music_setup") {
      if (this.musicSetup) this.musicSetup.render(root);
      else {
        const values = s.music_setup;
        root.append(el("p", this.t("music_home_summary")));
        const summary = new MusicSetup(this);
        summary.overview(root, values);
        root.append(this.row("music_setup", this.t("music_open_setup")));
      }
    } else if (this.draft) {
      if (view === "response") root.append(el("h3", this.t(`title_${this.draft.skill}`)));
      editor(this, root);
    } else if (view === "voice") {
      this.voice.render(root);
    } else if (view === "responses") {
      const enabled = skills.filter((key) => s[key]);
      if (!enabled.length)
        root.append(
          el("p", this.t("empty_responses")),
          button(this.t("choose"), () => this.back()),
        );
      for (const key of enabled)
        root.append(this.row("response", this.t(`title_${key}`), key, s.responses[key] || this.t(`example_${key}`)));
    } else if (view === "home") {
      root.append(el("p", this.t("intro")), this.row("music_setup", this.t("title_music_setup"), null, this.t("music_home_summary")));
      for (const key of skills) root.append(this.row(key, this.t(`title_${key}`), null, this.t(`example_${key}`)));
    } else {
      root.append(el("p", this.t(`example_${view}`)), this.row(view, this.t("configure")));
    }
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
    const title = el("h1", this.view === "home" ? "Pulsar" : this.t(`title_${this.view}`));
    title.tabIndex = -1;
    header.append(back, title);
    const focused = this.shadowRoot.activeElement;
    const restore = focused?.id && this.page.contains(focused);
    const selection =
      restore && focused.selectionStart != null ? [focused.selectionStart, focused.selectionEnd] : null;
    this.page.replaceChildren(header);
    if (this.failure) this.page.append(this.problem());
    if (!this.settings || ["not_found", "not_applied"].includes(this.failure)) return;
    const status = el("div", this.notice ? this.t(this.notice) : "", "notice");
    status.setAttribute("aria-live", "polite");
    const main = el("main", "", this.view === "home" ? "home" : "child");
    const selected = this.activeView;
    const root = el("section", "", "card detail");
    if (this.view === "home") root.append(el("h2", this.t(`title_${selected}`)));
    if (!this.draft && Object.keys(this.errors).length) {
      root.append(
        el("p", this.t(`error_${this.errors.base || Object.values(this.errors)[0]}`), "editor-error"),
      );
    }
    this.content(root, selected);
    main.append(this.cards(selected === "response" ? "responses" : selected), root);
    this.page.append(status, main);
    if (restore) {
      const field = this.shadowRoot.getElementById(focused.id);
      field?.focus({ preventScroll: true });
      if (selection) field?.setSelectionRange(...selection);
    } else if (focused?.tagName === "H1") title.focus({ preventScroll: true });
  }
}

customElements.define("pulsar-panel", PulsarPanel);
