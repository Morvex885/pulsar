const steps = ["speakers", "agent", "commands", "like", "review"];
const targets = ["wave", "favorites", "default"];
const defaults = ["resume", "wave", "favorites"];
const integrations = "/config/integrations";
const ma = `${integrations}/integration/music_assistant`;
const assistants = "/config/voice-assistants/assistants";
const expose = "/config/voice-assistants/expose";

function el(tag, text, cls) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}

const draftDefaults = () => ({
  enabled: true, agent_context: false, like: false, feedback: false,
  wave: null, favorites: null, default: null, everywhere: null,
  wave_server: null, favorites_server: null, default_server: null,
});
const hasUri = (values) => values.wave || values.favorites ||
  (values.default && !defaults.includes(values.default));
const isResolved = ({ status }) => status === "ready" || status === "not_exposed";

export class MusicSetup {
  constructor(panel) {
    this.panel = panel;
    this.step = 0;
    this.statusToken = 0;
    this.searchToken = 0;
    this.pairs = new Map();
  }

  t(key, vars = {}) {
    return this.panel.t(key).replace(/\{(\w+)\}/g, (match, name) => vars[name] ?? match);
  }

  text(key, vars, cls = "editor-help") {
    return el("p", this.t(`music_${key}`, vars), cls);
  }

  button(key, action, cls, id = key) {
    const node = el("button", this.t(`music_${key}`), cls);
    node.type = "button";
    node.id = `music-setup-${id}`;
    node.addEventListener("click", action, { signal: this.panel.signal });
    return node;
  }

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

  links(...nodes) {
    const group = el("div", "", "editor-links");
    group.append(...nodes);
    return group;
  }

  get draft() { return this.panel.draft; }
  get saved() { return this.panel.settings.music_setup; }
  get servers() { return this.status?.servers ?? []; }

  stopSearch() {
    clearTimeout(this.searchTimer);
    this.searchToken++;
    this.search = null;
  }

  close() {
    this.statusToken++;
    this.stopSearch();
  }

  edit(resume = false) {
    this.panel.draft = this.saved ? { ...this.saved } : draftDefaults();
    this.panel.baseline = JSON.stringify(this.draft);
    this.panel.errors = {};
    this.report = null;
    this.cleared = false;
    this.defaultIsUri = !!(this.draft.default && !defaults.includes(this.draft.default));
    this.go(0, !resume);
  }

  go(step, render = true) {
    this.stopSearch();
    this.step = step;
    if (!render) return;
    this.panel.render();
    this.panel.page.querySelector("#music-setup-heading")?.focus();
  }

  async reset() {
    const p = this.panel;
    if (!p.dirty || !(await p.confirm(p.t("discard_title"), p.t("discard_body"), this.t("music_reset")))) return;
    this.edit();
  }

  savedChanges() {
    this.stopSearch();
    this.report = null;
  }

  saveErrors() {
    if (!this.draft) return;
    const errors = this.panel.errors;
    if (targets.some((key) => errors[key]) || errors.everywhere || errors.base === "multiple_servers") {
      if (this.step !== 2) this.go(2, false);
    } else if (errors.agent_context) this.go(1, false);
    else if (errors.like || errors.feedback) this.go(3, false);
  }

  async load(pipeline = this.pipeline) {
    const p = this.panel;
    const token = ++this.statusToken;
    const current = () => p.musicSetup === this && p.view === "music_setup" && token === this.statusToken;
    this.pipeline = pipeline;
    this.report = null;
    this.checking = true;
    this.statusError = null;
    this.stopSearch();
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
    p.render();
  }

  field(key, label, control, help, options = {}) {
    const wrapper = el("div", "", "editor-field");
    const title = el("label", this.t(`music_${label}`), "editor-label");
    control.id = title.htmlFor = `music-setup-field-${label}`;
    wrapper.append(title, control);
    if (options.check) wrapper.classList.add("editor-checkbox");
    const describe = (suffix, message) => {
      message.id = `${control.id}-${suffix}`;
      control.setAttribute("aria-describedby", [control.getAttribute("aria-describedby"), message.id].filter(Boolean).join(" "));
      wrapper.append(message);
    };
    if (help) describe("help", this.text(help));
    const error = key && this.panel.errors[key];
    if (error) {
      control.setAttribute("aria-invalid", "true");
      describe("error", el("p", this.t(`error_${error}`), "editor-error"));
    }
    return wrapper;
  }

