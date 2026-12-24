import { badge, button, el, group, heading, icon, row, toggle } from "./elements.js";
import { MusicFields, PlaylistPicker } from "./music-setup.js";

const slots = ["wave", "favorites", "default"];
const defaults = ["resume", "wave", "favorites"];
const sharing = ["inherit", "always", "never"];
const usable = (station) => station?.available && !!station.space;
const shared = (profile, house) => profile.sharing === "always" || (profile.sharing === "inherit" && house);
const same = (a, b, key) => (a[key] ?? null) === (b[key] ?? null);
const samePair = (a, b) => same(a, b, "server") && same(a, b, "username");
const sameMusic = (a, b) => samePair(a, b) && slots.every((key) =>
  same(a, b, key) && same(a, b, `${key}_server`));
const hasDefaultUri = (music) => !!music.default && !defaults.includes(music.default);

function actions(...nodes) {
  const box = el("div", "", "ui-actions");
  box.append(...nodes);
  return box;
}

function pair(label, value) {
  const box = el("div", "", "ui-kv");
  box.append(el("span", label), el("b", value));
  return box;
}

export class SpeakerSetup {
  constructor(panel) {
    this.panel = panel;
    this.epoch = 0;
    this.name = "";
    this.station = "";
    this.path = [];
    this.playlistNames = new Map();
    this.fields = new MusicFields(panel, "speaker-playlist");
    this.picker = new PlaylistPicker(this.fields, {
      servers: () => this.data.servers.filter(({ entry_id }) => entry_id === this.music.server),
      scope: () => ({
        profile_id: this.selected,
        account: { server: this.music.server, username: this.music.username || null },
      }),
    });
  }

  t(key, vars = {}) {
    const id = `speaker_${key}`;
    const text = this.fields.t(id, vars);
    if (text !== id || !key.startsWith("error_")) return text;
    const message = `messages.${id}`;
    const fallback = this.fields.t(message, vars);
    return fallback === message ? id : fallback;
  }

  label(key, value, fallback) {
    const id = `${key}_${value}`;
    const text = this.t(id);
    return text === `speaker_${id}` ? this.t(fallback) : text;
  }

  action(key, callback, disabled = false, id = key, cls) {
    const node = button(this.t(key), callback, cls);
    node.id = `speaker-${id}`;
    node.disabled = disabled || this.busy;
    return node;
  }

  link(symbol, title, caption, key, accent) {
    const control = row(symbol, title, caption, () => this.open(key, control.id), accent);
    control.id = `speaker-${key}`;
    control.disabled = !!this.busy;
    return control;
  }

  field(label, control, suffix = label) {
    const wrapper = el("div", "", "editor-field");
    const title = el("label", this.t(label), "editor-label");
    title.htmlFor = control.id = `speaker-field-${suffix}`;
    wrapper.append(title, control);
    control.removeAttribute("aria-invalid");
    control.removeAttribute("aria-describedby");
    if (this.invalidField === control.id) {
      const message = el("p", this.t(`error_${this.error}`), "editor-error");
      message.id = `${control.id}-error`;
      message.setAttribute("role", "alert");
      control.setAttribute("aria-invalid", "true");
      control.setAttribute("aria-describedby", message.id);
      wrapper.append(message);
      wrapper.addEventListener("input", () => {
        this.invalidField = this.error = null;
        control.removeAttribute("aria-invalid");
        control.removeAttribute("aria-describedby");
        message.remove();
      }, { once: true });
    }
    return wrapper;
  }

  get active() {
    return this.panel.speakers === this && this.panel.isConnected && this.panel.view === "speakers";
  }

  get profile() { return this.data?.profiles.find(({ id }) => id === this.selected); }

  get nameDirty() { return this.rename !== this.nameBase; }

  get musicDirty() {
    return !sameMusic(this.music, this.musicBase) || this.defaultIsUri !== hasDefaultUri(this.musicBase);
  }

  close() {
    clearTimeout(this.timer);
    this.epoch++;
    if (this.confirmation && this.panel.dialog === this.confirmation) this.confirmation.close();
    this.dismiss();
  }

  resetName(profile) { this.nameBase = this.rename = profile.name; }

  resetMusic(profile) {
    this.musicBase = profile.music;
    this.music = { ...profile.music };
    this.username = this.music.username ?? "";
    this.defaultIsUri = hasDefaultUri(this.music);
  }

