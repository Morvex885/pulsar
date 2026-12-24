import { button, el, icon } from "./elements.js";

const commands = ["default", "wave", "favorites", "everywhere"];
const targets = ["wave", "favorites", "default"];
const defaults = ["resume", "wave", "favorites"];
const integrations = "/config/integrations";
const ma = `${integrations}/integration/music_assistant`;
const assistants = "/config/voice-assistants/assistants";
const expose = "/config/voice-assistants/expose";

const draftDefaults = () => ({
  enabled: true, agent_context: false, like: false, feedback: false,
  wave: null, favorites: null, default: null, everywhere: null,
  wave_server: null, favorites_server: null, default_server: null,
});
const hasUri = (values) => values.wave || values.favorites ||
  (values.default && !defaults.includes(values.default));
const isResolved = ({ status }) => status === "ready" || status === "not_exposed";

function caption(title, subtitle) {
  const text = el("span", "", "music-caption");
  text.append(el("strong", title));
  if (subtitle) text.append(el("small", subtitle));
  return text;
}

function line(image, title, subtitle, action, end, arrow = true) {
  const row = action ? button("", action, "music-line") : el("div", "", "music-line");
  row.append(image, caption(title, subtitle));
  if (end) row.append(end);
  if (action && arrow) row.append(icon("chevron-right"));
  return row;
}

function artwork(key) {
  const tile = el("span", "", `music-art art-${key}`);
  tile.setAttribute("aria-hidden", "true");
  if (key === "favorites") tile.append(icon("heart"));
  return tile;
}

function hint(message) {
  const box = el("div", "", "music-hint");
  box.append(icon("information-outline"), el("span", message));
  return box;
}

function pair(label, value) {
  const row = el("div", "", "music-kv");
  row.append(el("span", label), el("b", value));
  return row;
}

function indicator(ok) {
  const mark = icon(ok ? "check-circle-outline" : "alert-circle-outline");
  mark.className = ok ? "on" : "music-attention";
  return mark;
}

export class MusicFields {
  constructor(panel, prefix) {
    this.panel = panel;
    this.prefix = prefix;
  }

  get errors() { return null; }

  t(key, vars = {}) {
    return this.panel.t(key).replace(/\{(\w+)\}/g, (match, name) => vars[name] ?? match);
  }

  text(key, vars, cls = "editor-help") {
    return el("p", this.t(`music_${key}`, vars), cls);
  }

  button(key, action, cls, id = key) {
    const node = el("button", this.t(`music_${key}`), cls);
    node.type = "button";
    node.id = `${this.prefix}-${id}`;
    node.addEventListener("click", action, { signal: this.panel.signal });
    return node;
  }

  links(...nodes) {
    const group = el("div", "", "ui-actions");
    group.append(...nodes);
    return group;
  }

  field(key, label, control, help, options = {}) {
    const wrapper = el("div", "", "editor-field");
    const title = el("label", this.t(`music_${label}`), "editor-label");
    control.id = title.htmlFor = `${this.prefix}-field-${label}`;
    wrapper.append(title, control);
    if (options.check) wrapper.classList.add("editor-checkbox");
    const describe = (suffix, message) => {
      message.id = `${control.id}-${suffix}`;
      control.setAttribute("aria-describedby", [control.getAttribute("aria-describedby"), message.id].filter(Boolean).join(" "));
      wrapper.append(message);
    };
    if (help) describe("help", this.text(help));
    const error = key && this.errors?.[key];
    if (error) {
      control.setAttribute("aria-invalid", "true");
      describe("error", el("p", this.t(`error_${error}`), "editor-error"));
    }
    return wrapper;
  }

  select(options, value, change) {
    const input = el("select");
    for (const [id, label] of options) input.add(new Option(label, id));
    input.value = value ?? "";
    input.onchange = () => change(input.value);
    return input;
  }
}

export class PlaylistPicker {
  constructor(fields, options) {
    this.ui = fields;
    this.options = options;
    this.token = 0;
  }

  close() {
    clearTimeout(this.timer);
    this.token++;
    this.search = null;
  }

  field(key) {
    const { ui, options } = this;
    const input = el("input");
    input.type = "text";
    input.autocomplete = "off";
    input.spellcheck = false;
    input.placeholder = ui.t(options.placeholder ?? "music_unset");
    input.value = options.value(key) ?? "";
    input.disabled = options.disabled?.() ?? false;
    input.oninput = (event) => {
      const value = input.value.trim() || null;
      const pasted = event.inputType === "insertFromPaste" && event.data?.trim() === value;
      if (pasted || value !== (options.value(key) ?? null)) options.edit(key, value, pasted, input);
    };
    const help = options.help ?? (key === "default" ? "uri_help" : `help_${key}`);
    const wrapper = ui.field(key, `uri_${key}`, input, help);
    const find = ui.button("find_playlist", () => this.open(key), null, `find-${key}`);
    find.disabled = input.disabled;
    wrapper.append(ui.links(find, ui.button("clear", () => options.clear(key), null, `clear-${key}`)));
    if (this.search?.target === key) wrapper.append(this.results());
    return wrapper;
  }

  focus(id) {
    this.ui.panel.shadowRoot.getElementById(`${this.ui.prefix}-${id}`)?.focus();
  }

  open(target, selection = null) {
    this.close();
    const servers = this.options.servers();
    this.search = {
      target, query: "", server: servers.length === 1 ? servers[0].entry_id : "", items: [], selection,
    };
    if (this.search.server) this.fetch(0);
    else this.ui.panel.render();
    this.focus("field-playlist_query");
  }

