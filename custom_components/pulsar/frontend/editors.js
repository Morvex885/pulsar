const openDetails = new WeakMap();
const searches = new WeakMap();
const previews = new WeakMap();
const stateUpdates = new WeakMap();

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

function paragraph(panel, key, className = "editor-help", values) {
  return el("p", { class: className }, text(panel, key, values));
}

function button(panel, key, action, className) {
  const node = el("button", { type: "button", class: className }, panel.t(key));
  node.addEventListener("click", action);
  return node;
}

function summary(panel, key, open = false) {
  return el("details", { open: open ? "" : null }, el("summary", {}, panel.t(key)));
}

function advancedDetails(panel, key, fields) {
  const { signal, draft } = panel;
  const open = openDetails.get(draft) ?? new Set();
  openDetails.set(draft, open);
  const details = summary(panel, key, open.has(key) || fields.some((field) => panel.errors?.[field]));
  details.addEventListener("toggle", () => {
    if (signal.aborted) return;
    if (details.open) open.add(key);
    else open.delete(key);
  });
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

function trackStates(panel) {
  const updates = [];
  stateUpdates.set(panel, updates);
  panel.signal.addEventListener(
    "abort",
    () => {
      if (stateUpdates.get(panel) === updates) stateUpdates.delete(panel);
    },
    { once: true },
  );
  return updates;
}

export function updateEditorStates(panel) {
  stateUpdates.get(panel)?.forEach((update) => update());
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
  const details = el("p", { class: "editor-help", hidden: "" });
  const status = el("p", { class: "editor-help", "aria-live": "polite", hidden: "" });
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
  stateUpdates.get(panel).push(updateStatus);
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
      if (await panel.leave()) panel.host.navigate(href);
    });
  }
  return link;
}