  get dirty() {
    if (this.pendingDraft) return true;
    if (this.path[0]?.key === "add") return !!(this.station || this.name);
    return !!this.profile && !this.profile.deleting && (this.nameDirty || this.musicDirty);
  }

  dialogState() {
    // Только поля черновика. Токен, сессия записи и снимок дома за пределы редактора не выходят.
    if (this.pendingDraft) return this.pendingDraft;
    if (!this.selected) return { station: this.station, name: this.name };
    return {
      selected: this.selected, nameBase: this.nameBase, rename: this.rename,
      musicBase: this.musicBase, music: this.music, username: this.username,
      defaultIsUri: this.defaultIsUri,
    };
  }

  restoreDialog() {
    const draft = this.pendingDraft;
    this.pendingDraft = null;
    if (!draft.selected) {
      this.name = draft.name;
      this.station = draft.station;
      this.push("add", "speaker-add");
      return;
    }
    const profile = this.data.profiles.find(({ id }) => id === draft.selected);
    if (!profile || profile.deleting) return;
    Object.assign(this, draft);
    this.push("profile", `speaker-edit-${profile.id}`);
    if (this.nameDirty) {
      if (!this.musicDirty) this.resetMusic(profile);
      this.push("voice", "speaker-voice");
    } else {
      this.resetName(profile);
      this.push("music", "speaker-music");
    }
  }

  clearPassword() {
    if (this.password) this.password.value = "";
  }

  install(data, saved) {
    const old = this.profile;
    this.data = data;
    if (this.pendingDraft) {
      this.restoreDialog();
      return;
    }
    if (!this.selected) return;
    const profile = this.profile;
    if (!profile || profile.deleting || !old || !samePair(old.music, profile.music)) this.clearPassword();
    if (!profile || profile.deleting) {
      if (this.path[0]?.key === "profile") this.path.length = 1;
      this.picker.close();
      return;
    }
    if (saved === "rename" || !this.nameDirty) this.resetName(profile);
    if (saved === "music" || !this.musicDirty) this.resetMusic(profile);
    if (this.picker.search && !this.serverAvailable(this.music.server)) this.back(false);
  }

  schedule() {
    clearTimeout(this.timer);
    if (this.active) this.timer = setTimeout(() => this.load(),
      this.data?.stations.some(({ enrollment }) => enrollment?.active) ? 750 : 4000);
  }

  async load() {
    if (this.busy || !this.active) return;
    clearTimeout(this.timer);
    const token = ++this.epoch;
    try {
      const data = await this.panel.request("speaker_status");
      if (!this.active || token !== this.epoch) return;
      const changed = JSON.stringify(this.data) !== JSON.stringify(data);
      const recovering = this.connectionError;
      this.connectionError = null;
      if (changed) this.install(data);
      if (changed || recovering) this.panel.render();
    } catch (error) {
      if (!this.active || token !== this.epoch) return;
      if (this.connectionError !== (error.code || "unavailable")) {
        this.connectionError = error.code || "unavailable";
        this.panel.render();
      }
    }
    this.schedule();
  }

  async submit(command, fields, revision) {
    if (!this.active || this.busy) return;
    clearTimeout(this.timer);
    const token = ++this.epoch;
    const opener = this.panel.shadowRoot.activeElement?.id;
    const frame = this.path.at(-1);
    this.busy = true;
    this.error = this.notice = this.invalidField = null;
    this.panel.render();
    try {
      const data = await this.panel.request(command, { ...fields, revision });
      if (!this.active || token !== this.epoch) return;
      this.install(data, fields.action);
      if (fields.action === "begin" || fields.action === "rerecord") this.startedRecording(data, fields);
      this.notice = "updated";
      this.connectionError = null;
    } catch (error) {
      if (!this.active || token !== this.epoch) return;
      this.error = command === "speaker_token" && error.code === "invalid" ? "token_invalid" :
        error.code || "unavailable";
      if (this.error === "token_invalid" && fields.token) this.invalidField = "speaker-field-token";
      if (this.error === "invalid" && fields.values?.name) {
        if (fields.action === "begin") this.invalidField = "speaker-field-name";
        if (fields.action === "rename") this.invalidField = "speaker-field-rename";
      }
    } finally {
      if (this.active && token === this.epoch) {
        this.busy = false;
        if ((this.invalidField || opener) && this.path.at(-1) === frame) {
          this.restore = { opener: this.invalidField || opener, scroll: this.dialog?.querySelector(".ui-body").scrollTop };
        }
        this.panel.render();
        if (["conflict", "stale"].includes(this.error)) this.load();
        else this.schedule();
      }
    }
  }