  async fetch(offset) {
    const { search, ui, options } = this;
    if (!search?.server) return;
    const request = ++this.token;
    search.busy = true;
    search.error = null;
    ui.panel.render();
    try {
      const { items, next_offset } = await ui.panel.request("music_playlists", {
        server: search.server, search: search.query.trim(), offset, ...options.scope?.(),
      });
      if (request !== this.token) return;
      search.items = offset ? [...search.items, ...items] : items;
      search.next = next_offset;
    } catch (error) {
      if (request !== this.token) return;
      search.error = error.code === "server_unavailable" ? "search_server_unavailable" : "search_failed";
      search.retryOffset = offset;
    }
    search.busy = false;
    ui.panel.render();
  }

  results() {
    const { ui, search: s, options } = this;
    const servers = options.servers();
    const section = el("section", "", s.selection ? "music-search" : "music-section");
    if (servers.length > 1) {
      const select = ui.select([
        ["", ui.t("music_choose_server")],
        ...servers.map(({ entry_id, title }) => [entry_id, title]),
      ], s.server, (value) => {
        clearTimeout(this.timer);
        this.token++;
        Object.assign(s, { server: value, items: [], next: null, error: null, busy: false });
        if (value) this.fetch(0);
        else ui.panel.render();
      });
      section.append(ui.field(null, "playlist_server", select));
    }
    const query = el("input");
    query.type = "search";
    query.maxLength = 128;
    query.value = s.query;
    query.disabled = !s.server;
    query.oninput = () => {
      clearTimeout(this.timer);
      this.token++;
      Object.assign(s, { query: query.value, busy: true, error: null, items: [], next: null });
      ui.panel.render();
      this.timer = setTimeout(() => this.fetch(0), 250);
    };
    const title = servers.find(({ entry_id }) => entry_id === s.server)?.title;
    if (s.selection) {
      query.id = `${ui.prefix}-field-playlist_query`;
      query.placeholder = ui.t("music_search_library");
      query.setAttribute("aria-label", query.placeholder);
      section.append(query);
    } else {
      const close = ui.button("close_search", () => {
        this.close();
        ui.panel.render();
        this.focus(`find-${s.target}`);
      });
      section.append(ui.field(null, "playlist_query", query), close);
      if (title) section.append(ui.text("playlist_source", { name: title }));
    }
    if (s.busy || s.error || !s.items.length) {
      const message = ui.text(s.busy ? "searching" : s.error ||
        (s.server ? "search_empty" : servers.length ? "search_pick_server" : "no_server"));
      message.setAttribute("role", "status");
      section.append(message);
    }
    const results = s.selection && s.items.length ? el("div", "", "music-group music-results") : null;
    if (results) section.append(results);
    for (const [index, { name, uri }] of s.items.entries()) {
      if (s.selection) {
        const selected = s.selection.value === uri && s.selection.server === s.server;
        const pick = line(artwork(index % 6), name, title, () => {
          s.selection = { value: uri, server: s.server, name };
          ui.panel.render();
        }, icon("check"), false);
        pick.id = `${ui.prefix}-playlist-${index}`;
        pick.setAttribute("aria-pressed", String(selected));
        results.append(pick);
        continue;
      }
      const pick = ui.button("pick_playlist", () => {
        options.pick(s.target, uri, s.server, name);
        this.close();
        ui.panel.render();
        this.focus(`field-uri_${s.target}`);
      }, "music-playlist", `playlist-${index}`);
      pick.replaceChildren(el("span", name), el("small", uri));
      section.append(pick);
    }
    if (!s.busy && (s.error || s.next != null)) section.append(ui.button(s.error ? "retry_search" : "more", () => {
      this.fetch(s.error ? s.retryOffset : s.next);
    }));
    return section;
  }
}

export class MusicSetup extends MusicFields {
  constructor(panel) {
    super(panel, "music-setup");
    this.statusToken = 0;
    this.path = [];
    this.playlists = new Map();
    this.picker = new PlaylistPicker(this, { servers: () => this.checking ? [] : this.servers });
  }

  get errors() { return this.panel.errors; }

  link(label, url) {
    const node = el("a", label);
    node.href = url;
    if (url.startsWith("https:")) {
      node.target = "_blank";
      node.rel = "noopener";
    } else {
      node.addEventListener("click", async (event) => {
        if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        if (await this.panel.leave()) this.panel.host.navigate(url);
      }, { signal: this.panel.signal });
    }
    return node;
  }

  get draft() { return this.panel.draft; }
  get saved() { return this.panel.settings.music_setup; }
  get servers() { return this.status?.servers ?? []; }

  close() {
    this.statusToken++;
    this.picker.close();
    this.dialog?.remove();
    this.dialog = null;
  }

  edit() {
    this.panel.draft = this.saved ? { ...this.saved } : draftDefaults();
    this.panel.baseline = JSON.stringify(this.draft);
    this.panel.errors = {};
    this.panel.changed();
    this.report = null;
    this.cleared = false;
  }

  saveErrors() {
    const errors = this.errors;
    const key = commands.find((key) => errors[key]);
    if (key || errors.base === "multiple_servers") {
      this.section = "commands";
      if (key) this.push(key);
      if (key && key !== "everywhere" && !defaults.includes(this.draft[key])) this.pick(key);
    } else if (errors.agent_context) this.section = "agent";
    else if (errors.like || errors.feedback) this.section = "like";
  }

