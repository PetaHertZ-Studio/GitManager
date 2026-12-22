"use strict";

// Both menus use the same listbox interaction. The cursor moves independently
// of the selected Git target until the user clicks a row or presses Enter.
function targetPicker(kind, items, selected, choose) {
  const trigger = $(kind + "-trigger");
  const menu = $(kind + "-menu");
  const input = $(kind + "-search");
  const list = $(kind + "-options");
  const clear = menu.querySelector(".switch-clear");
  const empty = menu.querySelector(".switch-empty");
  const filters = menu.querySelectorAll("[data-filter]");
  let changedOnly = false;
  let cursor = null;

  function place() {
    const rect = trigger.getBoundingClientRect();
    const viewport = window.visualViewport;
    const left = viewport?.offsetLeft || 0;
    const top = viewport?.offsetTop || 0;
    const width = viewport?.width || document.documentElement.clientWidth;
    const height = viewport?.height || window.innerHeight;
    const below = top + height - rect.bottom - 18;
    const above = rect.top - top - 18;
    const detached = Math.max(above, below) < 216;
    const up = !detached && below < 270 && above > below;
    const size = Math.min(width - 24, Math.max(rect.width, kind === "repository" ? 448 : 390));
    const room = detached ? height - 24 : up ? above : below;
    menu.style.width = size + "px";
    menu.style.left = Math.max(left + 12, Math.min(rect.left, left + width - size - 12)) + "px";
    menu.style.maxHeight = Math.min(510, room) + "px";
    const y = detached ? top + 12 : up ? rect.top - 6 - menu.offsetHeight : rect.bottom + 6;
    menu.style.top = Math.max(top + 12, Math.min(y, top + height - 12 - menu.offsetHeight)) + "px";
  }

  function highlight(row, scroll = false) {
    cursor?.removeAttribute("data-active");
    cursor = row;
    if (!row) {
      input.removeAttribute("aria-activedescendant");
      return;
    }
    row.dataset.active = "";
    input.setAttribute("aria-activedescendant", row.id);
    if (scroll && menu.matches(":popover-open")) {
      const offset = row.offsetTop - list.scrollTop;
      if (offset < 0) list.scrollTop = row.offsetTop;
      else if (offset + row.offsetHeight > list.clientHeight) list.scrollTop += offset + row.offsetHeight - list.clientHeight;
    }
  }

  function highlightMatch(element, value, query) {
    const text = value.normalize();
    const start = query ? text.toLowerCase().indexOf(query) : -1;
    if (start === -1) element.textContent = text;
    else element.append(text.slice(0, start), node("mark", text.slice(start, start + query.length)),
      text.slice(start + query.length));
  }

  function render(preserve = false) {
    const query = input.value.trim().normalize().toLowerCase();
    const found = items().filter(item => !query ||
      [item.name, item.detail].some(text => text.normalize().toLowerCase().includes(query)));
    const changed = found.filter(item => item.tone === "changed");
    const visible = changedOnly ? changed : found;
    const activeId = preserve ? cursor?.dataset.value : null;
    const selectedId = selected();
    const scrollTop = list.scrollTop;
    const fragment = document.createDocumentFragment();
    let activeRow, selectedRow;
    for (const [index, item] of visible.entries()) {
      const row = $("switch-option").content.firstElementChild.cloneNode(true);
      row.id = kind + "-option-" + index;
      row.dataset.value = item.id;
      row.dataset.state = item.tone;
      row.setAttribute("aria-selected", String(item.id === selectedId));
      row.title = [item.name, item.detail, item.error].filter(Boolean).join("\n");
      row.querySelector("use").setAttribute("href", "#icon-" + kind);
      highlightMatch(row.querySelector("strong"), item.name, query);
      highlightMatch(row.querySelector("bdi"), item.detail, query);
      row.querySelector(".switch-status").textContent = item.status;
      if (item.id === activeId) activeRow = row;
      if (item.id === selectedId) selectedRow = row;
      fragment.append(row);
    }
    list.replaceChildren(fragment);
    clear.hidden = !input.value;
    empty.hidden = Boolean(visible.length);
    empty.querySelector("p").textContent = !found.length
      ? (kind === "repository" ? "没有匹配的仓库" : "没有匹配的分支")
      : "没有符合条件的改动";
    for (const button of filters) {
      const onlyChanges = button.dataset.filter === "changed";
      button.setAttribute("aria-pressed", String(changedOnly === onlyChanges));
      button.querySelector("span").textContent = onlyChanges ? changed.length : found.length;
    }
    menu.querySelector(".switch-count").textContent = visible.length + (kind === "repository" ? " 个仓库" : " 个分支");
    if (menu.matches(":popover-open")) place();
    list.scrollTop = preserve ? scrollTop : 0;
    highlight(activeRow || (query ? null : selectedRow) || list.firstElementChild, !preserve || !activeRow);
  }

  function close() {
    menu.hidePopover();
    trigger.focus({preventScroll: true});
  }

  function commit(row) {
    if (!row) return;
    close();
    choose(row.dataset.value);
  }

  function cleanSearch(resetFilter) {
    if (resetFilter) changedOnly = false;
    input.value = "";
    render();
    input.focus({preventScroll: true});
  }

  clear.addEventListener("click", () => cleanSearch(false));
  empty.querySelector("button").addEventListener("click", () => cleanSearch(true));
  for (const button of filters) button.addEventListener("click", () => {
    changedOnly = button.dataset.filter === "changed";
    render();
    input.focus({preventScroll: true});
  });
  input.addEventListener("input", () => render());
  list.addEventListener("pointerdown", event => {
    if (event.pointerType === "mouse" && event.target.closest('[role="option"]')) event.preventDefault();
  });
  list.addEventListener("click", event => commit(event.target.closest('[role="option"]')));
  input.addEventListener("keydown", event => {
    if (event.isComposing || event.keyCode === 229) return;
    if (event.key === "Tab" && event.shiftKey) {
      event.preventDefault();
      close();
    } else if (event.key === "Enter") {
      event.preventDefault();
      commit(cursor);
    } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      highlight(event.key === "ArrowDown" ? cursor?.nextElementSibling || list.firstElementChild
        : cursor?.previousElementSibling || list.lastElementChild, true);
    }
  });
  trigger.addEventListener("keydown", event => {
    if (["ArrowDown", "ArrowUp"].includes(event.key) && !menu.matches(":popover-open")) {
      event.preventDefault();
      menu.showPopover({source: trigger});
    }
  });
  menu.addEventListener("keydown", event => {
    if (event.key !== "Escape" || event.isComposing) return;
    event.preventDefault();
    close();
  });
  menu.addEventListener("focusout", event => {
    if (event.relatedTarget && !menu.contains(event.relatedTarget) && event.relatedTarget !== trigger) menu.hidePopover();
  });
  menu.addEventListener("beforetoggle", event => {
    const open = event.newState === "open";
    trigger.setAttribute("aria-expanded", String(open));
    input.setAttribute("aria-expanded", String(open));
    if (open) {
      input.value = "";
      changedOnly = false;
      render();
      place();
    }
  });
  menu.addEventListener("toggle", () => {
    const open = menu.matches(":popover-open");
    for (const surface of [window, window.visualViewport]) {
      if (!surface) continue;
      for (const event of ["resize", "scroll"]) {
        if (open) surface.addEventListener(event, place);
        else surface.removeEventListener(event, place);
      }
    }
    if (!open) return;
    place();
    highlight(cursor, true);
    input.focus({preventScroll: true});
    if (kind === "repository") refreshRepositoryStatuses();
  });
  return {refresh() { if (menu.matches(":popover-open")) render(true); }};
}

