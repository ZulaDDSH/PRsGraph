function workspaceHeading(title, id, detail, ...actions) {
  return el("div", { class: "sphead ws-hero" },
    el("div", { class: "ws-intro" },
      el("h2", { id, tabindex: "-1", text: title }),
      el("p", { text: detail })),
    el("div", { class: "ws-actions" }, ...actions));
}

function keepWorkspaceTabVisible(root, offset) {
  const tabs = root.querySelector(".sptabs"), current = tabs?.querySelector('[aria-current="page"]');
  if (!current || !(tabs.scrollWidth > tabs.clientWidth)) return;
  tabs.scrollLeft = offset || 0;
  const frame = tabs.getBoundingClientRect(), tab = current.getBoundingClientRect();
  if (tab.left < frame.left + 6) tabs.scrollLeft -= frame.left + 6 - tab.left;
  else if (tab.right > frame.right - 6) tabs.scrollLeft += tab.right - frame.right + 6;
}