  async load(pipeline = this.pipeline) {
    const p = this.panel;
    const token = ++this.statusToken;
    const current = () => p.musicSetup === this && p.view === "music_setup" && token === this.statusToken;
    this.pipeline = pipeline;
    this.library = null;
    this.report = null;
    this.checking = true;
    this.statusError = null;
    this.picker.close();
    p.render();
    try {
      const status = await p.request("music_status", pipeline ? { pipeline_id: pipeline } : {});
      if (!current()) return;
      this.status = status;
      this.pipeline = status.pipeline_id;
    } catch (error) {
      if (!current()) return;
      this.statusError = error.code === "pipeline_not_found" ? "pipeline_missing" : "check_failed";
      if (error.code === "pipeline_not_found") this.pipeline = null;
      this.status = null;
    }
    if (!current()) return;
    this.checking = false;
    const search = this.picker.search;
    if (search && !search.server && this.servers.length === 1) {
      search.server = this.servers[0].entry_id;
      this.picker.fetch(0);
    } else p.render();
  }

  set(key, value) {
    if (targets.includes(key) && (!value || defaults.includes(value))) this.draft[`${key}_server`] = null;
    this.draft[key] = value;
    delete this.panel.errors[key];
    if (this.panel.errors.base === "multiple_servers") delete this.panel.errors.base;
    this.report = null;
    this.panel.notice = null;
    this.panel.changed();
  }

  toggle(key) {
    const control = this.button(key, () => {
      this.set(key, !this.draft[key]);
      this.panel.render();
    }, "music-switch", `field-${key}`);
    control.setAttribute("aria-label", control.textContent);
    control.setAttribute("role", "switch");
    control.setAttribute("aria-checked", String(this.draft[key]));
    control.replaceChildren(el("i"));
    control.disabled = key === "feedback" && !this.draft.like;
    return control;
  }

  setting(key, help) {
    const row = el("div", "", "music-setting");
    const control = this.toggle(key);
    const label = caption(this.t(`music_${key}`), this.t(`music_${help}`));
    label.lastChild.id = `${control.id}-help`;
    control.setAttribute("aria-describedby", label.lastChild.id);
    row.append(label, control);
    if (this.errors[key]) {
      control.setAttribute("aria-invalid", "true");
      label.append(el("small", this.t(`error_${this.errors[key]}`), "editor-error"));
    }
    return row;
  }

  statusLine(root) {
    const status = this.status;
    const key = this.checking ? "checking" : this.statusError;
    if (key) root.append(this.text(key, {}, this.statusError ? "editor-error" : "editor-help"));
    const announcement = status && !this.checking ? this.t("music_checked") : key ? this.t(`music_${key}`) : "";
    if (this.panel.musicLive.textContent !== announcement) this.panel.musicLive.textContent = announcement;
    const id = root.classList.contains("music-footer") ? "check" : "check-dialog";
    const refresh = this.button("check", () => this.load(), "music-refresh", id);
    refresh.prepend(icon("refresh"));
    refresh.disabled = this.checking;
    root.append(refresh);
  }

  serversLine(root) {
    if (!this.status || this.checking) return;
    const names = this.servers.map(({ title }) => title).join(", ");
    root.append(this.text(names ? "servers" : "no_server", { names }));
  }

  candidate(candidate) {
    const { label, device_id } = candidate;
    return device_id ? this.link(label, `/config/devices/device/${encodeURIComponent(device_id)}`) : el("span", label);
  }

  playerName(speaker) {
    return speaker.candidates.find((item) => item.id === speaker.player)?.label || this.t("music_player_missing");
  }

  speakers(root) {
    root.append(this.text("pair_intro"));
    if (this.status && !this.checking) {
      const list = el("div", "", "music-group");
      for (const [index, speaker] of this.status.speakers.entries()) {
        const ok = speaker.status === "ready";
        const tile = icon("speaker");
        if (!ok) tile.className = "music-attention";
        const status = this.t(ok ? "music_connected" : "music_attention");
        const row = line(tile, speaker.area || this.t("music_no_area_label"),
          `${speaker.name} → ${this.playerName(speaker)} · ${status}`, () => this.enter("inspect", speaker), indicator(ok));
        row.id = `${this.prefix}-speaker-${index}`;
        list.append(row);
      }
      root.append(list.childElementCount ? list : this.text("no_speakers"), hint(this.t("music_pair_help")));
    }
    if (!this.status?.speakers.length || !this.servers.length) {
      this.serversLine(root);
      root.append(this.links(this.link(this.t("music_ma_settings"), ma), this.link(this.t("music_exposure"), expose)));
    }
    this.statusLine(root);
  }

  inspect(root) {
    const speaker = this.path.at(-1).speaker;
    const { area, name, status, reason, candidates, player, exposed, device_id } = speaker;
    const rows = el("div");
    rows.append(
      pair(this.t("music_area"), area || this.t("music_no_area_label")),
      pair(this.t("music_microphone"), name),
      pair(this.t("music_player"), this.playerName(speaker)),
      pair(this.t("music_exposed"), this.t(exposed ? "music_yes" : "music_no")),
    );
    root.append(rows);
    if (status !== "ready") root.append(this.text(`speaker_${status}`, {}, "editor-warning"));
    if (isResolved(speaker) && reason) root.append(hint(this.t(`music_reason_${reason}`)));
    const details = el("details");
    details.append(el("summary", this.t("music_agent_details")));
    if (candidates.length) {
      const list = el("ul", "", "music-list");
      for (const candidate of candidates) {
        const item = el("li");
        item.append(this.candidate(candidate));
        if (candidate.id === player) item.append(` · ${this.t("music_selected_player")}`);
        list.append(item);
      }
      details.append(el("strong", this.t("music_candidates")), list);
    }
    const links = this.links();
    if (device_id) links.append(this.link(this.t("music_device"), `/config/devices/device/${encodeURIComponent(device_id)}`));
    if (player && !exposed) links.append(this.link(this.t("music_exposure"), expose));
    if (!player) links.append(this.link(this.t("music_ma_settings"), ma));
    if (links.childElementCount) (status === "ready" ? details : root).append(links);
    this.serversLine(details);
    details.append(this.links(this.link(this.t("music_ma_settings"), ma), this.link(this.t("music_exposure"), expose)));
    root.append(details);
  }

