import { badge, button as makeButton, fold, group, heading, icon, row, toggle } from "./elements.js";

const openDetails = new WeakMap();
const searches = new WeakMap();
const previews = new WeakMap();
const updatesByPanel = new WeakMap();

const WEATHER_UNIT_LABELS = {
  "°C": "celsius", "°F": "fahrenheit",
  "m/s": "meters_per_second", "km/h": "kilometers_per_hour", mph: "miles_per_hour",
  kn: "knots", "ft/s": "feet_per_second", Beaufort: "beaufort",
  hPa: "hectopascals", kPa: "kilopascals", mbar: "millibars", mmHg: "millimeters_mercury",
  inHg: "inches_mercury", mm: "millimeters", in: "inches",
};
const CBR_CODES = ["RUB", "USD", "EUR", "GBP", "CNY", "JPY", "CHF"];
const RATES_SENSOR_EXAMPLE = `template:
  - sensor:
      - name: Exchange rates
        state: "ok"
        availability: "{{ is_number(states('sensor.eur_usd')) and is_number(states('sensor.eur_gbp')) }}"
        attributes:
          base: EUR
          rates: "{{ {'USD': states('sensor.eur_usd') | float(none), 'GBP': states('sensor.eur_gbp') | float(none)} }}"`;

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value != null) node.setAttribute(key, value);
  }
  node.append(...children);
  return node;
}

function text(panel, key, values = {}) {
  return panel.t(key).replace(/\{(\w+)\}/g, (match, name) => values[name] ?? match);
}

function paragraph(panel, key, className = "ui-hint") {
  return el("p", { class: className }, panel.t(key));
}

function button(panel, key, action, className) {
  return makeButton(panel.t(key), action, className);
}

function actions(...nodes) {
  return el("div", { class: "ui-actions" }, ...nodes);
}

function advancedDetails(panel, key, ...nodes) {
  const { signal, draft } = panel;
  const open = openDetails.get(draft) ?? new Set();
  openDetails.set(draft, open);
  const details = el("details", { class: "editor-inset ui-box", open: open.has(key) ? "" : null },
    el("summary", {}, panel.t(key)), el("div", { class: "ui-stack" }, ...nodes));
  details.addEventListener("toggle", () => {
    if (details.open) open.add(key);
    else open.delete(key);
  }, { signal });
  return details;
}

function watchFold(panel, details, open, close) {
  let wasOpen = details.open;
  details.addEventListener("toggle", () => {
    if (details.open === wasOpen) return;
    wasOpen = details.open;
    if (wasOpen) open();
    else close();
  }, { signal: panel.signal });
  if (wasOpen) open();
}

function liveFold(panel, id, iconName, title, subtitle, nodes, liveEntity = false) {
  const details = fold(panel, id, iconName, panel.t(title), subtitle(), ...nodes);
  const caption = details.querySelector("summary small");
  const update = () => {
    const value = subtitle();
    if (caption.textContent !== value) caption.textContent = value;
  };
  const { states, draft } = updatesByPanel.get(panel);
  if (liveEntity) states.push(update);
  draft.push(update);
  return details;
}

function errorText(panel, code) {
  return panel.t(`error_${code}`);
}

function field(panel, key, control, help) {
  const id = `pulsar-field-${key}`;
  control.id = id;
  const wrapper = el(
    "div",
    { class: "editor-field" },
    el("label", { class: "editor-label", for: id }, panel.t(`field_${key}`)),
    control,
  );
  const describedBy = [];
  const describe = (suffix, node) => {
    node.id = `${id}-${suffix}`;
    describedBy.push(node.id);
    control.setAttribute("aria-describedby", describedBy.join(" "));
    wrapper.append(node);
  };
  if (help) describe("help", paragraph(panel, help));
  const error = panel.errors?.[key];
  if (error) {
    control.setAttribute("aria-invalid", "true");
    describe("error", el("p", { class: "editor-error" }, errorText(panel, error)));
  }
  return { wrapper, describe };
}

function set(panel, key, value) {
  panel.draft[key] = value;
  panel.changed();
  updatesByPanel.get(panel).draft.forEach((update) => update());
}

function option(value, label) {
  return el("option", { value }, label);
}

function selectField(panel, key, items, help, onChange, emptyLabel = "editor_choose") {
  const control = el("select");
  const active = panel.draft[key];
  control.append(option("", panel.t(emptyLabel)));
  if (active && !items.some(([value]) => value === active)) {
    control.append(option(active, text(panel, "editor_not_found", { id: active })));
  }
  for (const [value, label] of items) control.append(option(value, label));
  control.value = active ?? "";
  control.addEventListener("change", () => {
    set(panel, key, control.value || null);
    onChange?.();
  });
  return field(panel, key, control, help).wrapper;
}