  change(action, values, revision = this.data.revision) {
    return this.submit("speaker_change", { action, values }, revision);
  }

  startedRecording(data, { action, values }) {
    const station = values.station ?? this.profile?.origin;
    const session = data.stations.find(({ id }) => id === station)?.enrollment?.session;
    if (action === "begin") {
      this.recording = { station, session };
      this.name = this.station = "";
    } else {
      this.rerecorded = { id: values.id, station, session };
    }
  }

  follows(session, station) {
    return session?.station === station.id && session.session === station.enrollment?.session;
  }

  confirm(key, vars, label, danger = false) {
    if (this.busy || this.panel.dialog) return false;
    return this.waitForConfirmation(this.panel.confirm(this.t(label), this.t(key, vars), this.t(label),
      this.t("keep_editing"), danger ? "danger" : "primary"));
  }

  async waitForConfirmation(result) {
    // Пока поверх редактора открыто подтверждение, опрос не должен пересоздавать поля.
    this.confirmation = this.panel.dialog;
    const accepted = await result;
    this.confirmation = null;
    if (!this.active) return false;
    this.panel.render();
    return accepted;
  }

  setUri(key, value, server) {
    this.music[key] = value;
    this.music[`${key}_server`] = value ? server : null;
  }

  setServer(server) {
    this.music.server = server || null;
    this.music.username = null;
    this.username = "";
    for (const key of slots) {
      if (key !== "default" || this.defaultIsUri) this.setUri(key, null, null);
    }
    if (!server) this.defaultIsUri = false;
    this.panel.render();
  }

  serverAvailable(server) { return this.data.servers.some(({ entry_id }) => entry_id === server); }

  textInput(value, change, size) {
    const input = el("input");
    input.value = value;
    input.maxLength = size;
    input.autocomplete = "off";
    input.disabled = !!this.busy;
    input.oninput = () => {
      change(input.value);
      this.panel.changed();
    };
    return input;
  }

  stationStatus(station) {
    if (!station?.available) return this.t("offline");
    if (station.error) return this.label("error", station.error, "error_unavailable");
    return this.t(station.space ? "available" : "error_unsupported");
  }

  enrollmentText({ enrollment }) {
    const prompt = enrollment.prompt || (enrollment.note === "saved" ? this.t("recorded") :
      this.label("note", enrollment.note, enrollment.active ? "recording" : "finished"));
    return [this.t("step", { done: enrollment.done }), prompt];
  }

  activity(station) {
    const { id, name, enrollment } = station;
    const [step, prompt] = this.enrollmentText(station);
    const box = el("div", "", "ui-box ui-stack");
    const progress = el("progress");
    progress.max = 5;
    progress.value = enrollment.done;
    progress.setAttribute("aria-label", `${name}: ${step}`);
    box.append(pair(name, step), progress, el("p", prompt));
    if (enrollment.active) box.append(actions(this.action("cancel", () => this.change("cancel", {
      station: id, session: enrollment.session,
    }), !station.available, `cancel-${id}`)));
    return box;
  }

  house(root) {
    const { share_default, llm_enabled, profiles } = this.data;
    const share = toggle(this.t("share_default"), "", share_default, async (value) => {
      const revision = this.data.revision;
      const names = profiles.filter((item) => !item.deleting && item.sharing === "inherit")
        .map(({ name }) => name).join(", ") || this.t("no_profiles");
      if (await this.confirm(value ? "share_house_on" : "share_house_off", { names }, "confirm")) {
        this.change("defaults", { share_default: value, llm_enabled }, revision);
      }
    });
    const llm = toggle(this.t("llm_enabled"), "", llm_enabled,
      (value) => this.change("defaults", { share_default, llm_enabled: value }));
    for (const [key, node] of [["share", share], ["llm", llm]]) {
      const control = node.querySelector("button");
      control.id = `speaker-house-${key}`;
      control.disabled = !!this.busy;
    }
    const privacy = el("details", "", "ui-box");
    privacy.open = !!this.dialog.querySelector("details[open]");
    privacy.append(el("summary", this.t("privacy_title")), el("p", this.t("intro")), el("p", this.t("privacy")));
    root.append(share, llm, privacy);
  }