  agentIssue() {
    const { agent, mcp, pipelines } = this.status;
    const serverIssue = !this.servers.length ? "no_server" :
      agent.ambiguous || this.servers.length > 1 ? "agent_ambiguous" :
      !mcp.length ? "agent_connect" : !mcp.some((api) => api.available) ? "agent_offline" : null;
    const issue = serverIssue || (
      !pipelines.length ? "no_pipelines" : !agent.name ? "no_agent" :
      agent.platform === "homeassistant" ? "agent_local" :
      agent.platform === "extended_openai_conversation" ? "agent_change" :
      agent.ma_selected == null ? "agent_unknown" :
      !agent.ma_selected ? "agent_select" : !agent.ma_tools ? "agent_unverified" :
      !agent.assist ? "agent_assist" : !agent.control ? "agent_control" : null
    );
    return { issue, serverIssue };
  }

  agentWarning(root, diagnostic) {
    const { agent } = this.status;
    const { issue, serverIssue } = diagnostic;
    const checks = el("div", "", "music-checks");
    const check = (key, ok) => {
      const row = el("div");
      const mark = indicator(ok);
      mark.setAttribute("aria-hidden", "false");
      mark.setAttribute("role", "img");
      mark.setAttribute("aria-label", this.t(ok ? "music_connected" : "music_attention"));
      row.append(mark, this.t(`music_agent_${key}`, { name: agent.name }));
      checks.append(row);
    };
    check("server_ready", this.servers.length === 1);
    check("mcp_ready", !serverIssue);
    check("assist_ready", agent.assist && agent.control);
    if (agent.name) check("selected", !serverIssue && agent.ma_selected && agent.ma_tools);
    root.append(checks);
    if (!issue) return;

    const warning = el("div", "", "editor-warning music-warning");
    const text = issue === "agent_select"
      ? caption(this.t("music_agent_select"), this.t(agent.assist ? "music_agent_keep_assist" : "music_agent_assist"))
      : this.text(issue, { name: agent.name }, "");
    let link;
    if (serverIssue) {
      link = this.servers.length ? this.link(this.t("music_integration_settings"), integrations)
        : this.link(this.t("music_ma_settings"), ma);
    } else if (agent.ma_selected != null && agent.platform) {
      link = this.link(this.t("profile_settings"), `${integrations}/integration/${encodeURIComponent(agent.platform)}`);
    } else {
      link = this.link(this.t("music_agent_settings"), assistants);
    }
    warning.append(indicator(false), text, link);
    root.append(warning);
  }

  agent(root) {
    const s = this.status;
    if (s?.pipelines.length) {
      const pipeline = this.select(s.pipelines.map(({ id, name }) => [id, name]), this.pipeline, (value) => this.load(value));
      root.append(this.field(null, "pipeline", pipeline, "pipeline_help"));
    }
    if (s && !this.checking) this.agentWarning(root, this.agentIssue());
    root.append(this.setting("agent_context", "context_short"));
    if (this.draft.agent_context) root.append(hint(this.t("music_privacy_short")));
    if (s && !this.checking) {
      const { agent, speakers } = s;
      const ready = speakers.filter((speaker) => speaker.status === "ready").length;

      const details = el("details");
      details.append(el("summary", this.t("music_agent_details")), this.text("context_help"), this.text("context_privacy"));
      details.append(speakers.length
        ? this.text("agent_speakers", { ready, total: speakers.length })
        : this.text("no_speakers"));
      if (speakers.some((speaker) => speaker.status === "not_exposed")) {
        details.append(this.links(this.link(this.t("music_exposure"), expose)));
      }
      this.serversLine(details);
      if (s.pipelines.length === 1) details.append(this.text("one_pipeline", { name: s.pipelines[0].name }));
      if (agent?.name) {
        details.append(this.text(agent.platform ? "agent_platform" : "agent_name", {
          name: agent.name, platform: agent.platform,
        }));
        if (agent.platform === "extended_openai_conversation") {
          details.append(this.text("extended"), this.links(
            this.link(this.t("music_extended_issue"), "https://github.com/jekalmin/extended_openai_conversation/issues/447"),
            this.link(this.t("music_extended2"), "https://github.com/outsharked/extended-openai-conversation-2#MCP-Options"),
            this.link(this.t("music_extended_pr"), "https://github.com/outsharked/extended-openai-conversation-2/pull/28"),
          ), this.text("extended2_help"));
        } else {
          const state = (ok) => this.t(ok == null ? "music_verify_agent" : ok ? "on" : "off");
          details.append(
            this.text("control_state", { state: state(agent.control) }),
            this.text("assist_state", { state: state(agent.assist) }),
            this.text("agent_selection_state", { state: state(agent.ma_selected) }),
            this.text("tools_state", { state: state(agent.ma_tools) }),
          );
        }
      }
      if (!s.mcp.length) details.append(this.text("no_mcp"));
      else {
        const sets = el("ul", "", "music-list");
        for (const { name, available } of s.mcp) sets.append(el("li", this.t("music_mcp_set", {
          name, state: this.t(available ? "music_loaded" : "offline"),
        })));
        details.append(el("strong", this.t("music_mcp")), sets);
      }
      details.append(this.text("agent_optional"));
      this.agentLinks(details);
      root.append(details);
    }
    this.statusLine(root);
  }

