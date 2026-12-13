/* Run menu: the model and depth one row reviews with */
function closeEffortMenu(refocus) {
  if (EM.root.hidden) return;
  const k = EM.key, trig = EM.trigger;
  EM.root.hidden = true; EM.key = ""; EM.trigger = null;
  if (trig && trig.isConnected) trig.setAttribute("aria-expanded", "false");
  if (refocus && k) focusRow(k, "options");
}
function fillRunMenu(pr) {
  const k = keyOf(pr), curM = modelFor(pr), curE = effortFor(pr);
  // A pick that matches the default no longer needs a row override.
  const choose = (map, v, base, focusKey) => {
    if (v === base) map.delete(k); else map.set(k, v);
    replaceRow(k);
    const trig = [...rowsEl.rows].find(r => r.dataset.key === k);
    const nt = trig && trig.querySelector('[data-act="options"]');
    if (nt) { EM.trigger = nt; nt.setAttribute("aria-expanded", "true"); }
    fillRunMenu(pr);
    const again = EM.root.querySelector(`[data-pick="${focusKey}"]`);
    if (again) again.focus();
  };
  const item = (key, on, kids, title, click) => el("button", { type: "button", role: "menuitemradio", tabIndex: -1, "aria-checked": String(on), dataset: { pick: key }, title: title || "", on: { click } },
    el("span", { class: "mi" }, ...kids), on ? icon("ok", true) : null);
  put(EM.root,
    el("div", { class: "mh", text: "Model" }),
    ...S.models.map(m => { const mp = modelParts(m); return item("m:" + m, m === curM, [el("span", { text: mp.name }), mp.via ? el("span", { class: "rv", text: mp.via }) : null], MODEL_NOTE[m], () => choose(S.rowModel, m, baseModel(), "m:" + m)); }),
    el("div", { class: "msep", role: "separator" }),
    el("div", { class: "mh", text: "Depth" }),
    ...S.efforts.map(e => item("e:" + e, e === curE, [el("span", { text: effLabel(e) })], EFFORT_NOTE[e], () => choose(S.rowEffort, e, baseEffort(), "e:" + e))),
    el("div", { class: "mh", text: EFFORT_NOTE[curE] || "" }));
}
function openRunMenu(pr, trigger) {
  const k = keyOf(pr);
  if (!EM.root.hidden && EM.key === k) { closeEffortMenu(true); return; }
  closeEffortMenu(false);
  fillRunMenu(pr);
  const r = trigger.getBoundingClientRect();
  EM.root.hidden = false; EM.key = k; EM.trigger = trigger;
  // Below the button when it fits, otherwise above it, and never off the screen.
  const h = Number(EM.root.offsetHeight) || 0, w = Number(EM.root.offsetWidth) || 300;
  const below = r.bottom + 4, top = below + h <= innerHeight - 8 ? below : Math.max(8, r.top - 4 - h);
  EM.root.style.top = top + "px";
  EM.root.style.left = Math.max(8, Math.min(r.right - w, innerWidth - w - 8)) + "px";
  trigger.setAttribute("aria-expanded", "true");
  const chosen = EM.root.querySelector('[aria-checked="true"]') || EM.root.querySelector("button");
  if (chosen) chosen.focus();
}