  stations(root) {
    if (!this.data.stations.length) root.append(el("p", this.t("no_stations"), "ui-hint"));
    for (const station of this.data.stations) {
      const { name, enrollment } = station;
      const box = el("div", "", "ui-box ui-stack");
      box.append(pair(name, this.stationStatus(station)));
      if (usable(station) && !station.encrypted) box.append(el("p", this.t("error_encryption_required"), "ui-hint"));
      if (enrollment && (enrollment.active || enrollment.note || enrollment.done)) box.append(this.activity(station));
      root.append(box);
    }
  }

  add(root, foot) {
    const stations = this.data.stations;
    for (const station of stations) {
      if (station.enrollment && (station.enrollment.active || this.follows(this.recording, station))) {
        root.append(this.activity(station));
      }
    }
    const choices = stations.filter((station) => usable(station) && !station.enrollment?.active);
    const chosen = choices.some(({ id }) => id === this.station);
    if (!choices.length) {
      const needsKey = stations.some((station) => station.error === "encryption_required");
      root.append(el("p", this.t(needsKey ? "error_encryption_required" : "no_recording_stations"), "ui-hint"));
      return;
    }
    const options = choices.map(({ id, name }) => [id, name]);
    if (this.station && !chosen) options.push([this.station, stations.find(({ id }) => id === this.station)?.name ??
      this.t("unknown_station")]);
    const select = this.fields.select([["", this.t("choose_station")], ...options], this.station, (id) => {
      this.station = id;
      this.panel.render();
    });
    select.disabled = !!this.busy;
    if (this.station && !chosen) select.selectedOptions[0].disabled = true;
    const name = this.textInput(this.name, (value) => { this.name = value; }, 64);
    const begin = async () => {
      if (!chosen || this.busy) return;
      const station = this.station;
      const name = this.name.trim();
      const revision = this.data.revision;
      if (this.data.share_default && !(await this.confirm(name ? "share_before" : "share_before_unnamed", { name }, "begin"))) return;
      this.change("begin", name ? { station, name } : { station }, revision);
    };
    name.onkeydown = (event) => { if (event.key === "Enter" && !event.isComposing) begin(); };
    root.append(this.field("station", select), this.field("new_name", name, "name"));
    foot.append(this.action("begin", begin, !chosen, "begin", "primary"));
  }

  copies(root, profile, origin) {
    const box = el("div", "", "ui-box ui-stack");
    const source = profile.copies[profile.origin];
    const original = origin?.name ?? this.t("unknown_station");
    box.append(pair(this.t("original"), `${original} · ${source ?
      this.label("copy", source, "error_unavailable") : this.stationStatus(origin)}`));
    const stations = new Map(this.data.stations.map(({ id, name }) => [id, name]));
    const copies = Object.entries(profile.copies).filter(([id]) => id !== profile.origin);
    if (copies.length) {
      box.append(el("h3", this.t("copies")));
      for (const [id, status] of copies) box.append(pair(stations.get(id) ?? this.t("unknown_station"),
        this.label("copy", status, "error_unavailable")));
    } else box.append(el("p", this.t("no_copies"), "ui-hint"));
    root.append(box);
    if (usable(origin) && !origin.encrypted && shared(profile, this.data.share_default)) {
      root.append(el("p", this.t("error_encryption_required"), "ui-hint"));
    }
  }

  profileList() {
    const profiles = this.data.profiles.map((profile) => {
      const { id, name, deleting, delete_conflict, delete_target, copies } = profile;
      const origin = this.data.stations.find((station) => station.id === profile.origin);
      const warning = deleting ? this.t(delete_conflict ? "delete_conflict" : "copy_removing") :
        Object.values(copies).find((state) => state !== "synced");
      const source = this.t("origin", { name: origin?.name ?? this.t("unknown_station") });
      const caption = warning ? `${source} · ${deleting ? warning : this.label("copy", warning, "error_unavailable")}` : source;
      const control = row("account-outline", delete_target?.name ?? name, caption,
        () => this.openProfile(profile.id, control.id), "purple");
      control.id = `speaker-edit-${id}`;
      control.disabled = !!this.busy;
      return control;
    });
    return group(this.t("profiles"), ...(profiles.length ? profiles : [el("p", this.t("no_profiles"), "ui-box")]));
  }