  agentLinks(root) {
    root.append(this.text("agent_next"), this.links(
      this.link(this.t("music_integration_settings"), integrations),
      this.link(this.t("music_agent_settings"), assistants),
      this.link(this.t("music_mcp_client"), "https://www.home-assistant.io/integrations/mcp/"),
      this.link(this.t("music_open_router"), "https://www.home-assistant.io/integrations/open_router/"),
      this.link(this.t("music_llama_cpp"), "https://www.home-assistant.io/integrations/llama_cpp/"),
    ));
  }

  reconcileCommands() {
    this.cleared = false;
    if (["wave", "favorites"].includes(this.draft.default) && !this.draft[this.draft.default]) {
      this.set("default", null);
      this.cleared = true;
    }
    if (!this.draft.default && this.draft.everywhere) {
      this.set("everywhere", null);
      this.cleared = true;
    }
  }

  phrase(key) {
    return this.t(key === "default" ? "music_default" : `music_phrase_${key}`);
  }

  commandValue(key) {
    const value = this.draft[key];
    if (!value) return this.t("music_unset");
    if (key === "everywhere") {
      const group = this.status?.groups.find((item) => item.id === value);
      return group ? group.label : this.t(this.status ? "missing" : "music_configured");
    }
    if (key === "default" && defaults.includes(value)) return this.t(`music_default_${value}`);
    const server = this.draft[`${key}_server`];
    if (this.status && !this.checking && !this.servers.some((s) => s.entry_id === server)) {
      return this.t("error_reselect_playlist");
    }
    const name = this.playlists.get(server)?.get(value);
    if (name) return name;
    return this.t(key === "default" ? "music_default_uri" : "music_configured");
  }

  async playlistNames() {
    const server = this.servers[0]?.entry_id;
    if (this.servers.length !== 1 || this.library === server || !hasUri(this.draft)) return;
    this.library = server;
    const token = this.statusToken;
    // Имена не хранятся в настройках. Не обходим всю библиотеку ради трёх подписей.
    let response;
    try {
      response = await this.panel.request("music_playlists", { server, search: "", offset: 0 });
    } catch {
      // Ошибка поиска не мешает редактировать URI вручную.
      if (token === this.statusToken) this.library = null;
      return;
    }
    if (token !== this.statusToken) return;
    for (const { name, uri } of response.items) this.rememberPlaylist(server, uri, name);
    if (this.section === "commands" && !this.picker.search) this.panel.render();
  }

  rememberPlaylist(server, uri, name) {
    if (!this.playlists.has(server)) this.playlists.set(server, new Map());
    this.playlists.get(server).set(uri, name);
  }

  commands(root) {
    root.append(this.text("commands_help"));
    if (this.servers.length > 1) root.append(this.text("multiple_servers", {}, "editor-warning"));
    const list = el("div", "", "music-group");
    for (const key of commands) {
      const row = line(artwork(key), this.phrase(key), this.commandValue(key), () => this.enter(key));
      row.id = `${this.prefix}-command-${key}`;
      list.append(row);
    }
    root.append(list);
    if (this.cleared) root.append(hint(this.t("music_dependencies_cleared")));
  }

  default(root) {
    root.append(this.text("action"));
    const choices = el("div", "", "music-choices");
    const current = this.draft.default;
    const custom = current && !defaults.includes(current);
    for (const value of [...defaults, "uri", ""]) {
      const label = el("label");
      const radio = el("input");
      radio.type = "radio";
      radio.name = "music-default";
      radio.id = `${this.prefix}-action-${value || "none"}`;
      radio.checked = (custom ? "uri" : current || "") === value;
      const linked = value === "wave" || value === "favorites";
      radio.disabled = linked && !this.draft[value];
      radio.onchange = () => {
        if (value === "uri") {
          this.pick("default");
          return;
        }
        this.set("default", value || null);
        this.reconcileCommands();
        this.panel.render();
      };
      const sub = linked ? this.commandValue(value) : value === "resume" ? this.t("music_resume_help") :
        value === "uri" ? (custom ? this.commandValue("default") : this.t("music_choose_library")) : "";
      label.append(radio, caption(this.t(value ? `music_default_${value}` : "music_unassign"), sub));
      choices.append(label);
    }
    root.append(choices);
    if (custom) root.append(this.button("change_playlist", () => this.pick("default")));
    if (!current) root.append(hint(this.t("music_default_empty")));
    if (this.errors.default) root.append(el("p", this.t(`error_${this.errors.default}`), "editor-error"));
  }

  playlist(root, key) {
    const value = this.draft[key];
    root.append(this.text(`help_${key}`));
    const list = el("div", "", "music-group");
    const select = () => this.pick(key);
    const row = line(artwork(key), this.commandValue(key),
      value ? this.servers.find(s => s.entry_id === this.draft[`${key}_server`])?.title : this.t("music_choose_library"), select);
    row.id = `${this.prefix}-source-${key}`;
    list.append(row);
    const choose = this.button("choose_playlist", select);
    choose.prepend(icon("playlist-music"));
    const actions = this.links(choose);
    if (value) actions.append(this.button("clear", () => {
      this.set(key, null);
      this.reconcileCommands();
      this.panel.render();
    }, "music-ghost"));
    root.append(list, actions);
    if (key === this.draft.default) root.append(hint(this.t("music_linked_playlist")));
    if (this.errors[key]) root.append(el("p", this.t(`error_${this.errors[key]}`), "editor-error"));
  }