function trackEditor(panel) {
  const updates = { states: [], draft: [] };
  updatesByPanel.set(panel, updates);
  panel.signal.addEventListener(
    "abort",
    () => {
      if (updatesByPanel.get(panel) === updates) updatesByPanel.delete(panel);
    },
    { once: true },
  );
}

export function updateEditorStates(panel) {
  updatesByPanel.get(panel)?.states.forEach((update) => update());
}

function choiceSummary(panel, key) {
  const id = panel.draft[key];
  if (!id) return panel.t("editor_choose");
  const choice = panel.choices[key].find((item) => item.id === id);
  if (!choice) return text(panel, "editor_not_found", { id });
  const state = panel.hass.states[choice.entity_id];
  const friendly = state?.attributes?.friendly_name;
  const name = friendly && friendly !== choice.entity_id ? friendly : choice.label || choice.entity_id;
  const unavailable = !state || state.state === "unavailable" || state.state === "unknown";
  return unavailable ? `${name} · ${panel.t("offline")}` : name;
}

function entityField(panel, key, help, optional = false) {
  const available = panel.choices[key];
  const control = el("select");
  const search = el("input", {
    type: "search",
    autocomplete: "off",
    id: `pulsar-search-${key}`,
    placeholder: panel.t("editor_search"),
    "aria-label": text(panel, "editor_search_field", { name: panel.t(`field_${key}`) }),
  });
  const terms = searches.get(panel.draft) ?? {};
  searches.set(panel.draft, terms);
  search.value = terms[key] ?? "";
  const details = el("p", { class: "ui-hint", hidden: "" });
  const status = el("p", { class: "ui-hint", "aria-live": "polite", hidden: "" });
  const { wrapper, describe } = field(panel, key, control, help);
  wrapper.insertBefore(search, control);
  describe("entity", details);
  describe("status", status);
  let selected;
  let selectedOption;
  let selectedLabel;
  let labelCounts;

  function updateStatus() {
    const entity = selected ? panel.hass.states[selected.entity_id] : null;
    if (selected) {
      const currentName = entity?.attributes?.friendly_name;
      const name = currentName && currentName !== selected.entity_id ? currentName : selected.label;
      const label = name ? [name, selected.area].filter(Boolean).join(" · ") : selectedLabel;
      const display =
        labelCounts.get(label) > (label === selectedLabel ? 1 : 0)
          ? `${label} · ${selected.entity_id}`
          : label;
      if (selectedOption.textContent !== display) selectedOption.textContent = display;
    }
    const identity = selected?.entity_id ?? "";
    if (details.textContent !== identity) details.textContent = identity;
    details.hidden = !identity;
    const missingChoice = Boolean(panel.draft[key] && !selected);
    const noState = Boolean(selected && !entity);
    const unavailable = entity && (entity.state === "unavailable" || entity.state === "unknown");
    const value = missingChoice
      ? panel.t("editor_binding_missing")
      : noState || unavailable
        ? panel.t("editor_binding_unavailable")
        : "";
    if (status.textContent !== value) status.textContent = value;
    status.hidden = !value;
  }

  function populate() {
    const active = panel.draft[key];
    selected = available.find(({ id }) => id === active);
    const term = search.value.trim().toLocaleLowerCase(panel.lang);
    const options = [option("", panel.t(optional ? "editor_none" : "editor_choose"))];
    labelCounts = new Map();
    const labels = available.map((choice, index) => {
      const name =
        choice.label ||
        text(panel, "editor_numbered_choice", { name: panel.t(`field_${key}`), number: index + 1 });
      const label = choice.area ? `${name} · ${choice.area}` : name;
      labelCounts.set(label, (labelCounts.get(label) ?? 0) + 1);
      return label;
    });
    let matched = false;
    if (active && !selected) options.push(option(active, text(panel, "editor_not_found", { id: active })));
    for (const [index, choice] of available.entries()) {
      const label = labels[index];
      const id = choice.entity_id;
      const matches = `${label} ${choice.area ?? ""} ${id}`.toLocaleLowerCase(panel.lang).includes(term);
      matched ||= matches;
      if (choice.id === active || matches) {
        const node = option(choice.id, labelCounts.get(label) > 1 ? `${label} · ${id}` : label);
        options.push(node);
        if (choice === selected) {
          selectedOption = node;
          selectedLabel = label;
        }
      }
    }
    if (term && !matched) {
      const empty = option("", panel.t("editor_no_matches"));
      empty.disabled = true;
      options.push(empty);
    }
    control.replaceChildren(...options);
    control.value = active ?? "";
    updateStatus();
  }

  search.addEventListener("input", () => {
    terms[key] = search.value;
    populate();
  });
  search.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.isComposing) {
      event.preventDefault();
      control.focus();
    }
  });
  control.addEventListener("change", () => {
    set(panel, key, control.value || null);
    populate();
  });
  updatesByPanel.get(panel).states.push(updateStatus);
  populate();
  return wrapper;
}

