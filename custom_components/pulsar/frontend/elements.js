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