  everywhere(root) {
    const groups = this.status?.groups ?? [];
    const options = groups.map(({ id, label, available }) => [id, available ? label : `${label} · ${this.t("offline")}`]);
    const current = this.draft.everywhere;
    if (current && !groups.some(({ id }) => id === current)) options.push([current, this.t("missing")]);
    const group = this.select([["", this.t("music_unset")], ...options], current, (value) => {
      this.set("everywhere", value || null);
      this.panel.render();
    });
    group.disabled = !current && (!this.draft.default || !groups.length);
    root.append(this.field("everywhere", "everywhere", group));
    if (!this.draft.default) {
      root.append(this.text("needs_default"), this.button("set_default", () => this.enter("default")));
    } else {
      root.append(hint(this.t("music_everywhere_help", { action: this.commandValue("default") })));
      if (this.status && !groups.length) root.append(this.text("no_groups"));
    }
  }

  pick(key) {
    const value = this.draft[key];
    const server = this.draft[`${key}_server`];
    this.push("picker");
    this.picker.open(key, { value: defaults.includes(value) ? null : value, server,
      name: this.playlists.get(server)?.get(value) });
  }

  choose(root, apply) {
    const s = this.picker.search;
    const key = s.target;
    const input = el("input");
    input.type = "text";
    input.autocomplete = "off";
    input.spellcheck = false;
    input.placeholder = "library://playlist/…";
    input.disabled = this.checking;
    input.value = s.selection.name ? "" : s.selection.value || "";
    const chosen = el("span", s.selection.name, "voice-live");
    chosen.setAttribute("role", "status");
    input.oninput = (event) => {
      const value = input.value.trim();
      // Правка пробелов или отмена ввода не переносит URI в другую библиотеку.
      const pasted = event.inputType === "insertFromPaste" && event.data?.trim() === value;
      const server = !pasted && value === s.selection.value ? s.selection.server :
        !pasted && value === this.draft[key] ? this.draft[`${key}_server`] :
        !pasted && value === this.saved?.[key] ? this.saved[`${key}_server`] :
        this.servers.length === 1 ? this.servers[0].entry_id : null;
      s.selection = { value, server };
      apply.disabled = !value;
      chosen.textContent = "";
      root.querySelector('.music-results [aria-pressed="true"]')?.setAttribute("aria-pressed", "false");
    };
    apply.disabled = !s.selection.value;
    root.append(this.picker.results(), this.field(key, "paste_uri", input));
    root.append(chosen);
    apply.onclick = () => {
      const { value, server, name } = s.selection;
      if (name) this.rememberPlaylist(server, value, name);
      this.draft[`${key}_server`] = server;
      this.set(key, value);
      this.reconcileCommands();
      this.finish();
    };
  }

  likeUpdates(root, speakers) {
    const outdated = speakers.filter((s) => s.like_update);
    if (!outdated.length) return;
    const notice = el("div", "", "editor-warning");
    const list = el("ul", "", "music-list");
    for (const speaker of outdated) {
      const row = el("li");
      row.append(this.candidate({ device_id: speaker.device_id, label: speaker.name }), ` — Pulsar ${speaker.like_update}`);
      list.append(row);
    }
    notice.append(el("strong", this.t("music_like_update")), list, this.text("like_update_help"));
    root.append(notice);
  }

  like(root) {
    root.append(this.setting("like", "like_help"), this.setting("feedback", "feedback_help"));
    if (this.status && !this.checking) {
      const rows = el("div");
      const details = el("details");
      details.append(el("summary", this.t("music_agent_details")));
      for (const s of this.status.speakers) {
        const problem = !s.pulsar ? "unsupported" : s.like_update ? "update_needed" :
          !s.event ? "event_missing" : !s.player ? "player_missing" : null;
        const feedback = s.led && s.clock ? "both" : s.led ? "led" : s.clock ? "clock" : "no_feedback";
        rows.append(pair(s.name, this.t(`music_${problem || feedback}`)));
        if (problem === "event_missing" || problem === "player_missing") {
          details.append(caption(s.name, this.t(s.event ? "music_like_no_player" : "music_like_no_event")));
        }
      }
      root.append(rows.childElementCount ? rows : this.text("no_speakers"));
      this.likeUpdates(details, this.status.speakers);
      if (details.childElementCount > 1) root.append(details);
    }
    root.append(hint(this.t("music_like_note")));
    if (this.statusError || this.checking) this.statusLine(root);
  }