function guideSnippet(panel, key, value) {
  const control = el("textarea", { rows: "5", readonly: "", spellcheck: "false" });
  control.value = value;
  const { wrapper } = field(panel, `agent_${key}`, control);
  const status = el("p", { class: "editor-help", role: "status" });
  const copy = button(panel, `agent_copy_${key}`, async () => {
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
  copy.id = `pulsar-agent-copy-${key}`;
  wrapper.append(el("div", { class: "editor-links" }, copy, status));
  return wrapper;
}

function guideOutput(panel, skill, result, output) {
  const { status, operations, functions, prompt } = result;
  const links = el("div", { class: "editor-links" });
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

  const extended = advancedDetails(panel, "agent_extended", []);
  extended.id = "pulsar-agent-extended";
  extended.append(
    paragraph(panel, "agent_extended_help"),
    paragraph(panel, `agent_extended_${skill}`),
  );
  if (skill === "weather") {
    extended.append(paragraph(panel, operations.includes("city_weather")
      ? "agent_extended_city_replace" : "agent_extended_city_keep"));
  }
  extended.append(paragraph(panel, "agent_extended_disabled"));
  if (functions) extended.append(guideSnippet(panel, "functions", functions));
  if (prompt) extended.append(guideSnippet(panel, "prompt", prompt));
  output.append(extended);
}

function agentGuide(panel, content) {
  const { draft, speechLanguage, localeEpoch, signal, view } = panel;
  const details = advancedDetails(panel, "agent_guide", []);
  details.id = "pulsar-agent-guide";
  const status = el("p", { id: "pulsar-agent-status", class: "editor-help", role: "status" });
  const output = el("div", { class: "agent-guide-output" });
  const check = button(panel, "agent_check", load);
  check.id = "pulsar-agent-check";
  let request = 0;
  let dirty = panel.dirty;
  let wasOpen = details.open;

  function reset() {
    request++;
    output.replaceChildren();
    check.disabled = dirty;
    status.textContent = panel.t(dirty ? "agent_save_first" : "agent_check_saved");
  }

  async function load() {
    if (signal.aborted || panel.localeEpoch !== localeEpoch || dirty) return;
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
  }
  content.addEventListener("change", updateDirty);
  content.addEventListener("input", updateDirty);
  details.addEventListener("toggle", () => {
    if (signal.aborted || details.open === wasOpen) return;
    wasOpen = details.open;
    if (wasOpen) void load();
    else reset();
  });
  details.append(
    paragraph(panel, "agent_guide_help"),
    status,
    el("div", { class: "editor-links" }, check),
    output,
  );
  content.append(details);
  reset();
  if (wasOpen) void load();
}

function weather(panel, content) {
  const cities = el("input", { type: "checkbox" });
  cities.checked = panel.draft.weather_cities;
  cities.addEventListener("change", () => set(panel, "weather_cities", cities.checked));
  const { wrapper } = field(panel, "weather_cities", cities, "weather_cities_help");
  wrapper.classList.add("editor-checkbox");
  content.append(entityField(panel, "weather_entity", "weather_source_help"), refreshButton(panel));
  agentGuide(panel, content);
  const choices = panel.choices.weather_units;
  const units = advancedDetails(panel, "weather_units", Object.keys(choices));
  units.append(paragraph(panel, "weather_units_help"));
  for (const [key, values] of Object.entries(choices)) {
    const items = values.map((value) => [value, panel.t(`weather_unit_${WEATHER_UNIT_LABELS[value]}`)]);
    units.append(selectField(panel, key, items, undefined, undefined, "weather_units_auto"));
  }
  units.append(paragraph(panel, "weather_precipitation_unit_help"));
  content.append(units);
  const credits = advancedDetails(panel, "weather_credits", []);
  credits.append(
    el("div", { class: "editor-links" },
      editorLink(panel, "weather_open_meteo_terms", "https://open-meteo.com/en/terms"),
      editorLink(panel, "weather_open_meteo_data", "https://open-meteo.com/"),
      editorLink(panel, "weather_geonames_data", "https://www.geonames.org/"),
      editorLink(panel, "weather_met_terms", "https://api.met.no/doc/TermsOfService"),
      editorLink(panel, "weather_met_data", "https://api.met.no/weatherapi/locationforecast/2.0/documentation"),
      editorLink(panel, "weather_cc_license", "https://creativecommons.org/licenses/by/4.0/"),
    ),
  );
  content.append(wrapper, credits);
}

function currency(panel, content) {
  const { draft, choices } = panel;
  const sensor = entityField(panel, "rates_sensor", "currency_sensor_help");
  const formatHint = el("p", { class: "editor-help", role: "status" });
  sensor.append(formatHint);
  const setup = advancedDetails(panel, "currency_sensor_setup", []);
  const example = el("pre", { class: "currency-sensor-example" });
  example.textContent = RATES_SENSOR_EXAMPLE;
  setup.append(
    paragraph(panel, "currency_sensor_formats"),
    paragraph(panel, "currency_sensor_example_help"),
    example,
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

  let format;
  function updatePlaceholder() {
    control.placeholder = format === "table" ? panel.hass.config.currency : format === "cbr" ? "RUB" : "";
  }

  function updateSource() {
    const builtin = draft.rates_source === "builtin";
    const ownSensor = draft.rates_source === "sensor";
    const selected = ownSensor ? choices.rates_sensor.find(({ id }) => id === draft.rates_sensor) : null;
    format = builtin ? "cbr" : selected?.format;
    sensor.hidden = setup.hidden = !ownSensor;
    formatHint.hidden = !selected?.format;
    formatHint.textContent = selected?.format ? panel.t(`currency_sensor_format_${selected.format}`) : "";
    const codes = builtin ? CBR_CODES : selected?.codes ?? [];
    suggestions.replaceChildren(...codes.map((code) => option(code, code)));
    updatePlaceholder();
  }

  sensor.addEventListener("change", updateSource);
  stateUpdates.get(panel).push(updatePlaceholder);
  updateSource();
  const sources = ["builtin", "sensor"].map((key) => [key, panel.t(`currency_${key}`)]);
  content.append(
    selectField(panel, "rates_source", sources, "currency_source_help", updateSource),
    quote,
    sensor,
    setup,
    refreshButton(panel),
  );
  agentGuide(panel, content);
  const advanced = advancedDetails(panel, "editor_advanced", ["llm_agent"]);
  advanced.append(entityField(panel, "llm_agent", "currency_agent_help", true));
  content.append(advanced);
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

function responsePreview(panel, content) {
  const { signal, draft } = panel;
  const status = el("p", { class: "editor-help", role: "status" });
  const output = el("div", { class: "editor-preview", "aria-live": "polite" });
  const queue = previews.get(panel) ?? { pending: null, running: false };
  previews.set(panel, queue);
  let timer;
  let current;
  function update() {
    clearTimeout(timer);
    if (queue.pending === current) queue.pending = null;
    const values = { skill: draft.skill, source: draft.source, language: panel.speechLanguage };
    status.textContent = panel.t("response_preview_loading");
    output.replaceChildren();
    const job = async () => {
      if (signal.aborted || current !== job) return;
      try {
        const result = await panel.request("preview", values);
        if (signal.aborted || current !== job) return;
        status.textContent = "";
        if (result.errors?.source) {
          output.append(el("p", { class: "editor-error" }, errorText(panel, result.errors.source)));
        } else output.append(el("p", {}, result.text));
      } catch {
        if (signal.aborted || current !== job) return;
        status.textContent = panel.t("response_preview_failed");
        output.replaceChildren(button(panel, "editor_retry", update));
      }
    };
    current = job;
    timer = setTimeout(() => {
      queue.pending = job;
      runPreview(queue);
    }, 400);
  }
  signal.addEventListener(
    "abort",
    () => {
      clearTimeout(timer);
      if (queue.pending === current) queue.pending = null;
    },
    { once: true },
  );
  content.append(
    el("h3", {}, panel.t("response_preview")),
    paragraph(panel, "response_preview_help"),
    status,
    output,
  );
  update();
  return update;
}

function response(panel, content) {
  const control = el("textarea", { rows: "6", spellcheck: "false" });
  control.value = panel.draft.source ?? "";
  const { wrapper } = field(panel, "source", control, "response_source_help");
  const tools = el("div", { class: "editor-links" });
  function edit() {
    set(panel, "source", control.value);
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
  content.append(
    wrapper,
    tools,
    paragraph(panel, "response_language_help"),
    el(
      "pre",
      { class: "editor-code", tabindex: "0" },
      `{% if language == '${panel.speechLanguage}' %}\n${panel.t("response_example_prefix")}{{ answer }}\n{% else %}\n{{ answer }}\n{% endif %}`,
    ),
    paragraph(panel, "response_answer_warning", "editor-warning"),
  );
  const preview = responsePreview(panel, content);
  control.addEventListener("input", edit);
}

function disableSkill(panel, actions, form) {
  const skill = panel.view;
  if (!panel.settings[skill]) return;
  const disable = button(
    panel,
    `editor_disable_${skill}`,
    async () => {
      if (!panel.dirty) await panel.save("enabled", { skill, enabled: false });
    },
    "danger",
  );
  const sync = () => {
    disable.hidden = panel.dirty;
  };
  sync();
  form.addEventListener("input", sync);
  form.addEventListener("change", sync);
  actions.append(disable);
}

const EDITORS = { weather, currency, response };

export function editor(panel, root) {
  const form = el("form", { class: "editor-form", novalidate: "" });
  const content = el("fieldset");
  const actions = el("div", { class: "editor-actions" });
  trackStates(panel);
  if (panel.errors?.base) {
    content.append(el("p", { class: "editor-error", role: "alert" }, errorText(panel, panel.errors.base)));
  }
  EDITORS[panel.view](panel, content);
  const isSkill = panel.view !== "response";
  if (isSkill) disableSkill(panel, actions, form);
  const submitLabel = isSkill && !panel.settings[panel.view] ? "editor_save_enable" : "editor_save";
  actions.append(
    button(panel, "editor_cancel", () => panel.back()),
    el("button", { type: "submit", class: "primary" }, panel.t(submitLabel)),
  );
  form.append(content);
  content.append(actions);
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    void panel.save(panel.view, { ...panel.draft });
  });
  root.append(form);
}