  openProfile(id, opener) {
    this.selected = id;
    this.resetName(this.profile);
    this.resetMusic(this.profile);
    this.open("profile", opener);
  }

  profileSummary(root, profile, origin) {
    const name = profile.delete_target?.name ?? profile.name;
    const persona = el("div", "", "ui-box speaker-persona");
    const mark = el("span", "", "speaker-avatar");
    mark.append(icon("account-outline"));
    const caption = el("div");
    caption.append(el("strong", name), el("small", origin?.name ?? this.t("unknown_station")));
    persona.append(mark, caption);
    root.append(persona);
    const { id, deleting, delete_conflict, delete_target } = profile;
    if (deleting) {
      root.append(badge(this.t("copy_removing"), "warn"),
        el("p", this.t(delete_conflict ? "delete_conflict" : "deleting"), "ui-hint"));
      this.copies(root, profile, origin);
      if (delete_target) root.append(actions(this.action("retry_delete", async () => {
        const revision = this.data.revision;
        if (await this.confirm("delete_retry_confirm", delete_target, "delete", true)) {
          this.change("delete_conflict", { id, name: delete_target.name, profile_revision: delete_target.revision }, revision);
        }
      }, !usable(origin), `delete-${id}`, "danger")));
      return;
    }
    const music = profile.music;
    const server = this.data.servers.find(({ entry_id }) => entry_id === music.server)?.title;
    const musicStatus = music.server ? music.username || server || this.t("server_unavailable") : this.t("inherit_music");
    root.append(group("",
      this.link("microphone-outline", this.t("voice"), this.t("voice_summary"), "voice", "purple"),
      this.link("sync", this.t("sync"), this.t(`share_${profile.sharing}`), "sync", "green"),
      this.link("music-note", this.t("music"), musicStatus, "music"),
      this.link("heart-outline", this.t("likes"), this.t(profile.linked ? "linked" : "not_linked"), "likes", "pink"),
    ));
    root.append(actions(this.action("delete", async () => {
      const revision = this.data.revision;
      if (await this.confirm("delete_confirm", { name }, "delete", true)) this.change("delete", { id }, revision);
    }, !!origin?.enrollment?.active, `delete-${id}`, "danger")));
  }

  voice(root, foot, profile, origin) {
    const { id, name } = profile;
    const unavailable = !usable(origin) || !!origin.enrollment?.active;
    const stale = this.nameDirty && this.nameBase !== name;
    const rename = this.textInput(this.rename, (value) => {
      this.rename = value;
      save.disabled = unavailable || stale || !value.trim() || value.trim() === name;
    }, 64);
    const revision = this.data.revision;
    const save = this.action("rename", () => this.change("rename", { id, name: this.rename.trim() }, revision),
      unavailable || stale || !this.rename.trim() || this.rename.trim() === name, "rename", "primary");
    rename.disabled = unavailable || this.busy;
    rename.onkeydown = (event) => { if (event.key === "Enter" && !event.isComposing) save.click(); };
    root.append(this.field("name", rename, "rename"));
    if (stale) root.append(el("p", this.t("error_stale"), "editor-warning"), actions(this.action("reset", () => {
      this.resetName(profile);
      this.invalidField = this.error = null;
      this.panel.render();
    })));
    if (!usable(origin)) root.append(el("p", this.stationStatus(origin), "ui-hint"));
    if (origin?.enrollment && (origin.enrollment.active || this.rerecorded?.id === id &&
        this.follows(this.rerecorded, origin))) root.append(this.activity(origin));
    foot.append(save, this.action("rerecord", async () => {
      const body = shared(profile, this.data.share_default) ? "rerecord_shared" : "rerecord_confirm";
      if (await this.confirm(body, { name }, "rerecord")) this.change("rerecord", { id }, revision);
    }, unavailable));
  }

  sync(root, profile, origin) {
    const { id, name } = profile;
    const share = this.fields.select(sharing.map((mode) => [mode, this.t(`share_${mode}`)]),
      profile.sharing, async (value) => {
        share.value = profile.sharing;
        const revision = this.data.revision;
        if (await this.confirm(shared({ sharing: value }, this.data.share_default) ? "share_on" : "share_off",
          { name }, "confirm")) this.change("sharing", { id, sharing: value }, revision);
      });
    share.disabled = !!this.busy;
    root.append(this.field("sharing", share));
    this.copies(root, profile, origin);
  }