function refreshButton(panel) {
  return button(panel, "editor_refresh", () => panel.refresh());
}

function editorLink(panel, key, href) {
  const link = el("a", { href }, panel.t(key));
  if (href.startsWith("https:")) {
    link.target = "_blank";
    link.rel = "noopener";
  } else {
    link.addEventListener("click", async (event) => {
      if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      const dialog = link.closest("dialog");
      if (dialog) {
        dialog.close();
        if (panel.dialog === dialog) panel.dialog = null;
      }
      if (await panel.leave()) panel.host.navigate(href);
    });
  }
  return link;
}

function copySnippet(panel, fieldKey, copyKey, value, id) {
  const control = el("textarea", { rows: "5", readonly: "", spellcheck: "false" });
  control.value = value;
  const { wrapper } = field(panel, fieldKey, control);
  wrapper.classList.add("editor-snippet");
  const status = el("p", { class: "ui-hint", role: "status" });
  const copy = button(panel, copyKey, async () => {
    try {
      await navigator.clipboard.writeText(control.value);
      status.textContent = panel.t("agent_copied");
    } catch {
      if (!control.isConnected) return;
      control.focus({ preventScroll: true });
      control.select();
      status.textContent = panel.t("agent_copy_manually");
    }
  });
  copy.id = id;
  wrapper.append(actions(copy, status));
  return wrapper;
}

function guideOutput(panel, skill, result, output) {
  const { status, operations, functions, prompt } = result;
  const links = actions();
  if (status === "not_exposed") {
    links.append(editorLink(panel, "agent_open_exposure", "/config/voice-assistants/expose"));
  }
  if (operations.length) {
    output.append(
      el("h3", {}, panel.t("agent_operations")),
      el("ul", { class: "agent-operations" }, ...operations.map((operation) =>
        el("li", {}, text(panel, "agent_operation_label", {
          name: panel.t(`agent_operation_${operation}`), operation,
        })),
      )),
    );
    links.append(editorLink(panel, "agent_open_assist", "/config/voice-assistants/assistants"));
  }
  if (links.childElementCount) output.append(links);
  if (!functions && !prompt) return;

  const nodes = [
    paragraph(panel, "agent_extended_help"),
    paragraph(panel, `agent_extended_${skill}`),
  ];
  if (skill === "weather") {
    nodes.push(paragraph(panel, operations.includes("city_weather")
      ? "agent_extended_city_replace" : "agent_extended_city_keep"));
  }
  nodes.push(paragraph(panel, "agent_extended_disabled"));
  if (functions) nodes.push(copySnippet(panel, "agent_functions", "agent_copy_functions", functions, "pulsar-agent-copy-functions"));
  if (prompt) nodes.push(copySnippet(panel, "agent_prompt", "agent_copy_prompt", prompt, "pulsar-agent-copy-prompt"));
  const extended = advancedDetails(panel, "agent_extended", ...nodes);
  extended.id = "pulsar-agent-extended";
  output.append(extended);
}

function agentGuide(panel) {
  const { draft, speechLanguage, localeEpoch, signal, view } = panel;
  const status = el("p", { id: "pulsar-agent-status", class: "ui-hint", role: "status" });
  const output = el("div", { class: "agent-guide-output ui-stack" });
  const check = button(panel, "agent_check", load);
  check.id = "pulsar-agent-check";
  const details = fold(panel, "assist", "creation-outline", panel.t("weather_currency_assist_title"),
    panel.t("weather_currency_assist_subtitle"), paragraph(panel, "agent_guide_help"), status, actions(check), output);
  details.id = "pulsar-agent-guide";
  let request = 0;
  let dirty = panel.dirty;

  function reset() {
    request++;
    output.replaceChildren();
    check.disabled = dirty;
    status.textContent = panel.t(dirty ? "agent_save_first" : "agent_check_saved");
  }

  async function load() {
    if (signal.aborted || panel.localeEpoch !== localeEpoch || dirty || !details.open) return;
    const token = ++request;
    const current = () => !signal.aborted && request === token &&
      details.open && panel.draft === draft && panel.localeEpoch === localeEpoch;
    output.replaceChildren();
    status.textContent = panel.t("agent_checking");
    try {
      const result = await panel.request("agent_guide", { skill: view, language: speechLanguage });
      if (!current()) return;
      status.textContent = panel.t(`agent_status_${result.status}`);
      guideOutput(panel, view, result, output);
    } catch {
      if (current()) status.textContent = panel.t("agent_check_failed");
    }
  }

  function updateDirty() {
    const next = panel.dirty;
    if (next === dirty) return;
    dirty = next;
    reset();
    if (!dirty && details.open) void load();
  }
  updatesByPanel.get(panel).draft.push(updateDirty);
  reset();
  watchFold(panel, details, load, reset);
  return details;
}

