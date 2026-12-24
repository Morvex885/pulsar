export function el(tag, text, cls) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}

export function icon(name) {
  const node = el("ha-icon");
  node.icon = `mdi:${name}`;
  node.setAttribute("aria-hidden", "true");
  return node;
}

export function button(text, click, cls) {
  const node = el("button", text, cls);
  node.type = "button";
  node.onclick = click;
  return node;
}

export function heading(iconName, title, subtitle, action) {
  const head = el("div", "", "ui-heading");
  const caption = el("div");
  const name = el("h1", title);
  name.tabIndex = -1;
  caption.append(name);
  if (subtitle) caption.append(el("small", subtitle));
  head.append(icon(iconName), caption);
  if (action) head.append(action);
  return head;
}

export function group(title, ...nodes) {
  const section = el("section", "", "ui-group");
  const rows = el("div", "", "ui-rows");
  rows.append(...nodes);
  if (title) section.append(el("h3", title));
  section.append(rows);
  return section;
}

function caption(title, subtitle) {
  const label = el("span", "", "ui-caption");
  label.append(el("strong", title), el("small", subtitle));
  return label;
}

export function row(iconName, title, subtitle, onClick, accent = "") {
  const node = button("", onClick, `ui-row ${accent}`.trim());
  node.append(icon(iconName), caption(title, subtitle), icon("chevron-right"));
  return node;
}

export function badge(text, tone = "") {
  return el("span", text, `ui-badge ${tone}`.trim());
}

export function toggle(title, subtitle, checked, onChange) {
  const setting = el("div", "", "music-setting");
  const control = button("", () => {
    const next = control.getAttribute("aria-checked") !== "true";
    control.setAttribute("aria-checked", String(next));
    onChange(next);
  }, "music-switch");
  control.setAttribute("role", "switch");
  control.setAttribute("aria-label", title);
  control.setAttribute("aria-checked", String(checked));
  control.append(el("i"));
  setting.append(caption(title, subtitle), control);
  return setting;
}

export function fold(panel, id, iconName, title, subtitle, ...nodes) {
  const details = el("details", "", "ui-fold");
  details.name = "pulsar-settings";
  details.open = panel.expanded === id;
  const summary = el("summary", "", "ui-row");
  summary.append(icon(iconName), caption(title, subtitle), icon("chevron-down"));
  const body = el("div", "", "ui-stack");
  body.append(...nodes);
  details.append(summary, body);
  // Соседнюю секцию синхронно закрывает браузер по name. Отложенный toggle
  // предыдущей секции не должен закрыть поле с ошибкой после сохранения.
  details.ontoggle = () => {
    if (!details.isConnected) return;
    if (details.open) panel.expanded = id;
    else if (panel.expanded === id) panel.expanded = null;
  };
  return details;
}