  playlistField(key, available) {
    const value = this.music[key];
    const name = this.playlistNames.get(this.music[`${key}_server`])?.get(value);
    const control = row(key === "favorites" ? "heart-outline" : "music-note",
      this.panel.t(`music_default_${key === "default" ? "uri" : key}`), name || value || this.t("inherit_music"),
      () => this.pick(key, control.id), key === "favorites" ? "pink" : "");
    control.id = `speaker-playlist-${key}`;
    control.disabled = !available || this.busy;
    return control;
  }

  musicForm(root, foot, profile) {
    const fields = el("fieldset", "", "ui-stack");
    fields.disabled = this.busy;
    const servers = this.data.servers.map(({ entry_id, title }) => [entry_id, title]);
    const available = this.serverAvailable(this.music.server);
    if (this.music.server && !available) servers.push([this.music.server, this.t("server_unavailable")]);
    const server = this.fields.select([["", this.t("inherit_music")], ...servers],
      this.music.server, (value) => this.setServer(value));
    const revocation = el("p", this.t("likes_revocation"), "ui-hint");
    const updateRevocation = () => { revocation.hidden = !profile.linked || samePair(this.music, profile.music); };
    const username = this.textInput(this.username, (value) => {
      this.username = value;
      this.music.username = value.trim() || null;
      updateRevocation();
    }, 128);
    username.disabled = !available;
    fields.append(this.field("music_server", server), this.field("username", username),
      group("", this.playlistField("wave", available), this.playlistField("favorites", available)));
    const select = this.fields.select([["", this.t("inherit_music")], ...defaults.map((key) =>
      [key, this.panel.t(`music_default_${key}`)]), ["uri", this.panel.t("music_default_uri")]],
    this.defaultIsUri ? "uri" : this.music.default, (value) => {
      this.defaultIsUri = value === "uri";
      this.setUri("default", this.defaultIsUri ? null : value || null, null);
      this.panel.render();
    });
    select.querySelector('option[value="uri"]').disabled = !available;
    fields.append(this.field("music_default", select));
    if (this.defaultIsUri) fields.append(group("", this.playlistField("default", available)));
    updateRevocation();
    root.append(el("p", this.t("music_help"), "ui-hint"), fields, revocation);
    const stale = this.musicDirty && !sameMusic(this.musicBase, profile.music);
    if (stale) root.append(el("p", this.t("error_stale"), "editor-warning"), actions(this.action("reset", () => {
      this.resetMusic(profile);
      this.panel.render();
    })));
    const revision = this.data.revision;
    foot.append(this.action("save_music", () => this.change("music", { id: profile.id, music: this.music }, revision),
      stale || (!!this.music.server && !available), "save-music", "primary"));
  }

  pick(key, opener) {
    const value = this.music[key];
    const server = this.music[`${key}_server`];
    this.push("playlist", opener);
    this.picker.open(key, { value, server, name: this.playlistNames.get(server)?.get(value) });
  }

  playlist(root, foot) {
    const search = this.picker.search;
    const key = search.target;
    const results = el("div", "", "music-setup");
    results.append(this.picker.results());
    const selected = el("p", search.selection.name, "ui-hint");
    selected.hidden = !search.selection.name;
    selected.setAttribute("role", "status");
    const update = (value) => {
      search.selection = { value, server: value ? this.music.server : null };
      selected.hidden = true;
      results.querySelector('[aria-pressed="true"]')?.setAttribute("aria-pressed", "false");
      select.disabled = !value && !this.music[key];
      select.textContent = this.panel.t(value ? "music_select" : "profile_apply");
    };
    const input = el("input");
    input.value = search.selection.name ? "" : search.selection.value ?? "";
    input.autocomplete = "off";
    input.spellcheck = false;
    input.placeholder = "library://playlist/…";
    input.oninput = () => update(input.value.trim() || null);
    const select = button(this.panel.t(search.selection.value ? "music_select" : "profile_apply"), () => {
      const { value, server, name } = search.selection;
      if (name) {
        if (!this.playlistNames.has(server)) this.playlistNames.set(server, new Map());
        this.playlistNames.get(server).set(value, name);
      }
      this.setUri(key, value || null, server);
      this.back();
    }, "primary");
    select.id = "speaker-playlist-apply";
    select.disabled = !search.selection.value && !this.music[key];
    const clear = this.fields.button("clear", () => {
      input.value = "";
      update(null);
      input.focus();
    }, "text", "clear");
    root.append(results, selected, this.fields.field(null, "paste_uri", input, "speaker_playlist_help"));
    foot.append(clear, select);
  }