  test(root) {
    if (!this.saved || this.panel.dirty) {
      root.append(hint(this.t("music_test_save")));
      return;
    }
    root.append(this.text("voice_test"));
    const examples = el("div", "", "music-group");
    const status = this.status;
    const issue = status && this.agentIssue().issue;
    const area = status?.speakers.find((s) => s.status === "ready" && s.area)?.area;
    const unavailable = this.checking ? "checking" : this.statusError || (!this.servers.length && "no_server");
    const example = (symbol, phrase, result, ai = true) => {
      const reason = unavailable || (ai && issue);
      examples.append(line(icon(symbol), phrase,
        reason ? this.t(`music_${reason}`, { name: status?.agent.name }) : result));
    };
    example("microphone-outline", this.t("music_test_current"),
      this.t(this.draft.agent_context ? "music_test_here" : "music_test_clarify"));
    if (this.saved.default) {
      example("music-note-outline", this.phrase("default"), this.commandValue("default"), false);
    }
    example("microphone-outline", this.t("music_test_other", { area: area || this.t("music_test_area") }),
      this.t(area ? "music_test_other_result" : "music_player_missing", { area }));
    root.append(examples);
    const options = this.links(...["test_worked", "test_failed", "test_later"].map((key) => {
      const b = this.button(key, () => { this.report = key; this.panel.render(); },
        key === "test_worked" ? "" : "music-ghost");
      b.setAttribute("aria-pressed", String(this.report === key));
      return b;
    }));
    root.append(options);
    if (this.report) root.append(hint(this.t(`music_${this.report}_next`)));
    if (this.report === "test_failed") {
      root.append(this.button("troubleshoot", () => {
        this.finish();
        this.open(this.draft.agent_context ? "agent" : "speakers");
      }));
    }
  }

  open(section) {
    this.section = section;
    if (section === "commands") this.playlistNames();
    this.panel.render();
  }

  dialogState() {
    if (!this.section) return null;
    // Результаты поиска и карточка колонки привязаны к прежней диагностике.
    return { section: this.section, before: this.before, cleared: this.cleared,
      path: this.path.filter(({ key }) => key !== "picker" && key !== "inspect") };
  }

  checkpoint() {
    return { values: { ...this.draft }, errors: { ...this.errors }, cleared: this.cleared };
  }

  push(key, speaker) {
    this.path.push({ key, speaker, ...this.checkpoint(), scroll: this.dialog?.scrollTop || 0,
      focus: this.panel.shadowRoot.activeElement?.id });
    if (this.dialog) this.dialog.scrollTop = 0;
  }

  enter(key, speaker) {
    this.push(key, speaker);
    this.panel.render();
    this.dialog.querySelector("h2").focus();
  }

  finish(cancel = false, all = false) {
    const p = this.panel;
    const section = this.section;
    if (all) this.path.length = 0;
    const frame = this.path.pop();
    if (cancel) {
      const snapshot = frame || this.before;
      p.draft = snapshot.values;
      p.errors = snapshot.errors;
      this.cleared = snapshot.cleared;
      p.changed();
    }
    this.picker.close();
    if (!frame) {
      this.cleared = false;
      this.section = this.before = null;
      this.dialog.close();
      this.dialog.remove();
      this.dialog = null;
    }
    p.render();
    if (frame) this.dialog.scrollTop = frame.scroll;
    const target = frame ? frame.focus : `${this.prefix}-${section}`;
    p.shadowRoot.getElementById(target)?.focus({ preventScroll: true });
  }

  renderDialog() {
    const frame = this.path.at(-1);
    const key = frame?.key || this.section;
    const dialog = this.dialog ??= el("dialog", "", "music-setup music-dialog");
    dialog.style.colorScheme = this.scheme;
    const title = commands.includes(key) ? this.phrase(key) : key === "inspect" ?
      frame.speaker.area || frame.speaker.name : this.t(`music_title_${key}`);
    const header = el("div", "", "music-titlebar");
    const body = el("div", "", "music-body");
    const actions = el("div", "", "music-actions");
    const editable = !["speakers", "inspect", "test"].includes(key);
    const cancel = () => this.finish(true);
    const close = () => this.finish(true, true);
    if (!dialog.open) {
      this.before ??= this.checkpoint();
      dialog.oncancel = (event) => {
        event.preventDefault();
        close();
      };
      this.panel.shadowRoot.append(dialog);
    }
    const tool = (symbol, label, action) => {
      const control = button("", action, "music-tool");
      control.setAttribute("aria-label", this.t(label));
      control.append(icon(symbol));
      return control;
    };
    if (frame) header.append(tool("arrow-left", "go_back", cancel));
    const heading = el("h2", title);
    heading.tabIndex = -1;
    header.append(heading, tool("close", "music_close_dialog", close));
    if (editable) actions.append(button(this.t("editor_cancel"), cancel, "music-ghost"));
    const label = key === "picker" ? "music_select" : frame ? "music_done" : editable ? "profile_apply" : "profile_close";
    const apply = button(this.t(label), () => this.finish(), "primary");
    actions.append(apply);
    if (key === "picker") this.choose(body, apply);
    else if (key === "wave" || key === "favorites") this.playlist(body, key);
    else this[key](body);
    const scroll = dialog.scrollTop;
    const resultScroll = dialog.querySelector(".music-results")?.scrollTop;
    const details = body.querySelector("details");
    if (details && dialog.getAttribute("aria-label") === title) details.open = !!dialog.querySelector("details[open]");
    dialog.setAttribute("aria-label", title);
    dialog.replaceChildren(header, body, actions);
    if (!dialog.open) dialog.showModal();
    dialog.scrollTop = scroll;
    const results = body.querySelector(".music-results");
    if (resultScroll && results) results.scrollTop = resultScroll;
  }

  row(section, symbol, hint, badge, attention = false) {
    const row = button("", () => this.open(section), `card-link music-row music-${section}`);
    row.id = `${this.prefix}-${section}`;
    const label = el("span");
    label.append(el("strong", this.t(`music_title_${section}`)), el("small", hint));
    row.append(icon(symbol), label);
    if (badge) {
      const badgeNode = el("span", badge, "music-badge");
      if (attention) badgeNode.classList.add("attention");
      row.append(badgeNode);
    }
    row.append(icon("chevron-right"));
    return row;
  }