function weather(panel) {
  const source = liveFold(panel, "source", "home-outline", "weather_home_source",
    () => choiceSummary(panel, "weather_entity"),
    [entityField(panel, "weather_entity", "weather_source_help"), actions(refreshButton(panel))], true);
  const choices = panel.choices.weather_units;
  const keys = Object.keys(choices);
  const unitFields = keys.map((key) => {
    const items = choices[key].map((value) => [value, panel.t(`weather_unit_${WEATHER_UNIT_LABELS[value]}`)]);
    return selectField(panel, key, items, undefined, undefined, "weather_units_auto");
  });
  const units = liveFold(panel, "units", "cog-outline", "weather_units", () => {
    let count = 0;
    for (const key of keys) if (panel.draft[key]) count++;
    return count ? text(panel, "weather_units_summary", { count, total: keys.length }) : panel.t("weather_units_auto");
  }, [paragraph(panel, "weather_units_help"), ...unitFields, paragraph(panel, "weather_precipitation_unit_help")]);
  const credits = el("div", { class: "ui-box ui-stack" },
    el("h3", {}, panel.t("weather_credits")),
    actions(
      editorLink(panel, "weather_open_meteo_terms", "https://open-meteo.com/en/terms"),
      editorLink(panel, "weather_open_meteo_data", "https://open-meteo.com/"),
      editorLink(panel, "weather_geonames_data", "https://www.geonames.org/"),
      editorLink(panel, "weather_met_terms", "https://api.met.no/doc/TermsOfService"),
      editorLink(panel, "weather_met_data", "https://api.met.no/weatherapi/locationforecast/2.0/documentation"),
      editorLink(panel, "weather_cc_license", "https://creativecommons.org/licenses/by/4.0/"),
    ),
  );
  const citySwitch = toggle(panel.t("weather_cities_enable"), "", panel.draft.weather_cities,
    (checked) => set(panel, "weather_cities", checked));
  const cityButton = citySwitch.querySelector("button");
  cityButton.id = "pulsar-field-weather_cities";
  const cityError = panel.errors?.weather_cities;
  if (cityError) {
    cityButton.setAttribute("aria-invalid", "true");
    cityButton.setAttribute("aria-describedby", "pulsar-field-weather_cities-error");
  }
  const cityFields = [paragraph(panel, "weather_cities_help"), credits, citySwitch];
  if (cityError) {
    cityFields.push(el("p", { id: "pulsar-field-weather_cities-error", class: "editor-error" }, errorText(panel, cityError)));
  }
  const cities = liveFold(panel, "cities", "earth", "field_weather_cities",
    () => panel.t(panel.draft.weather_cities ? "on" : "off"), cityFields);
  return [
    group(panel.t("weather_currency_main_group"), source, cities, units),
    group(panel.t("weather_currency_ai_group"), agentGuide(panel), response(panel)),
  ];
}