  likes(root, foot, profile) {
    const { id, linked, music } = profile;
    const revision = this.data.revision;
    const eligible = !!music.username && samePair(music, this.music) && this.serverAvailable(music.server);
    if (!this.password) {
      this.password = el("input");
      this.password.type = "password";
      this.password.maxLength = 8192;
      this.password.autocomplete = "new-password";
    }
    const input = this.password;
    input.disabled = !eligible || this.busy;
    if (!eligible) this.clearPassword();
    const send = () => {
      const token = input.value.trim();
      this.clearPassword();
      if (eligible && token && this.profile === profile && this.data.revision === revision) {
        this.submit("speaker_token", { profile_id: id, token }, revision);
      }
    };
    input.onkeydown = (event) => { if (event.key === "Enter" && !event.isComposing && !this.busy) send(); };
    root.append(pair(this.t("username"), music.username || this.t("inherit_music")),
      badge(this.t(linked ? "linked" : "not_linked"), linked ? "" : "muted"),
      el("p", this.t("token_help"), "ui-hint"), this.field("token", input));
    foot.append(this.action(linked ? "replace_token" : "save_token", send, !eligible, "save-token", "primary"));
    if (linked) foot.append(this.action("unlink", async () => {
      this.clearPassword();
      if (await this.confirm("unlink_confirm", { name: profile.name }, "unlink", true)) {
        this.submit("speaker_token", { profile_id: id, token: null }, revision);
      }
    }, false, "unlink", "danger"));
  }

  push(key, opener) {
    this.path.push({ key, opener, scroll: this.dialog?.querySelector(".ui-body")?.scrollTop ?? 0 });
    this.error = this.notice = this.invalidField = null;
  }

  open(key, opener) {
    this.push(key, opener);
    this.panel.render();
  }

  back(render = true) {
    const frame = this.path.pop();
    if (frame.key === "playlist") this.picker.close();
    if (frame.key === "likes") this.clearPassword();
    this.error = this.notice = this.invalidField = null;
    this.restore = frame;
    if (render) this.panel.render();
  }

  dismiss() {
    this.path.length = 0;
    this.restore = null;
    this.picker.close();
    this.clearPassword();
    this.password = null;
    this.selected = null;
    this.name = this.station = "";
    if (this.dialog) {
      this.dialog.close();
      this.dialog.remove();
      this.dialog = null;
    }
  }

  async closeDialog() {
    if (this.busy || this.panel.dialog) return;
    const { opener } = this.path[0];
    if (this.dirty && !(await this.waitForConfirmation(this.panel.confirmDiscard()))) return;
    this.dismiss();
    this.error = this.notice = this.invalidField = null;
    this.panel.render();
    (this.panel.shadowRoot.getElementById(opener) ?? this.panel.shadowRoot.getElementById("speaker-add"))?.focus();
  }

  feedback(root) {
    for (const error of new Set([this.connectionError, this.invalidField ? null : this.error])) {
      if (!error) continue;
      const alert = el("p", this.label("error", error, "error_unavailable"), "editor-error");
      alert.setAttribute("role", "alert");
      root.append(alert);
    }
    if (this.connectionError) root.append(actions(this.action("retry", () => this.load())));
    if (this.busy || this.notice) root.append(el("p", this.t(this.busy ? "updating" : this.notice), "ui-hint"));
  }