  render(root) {
    root.classList.add("music-setup");
    const p = this.panel;
    this.scheme = p.hass.themes ? (p.hass.themes.darkMode ? "dark" : "light") : "inherit";
    root.style.colorScheme = this.scheme;
    const d = this.draft;
    const status = !this.checking && this.status;
    const head = el("div", "", "music-head");
    const toggle = this.toggle("enabled");
    toggle.prepend(el("span", this.t(d.enabled ? "music_on" : "music_off")));
    const test = this.button("title_test", () => this.open("test"), "music-test", "test");
    test.prepend(icon("microphone-outline"));
    test.disabled = !d.enabled;
    const title = el("h1", this.t("title_music_setup"));
    title.tabIndex = -1;
    const label = el("div", "", "music-caption");
    label.append(title, el("small", "Music Assistant"));
    head.append(icon("music-note-outline"), label, test, toggle);
    root.append(head);
    if (!d.enabled) {
      const disabled = hint(this.t("music_enabled_help"));
      disabled.append(this.button("turn_on", () => toggle.click()));
      root.append(disabled);
    }
    const error = this.errors.base || Object.values(this.errors)[0];
    if (error) root.append(el("p", this.t(`error_${error}`), "editor-error"));

    const speakers = status ? status.speakers : [];
    const ready = speakers.filter(isResolved).length;
    const issue = status && this.agentIssue().issue;
    const warning = (message, section, label) => {
      const box = el("div", "", "editor-warning music-warning");
      box.append(indicator(false), el("p", message), button(this.t(`music_${label}`), () => this.open(section)));
      root.append(box);
    };
    if (d.enabled && issue) {
      warning(this.t(`music_${issue === "agent_select" ? "mcp_notice" : issue}`, { name: status.agent.name }), "agent", "agent_help");
    } else if (d.enabled && status && speakers.some(s => !isResolved(s))) {
      warning(this.t("music_pair_notice"), "speakers", "attention");
    } else if (d.enabled && status && !d.default && !d.wave && !d.favorites && !d.like && !d.agent_context) {
      const intro = hint(this.t("music_first"));
      intro.append(this.button("set_default", () => { this.open("commands"); this.enter("default"); }, null, "intro"));
      root.append(intro);
    }
    if (d.enabled && status && hasUri(d) && this.servers.length > 1) {
      warning(this.t("music_multiple_servers"), "commands", "title_commands");
    } else if (d.enabled && status && targets.some((key) => d[`${key}_server`] && d[`${key}_server`] !== this.servers[0]?.entry_id)) {
      warning(this.t("error_reselect_playlist"), "commands", "title_commands");
    }
    if (d.enabled && status && d.everywhere && !status.groups.some((g) => g.id === d.everywhere && g.available)) {
      warning(this.t("music_review_group_next"), "commands", "title_commands");
    }

    const group = el("div", "", "music-group");
    const ok = this.t("music_connected");
    const check = this.t("music_attention");
    const speakerIssue = !speakers.length || speakers.some((s) => s.status !== "ready" || !s.exposed);
    group.append(
      this.row("speakers", "speaker", status ? this.t("music_resolved", { ready, total: speakers.length }) : "",
        status && (speakerIssue ? check : ok), speakerIssue),
      this.row("agent", "creation", status ? status.agent.name || this.t("music_no_agent") : "",
        status && (issue ? check : this.t("music_agent_ready")), !!issue),
    );
    const local = el("div", "", "music-group");
    const count = commands.filter((key) => d[key]).length;
    const likes = d.like && d.enabled;
    const noLike = likes && status && !speakers.some((s) => s.event && s.player);
    const action = d.default ? `${this.phrase("default")} · ${this.commandValue("default")}` : this.t("music_sources");
    local.append(
      this.row("commands", "playlist-music", action, this.t("music_count", { count })),
      this.row("like", "heart-outline", this.t(!likes ? "music_like_off" :
        d.feedback && !noLike ? "music_like_feedback_on" : "music_like_short"),
        likes && this.t(noLike ? "offline" : "music_like_on"), noLike),
    );
    root.append(group, el("h3", this.t("music_voice_commands"), "editor-help"), local);
    if (status && d.enabled) {
      if (!ready && count) root.append(this.text("review_local_next", {}, "editor-warning"));
      if (noLike) root.append(this.text("review_like_next", {}, "editor-warning"));
    }
    const footer = el("div", "", "music-footer");
    if (status && this.servers.length) {
      const server = el("span", this.t("music_servers_online", { names: this.servers.map((s) => s.title).join(", ") }));
      server.prepend(icon("check-circle-outline"));
      footer.append(server);
    }
    this.statusLine(footer);
    root.append(footer);
    if (!this.saved || p.dirty) {
      const actions = el("div", "", "music-actions music-save");
      if (p.dirty) actions.append(icon("content-save-outline"), el("span", this.t("music_dirty")));
      if (p.dirty) actions.append(this.button("reset", async () => {
        const discard = await p.confirm(p.t("discard_title"), p.t("discard_body"), this.t("music_reset"));
        if (discard && p.musicSetup === this) {
          this.edit();
          p.render();
        }
      }, "music-ghost"));
      const save = this.button("save", () => p.save("music_setup", d), "primary");
      save.disabled = d.enabled && this.servers.length > 1 && !!hasUri(d);
      actions.append(save);
      root.append(actions);
    }
    if (this.section) this.renderDialog();
  }
}