  set(key, value) {
    if (targets.includes(key) && (!value || defaults.includes(value))) this.draft[`${key}_server`] = null;
    this.draft[key] = value;
    delete this.panel.errors[key];
    if (this.panel.errors.base === "multiple_servers") delete this.panel.errors.base;
    this.report = null;
    this.panel.changed();
  }

  check(key, help) {
    const input = el("input");
    input.type = "checkbox";
    input.checked = this.draft[key];
    input.onchange = () => this.set(key, input.checked);
    return this.field(key, key, input, help, { check: true });
  }

  select(options, value, change) {
    const input = el("select");
    for (const [id, label] of options) input.add(new Option(label, id));
    input.value = value ?? "";
    input.onchange = () => change(input.value);
    return input;
  }

  statusLine(root) {
    const status = this.status;
    const key = this.checking ? "checking" : this.statusError;
    if (key) root.append(this.text(key, {}, this.statusError ? "editor-error" : "editor-help"));
    const announcement = status && !this.checking ? this.t("music_checked") : key ? this.t(`music_${key}`) : "";
    if (this.panel.musicLive.textContent !== announcement) this.panel.musicLive.textContent = announcement;
    root.append(this.button("check", () => this.load()));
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

  speakers(root) {
    this.serversLine(root);
    if (this.status && !this.checking) {
      const speakers = this.status.speakers;
      const ready = speakers.filter(isResolved).length;
      root.append(this.text("resolved", { ready, total: speakers.length }));
      if (!speakers.length) root.append(this.text("no_speakers"));
      for (const speaker of speakers) {
        const { area, candidates, device_id, name, player, reason, status, exposed } = speaker;
        const details = el("details", "", "music-pair");
        details.open = this.pairs.get(device_id) ?? (status !== "ready" || !exposed);
        details.addEventListener("toggle", () => this.pairs.set(device_id, details.open), { signal: this.panel.signal });
        const summary = el("summary", name);
        summary.append(el("small", area || this.t("music_no_area_label")));
        details.append(summary);
        if (isResolved(speaker) && reason) details.append(this.text(`reason_${reason}`));
        if (status !== "ready") details.append(this.text(`speaker_${status}`, {}, "editor-warning"));
        if (!exposed && isResolved(speaker)) {
          if (status !== "not_exposed") details.append(this.text("speaker_not_exposed"));
          details.append(this.links(this.link(this.t("music_exposure"), expose)));
        }
        if (candidates.length) {
          const list = el("ul", "", "music-list");
          for (const candidate of candidates) {
            const item = el("li");
            item.append(this.candidate(candidate));
            if (candidate.id === player) item.append(document.createTextNode(` · ${this.t("music_selected_player")}`));
            list.append(item);
          }
          details.append(el("h3", this.t("music_candidates")), list);
        }
        details.append(this.links(this.link(this.t("music_device"), `/config/devices/device/${encodeURIComponent(device_id)}`)));
        root.append(details);
      }
    }
    root.append(this.links(this.link(this.t("music_ma_settings"), ma), this.link(this.t("music_exposure"), expose)));
    this.statusLine(root);
  }

  agent(root) {
    root.append(this.check("agent_context", "context_help"), this.text("context_privacy"));
    const s = this.status;
    if (s?.pipelines.length > 1) {
      const pipeline = this.select(s.pipelines.map(({ id, name }) => [id, name]), this.pipeline, (value) => this.load(value));
      root.append(this.field(null, "pipeline", pipeline, "pipeline_help"));
    }
    if (s && !this.checking) {
      const { agent, speakers, mcp } = s;
      const ready = speakers.filter((speaker) => speaker.status === "ready").length;
      root.append(speakers.length
        ? this.text("agent_speakers", { ready, total: speakers.length })
        : this.text("no_speakers"));
      if (speakers.some((speaker) => speaker.status === "not_exposed")) {
        root.append(this.links(this.link(this.t("music_exposure"), expose)));
      }
      const connected = mcp.some((api) => api.available);
      const ambiguous = agent?.ambiguous || this.servers.length > 1;
      const serverIssue = !this.servers.length ? "no_server" : ambiguous ? "agent_ambiguous" :
        !mcp.length ? "agent_connect" : !connected ? "agent_offline" : null;
      if (serverIssue) {
        root.append(this.text(serverIssue, {}, "editor-warning"), this.links(
          this.servers.length ? this.link(this.t("music_integration_settings"), integrations)
            : this.link(this.t("music_ma_settings"), ma)));
      }
      const extended = agent?.platform === "extended_openai_conversation";
      const agentIssue = !s.pipelines.length ? "no_pipelines" : !agent?.name ? "no_agent" :
        extended ? "agent_change" : agent.ma_tools == null ? "agent_unknown" :
        !agent.control || !agent.ma_tools ? "agent_select" : !agent.assist ? "agent_assist" : null;
      if (agentIssue && !(serverIssue && agentIssue === "agent_select")) {
        root.append(this.text(agentIssue), this.links(this.link(this.t("music_agent_settings"), assistants)));
      }
      if (!serverIssue && !agentIssue) root.append(this.text("agent_ready"));
      else root.append(this.text("agent_optional"));

      const details = el("details");
      details.append(el("summary", this.t("music_agent_details")));
      this.serversLine(details);
      if (s.pipelines.length === 1) details.append(this.text("one_pipeline", { name: s.pipelines[0].name }));
      if (agent?.name) {
        details.append(this.text(agent.platform ? "agent_platform" : "agent_name", {
          name: agent.name, platform: agent.platform,
        }));
        if (extended) {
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

  setUri(key, value, server) {
    this.draft[`${key}_server`] = server;
    this.set(key, value);
    this.reconcileCommands();
  }

  uriField(key) {
    const input = el("input");
    input.type = "text";
    input.autocomplete = "off";
    input.spellcheck = false;
    input.placeholder = this.t("music_unset");
    input.value = this.draft[key] ?? "";
    input.oninput = (event) => {
      const value = input.value.trim() || null;
      const pasted = event.inputType === "insertFromPaste" && event.data?.trim() === value;
      if (!pasted && value === this.draft[key]) return;
      const server = this.servers.length === 1 ? this.servers[0].entry_id : null;
      // Правка пробелов или отмена ввода не переносит URI в другую библиотеку.
      const owner = !pasted && value === this.saved?.[key] ? this.saved[`${key}_server`] : server;
      this.setUri(key, value, owner);
      this.updateCommandControls(input.closest(".music-setup"));
    };
    const wrapper = this.field(key, `uri_${key}`, input, key === "default" ? "uri_help" : `help_${key}`);
    wrapper.append(this.links(
      this.button("find_playlist", () => this.openSearch(key), null, `find-${key}`),
      this.button("clear", () => this.clearUri(key), null, `clear-${key}`),
    ));
    if (this.search?.target === key) this.playlistSearch(wrapper);
    return wrapper;
  }

  clearUri(key) {
    this.set(key, null);
    if (key === "default") this.defaultIsUri = false;
    this.reconcileCommands();
    this.panel.render();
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

  updateCommandControls(root) {
    const defaultSelect = root.querySelector("#music-setup-field-default");
    for (const option of defaultSelect.options) {
      if (["wave", "favorites"].includes(option.value)) option.disabled = !this.draft[option.value];
    }
    defaultSelect.value = this.defaultIsUri ? "uri" : (this.draft.default ?? "");
    const group = root.querySelector("#music-setup-field-everywhere");
    group.disabled = !this.draft.everywhere && (!this.draft.default || !this.status?.groups.length);
    group.value = this.draft.everywhere ?? "";
    root.querySelector("#music-dependencies-cleared").hidden = !this.cleared;
  }

  commands(root) {
    root.append(this.text("uri_help"));
    if (this.servers.length > 1) root.append(this.text("multiple_servers", {}, "editor-warning"));
    root.append(this.uriField("wave"), this.uriField("favorites"));
    const option = (key) => [key, this.t(`music_default_${key}`)];
    const defaultSelect = this.select([
      ["", this.t("music_unset")], option("resume"),
      option("wave"), option("favorites"), option("uri"),
    ], this.defaultIsUri ? "uri" : this.draft.default, (value) => {
      this.defaultIsUri = value === "uri";
      this.set("default", this.defaultIsUri ? null : value || null);
      this.reconcileCommands();
      if (this.search?.target === "default") this.stopSearch();
      this.panel.render();
    });
    root.append(this.field(this.defaultIsUri ? null : "default", "default", defaultSelect));
    if (this.defaultIsUri) root.append(this.uriField("default"));
    const groups = this.status?.groups ?? [];
    const groupOptions = groups.map(({ id, label, available }) => [id, available ? label : `${label} · ${this.t("offline")}`]);
    const current = this.draft.everywhere;
    if (current && !groups.some(({ id }) => id === current)) groupOptions.push([current, this.t("missing")]);
    const group = this.select([["", this.t("music_unset")], ...groupOptions], current, (value) => this.set("everywhere", value || null));
    root.append(this.field("everywhere", "everywhere", group, "everywhere_help"));
    if (this.status && !groups.length) root.append(this.text("no_groups"));
    const cleared = this.text("dependencies_cleared");
    cleared.id = "music-dependencies-cleared";
    cleared.setAttribute("role", "status");
    root.append(cleared);
    this.updateCommandControls(root);
    this.statusLine(root);
  }

  openSearch(target) {
    this.stopSearch();
    this.search = { target, query: "", server: this.servers.length === 1 ? this.servers[0].entry_id : "", items: [] };
    if (this.search.server) this.searchPlaylists(0);
    else this.panel.render();
    this.panel.page.querySelector("#music-setup-field-playlist_query")?.focus();
  }

  async searchPlaylists(offset) {
    const search = this.search;
    const request = ++this.searchToken;
    const current = () => this.search === search && this.searchToken === request;
    if (!search.server) return;
    search.busy = true;
    search.error = null;
    this.panel.render();
    try {
      const { items, next_offset } = await this.panel.request("music_playlists", {
        server: search.server, search: search.query.trim(), offset,
      });
      if (!current()) return;
      search.items = offset ? [...search.items, ...items] : items;
      search.next = next_offset;
    } catch (error) {
      if (!current()) return;
      search.error = error.code === "server_unavailable" ? "search_server_unavailable" : "search_failed";
      search.retryOffset = offset;
    }
    search.busy = false;
    this.panel.render();
  }

  playlistSearch(root) {
    const s = this.search;
    const section = el("section", "", "music-section");
    if (this.servers.length > 1) {
      const select = this.select([
        ["", this.t("music_choose_server")],
        ...this.servers.map(({ entry_id, title }) => [entry_id, title]),
      ], s.server, (value) => {
        clearTimeout(this.searchTimer);
        this.searchToken++;
        Object.assign(s, { server: value, items: [], next: null, error: null, busy: false });
        if (value) this.searchPlaylists(0);
        else this.panel.render();
      });
      section.append(this.field(null, "playlist_server", select));
    }
    const query = el("input");
    query.type = "search";
    query.maxLength = 128;
    query.value = s.query;
    query.oninput = () => {
      clearTimeout(this.searchTimer);
      this.searchToken++;
      Object.assign(s, { query: query.value, busy: true, error: null, items: [], next: null });
      this.panel.render();
      this.searchTimer = setTimeout(() => this.searchPlaylists(0), 250);
    };
    query.disabled = !s.server;
    const close = this.button("close_search", () => {
      this.stopSearch();
      this.panel.render();
      this.panel.page.querySelector(`#music-setup-find-${s.target}`)?.focus();
    });
    section.append(this.field(null, "playlist_query", query), close);
    const title = this.servers.find(({ entry_id }) => entry_id === s.server)?.title;
    if (title) section.append(this.text("playlist_source", { name: title }));
    const message = this.text(s.busy ? "searching" : s.error ||
      (s.server ? "search_empty" : this.servers.length ? "search_pick_server" : "no_server"));
    if (s.busy || s.error || !s.items.length) {
      message.setAttribute("role", "status");
      section.append(message);
    }
    for (const [index, { name, uri }] of s.items.entries()) {
      const pick = this.button("pick_playlist", () => {
        this.setUri(s.target, uri, s.server);
        this.stopSearch();
        this.panel.render();
        this.panel.page.querySelector(`#music-setup-field-uri_${s.target}`)?.focus();
      }, "music-playlist", `playlist-${index}`);
      pick.replaceChildren(el("span", name), el("small", uri));
      section.append(pick);
    }
    if (!s.busy && (s.error || s.next != null)) section.append(this.button(s.error ? "retry_search" : "more", () => {
      this.searchPlaylists(s.error ? s.retryOffset : s.next);
    }));
    root.append(section);
  }

  likeUpdates(root, speakers) {
    const outdated = speakers.filter((s) => s.like_update);
    if (!outdated.length) return;
    const notice = el("div", "", "editor-warning");
    const list = el("ul", "", "music-list");
    for (const speaker of outdated) {
      const row = el("li");
      row.append(this.candidate({ device_id: speaker.device_id, label: speaker.name }), ` — Pulsar ${speaker.like_update}`);
      if (this.step === steps.indexOf("like")) row.append(this.feedbackInfo(speaker));
      list.append(row);
    }
    notice.append(el("strong", this.t("music_like_update")), list, this.text("like_update_help"));
    root.append(notice);
  }

  feedbackInfo(speaker) {
    const lights = [speaker.led && this.t("music_led"), speaker.clock && this.t("music_clock")].filter(Boolean).join(", ");
    return el("small", this.t(lights ? "music_like_feedback" : "music_like_no_feedback", { lights }));
  }

  like(root) {
    root.append(this.check("like", "like_help"), this.check("feedback", "feedback_help"));
    if (this.status && !this.checking) {
      const list = el("ul", "", "music-list");
      this.likeUpdates(root, this.status.speakers);
      for (const s of this.status.speakers) {
        if (s.like_update) continue;
        const item = el("li", s.name);
        const rate = !s.pulsar ? "like_other_platform" : !s.event ? "like_no_event" : !s.player ? "like_no_player" : "like_ready";
        item.append(el("small", this.t(`music_${rate}`)), this.feedbackInfo(s));
        list.append(item);
      }
      if (list.childElementCount) root.append(list);
      if (!this.status.speakers.length) root.append(this.text("no_speakers"));
    }
    this.statusLine(root);
  }

  overview(root, values) {
    const data = this.status;
    const { enabled } = values;
    if (!enabled) root.append(this.text("mode_disabled"));
    const list = el("ul", "", "music-list");
    const line = (key, state) => list.append(el("li", this.t(`music_${key}`, { state })));
    if (data) {
      const ready = data.speakers.filter(isResolved).length;
      list.append(el("li", this.t("music_resolved", { ready, total: data.speakers.length })));
    }
    const mark = (condition) => this.t(condition ? "on" : "off");
    const available = (key) => {
      if (!values[key]) return this.t("music_unset");
      if (!enabled) return this.t("music_saved_inactive");
      if (key === "everywhere") key = "default";
      if (key === "default" && ["wave", "favorites"].includes(values.default)) key = values.default;
      if (data && values[key] !== "resume") {
        if (this.servers.length !== 1) return this.t("offline");
        if (values[`${key}_server`] !== this.servers[0].entry_id) return this.t("error_reselect_playlist");
      }
      return this.t("music_configured");
    };
    line("review_context", mark(enabled && values.agent_context));
    if (enabled && values.agent_context && (!data || data.agent?.assist !== true || data.agent.ma_tools !== true || data.agent.ambiguous)) {
      list.append(el("li", this.t("music_review_agent_next")));
    }
    for (const key of [...targets, "everywhere"]) line(`review_${key}`, available(key));
    const likes = enabled && values.like;
    const canLike = data?.speakers.some((s) => s.event && s.player);
    line("review_like", likes && data && !canLike ? this.t("offline") : mark(likes));
    line("review_feedback", likes && values.feedback && data && !canLike ? this.t("offline") : mark(likes && values.feedback));
    root.append(list);
    if (data && enabled) {
      const local = values.default === "resume" || (this.servers.length === 1 && hasUri(values));
      if (local && !data.speakers.some(isResolved)) root.append(this.text("review_local_next"));
      if (likes) {
        this.likeUpdates(root, data.speakers);
        if (!canLike && !data.speakers.some((s) => s.like_update)) root.append(this.text("review_like_next"));
      }
      if (values.everywhere && !data.groups.some((g) => g.id === values.everywhere && g.available)) root.append(this.text("review_group_next"));
    }
    if (this.servers.length > 1 && hasUri(values)) root.append(this.text("multiple_servers", {}, "editor-warning"));
  }

  review(root) {
    root.append(this.text("review_help"));
    if (this.cleared) root.append(this.text("dependencies_cleared"));
    this.overview(root, this.draft);
  }

  summary(root, values) {
    const heading = el("h2", this.t("music_summary"));
    heading.id = "music-setup-heading";
    heading.tabIndex = -1;
    root.append(heading);
    this.overview(root, values);
    if (values.enabled) {
      root.append(this.text("voice_test"));
      const options = this.links(...["test_worked", "test_failed", "test_later"].map((key) => {
        const b = this.button(key, () => { this.report = key; this.panel.render(); });
        b.setAttribute("aria-pressed", String(this.report === key));
        return b;
      }));
      root.append(options);
      if (this.report) root.append(this.text(`${this.report}_next`));
      if (this.report === "test_failed") {
        root.append(this.button("troubleshoot", () => {
          this.edit(true);
          this.go(values.agent_context ? 1 : 0);
        }));
      }
    }
    this.statusLine(root);
    const toggle = this.button(values.enabled ? "disable" : "enable", () => {
      this.panel.save("music_setup", { ...values, enabled: !values.enabled });
    }, values.enabled ? "danger" : "primary");
    toggle.disabled = (!values.enabled && this.servers.length > 1 && !!hasUri(values)) || this.panel.failure === "not_applied";
    root.append(this.links(this.button("edit", () => this.edit(), "primary"), toggle));
  }

  render(root) {
    root.classList.add("music-setup");
    if (!this.draft) {
      this.summary(root, this.saved);
      return;
    }
    const key = steps[this.step];
    const heading = el("h2", this.t(`music_step_${key}`));
    heading.id = "music-setup-heading";
    heading.tabIndex = -1;
    root.append(heading, this.text("progress", { step: this.step + 1, total: steps.length }));
    if (this.panel.errors.base) {
      const error = el("p", this.t(`error_${this.panel.errors.base}`), "editor-error");
      error.setAttribute("role", "alert");
      root.append(error);
    }
    this[key](root);
    const actions = el("div", "", "editor-actions");
    if (this.step > 0) actions.append(this.button("previous", () => this.go(this.step - 1)));
    actions.append(this.button("reset", () => this.reset()));
    if (this.step < steps.length - 1) {
      actions.append(this.button("next", () => {
        if (key === "commands") this.reconcileCommands();
        this.go(this.step + 1);
      }, "primary"));
    } else {
      const save = this.button("save", () => this.panel.save("music_setup", this.draft), "primary");
      save.disabled = this.panel.failure === "not_applied" ||
        (this.draft.enabled && this.servers.length > 1 && !!hasUri(this.draft));
      actions.append(save);
      root.append(this.check("enabled", "enabled_help"));
      const enabled = root.querySelector("#music-setup-field-enabled");
      enabled.onchange = () => { this.set("enabled", enabled.checked); this.panel.render(); };
    }
    root.append(actions);
  }
}