function currency(panel) {
  const { draft, choices } = panel;
  const sensor = entityField(panel, "rates_sensor", "currency_sensor_help");
  const formatHint = el("p", { class: "ui-hint", role: "status" });
  sensor.append(formatHint);
  const setup = advancedDetails(panel, "currency_sensor_setup",
    paragraph(panel, "currency_sensor_formats"),
    paragraph(panel, "currency_sensor_example_help"),
    copySnippet(panel, "currency_sensor_example", "currency_sensor_copy", RATES_SENSOR_EXAMPLE, "pulsar-currency-sensor-copy"),
    paragraph(panel, "currency_sensor_exposure"),
  );

  const suggestions = el("datalist", { id: "pulsar-rates-quote-codes" });
  const control = el("input", {
    type: "text",
    maxlength: 3,
    list: suggestions.id,
    autocomplete: "off",
    spellcheck: "false",
  });
  const { wrapper: quote } = field(panel, "rates_quote", control, "currency_quote_help");
  quote.append(suggestions);
  control.value = draft.rates_quote ?? "";
  control.addEventListener("input", () => set(panel, "rates_quote", control.value || null));

  let format, selected, codes;
  function updatePlaceholder() {
    control.placeholder = format === "table" ? panel.hass.config.currency : format === "cbr" ? "RUB" : "";
  }

  function updateSource() {
    const builtin = draft.rates_source === "builtin";
    const ownSensor = draft.rates_source === "sensor";
    selected = ownSensor ? choices.rates_sensor.find(({ id }) => id === draft.rates_sensor) : null;
    format = builtin ? "cbr" : selected?.format;
    sensor.hidden = setup.hidden = !ownSensor;
    formatHint.hidden = !selected;
    formatHint.textContent = selected?.format ? panel.t(`currency_sensor_format_${selected.format}`) :
      selected ? errorText(panel, "invalid_rates") : "";
    codes = builtin ? CBR_CODES : selected?.codes ?? [];
    suggestions.replaceChildren(...codes.map((code) => option(code, code)));
    updatePlaceholder();
  }

  sensor.addEventListener("change", updateSource);
  updatesByPanel.get(panel).states.push(() => {
    if (selected && (selected.format !== format || selected.codes !== codes)) updateSource();
    else updatePlaceholder();
  });
  updateSource();
  const sources = ["builtin", "sensor"].map((key) => [key, panel.t(`currency_${key}`)]);
  const source = liveFold(panel, "source", "currency-usd", "currency_source_title", () => {
    const chosen = draft.rates_source === "builtin" ? panel.t("currency_builtin") :
      draft.rates_source === "sensor" ? choiceSummary(panel, "rates_sensor") : panel.t("editor_choose");
    return draft.rates_quote ? `${chosen} · ${draft.rates_quote.toUpperCase()}` : chosen;
  }, [
    selectField(panel, "rates_source", sources, "currency_source_help", updateSource),
    quote,
    sensor,
    setup,
    actions(refreshButton(panel)),
  ], true);
  const fallback = liveFold(panel, "fallback", "account-outline", "currency_fallback_title",
    () => draft.llm_agent ? choiceSummary(panel, "llm_agent") : panel.t("editor_none"), [
      entityField(panel, "llm_agent", "currency_agent_help", true),
      actions(refreshButton(panel), editorLink(panel, "agent_open_assist", "/config/voice-assistants/assistants")),
    ], true);
  return [
    group(panel.t("weather_currency_main_group"), source),
    group(panel.t("weather_currency_ai_group"), agentGuide(panel), fallback, response(panel)),
  ];
}

function runPreview(queue) {
  if (queue.running || !queue.pending) return;
  const job = queue.pending;
  queue.pending = null;
  queue.running = true;
  void job().finally(() => {
    queue.running = false;
    runPreview(queue);
  });
}

function responsePreview(panel, details, content) {
  const { signal, draft } = panel;
  const status = el("p", { class: "ui-hint", role: "status" });
  const output = el("div", { class: "editor-preview", "aria-live": "polite", hidden: "" });
  const queue = previews.get(panel) ?? { pending: null, running: false };
  previews.set(panel, queue);
  let timer;
  let current;
  function cancel() {
    clearTimeout(timer);
    if (queue.pending === current) queue.pending = null;
    current = null;
  }
  function update() {
    if (!details.open) return;
    cancel();
    const values = { skill: panel.view, source: draft.source, language: panel.speechLanguage };
    status.textContent = panel.t("response_preview_loading");
    output.replaceChildren();
    output.hidden = true;
    const job = async () => {
      const active = () => !signal.aborted && details.open && current === job;
      if (!active()) return;
      try {
        const result = await panel.request("preview", values);
        if (!active()) return;
        status.textContent = "";
        output.hidden = false;
        if (result.errors?.source) {
          output.append(el("p", { class: "editor-error" }, errorText(panel, result.errors.source)));
        } else output.append(el("p", {}, result.text));
      } catch {
        if (!active()) return;
        status.textContent = panel.t("response_preview_failed");
        output.replaceChildren(button(panel, "editor_retry", update));
        output.hidden = false;
      }
    };
    current = job;
    timer = setTimeout(() => {
      queue.pending = job;
      runPreview(queue);
    }, 400);
  }
  signal.addEventListener("abort", cancel, { once: true });
  content.append(
    el("h3", {}, panel.t("response_preview")),
    paragraph(panel, "response_preview_help"),
    status,
    output,
  );
  watchFold(panel, details, update, cancel);
  return update;
}