function currentRepository() {
  return state.repositories.find(entry => entry.id === state.repositoryId);
}

function repositoryState(entry) {
  if (entry.status_error) return {tone: "error", status: "读取失败"};
  if (!Number.isInteger(entry.changes)) return {tone: "unknown", status: "状态未知"};
  return entry.changes > 0 ? {tone: "changed", status: entry.changes + " 项改动"} : {tone: "clean", status: "无改动"};
}

function branchInfo(branch, current) {
  const upstream = [branch.remote, branch.ref?.replace(/^refs\/heads\//, "")].filter(Boolean).join("/");
  return {
    id: branch.name, name: branch.name,
    detail: [branch.sha ? short(branch.sha) : "尚无提交", upstream].filter(Boolean).join(" · "),
    status: branch.name === current ? "当前工作分支" : branch.path ? "已检出" : "未检出",
    tone: branch.name === current ? "current" : "normal",
  };
}

const repositoryPicker = targetPicker("repository",
  () => state.repositories.map(entry => ({
    id: entry.id, name: entry.label, detail: entry.path || "本机仓库", error: entry.status_error, ...repositoryState(entry),
  })),
  () => state.repositoryId,
  id => {
    if (id === state.repositoryId && state.view) {
      if (currentRepository()?.status_error) void loadRepo(id, state.view.selected.name);
      return;
    }
    void loadRepo(id, state.prefs.repos[id]?.branch || "", true);
  });

const branchPicker = targetPicker("branch",
  () => state.view?.branches.map(branch => branchInfo(branch, state.view.current_branch)) || [],
  () => state.view?.selected.name, selectBranch);

function selectBranch(name) {
  if (!state.view || !state.view.branches.some(branch => branch.name === name)) return;
  if (!state.loadPending && name === state.view.selected.name) return;
  void loadRepo(state.repositoryId, name);
}

let listUpdated = 0;
let refreshingRepos = false;
const revealingRepos = new Set();

async function refreshRepositoryStatuses(force = false) {
  if (refreshingRepos || (!force && Date.now() - listUpdated < 15000)) return;
  const entries = state.repositories;
  const revision = state.revision;
  const refresh = $("repository-refresh");
  refreshingRepos = true;
  refresh.setAttribute("aria-busy", "true");
  alertLine("repository-notice");
  try {
    const result = await call("list_repositories", {}, true);
    if (entries !== state.repositories || revision !== state.revision) return;
    const fresh = new Map(result.repositories.map(entry => [entry.id, entry]));
    // Only refresh metadata here. Registration changes are handled by connect().
    state.repositories = entries.map(entry => fresh.get(entry.id) || {...entry, status_error: "仓库已移除，请重新连接。", web_url: null});
    listUpdated = Date.now();
    updateRepositoryActions();
  } catch (error) {
    if (entries !== state.repositories || revision !== state.revision) return;
    const time = new Date(listUpdated).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"});
    alertLine("repository-notice", "刷新失败，显示 " + time + " 的状态。请重试。");
  } finally {
    refreshingRepos = false;
    refresh.setAttribute("aria-busy", "false");
  }
}

function updateRepositoryActions() {
  const entry = currentRepository();
  const trigger = $("repository-trigger");
  const remote = $("open-repository-web");
  const finder = $("reveal-repository");
  const {tone, status} = entry ? repositoryState(entry) : {tone: "unknown", status: ""};
  $("repository-label").textContent = entry?.label || "选择仓库";
  trigger.title = entry ? entry.label + " · " + entry.path + " · " + status : "选择仓库";
  trigger.dataset.state = tone;
  $("repository-status").hidden = !entry;
  $("repository-status").textContent = status;
  remote.disabled = !entry?.web_url?.startsWith("https://");
  remote.title = remote.disabled ? "没有可用的远程仓库地址" : "打开远程仓库 · " + entry.web_url;
  finder.disabled = !entry?.path || revealingRepos.has(entry.id);
  finder.title = entry ? "在 Finder 中显示 · " + entry.path : "在 Finder 中显示本地仓库";
  repositoryPicker.refresh();
}

function showBranchTarget(name, loading = false) {
  const trigger = $("branch-trigger");
  trigger.disabled = !state.view;
  if (trigger.disabled && $("branch-menu").matches(":popover-open")) $("branch-menu").hidePopover();
  trigger.setAttribute("aria-busy", String(loading));
  $("branch-label").textContent = name;
  trigger.title = name;
  branchPicker.refresh();
}

$("repository-refresh").addEventListener("click", () => void refreshRepositoryStatuses(true));
$("branch-list").addEventListener("click", event => {
  const row = event.target.closest(".branch-item");
  if (!row || state.loadPending) return;
  selectBranch(row.value);
  $("branch-trigger").focus({preventScroll: true});
});
$("open-repository-web").addEventListener("click", () => {
  const url = currentRepository()?.web_url;
  if (url?.startsWith("https://")) window.open(url, "_blank", "noopener,noreferrer");
});
$("reveal-repository").addEventListener("click", async () => {
  const entry = currentRepository();
  if (!entry || revealingRepos.has(entry.id)) return;
  revealingRepos.add(entry.id);
  updateRepositoryActions();
  try {
    await call("reveal_repository", {repo_id: entry.id}, true);
  } catch (error) {
    if (entry.id === state.repositoryId) alertLine("banner", message(error));
  } finally {
    revealingRepos.delete(entry.id);
    updateRepositoryActions();
  }
});