  renderDialog(announcement) {
    if (this.panel.dialog?.open) return;
    const { key } = this.path.at(-1);
    const dialog = this.dialog ??= el("dialog", "", "ui-dialog speaker-dialog");
    const oldBody = dialog.querySelector(".ui-body");
    const samePage = dialog.dataset.screen === key;
    const scroll = this.restore?.scroll ?? (samePage ? oldBody?.scrollTop : 0);
    const focused = this.panel.shadowRoot.activeElement;
    const target = this.restore?.opener ?? (samePage && dialog.contains(focused) ? focused.id : null);
    const selection = target && focused?.selectionStart != null ? [focused.selectionStart, focused.selectionEnd] : null;
    const title = key === "profile" ? this.panel.t("title_speakers") : key === "playlist" ?
      this.panel.t("music_title_picker") : this.t(key);
    const header = el("div", "", "ui-title");
    const body = el("div", "", "ui-body");
    const foot = el("div", "", "ui-foot");
    const tool = (id, symbol, label, fn) => {
      const node = button("", fn, "text");
      node.id = `speaker-dialog-${id}`;
      node.setAttribute("aria-label", this.panel.t(label));
      node.append(icon(symbol));
      node.disabled = !!this.busy;
      return node;
    };
    if (this.path.length > 1) header.append(tool("back", "arrow-left", "go_back", () => this.back()));
    const h2 = el("h2", title);
    h2.tabIndex = -1;
    header.append(h2, tool("close", "close", "profile_close", () => this.closeDialog()));
    this.feedback(body);
    const profile = this.profile;
    const origin = profile && this.data.stations.find(({ id }) => id === profile.origin);
    if (key === "profile") {
      if (profile) this.profileSummary(body, profile, origin);
      else body.append(el("p", this.t("removed"), "ui-hint"));
    } else if (key === "voice") this.voice(body, foot, profile, origin);
    else if (key === "sync") this.sync(body, profile, origin);
    else if (key === "music") this.musicForm(body, foot, profile);
    else if (key === "likes") this.likes(body, foot, profile);
    else if (key === "playlist") this.playlist(body, foot);
    else if (key === "add") this.add(body, foot);
    else if (key === "house") this.house(body);
    else if (key === "stations") this.stations(body);
    const live = dialog.querySelector(".voice-live") ?? el("div", "", "voice-live");
    live.setAttribute("role", "status");
    dialog.dataset.screen = key;
    dialog.setAttribute("aria-label", title);
    dialog.replaceChildren(header, body, live);
    if (foot.childElementCount) dialog.append(foot);
    if (!dialog.open) {
      dialog.oncancel = (event) => {
        event.preventDefault();
        this.closeDialog();
      };
      this.panel.shadowRoot.append(dialog);
      dialog.showModal();
    }
    body.scrollTop = scroll;
    const control = target && this.panel.shadowRoot.getElementById(target);
    if (control && !control.disabled) {
      if (selection && control !== focused && focused.id === control.id && focused.value.trim() === control.value.trim()) {
        control.value = focused.value;
        control.setSelectionRange(...selection);
      }
      if (!this.panel.dialog) control.focus({ preventScroll: true });
      if (this.restore && this.invalidField === control.id) {
        control.parentElement.scrollIntoView({ block: "nearest" });
      }
    } else if (!this.panel.dialog) h2.focus({ preventScroll: true });
    this.restore = null;
    const message = announcement || (this.notice ? this.t(this.notice) : "");
    if (live.textContent !== message) live.textContent = message;
  }

  render(root) {
    this.panel.changed();
    const stations = this.data?.stations ?? [];
    const recording = stations.filter(({ enrollment }) => enrollment?.active);
    const add = this.action(recording.length ? "open_recording" : "add",
      () => this.open("add", "speaker-add"), !this.data, "add", "primary");
    root.classList.add("ui-stack");
    root.append(heading("account-multiple-outline", this.panel.t("title_speakers"), this.t("summary"), add));
    if (!this.path.length) this.feedback(root);
    if (!this.data) {
      if (!this.connectionError) root.append(el("p", this.t("loading"), "ui-hint"));
      return;
    }
    const messages = stations.filter((station) => station.enrollment && (station.enrollment.active ||
      this.follows(this.recording, station) || this.follows(this.rerecorded, station)))
      .map((station) => `${station.name}: ${this.enrollmentText(station).join(". ")}`);
    const announcement = messages.join(". ");
    if (this.panel.speakerLive.textContent !== announcement) this.panel.speakerLive.textContent = announcement;
    if (recording.length) {
      const box = el("div", "", "ui-box ui-stack");
      box.append(badge(this.t("recording"), "warn"));
      for (const station of recording) box.append(pair(station.name, this.enrollmentText(station)[0]));
      root.append(box);
    }
    const offline = stations.filter(({ available }) => !available).length;
    root.append(this.profileList(), group(this.t("settings"),
      this.link("speaker", this.t("stations"), offline ? this.t("stations_offline", { count: offline }) : this.t("stations_summary"), "stations"),
      this.link("home-outline", this.t("house"), this.t(this.data.share_default ? "sync_on" : "sync_off"), "house"),
    ));
    if (this.path.length) this.renderDialog(announcement);
  }
}