function response(panel) {
  const control = el("textarea", { rows: "6", spellcheck: "false" });
  control.value = panel.draft.source ?? "";
  const { wrapper } = field(panel, "source", control, "response_source_help");
  const tools = actions();
  const warning = paragraph(panel, "response_answer_warning", "editor-warning");
  function syncWarning() {
    warning.hidden = !control.value.trim() || /\{\{[-+]?\s*answer\b/.test(control.value);
  }
  function edit() {
    set(panel, "source", control.value);
    syncWarning();
    preview();
  }
  for (const variable of ["answer", "sentence"]) {
    tools.append(
      button(panel, `response_insert_${variable}`, () => {
        control.setRangeText(`{{ ${variable} }}`, control.selectionStart, control.selectionEnd, "end");
        control.focus();
        edit();
      }),
    );
  }
  tools.append(
    button(panel, "response_reset", () => {
      control.value = "";
      control.focus();
      edit();
    }),
  );
  const example = el("div", { class: "ui-box ui-stack" },
    paragraph(panel, "response_language_help"),
    el(
      "pre",
      { class: "editor-code", tabindex: "0" },
      `{% if language == '${panel.speechLanguage}' %}\n${panel.t("response_example_prefix")}{{ answer }}\n{% else %}\n{{ answer }}\n{% endif %}`,
    ));
  const output = el("div", { class: "ui-box ui-stack" });
  const details = liveFold(panel, "response", "message-text-outline", "title_response",
    () => panel.t(panel.draft.source?.trim() ? "weather_currency_response_custom" : "weather_currency_response_default"),
    [wrapper, tools, example, warning, output]);
  const preview = responsePreview(panel, details, output);
  syncWarning();
  control.addEventListener("input", edit);
  return details;
}

function disableSkill(panel) {
  const skill = panel.view;
  const disable = button(
    panel,
    `editor_disable_${skill}`,
    async () => {
      if (!panel.dirty) await panel.save("enabled", { skill, enabled: false });
    },
    "danger",
  );
  const container = actions(disable);
  const update = () => { container.hidden = panel.dirty; };
  updatesByPanel.get(panel).draft.push(update);
  update();
  return container;
}

function profileShell(panel, title, className = "") {
  const titleId = "pulsar-profile-dialog-title";
  const dialog = el("dialog", { class: `ui-dialog profile-dialog ${className}`.trim(), "aria-labelledby": titleId });
  const close = makeButton("", () => dialog.close(), "text");
  close.setAttribute("aria-label", panel.t("profile_close"));
  close.append(icon("close"));
  const body = el("div", { class: "ui-body" });
  const foot = el("div", { class: "ui-foot" });
  dialog.append(el("div", { class: "ui-title" }, el("h2", { id: titleId }, title), close), body, foot);
  return { dialog, body, foot };
}

function profileMode(panel, mode) {
  return panel.t(`profile_mode_${mode}`);
}

function profileModeInfo(panel, mode) {
  return el("div", { class: "ui-kv" },
    el("span", {}, panel.t("profile_effective_mode")), el("b", {}, profileMode(panel, mode)));
}

function assistWarning(panel, agent) {
  return paragraph(panel, agent.assist === false ? "profile_assist_off" : "profile_assist_unknown", "editor-warning");
}

function showProfileDialog(panel, dialog) {
  const abort = () => dialog.close();
  const { signal } = panel;
  signal.addEventListener("abort", abort, { once: true });
  dialog.onclose = () => {
    signal.removeEventListener("abort", abort);
    dialog.remove();
    if (panel.dialog === dialog) panel.dialog = null;
  };
  panel.dialog = dialog;
  panel.shadowRoot.append(dialog);
  dialog.showModal();
}

function profilePreview(panel, agents) {
  const { signal, speechLanguage: language, draft } = panel;
  const { dialog, body, foot } = profileShell(panel, panel.t("profile_preview"), "profile-preview");
  const target = el("select", { id: "profile-preview-target" }, option("", panel.t("profile_default_title")));
  for (const agent of agents) target.append(option(agent.id, agent.label || agent.entity_id));
  const scope = el("select", { id: "profile-preview-scope" },
    option("pulsar", panel.t("profile_station")), option("satellite", panel.t("profile_other_satellite")),
    option("chat", panel.t("profile_chat")));
  target.onchange = scope.onchange = load;
  const output = el("pre", { class: "editor-code editor-preview", tabindex: "0", hidden: "" });
  const status = el("p", { class: "ui-hint", role: "status" });
  const example = el("p", { class: "ui-hint" });
  const retry = button(panel, "editor_retry", load);
  const selection = el("div", { class: "ui-stack" });
  const effective = el("div", { class: "ui-box ui-stack" }, selection, output, example, status, retry);
  let current = 0;
  async function load() {
    const token = ++current;
    const agent = agents.find(({ id }) => id === target.value);
    const mode = draft.agents[target.value] ?? draft.default_mode;
    const voice = mode === "voice_all" || (mode === "pulsar" && scope.value === "pulsar") ||
      (scope.value !== "chat" && (mode === "satellites" || mode === "voice"));
    selection.replaceChildren(profileModeInfo(panel, mode));
    if (agent && agent.assist !== true) selection.append(assistWarning(panel, agent));
    output.hidden = example.hidden = retry.hidden = true;
    if (agent?.assist === false || (!voice && mode !== "rules" && mode !== "voice")) {
      status.textContent = panel.t("profile_preview_none");
      return;
    }
    example.textContent = panel.t(voice ? "profile_example_voice" : "profile_example_rules");
    example.hidden = false;
    status.textContent = panel.t("response_preview_loading");
    try {
      const result = await panel.request("assistant_profile_preview", { voice, language });
      if (!dialog.open || signal.aborted || current !== token) return;
      status.textContent = "";
      output.textContent = result.text;
      output.hidden = false;
      output.scrollTop = 0;
    } catch {
      if (!dialog.open || signal.aborted || current !== token) return;
      status.textContent = panel.t("response_preview_failed");
      retry.hidden = false;
    }
  }
  const labeled = (key, control) => el("div", { class: "editor-field" },
    el("label", { class: "editor-label", for: control.id }, panel.t(key)), control);
  body.append(paragraph(panel, "profile_preview_help"),
    labeled("profile_preview_target", target), labeled("profile_scope", scope), effective);
  foot.append(button(panel, "profile_close", () => dialog.close()));
  target.autofocus = true;
  showProfileDialog(panel, dialog);
  load();
}

function changeProfile(panel, id, mode) {
  if (id) {
    const agents = panel.draft.agents;
    if (mode === "inherit") delete agents[id];
    else agents[id] = mode;
    set(panel, "agents", panel.profileAgents(agents));
  } else {
    set(panel, "default_mode", mode);
  }
  panel.render();
  (panel.shadowRoot.getElementById(`profile-${id ?? "default"}`) ??
    panel.shadowRoot.getElementById("profile-default"))?.focus({ preventScroll: true });
}

function profileDialog(panel, agent, title) {
  const { draft } = panel;
  const { dialog, body, foot } = profileShell(panel, title);
  if (agent) {
    body.append(el("p", { class: "ui-hint" }, `${agent.platform} · ${agent.entity_id}`));
    if (agent.assist === true) body.append(badge(panel.t("profile_assist_ready")));
    else body.append(assistWarning(panel, agent));
  } else {
    body.append(paragraph(panel, "profile_default_help"));
  }
  const modes = ["satellites", "pulsar", "rules", "voice", "voice_all", "off"];
  if (agent) modes.unshift("inherit");
  const initial = agent ? draft.agents[agent.id] ?? "inherit" : draft.default_mode;
  let selected = initial;
  const devices = el("div", { class: "ui-box ui-stack", "aria-live": "polite" });
  function showDevices() {
    const mode = selected === "inherit" ? draft.default_mode : selected;
    devices.replaceChildren(profileModeInfo(panel, mode));
    if (mode === "off") return;
    const matching = panel.choices.profile_devices.filter((d) => mode !== "pulsar" || d.source === "pulsar");
    devices.append(el("p", { class: "ui-hint" }, text(panel, "profile_devices", { count: matching.length })));
    if (matching.length) {
      devices.append(el("p", { class: "ui-hint" }, matching.map((d) => d.name || panel.t("profile_unnamed")).join(", ")));
    }
  }
  const options = el("fieldset", { class: "profile-options", "aria-label": title });
  for (const key of modes) {
    const input = el("input", { type: "radio", name: "profile-mode", value: key });
    input.checked = key === selected;
    input.autofocus = input.checked;
    input.onchange = () => {
      selected = key;
      showDevices();
    };
    const caption = el("span", { id: `profile-${key}-label`, class: "editor-label" }, profileMode(panel, key));
    const description = el("small", { id: `profile-${key}-help` }, key === "inherit"
      ? text(panel, "profile_help_inherit", { mode: profileMode(panel, draft.default_mode) })
      : panel.t(`profile_help_${key}`));
    input.setAttribute("aria-labelledby", caption.id);
    input.setAttribute("aria-describedby", description.id);
    options.append(el("label", {}, input, caption, description));
  }
  showDevices();
  body.append(options, devices);
  if (agent) {
    body.append(actions(editorLink(panel, "profile_settings", `/config/integrations/integration/${encodeURIComponent(agent.platform)}`)));
  } else body.append(paragraph(panel, "profile_notes"));
  foot.append(button(panel, "editor_cancel", () => dialog.close()),
    button(panel, "profile_apply", () => {
      dialog.close();
      if (selected !== initial) changeProfile(panel, agent?.id, selected);
    }, "primary"));
  showProfileDialog(panel, dialog);
}

function missingProfile(panel, id) {
  const { dialog, body, foot } = profileShell(panel, panel.t("profile_unavailable"));
  body.append(el("div", { class: "ui-box ui-stack" }, el("p", { class: "ui-hint" }, id),
    profileModeInfo(panel, panel.draft.agents[id])),
    actions(editorLink(panel, "agent_open_assist", "/config/voice-assistants/assistants")));
  foot.append(button(panel, "editor_cancel", () => dialog.close()),
    button(panel, "profile_remove", () => {
      dialog.close();
      changeProfile(panel, id, "inherit");
    }, "danger"));
  showProfileDialog(panel, dialog);
}

function profileRow(panel, agent) {
  const name = agent ? agent.label || agent.entity_id : panel.t("profile_default_title");
  const mode = agent ? panel.draft.agents[agent.id] ?? "inherit" : panel.draft.default_mode;
  const status = agent?.assist === false ? panel.t("profile_assist_disabled_short") :
    agent && agent.assist !== true ? panel.t("profile_assist_unknown_short") : "";
  const summary = status ? `${profileMode(panel, mode)} · ${status}` : profileMode(panel, mode);
  const node = row(agent ? "account-outline" : "tune", name, summary,
    () => profileDialog(panel, agent, name), agent ? (agent.assist === true ? "green" : "") : "purple");
  node.id = `profile-${agent?.id ?? "default"}`;
  return node;
}

function profileError(panel, node, key) {
  const error = panel.errors?.[key];
  if (!error) return [];
  const id = `pulsar-profile-error-${key}`;
  node.setAttribute("aria-invalid", "true");
  node.setAttribute("aria-describedby", id);
  return [el("p", { id, role: "alert", class: "editor-error" }, errorText(panel, error))];
}

function assistantProfile(panel) {
  const agents = panel.choices.llm_agent.filter((agent) => agent.platform);
  const general = profileRow(panel);
  const agentRows = [];
  const missing = new Set(Object.keys(panel.draft.agents));
  for (const agent of agents) {
    missing.delete(agent.id);
    agentRows.push(profileRow(panel, agent));
  }
  for (const id of missing) {
    const node = row("account-off-outline", panel.t("profile_unavailable"),
      `${id} · ${profileMode(panel, panel.draft.agents[id])}`, () => missingProfile(panel, id));
    node.id = `profile-${id}`;
    agentRows.push(node);
  }
  if (!agents.length) {
    agentRows.push(row("account-plus-outline", panel.t("profile_settings"), panel.t("profile_empty"), async () => {
      if (await panel.leave()) panel.host.navigate("/config/voice-assistants/assistants");
    }));
  }
  return [
    group(panel.t("profile_group_mode"), general, ...profileError(panel, general, "default_mode")),
    group(panel.t("profile_agents"), ...agentRows, ...profileError(panel, agentRows[0], "agents")),
    group(panel.t("profile_group_preview"),
      row("eye-outline", panel.t("profile_preview"), panel.t("profile_preview_subtitle"),
        () => profilePreview(panel, agents), "purple")),
    actions(refreshButton(panel)),
  ];
}

const EDITORS = {
  assistant_profile: ["message-text-outline", "profile_section_intro", assistantProfile],
  weather: ["weather-partly-cloudy", "weather_section_intro", weather],
  currency: ["currency-usd", "currency_section_intro", currency],
};

export function editor(panel, root) {
  const { view } = panel;
  const [iconName, intro, fields] = EDITORS[view];
  const isSkill = view !== "assistant_profile";
  const enabled = isSkill && panel.settings[view];
  const enabling = isSkill && !enabled;
  const status = isSkill ? panel.t(enabled ? "on" : "off") :
    profileMode(panel, panel.settings.assistant_profile.default_mode);
  root.append(heading(iconName, panel.t(`title_${view}`), panel.t(intro), badge(status, enabling ? "muted" : "")));
  const form = el("form", { class: "editor-form ui-stack", novalidate: "" });
  trackEditor(panel);
  if (panel.errors?.base) {
    form.append(el("p", { class: "editor-error", role: "alert" }, errorText(panel, panel.errors.base)));
  }
  form.append(...fields(panel));
  if (enabled) form.append(disableSkill(panel));
  const cancel = button(panel, "editor_cancel", () => {
    panel.enter(false);
    panel.render();
    panel.shadowRoot.querySelector(".ui-heading h1")?.focus({ preventScroll: true });
  });
  const save = el("div", { class: "ui-save" }, cancel,
    el("button", { type: "submit", class: "primary" }, panel.t(enabling ? "editor_save_enable" : "editor_save")));
  const sync = () => {
    const dirty = panel.dirty;
    cancel.hidden = !dirty;
    save.hidden = !enabling && !dirty;
  };
  updatesByPanel.get(panel).draft.push(sync);
  sync();
  form.append(save);
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (!save.hidden) void panel.save(view, { ...panel.draft });
  });
  root.append(form);
}
