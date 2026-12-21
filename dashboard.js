"use strict";

const server = "git-dashboard";
const $ = (id) => document.getElementById(id);
const fields = Array.from(document.querySelectorAll('[name="action"]'));
const jobPanel = $("job-panel");
const activity = $("activity-panel");
const activityToggle = $("activity-toggle");
const activeStatuses = new Set(["queued", "running", "approved"]);
const actionNames = { commit: "Commit", push: "Push", build: "Build", release: "Release", notes: "Release Notes", integrate: "分支整合" };
const labels = { approved: "待执行", expired: "确认已过期", queued: "排队", running: "运行中", completed: "完成", failed: "失败", pending: "等待", skipped: "已跳过" };
const savedActions = new Set(["commit", "build", "notes"]);
const disclosureHelp = new Map([
  ["none", "建议忽略所有识别出的 Agent 文件。"],
  ["minimal", "允许简短署名或工具说明，建议忽略 Agent 指令、配置和内部资料。"],
  ["documents", "允许普通说明和示例，建议忽略主要提示词及项目规划。"],
  ["most", "允许大部分内容，建议忽略关键提示、未公开的重要规划和私有记录。"],
]);
const disclosurePromptDefaults = new Map([
  ["none", "把所有主要用于 Agent 的说明、提示、规则、配置、记忆、工作记录和明显的 Agent 痕迹建议忽略。普通业务代码与无关文档保留。证据不足时倾向于忽略，并说明原因。"],
  ["minimal", "只保留轻量痕迹，例如简短署名或公开工具说明。面向 Agent 的指令、规则、配置、项目规划、工作记录和内部文档建议忽略。"],
  ["documents", "允许普通说明、公开示例和低敏感协作资料。主要提示词、面向 Agent 的指令、项目规划和内部工作记录建议忽略。"],
  ["most", "允许大部分 Agent 相关内容，但关键提示、未公开的重要规划、私有记忆、会话记录、凭据和敏感内部信息必须忽略。"],
]);
const defaultDisclosure = "documents";
const state = {
  mcp: null, dbRef: null, permissions: null, comments: null, sample: null, prefs: { repos: {} },
  repositories: [], view: null, selectedFiles: new Set(), prepared: null, ticket: null,
  selectedAuthors: new Set(), customAuthors: new Map(),
  jobId: null, watching: null, jobListRequest: 0, noteChannel: null, revision: 0, prefsGeneration: 0,
  loadPending: false, lastInspection: 0, planning: false, dispatching: false, sendingAgent: false, jobs: [],
  agentReview: null, importPreview: null, initPreview: null, importing: false,
};

function node(tag, value, cls) {
  const el = document.createElement(tag);
  if (value !== undefined) el.textContent = value;
  if (cls) el.className = cls;
  return el;
}

function message(error) {
  const details = error?.result?.structuredContent?.message
    || error?.result?.content?.find((x) => x.type === "text")?.text
    || error?.message || String(error);
  return String(details).slice(0, 2600);
}

function alertLine(id, value = "", repairContext) {
  const target = $(id);
  target.hidden = !value;
  target.classList.remove("repair-error");
  target.textContent = typeof value === "string" ? value : message(value);
  if (value && (repairContext || isMagpieRequestError(value))) appendRepairAction(target, value, repairContext);
}

function formatDate(timestamp) {
  return timestamp ? new Date(timestamp * 1000).toLocaleString("zh-CN", {
    month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit",
  }) : "";
}

function short(sha) {
  return sha ? sha.slice(0, 12) : "—";
}

function activeActions() {
  return fields.filter((field) => field.checked && !field.disabled).map((field) => field.value);
}

function chosen(action) {
  return activeActions().includes(action);
}

function usesLocalAutomation(actions, skipCommitTests = false) {
  return actions.length > 0 && ((skipCommitTests && actions.includes("commit"))
    || actions.every((action) => action === "commit" || action === "push"));
}

async function call(name, input = {}, fresh = false) {
  if (!state.mcp) throw Error("Magpie MCP 连接不可用。");
  const result = await state.mcp.callTool(server, name, input, fresh ? { cache: false } : undefined);
  if (!result) throw Error("Magpie MCP 未返回结果。");
  if (result.isError) throw Object.assign(Error(message({result})), {result});
  return result.payload;
}

async function loadPrefs() {
  if (!state.dbRef) return;
  try {
    const snapshot = await state.dbRef.get();
    if (snapshot.exists && snapshot.data()?.repos && typeof snapshot.data().repos === "object") {
      state.prefs = snapshot.data();
    }
  } catch (error) {
    alertLine("banner", "偏好读取失败。 " + message(error));
  }
}

function savePrefs() {
  const repo = state.view?.repository?.id;
  if (!repo || !state.dbRef) return;
  state.prefs = {
    repos: {
      ...state.prefs.repos,
      [repo]: {
        branch: $("branch").value,
        channel: $("channel").value,
        distribution: $("distribution").value,
        ignoreAgent: $("ignore-agent-files").checked,
        agentDisclosure: $("agent-disclosure").value,
        agentDisclosurePrompts: {
          ...(state.prefs.repos[repo]?.agentDisclosurePrompts || {}),
          [$("agent-disclosure").value]: $("agent-disclosure-prompt").value.trim(),
        },
        skipCommitTests: $("skip-commit-tests").checked,
        actions: activeActions().filter((action) => savedActions.has(action)),
      },
    },
    last: repo,
  };
  const generation = ++state.prefsGeneration;
  clearTimeout(savePrefs.timer);
  const payload = structuredClone(state.prefs);
  savePrefs.timer = setTimeout(async () => {
    try {
      await state.dbRef.set(payload);
    } catch (error) {
      if (generation === state.prefsGeneration) alertLine("banner", "偏好保存失败。 " + message(error));
    }
  }, 180);
}

function options(select, values, chosen) {
  select.replaceChildren();
  for (const entry of values) {
    const option = node("option", entry.label);
    option.value = entry.id;
    option.selected = chosen === entry.id;
    select.append(option);
  }
}

function repositoryState(entry) {
  if (entry.status_error) return {state: "error", label: "无法读取"};
  if (entry.changes === null || entry.changes === undefined) return {state: "unknown", label: "状态未知"};
  if (entry.changes) return {state: "changed", label: entry.changes + " 项改动"};
  return {state: "clean", label: "工作树干净"};
}

function paintRepositoryOptions(query = "") {
  const area = $("repository-options");
  const current = $("repository").value;
  const normalized = query.trim().toLowerCase();
  const matches = state.repositories.filter((entry) => [entry.label, entry.path].some((value) =>
    String(value || "").toLowerCase().includes(normalized)));
  area.replaceChildren();
  if (!matches.length) {
    area.append(node("p", "没有匹配的仓库", "repository-menu-empty"));
    return;
  }
  for (const entry of matches) {
    const button = node("button", undefined, "repository-option");
    const status = repositoryState(entry);
    button.type = "button";
    button.dataset.repoId = entry.id;
    button.dataset.state = status.state;
    button.setAttribute("role", "option");
    button.setAttribute("aria-selected", String(entry.id === current));
    button.append(node("strong", entry.label), node("small", entry.path || "本机仓库"), node("span", status.label, "repo-status"));
    button.addEventListener("click", () => selectRepository(entry.id));
    area.append(button);
  }
}

function updateRepositoryTrigger() {
  const entry = state.repositories.find((item) => item.id === $("repository").value);
  if (!entry) {
    $("repository-label").textContent = "选择仓库";
    return;
  }
  const status = repositoryState(entry);
  $("repository-label").textContent = entry.label;
  $("repository-label").title = [entry.label, status.label].join(" · ");
  $("repository-trigger").dataset.state = status.state;
  $("repository-trigger").setAttribute("aria-label", `仓库 ${entry.label}，${status.label}`);
}

function updateRepositoryActions() {
  const entry = state.repositories.find((item) => item.id === $("repository").value);
  const remote = $("open-repository-web");
  const finder = $("reveal-repository");
  remote.hidden = !entry;
  remote.disabled = !entry?.web_url;
  remote.title = entry?.web_url ? "打开远程仓库" : "没有可识别的 GitHub 远程地址";
  finder.hidden = !entry;
  finder.disabled = !entry?.path;
  updateRepositoryTrigger();
  if (entry) paintRepositoryOptions($("repository-search").value);
}

function selectRepository(id) {
  const select = $("repository");
  if (!state.repositories.some((entry) => entry.id === id)) return;
  if (select.value === id) {
    toggleRepositoryMenu(false);
    return;
  }
  select.value = id;
  toggleRepositoryMenu(false);
  updateRepositoryActions();
  void loadRepo(id, state.prefs.repos[id]?.branch || "", true);
}

function toggleRepositoryMenu(open) {
  const menu = $("repository-menu");
  menu.hidden = !open;
  $("repository-trigger").setAttribute("aria-expanded", String(open));
  if (open) {
    $("repository-search").value = "";
    paintRepositoryOptions();
    requestAnimationFrame(() => $("repository-search").focus());
  }
}

function onConnection(copy, label, empty = false) {
  $("workspace").hidden = true;
  $("connection").hidden = false;
  $("connection-title").textContent = empty ? "还没有本机仓库" : "连接本机 Git";
  $("connection-copy").textContent = copy;
  $("first-repo").hidden = !empty;
  $("connect").textContent = label || "连接";
  $("connect").hidden = !label;
}

async function connect(promptForPermission = false, selectRepo = null) {
  if (!state.mcp || !state.permissions) {
    onConnection("请在 Magpie 的私有 Artifact 视图中打开页面。");
    return;
  }
  $("connect").disabled = true;
  try {
    let permission = await state.permissions.state("mcp:" + server);
    if (permission === "prompt" && !promptForPermission) {
      onConnection("允许本机 MCP 读取已登记仓库的 Git 状态。", "连接");
      return;
    }
    if (permission === "prompt") {
      await state.permissions.request(["mcp:" + server]);
      permission = await state.permissions.state("mcp:" + server);
    }
    if (permission === "denied") {
      onConnection("Git MCP 权限已关闭。可在 Magpie 的权限面板查看当前授权。", "查看权限");
      return;
    }
    const result = await call("list_repositories", {}, true);
    setPickerLanguage(result.system_language);
    state.repositories = result.repositories;
    if (!state.repositories.length) {
      onConnection("添加仓库后，即可查看分支、工作树和执行记录。", null, true);
      return;
    }
    $("workspace").hidden = false;
    $("connection").hidden = true;
    $("refresh").disabled = false;
    const preferred = selectRepo || state.view?.repository.id || state.prefs.last || "whiskymac";
    options($("repository"), state.repositories.map((r) => ({ id: r.id, label: r.label })), preferred);
    updateRepositoryActions();
    const id = $("repository").value;
    await loadRepo(id, state.prefs.repos[id]?.branch || "", true);
  } catch (error) {
    const detail = message(error);
    const hubDisabled = /MCP hub is off/i.test(detail);
    onConnection(hubDisabled ? "Magpie 的 MCP Hub 已关闭。可在 Magpie → Library → MCP 打开后重新连接。"
      : "本机服务连接失败。 " + detail, "重新连接");
  } finally {
    $("connect").disabled = false;
  }
}

async function loadRepo(id, branch, switchRepo = false) {
  if (!id) return;
  const request = ++state.revision;
  const before = state.view;
  state.loadPending = true;
  $("refresh").disabled = true;
  alertLine("banner");
  if (switchRepo) {
    alertLine("init-success");
    alertLine("special-git-sent");
    alertLine("remote-config-success");
    state.view = null;
    resetJobView();
    renderRepo({ loading: true });
  } else {
    if (branch !== before?.selected.name) renderIndicators(null, "检查中…");
    updateFields();
  }
  let loaded = null;
  let changed = false;
  try {
    const view = await call("inspect_repository", { repo_id: id, branch, remote: false, background_sync: true }, true);
    if (request !== state.revision) return;
    changed = switchRepo || !before || before.selected.name !== view.selected.name;
    state.view = view;
    if (switchRepo) {
      const preferences = state.prefs.repos[id] ?? {};
      $("channel").value = preferences.channel || (view.selected.name === "Beta" ? "beta" : "stable");
      $("distribution").value = preferences.distribution || "local";
      $("ignore-agent-files").checked = preferences.ignoreAgent === true;
      $("agent-disclosure").value = disclosureHelp.has(preferences.agentDisclosure) ? preferences.agentDisclosure : defaultDisclosure;
      disclosurePromptLevel = $("agent-disclosure").value;
      $("agent-disclosure-prompt").value = preferences.agentDisclosurePrompts?.[disclosurePromptLevel] || "";
      $("skip-commit-tests").checked = preferences.skipCommitTests === true;
      for (const field of fields) {
        field.checked = savedActions.has(field.value) && Array.isArray(preferences.actions) && preferences.actions.includes(field.value);
      }
    }
    if (changed) {
      state.selectedFiles.clear();
      $("file-filter").value = "";
      $("files").scrollTop = 0;
      state.selectedAuthors.clear();
      $("message").value = "";
      $("commit-description").value = "";
      $("author-url").value = "";
      alertLine("author-error");
      state.noteChannel = null;
      $("notes").value = "";
      $("notes-source").textContent = "";
      $("desired-version").value = "";
      $("release-mode").value = "draft";
      if (!switchRepo && ["main", "Beta"].includes(view.selected.name)) {
        $("channel").value = view.selected.name === "Beta" ? "beta" : "stable";
      }
      setSuggestions();
    }
    renderRepo();
    loaded = view;
    savePrefs();
  } catch (error) {
    if (request !== state.revision) return;
    if (switchRepo) {
      state.view = null;
      resetJobView();
      renderRepo();
    } else if (before) {
      $("branch").value = before.selected.name;
      if (branch === before.selected.name) renderIndicators(null, "读取失败");
      else renderIndicators(before);
    }
    alertLine("banner", message(error), { stage: "读取仓库状态", repository: state.repositories.find((item) => item.id === id) || null, branch });
  } finally {
    if (request === state.revision) {
      state.loadPending = false;
      state.lastInspection = Date.now();
      $("refresh").disabled = false;
      updateFields();
    }
  }
  if (!loaded || request !== state.revision) return;
  if (loaded.sync_id) void watchRepositorySync(loaded, request);
  if (switchRepo) {
    void loadJobs().then(() => {
      if (request !== state.revision) return;
      const current = state.jobs.find((job) => activeStatuses.has(job.status));
      if (current) void selectJob(current.job_id);
    });
  }
  if (changed && chosen("notes")) void loadNotes(false);
}

async function watchRepositorySync(view, revision) {
  const current = () => revision === state.revision && view === state.view;
  const deadline = Date.now() + 24000;
  let result;
  try {
    do {
      await new Promise((resolve) => setTimeout(resolve, 700));
      if (!current()) return;
      ({ sync: result } = await call("repository_sync", { sync_id: view.sync_id }, true));
    } while (!result && current() && Date.now() < deadline);
    if (!result) throw Error("远程检查尚未完成，请刷新状态重试。");
  } catch (error) {
    result = { ...view.sync, status: "unknown", error: message(error) };
  }
  if (!current()) return;
  view.sync = result;
  renderIndicators(view);
  updateFields();
}

// Pick up work done in another app without polling inactive repositories.
function refreshOnReturn() {
  if (document.hidden || $("workspace").hidden || !state.view || state.loadPending || state.planning
      || state.dispatching || state.importing || document.querySelector("dialog[open]") || !$("banner").hidden
      || Date.now() - state.lastInspection < 10000) return;
  void loadRepo(state.view.repository.id, state.view.selected.name);
}

function setSuggestions() {
  const packs = state.view?.packages || {};
  if (packs.suggestions) $("desired-version").value = packs.suggestions[$("channel").value] || "";
  $("build-number").value = (packs.latest_build || 0) + 1;
}

function indicator(id, label, icon = "") {
  const el = $(id);
  el.dataset.icon = icon;
  el.textContent = label;
  if (!icon) return;
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.classList.add("icon");
  svg.setAttribute("aria-hidden", "true");
  const use = document.createElementNS(svg.namespaceURI, "use");
  use.setAttribute("href", "#icon-" + icon);
  svg.append(use);
  el.prepend(svg);
}

function countBadge(id, count, unit) {
  const badge = $(id);
  badge.hidden = !count;
  badge.textContent = count ? String(count) : "";
  badge.title = count ? count + " " + unit : "";
  badge.setAttribute("aria-label", badge.title);
}

function renderIndicators(view, placeholder = "—") {
  const { selected, changes, remote, sync } = view || {};
  const count = selected?.path ? changes.length : 0;
  const known = sync?.status === "known" && !sync.error
    && [sync.ahead, sync.behind].every(n => Number.isInteger(n) && n >= 0);
  countBadge("change-count", count, "个文件有改动");
  countBadge("push-count", known ? sync.ahead : 0, "个提交未推送");
  $("sync-detail").title = "";
  if (!view) {
    indicator("worktree", placeholder);
    indicator("sync", placeholder);
    $("change-summary").textContent = $("sync-detail").textContent = "—";
    $("commit-hint").textContent = "提交选定文件";
    $("push-hint").textContent = "快进推送分支";
    return;
  }

  if (!selected.path) {
    indicator("worktree", "未检出");
    $("change-summary").textContent = "此分支没有工作树";
    $("commit-hint").textContent = "检出分支后才能提交";
  } else if (!count) {
    indicator("worktree", "无本地改动", "check");
    $("change-summary").textContent = "工作树干净";
    $("commit-hint").textContent = "没有待提交的文件";
  } else {
    indicator("worktree", count + " 个文件有改动", "changed");
    const staged = changes.filter(c => !["?", " "].includes(c.status[0])).length;
    const unstaged = changes.filter(c => !["?", " "].includes(c.status[1])).length;
    const untracked = changes.filter(c => c.status === "??").length;
    const summary = $("change-summary");
    summary.replaceChildren();
    for (const [label, total] of [["已暂存", staged], ["未暂存", unstaged], ["未跟踪", untracked]]) {
      if (total) summary.append(node("span", label + " " + total));
    }
    $("commit-hint").textContent = "提交选定文件";
  }

  const target = remote ? remote.name + "/" + (remote.ref?.replace(/^refs\/heads\//, "") || selected.name) : "";
  const checking = sync.status === "checking";
  const lastRead = formatDate(sync.last_success || (!checking && !sync.error && sync.checked_at));
  const detail = $("sync-detail");
  detail.title = [target, lastRead, sync.error || sync.sha].filter(Boolean).join(" · ");
  detail.textContent = [remote?.name, lastRead].filter(Boolean).join(" · ");
  if (checking) {
    indicator("sync", "正在检查远程…");
    if (lastRead) detail.textContent = [remote?.name, "上次读取 " + lastRead].filter(Boolean).join(" · ");
    $("push-hint").textContent = "推送前会重新检查远程";
  } else if (!selected.sha) {
    indicator("sync", "尚无本地提交");
    if (!remote) detail.textContent = "尚未配置推送目标";
    else if (sync.sha) detail.textContent = "远程已有同名分支";
    else if (sync.error) detail.textContent = "已配置远程，状态未知";
    $("push-hint").textContent = !remote ? "配置远程后可推送"
      : sync.sha ? "远程已有提交，请先同步" : sync.error ? "推送前会重新检查远程" : "可与初始 Commit 一起推送";
  } else if (known) {
    const { ahead, behind } = sync;
    if (ahead) {
      indicator("sync", ahead + " 个提交未推送", "up");
      if (behind) detail.textContent = "同时落后远程 " + behind + " 个提交";
    } else if (behind) {
      indicator("sync", "落后 " + behind + " 个提交", "down");
    } else {
      indicator("sync", "已同步", "check");
    }
    $("push-hint").textContent = behind ? "需先整合远程提交" : ahead ? "快进推送到 " + target : "没有未推送的提交";
  } else if (sync.status === "unpublished" && !sync.error) {
    indicator("sync", "分支未发布", "up");
    $("push-hint").textContent = "首次推送到 " + target;
  } else {
    indicator("sync", "同步状态未知");
    detail.textContent = !remote ? "无法确定远程目标" : sync.sha ? "缺少远程提交历史"
      : lastRead ? "上次读取 " + lastRead : "无法读取远程";
    $("push-hint").textContent = "无法确定未推送的提交数";
  }
}

function renderRepo({ loading = false } = {}) {
  const view = state.view;
  const placeholder = loading ? "加载中…" : "—";
  renderIndicators(view, placeholder);
  $("branch").disabled = !view;
  $("branch").setAttribute("aria-busy", String(loading));
  if (!view) {
    $("root-path").textContent = "本机仓库";
    $("root-path").removeAttribute("title");
    $("branch").replaceChildren(new Option(loading ? placeholder : "分支不可用", ""));
    $("branch-list").replaceChildren();
    $("version-source").removeAttribute("title");
    $("release-availability").textContent = "保存 GitHub 草稿或公开发布";
    for (const field of fields) {
      field.disabled = true;
      field.checked = false;
    }
    for (const id of ["head", "version"]) $(id).textContent = placeholder;
    for (const id of ["checkout", "version-source"]) $(id).textContent = "—";
    updateFields();
    return;
  }
  const branch = view.selected;
  $("root-path").textContent = branch.path || view.repository.path;
  $("root-path").title = $("root-path").textContent;
  options($("branch"), view.branches.map((b) => ({ id: b.name, label: b.name })), branch.name);
  paintBranches(view);
  $("head").textContent = branch.sha ? short(branch.sha) : "尚无提交";
  $("checkout").textContent = !branch.sha ? "选择文件后即可首次提交"
    : branch.path ? "工作树已检出" : "分支未检出 · 仓库当前 " + (view.current_branch || "游离 HEAD");
  $("version").textContent = view.version || "未知";
  $("version-source").textContent = view.version_source || "未找到版本来源";
  if (view.packages.stable || view.packages.beta) {
    $("version-source").title = ["正式包 " + (view.packages.stable?.version || "—"), "Beta 包 " + (view.packages.beta?.version || "—")].join(" · ");
  } else $("version-source").title = "";
  $("release-availability").textContent = view.release_reason || "保存 GitHub 草稿或公开发布";
  for (const field of fields) {
    field.disabled = field.value === "commit" ? !branch.path || !view.changes.length
      : field.value === "build" ? !view.can_build
        : field.value === "release" ? !view.can_release
          : field.value === "notes" ? !branch.sha : false;
    if (field.disabled) field.checked = false;
  }
  paintFiles();
  paintAuthors();
  updateFields();
}

function paintBranches(view) {
  const list = $("branch-list");
  list.replaceChildren();
  if (view.branches.length < 2) return;
  const fragment = document.createDocumentFragment();
  for (const branch of view.branches) {
    const row = $("branch-item").content.firstElementChild.cloneNode(true);
    row.value = branch.name;
    row.setAttribute("aria-pressed", String(view.selected.name === branch.name));
    row.querySelector(".branch-name").textContent = branch.name;
    row.querySelector(".branch-state").textContent = branch.name === view.current_branch
      ? "当前工作分支" : branch.path ? "已检出" : "未检出";
    const upstream = [branch.remote, branch.ref?.replace(/^refs\/heads\//, "")].filter(Boolean).join("/");
    row.querySelector(".branch-detail").textContent = [branch.sha ? short(branch.sha) : "尚无提交", upstream].filter(Boolean).join(" · ");
    fragment.append(row);
  }
  list.append(fragment);
}

function fileStatus(code, area) {
  const names = { M: "modified", A: "added", D: "deleted", T: "typeChanged", U: "conflict", "?": "untracked" };
  const status = node("span", names[code] ? pickerText(names[code]) : code.trim() || "—", "file-status");
  status.dataset.code = code;
  status.setAttribute("aria-label", area + " " + status.textContent);
  return status;
}

function paintFiles() {
  const area = $("files");
  const current = state.view?.changes || [];
  $("file-browser").hidden = !current.length;
  $("worktree-empty").hidden = Boolean(current.length);
  if (!current.length) {
    const branch = state.view.selected;
    $("worktree-empty").querySelector("svg").toggleAttribute("hidden", !branch.path);
    $("worktree-empty-title").textContent = branch.path ? pickerText("clean") : pickerText("unchecked");
    $("worktree-empty-hint").textContent = branch.path ? pickerText("noChanges", branch.name) : pickerText("inspectBranch");
  }
  const names = new Set(selectableFiles().map((item) => item.path));
  state.selectedFiles = new Set([...state.selectedFiles].filter((name) => names.has(name)));
  area.replaceChildren();
  const fragment = document.createDocumentFragment();
  for (const item of current) {
    const row = node("label", undefined, "file");
    const cb = node("input");
    cb.type = "checkbox";
    cb.value = item.path;
    cb.disabled = !names.has(item.path);
    cb.checked = state.selectedFiles.has(item.path);
    cb.addEventListener("change", () => {
      if (cb.checked) state.selectedFiles.add(item.path);
      else state.selectedFiles.delete(item.path);
      updateFields();
    });
    const path = node("span", item.path, "file-path");
    if (cb.disabled) path.append(node("small", pickerText("protected"), "file-protection"));
    const [index, worktree] = item.status === "??" ? " ?" : item.status;
    row.title = item.status + "  " + item.path;
    row.append(cb, path, fileStatus(index, pickerText("index")), fileStatus(worktree, pickerText("worktree")));
    fragment.append(row);
  }
  area.append(fragment);
  filterFiles();
}

function fileQuery() {
  return $("file-filter").value.trim().toLowerCase();
}

function filterFiles() {
  const query = fileQuery();
  let matches = 0;
  for (const checkbox of $("files").querySelectorAll("input")) {
    const match = checkbox.value.toLowerCase().includes(query);
    checkbox.parentElement.hidden = !match;
    if (match) matches++;
  }
  $("file-matches").textContent = query ? pickerText("matchCount", matches) : "";
  $("no-file-match").hidden = matches > 0;
  updateFileSelectionControls();
}

function selectableFiles() {
  return (state.view?.changes || []).filter((item) => item.commit_allowed === true);
}

function matchingFiles(files, query) {
  return query ? files.filter(item => item.path.toLowerCase().includes(query)) : files;
}

function updateFileSelectionControls() {
  const files = selectableFiles();
  const query = fileQuery();
  const visible = matchingFiles(files, query);
  const selected = state.selectedFiles.size;
  const inView = query ? visible.filter(item => state.selectedFiles.has(item.path)).length : selected;
  const all = visible.length > 0 && visible.length === inView;
  const button = $("select-all-files");
  button.disabled = !visible.length || state.loadPending;
  button.textContent = pickerText(query ? (all ? "deselectMatches" : "selectMatches") : (all ? "deselectAll" : "selectAll"));
  $("file-selection-summary").textContent = pickerText("selected", selected, files.length);
  $("show-all-files").hidden = !chosen("commit") || selected <= inView;
  $("show-all-files").textContent = pickerText("hiddenSelected", selected - inView);
}

function paintAuthors() {
  const options = [...(state.view?.coauthor_presets || []), ...state.customAuthors.values()];
  $("author-options").replaceChildren();
  for (const author of options) {
    const label = node("label", undefined, "author");
    const checkbox = node("input");
    checkbox.type = "checkbox";
    checkbox.checked = state.selectedAuthors.has(author.ref);
    checkbox.addEventListener("change", () => {
      if (checkbox.checked) state.selectedAuthors.add(author.ref);
      else state.selectedAuthors.delete(author.ref);
    });
    label.append(checkbox, node("span", author.login ? `${author.name} (@${author.login})` : author.name));
    $("author-options").append(label);
  }
}

async function addAuthor() {
  const input = $("author-url");
  const value = input.value.trim();
  if (!value || !input.reportValidity()) return;
  const view = state.view;
  $("add-author").disabled = true;
  alertLine("author-error");
  try {
    const author = await call("resolve_coauthor", { value });
    if (view !== state.view) return;
    if (!(view.coauthor_presets || []).some((item) => item.ref === author.ref)) state.customAuthors.set(author.ref, author);
    state.selectedAuthors.add(author.ref);
    if (input.value.trim() === value) input.value = "";
    paintAuthors();
    input.focus();
  } catch (error) {
    if (view === state.view) alertLine("author-error", message(error));
  } finally {
    $("add-author").disabled = false;
  }
}

async function openRepositoryWeb() {
  const entry = state.repositories.find((item) => item.id === $("repository").value);
  if (!entry?.web_url) return;
  window.open(entry.web_url, "_blank", "noopener,noreferrer");
}

async function revealRepository() {
  const entry = state.repositories.find((item) => item.id === $("repository").value);
  if (!entry) return;
  const button = $("reveal-repository");
  button.disabled = true;
  try {
    await call("reveal_repository", {repo_id: entry.id}, true);
  } catch (error) {
    alertLine("banner", message(error));
  } finally {
    button.disabled = !entry.path;
  }
}

function updateFields() {
  if (state.view && !state.view.selected.sha) {
    const push = fields.find((field) => field.value === "push");
    push.disabled = !chosen("commit") || !state.view.remote || Boolean(state.view.sync.sha);
    if (push.disabled) push.checked = false;
  }
  const actions = activeActions();
  $("workspace").setAttribute("aria-busy", String(state.loadPending));
  $("operations").disabled = !state.view || state.loadPending;
  $("refresh-job").disabled = !state.view || state.loadPending;
  activityToggle.disabled = !state.view || state.view.repository.id !== $("repository").value;
  $("open-integration").disabled = !state.view?.selected.sha || state.loadPending;
  $("open-special-git").disabled = !state.view || state.loadPending;
  updateCommitPromptSummary();
  $("open-remote-config").hidden = !state.view || Boolean(state.view.remote);
  $("open-remote-config").disabled = state.loadPending;
  $("selected-count").textContent = "已选 " + actions.length + " 项";
  const committing = chosen("commit");
  $("commit-fields").hidden = !committing;
  $("skip-commit-tests").disabled = state.loadPending || state.planning;
  $("agent-ignore-option").hidden = !actions.some((action) => ["commit", "push", "release"].includes(action));
  const agentReviewEnabled = $("ignore-agent-files").checked;
  $("agent-disclosure-field").hidden = !agentReviewEnabled;
  $("agent-disclosure-prompt-field").hidden = !agentReviewEnabled;
  $("ignore-agent-files").disabled = $("agent-disclosure").disabled = state.loadPending || state.planning;
  $("agent-disclosure-hint").textContent = agentReviewEnabled
    ? disclosureHelp.get($("agent-disclosure").value) + " 预览时由 Codex 读取候选文本。"
    : "允许 Agent 文件，跳过 AI 复核。";
  const promptLevel = $("agent-disclosure").value;
  $("agent-disclosure-prompt").placeholder = disclosurePromptDefaults.get(promptLevel);
  $("agent-disclosure-prompt-hint").textContent = $("agent-disclosure-prompt").value.trim()
    ? "已追加自定义提示词。留空即可恢复默认规则。"
    : "留空使用默认提示词。自定义内容会追加到这个档位的规则后面。";
  $("agent-disclosure-prompt").disabled = state.loadPending || state.planning;
  $("version-fields").hidden = !["build", "release", "notes"].some(chosen);
  $("files-details").hidden = !state.view || (!committing && !$("version-fields").hidden);
  $("branch-overview").hidden = $("files-details").hidden || committing || !(state.view?.branches.length > 1);
  $("branch-overview").inert = $("files-details").inert = state.loadPending;
  $("files-title").textContent = committing ? pickerText("chooseCommit") : pickerText("changes");
  $("choose-files").hidden = committing || !state.view?.changes.length;
  $("file-actions").hidden = $("file-warning").hidden = !committing;
  $("files").disabled = !committing || state.loadPending;
  updateFileSelectionControls();
  $("release-mode-field").hidden = !chosen("release");
  $("build-fields").hidden = !chosen("build");
  $("distribution-label").hidden = chosen("release");
  $("release-distribution").hidden = !chosen("release");
  $("channel-note").hidden = state.view?.repository.profile !== "whiskymac" || (!chosen("build") && !chosen("release"));
  $("channel-note").textContent = "正式版使用 main，预发布使用 Beta。";
  $("notes-fields").hidden = !chosen("notes") && !chosen("release");
  $("generate-notes").hidden = $("notes-fields").hidden;
  const needsFiles = chosen("commit") && !state.selectedFiles.size;
  const needsReleaseVersion = chosen("release") && !$("desired-version").value.trim();
  $("preview-hint").textContent = !state.view || state.loadPending ? ""
    : !actions.length ? "请至少选择一项操作"
      : needsFiles ? pickerText("chooseCommit") : needsReleaseVersion ? "请填写要保存或发布的版本号" : "";
  $("preview").disabled = !state.view || state.loadPending || !actions.length || state.planning || needsFiles || needsReleaseVersion;
}

async function loadNotes(explicit) {
  const view = state.view;
  if (!view || (!chosen("notes") && !chosen("release")) || (!explicit && (state.noteChannel || $("notes").value))) return;
  const target = view.repository.id + ":" + view.selected.name;
  $("generate-notes").disabled = true;
  try {
    const draft = await call("preview_notes", {
      repo_id: view.repository.id, branch: view.selected.name, version: $("desired-version").value.trim(),
    }, true);
    const loaded = state.view;
    if (loaded && loaded.repository.id + ":" + loaded.selected.name === target) {
      $("notes").value = draft.text;
      $("notes-source").textContent = draft.source;
      state.noteChannel = target;
    }
  } catch (error) {
    alertLine("banner", message(error), { stage: "读取发布说明", branch: view.selected.name, repository: view.repository, actions: ["notes"] });
  } finally {
    $("generate-notes").disabled = false;
  }
}

function planPart(label, description, list) {
  const section = node("section");
  section.append(node("h3", label));
  if (description) section.append(node("p", description));
  if (list?.length) section.append(node("pre", list.join("\n"), "output"));
  $("plan-body").append(section);
}

function planSummaryItem(label, value, tone = "") {
  const item = node("div", undefined, "plan-summary-item");
  if (tone) item.dataset.tone = tone;
  item.append(node("dt", label), node("dd", value || "—"));
  return item;
}

function planActionChip(action) {
  const chip = node("span", actionNames[action] || action, "plan-action-chip");
  chip.dataset.action = action;
  return chip;
}

function renderPlanOverview(plan) {
  const branch = plan.branch || {};
  const actions = plan.actions || [];
  const actionText = actions.map((action) => actionNames[action] || action).join("、");
  const target = [plan.repository, branch.name].filter(Boolean).join(" / ");
  const base = branch.sha ? "基于 " + short(branch.sha) : "尚无提交 · 首次提交";
  const local = usesLocalAutomation(actions, plan.commit?.skip_tests);

  $("plan-overview-title").textContent = target || "操作计划";
  $("plan-overview-subtitle").textContent = [base, branch.path ? "已检出工作树" : "分支未检出"].join(" · ");
  $("plan-overview-mode").textContent = local ? "本机执行" : "确认后执行";
  $("plan-overview-mode").dataset.tone = local ? "local" : "remote";
  $("plan-action-chips").replaceChildren(...actions.map(planActionChip));

  const summary = [];
  if (plan.commit) {
    const count = plan.commit.snapshot?.files?.length || 0;
    summary.push(planSummaryItem("Commit", [plan.commit.message, count ? count + " 个文件" : "文件待确认"].filter(Boolean).join(" · ")));
  }
  if (plan.push) {
    const push = plan.push;
    const remote = [push.name, push.ref?.replace(/^refs\/heads\//, "")].filter(Boolean).join(" / ");
    const count = Number.isFinite(push.commit_count) ? push.commit_count + " 个提交" : "提交范围待确认";
    summary.push(planSummaryItem("Push", [remote, count].filter(Boolean).join(" · "), "attention"));
  }
  if (plan.integration) {
    const merge = plan.integration;
    const source = [merge.source?.remote, merge.source?.branch].filter(Boolean).join("/") || "来源分支";
    summary.push(planSummaryItem("分支整合", `${source} → ${merge.result_branch || branch.name}`, merge.files?.length ? "attention" : ""));
  }
  if (plan.build) {
    const build = plan.build;
    summary.push(planSummaryItem("Build", [build.version, "#" + build.number].filter(Boolean).join(" · ")));
  }
  if (plan.release) {
    const release = plan.release;
    const mode = release.mode === "draft" ? "GitHub 草稿" : "公开发布";
    summary.push(planSummaryItem("Release", [release.tag, mode].filter(Boolean).join(" · "), release.mode === "publish" ? "danger" : "attention"));
  }
  if (actions.includes("notes")) summary.push(planSummaryItem("Release Notes", plan.notes ? "生成本地发布说明" : "发布说明为空"));
  $("plan-summary-grid").replaceChildren(...summary);

  const note = $("plan-overview-note");
  const confirmations = actions.filter((action) => ["push", "release"].includes(action));
  const notes = [];
  if (confirmations.length) notes.push("需要确认 " + confirmations.map((action) => actionNames[action]).join("、"));
  if (plan.commit?.skip_tests) notes.push("已选择跳过本机测试");
  if (plan.agent_ignore) notes.push("包含 Agent 文件复核结果");
  note.hidden = !notes.length;
  note.textContent = notes.join(" · ");
}

function review(result, copy) {
  state.prepared = result;
  const plan = result.plan;
  $("plan-body").replaceChildren();
  $("confirmations").replaceChildren();
  alertLine("review-error");
  renderPlanOverview(plan);
  $("plan-details").open = false;
  planPart(plan.repository + " · " + plan.branch.name, plan.branch.sha ? "基于 " + plan.branch.sha : "初始提交",
    plan.branch.path ? [plan.branch.path] : []);
  if (plan.agent_ignore) {
    const ignored = plan.agent_ignore;
    const model = ignored.model ? ignored.model + " · " + ignored.effort : "无需调用模型";
    planPart("Agent 文件复核", [agentDisclosureLabel(ignored.disclosure), model].filter(Boolean).join(" · "),
      ignored.paths.length ? ignored.paths : ["没有选中要忽略的文件"]);
    if (ignored.content !== null) planPart(".gitignore 新增规则",
      ignored.commit_rules ? "将随本次 Commit 提交，规则中包含被忽略的路径名称。" : "将写入本地工作树。", ignored.rules);
    if (state.agentReview && copy?.ignore_review === state.agentReview.result.review_id) {
      const edit = node("button", "返回调整忽略项", "button quiet");
      edit.type = "button";
      edit.addEventListener("click", () => {
        $("plan-dialog").close();
        $("agent-review-dialog").showModal();
      });
      $("plan-body").append(edit);
    }
  }
  for (const action of plan.actions) {
    if (action === "integrate") {
      const merge = plan.integration;
      const source = [merge.source.remote, merge.source.branch].filter(Boolean).join("/");
      planPart("分支整合", `${source} · ${merge.source.sha}`, [
        (merge.destination === "review" ? "新建本地审阅分支 " : "应用到本地目标分支 ") + merge.result_branch,
        `${merge.files.length} 个文件有变更 · 已解决 ${merge.resolved.length} 个冲突`,
        ...(merge.requirements ? ["处理要求  " + merge.requirements] : []),
      ]);
      if (merge.files.length) planPart("变更文件", "", merge.files);
      planPart("结果差异", merge.diff_truncated ? "差异较长，下方为前 21,000 字符。" : "", [merge.diff_excerpt || "没有内容差异。"]);
      if (merge.warnings) planPart("Git 检查提示", "", [merge.warnings]);
      if (integrationUI.draft?.draft_id === merge.draft_id) {
        const edit = node("button", "返回编辑整合结果", "button quiet");
        edit.type = "button";
        edit.addEventListener("click", () => {
          $("plan-dialog").close();
          $("integration-dialog").showModal();
        });
        $("plan-body").append(edit);
      }
    } else if (action === "commit") {
      const guidance = copy?.commitPrompt;
      const details = [copy?.commitModel && "文案模型 · " + copy.commitModel,
        guidance?.custom && "自定义写法", guidance?.path && "项目规范 " + guidance.path].filter(Boolean);
      planPart("Commit", details.join(" · "), [plan.commit.message,
        ...(plan.commit.skip_tests ? ["本机直接提交 · 跳过额外的本地测试"] : [])]);
      if (copy) {
        const edit = node("button", "编辑提交文案", "button quiet");
        edit.type = "button";
        edit.addEventListener("click", () => {
          $("message").value = copy.message;
          $("commit-description").value = copy.description;
          $("plan-dialog").close();
          $("message").focus();
        });
        $("plan-body").lastElementChild.append(edit);
      }
      const files = plan.commit.snapshot?.files.map((f) => f[1] + " " + f[0]) || [];
      if (plan.agent_ignore?.commit_rules && !plan.commit.snapshot?.files.some((file) => file[0] === ".gitignore")) files.push(".gitignore");
      planPart("提交文件", "", files);
    } else if (action === "notes") {
      planPart("Release Notes", plan.notes_source, [plan.notes || "空草稿"]);
    } else if (action === "build") {
      const build = plan.build;
      planPart("Build " + build.version + " · " + build.number, build.directory + " · ad-hoc 签名",
        [...build.assets, ...build.changes.map((item) => item.status + " " + item.path)]);
    } else if (action === "push") {
      const push = plan.push;
      planPart("Push", push.name + " / " + push.ref + " · 基于远程 " + short(push.before),
        [...(plan.commit ? ["包含本计划的 Commit"] : []), ...push.commits,
          ...(push.commit_count > push.commits.length ? ["另有 " + (push.commit_count - push.commits.length) + " 个提交 · 见完整 SHA 范围"] : []),
          ...(push.ci || []).map((ci) => "Push 后 GitHub Actions  " + ci)]);
    } else if (action === "release") {
      const release = plan.release;
      const isDraft = release.mode === "draft";
      const assetList = release.bundle?.assets.map((item) => item.name + " · SHA-256 " + item.sha256) || plan.build?.assets || [];
      const signing = release.bundle?.signing || plan.build?.signing;
      planPart((isDraft ? "保存 GitHub 草稿 " : "公开发布 ") + release.tag,
        (release.prerelease ? "预发布" : "正式版") + " · " + release.slug,
        [(plan.commit ? "使用本次提交的 SHA" : "目标提交  " + release.sha),
          release.draft ? "沿用现有 GitHub 草稿" : "新建 GitHub 草稿",
          release.tag_sha ? "使用已有远程标签" : isDraft ? "标签将在公开发布时创建" : "发布时由 GitHub 创建标签",
          ...(signing ? ["签名  " + signing] : []), ...assetList,
          ...(!assetList.length && release.draft?.assets?.length ? release.draft.assets.map((asset) => "保留附件  " + asset[1]) : []),
          ...(release.workflows || []).map((workflow) => "发布后 GitHub Actions · " + workflow)]);
      if (!plan.actions.includes("notes")) planPart("发布正文", "", [plan.notes || "正文为空"]);
    }
  }
  for (const kind of ["push", "release"]) {
    if (!plan.actions.includes(kind)) continue;
    const label = node("label");
    const checkbox = node("input");
    checkbox.type = "checkbox";
    checkbox.dataset.confirm = kind;
    checkbox.addEventListener("change", setApprove);
    label.append(checkbox, node("span", kind === "push" ? "确认推送到所列远程分支"
      : plan.release.mode === "draft" ? "确认将该版本保存为 GitHub 草稿" : "确认公开发布所列版本和附件"));
    $("confirmations").append(label);
  }
  $("approve").textContent = usesLocalAutomation(plan.actions, plan.commit?.skip_tests) ? "确认并执行" : "确认计划";
  setApprove();
  $("plan-dialog").showModal();
}

function setApprove() {
  $("approve").disabled = state.dispatching || !state.prepared
    || !Array.from($("confirmations").querySelectorAll("input")).every((input) => input.checked);
}

async function fillCommitCopy(input, selection, settings) {
  const { message: title, description } = input;
  if (title && description) return input;
  $("preview-label").textContent = "正在生成提交文案…";
  const repoBranch = { repo_id: input.repo_id, branch: input.branch };
  const [summary, project] = await Promise.all([
    input.files.length ? call("describe_commit_selection", {
      ...repoBranch, files: input.files, ...(input.ignore_review ? {ignore_review: input.ignore_review} : {}),
    }, true) : { total: 1, changes: [{path: ".gitignore", status: "new rules"}] },
    settings.path ? call("commit_prompt_context", { ...repoBranch, path: settings.path }, true) : null,
  ]);
  const prompt = makeCommitPrompt(input, summary, settings.custom, project);
  let draft;
  try {
    draft = await askDashboardModel("commit", prompt, selection);
  } catch (error) {
    throw Error("AI 未能生成提交文案。可重试，或手动填写空白项。 " + message(error), {cause: error});
  }
  const nextTitle = title || (typeof draft?.title === "string" ? draft.title.replace(/[\r\n]+/g, " ").trim() : "");
  const nextDescription = description || (typeof draft?.description === "string"
    ? draft.description.replace(/^\s*Co-authored-by:.*$/gim, "").trim() : "");
  if (!nextTitle || !nextDescription || nextTitle.length > 160 || nextDescription.length > 1600) {
    throw Error("AI 返回的提交文案不完整或太长。可重试，或手动填写空白项。");
  }
  return { ...input, message: nextTitle, description: nextDescription, ...(summary.context ? { commit_context: summary.context } : {}) };
}

function planForm(view) {
    const actions = activeActions();
    const input = {
      repo_id: view.repository.id, branch: view.selected.name, actions,
      version: $("desired-version").value.trim(), channel: $("channel").value,
      build_number: Number($("build-number").value), distribution: $("distribution").value === "public",
      notes: $("notes").value,
    };
    if (actions.includes("commit")) Object.assign(input, {
      files: [...state.selectedFiles], message: $("message").value.trim(),
      description: $("commit-description").value.trim(), coauthors: [...state.selectedAuthors],
      ...($("skip-commit-tests").checked ? {skip_commit_tests: true} : {}),
    });
    if (actions.includes("release")) input.release_mode = $("release-mode").value;
    if (!$("agent-ignore-option").hidden && $("ignore-agent-files").checked) {
      input.agent_disclosure = $("agent-disclosure").value;
      input.agent_disclosure_prompt = $("agent-disclosure-prompt").value.trim();
    }
    return input;
}

function agentDisclosureLabel(value) {
  return [...$("agent-disclosure").options].find((option) => option.value === value)?.textContent || "";
}

let disclosurePromptLevel = defaultDisclosure;

function loadDisclosurePrompt(level) {
  disclosurePromptLevel = level;
  const repo = state.view?.repository?.id;
  const prompts = repo ? state.prefs.repos[repo]?.agentDisclosurePrompts : null;
  $("agent-disclosure-prompt").value = prompts?.[level] || "";
  updateFields();
}

function saveCurrentDisclosurePrompt() {
  const current = $("agent-disclosure").value;
  if (current !== disclosurePromptLevel) loadDisclosurePrompt(current);
}

function openAgentReview(result, original, revision) {
  const files = $("agent-review-files");
  files.replaceChildren();
  const selections = new Map();
  const group = node("details");
  group.append(node("summary", "查看 AI 建议保留的文件"));
  for (const entry of result.records) {
    const row = node("label", undefined, "import-row");
    const toggle = node("input");
    toggle.type = "checkbox";
    toggle.checked = entry.decision === "ignore";
    toggle.disabled = entry.protected || entry.already_ignored || entry.rule_file;
    const text = node("span");
    const exposure = entry.states.includes("outgoing") || entry.states.includes("release") ? " · 已在待公开内容中" : "";
    const detail = (entry.decision === "unsure" ? "需判断 · " : "") + entry.reason + exposure;
    text.append(node("strong", entry.path), node("small", detail, "fine"));
    row.append(toggle, text);
    (entry.decision === "keep" ? group : files).append(row);
    selections.set(entry.path, toggle);
  }
  if (group.children.length > 1) files.append(group);
  const model = result.model ? result.model + " · " + result.effort : "无需调用模型";
  $("agent-review-summary").textContent = [agentDisclosureLabel(result.disclosure),
    result.custom_prompt ? "自定义提示词" : "默认提示词", model, result.records.length + " 项已检查"]
    .filter(Boolean).join(" · ");
  $("agent-review-status").textContent = "模型已返回忽略建议。请逐项调整勾选，新增规则会在操作计划中单独列出。";
  alertLine("agent-review-error");
  state.agentReview = { result, original, revision, selections };
  $("agent-review-dialog").showModal();
}

async function prepare(continued = false) {
  const view = state.view;
  if (!view || state.planning) return;
  const revision = state.revision;
  const original = planForm(view);
  const auditing = Boolean(original.agent_disclosure);
  const audit = continued ? state.agentReview : null;
  state.planning = true;
  updateFields();
  alertLine("banner");
  alertLine("agent-review-error");
  $("continue-agent-review").disabled = true;
  try {
    if (auditing && !audit) {
      $("preview-label").textContent = "AI 正在复核文件…";
      const routing = dashboardModels.saved.files;
      const result = await call("review_agent_files", {repo_id: original.repo_id, branch: original.branch, actions: original.actions,
        disclosure: original.agent_disclosure,
        prompt: original.agent_disclosure_prompt || "",
        ...(routing ? {routing} : {})});
      if (state.revision !== revision) return;
      if (JSON.stringify(original) !== JSON.stringify(planForm(view)) || !$("ignore-agent-files").checked) {
        throw Error("操作选项已变化，请重新预览。");
      }
      openAgentReview(result, original, revision);
      return;
    }
    if (audit && (!auditing || audit.revision !== revision || JSON.stringify(audit.original) !== JSON.stringify(original))) {
      throw Error("操作选项已变化，请关闭并重新预览。");
    }
    let request = original;
    if (audit) {
      const ignored = [...audit.selections].filter(([, checkbox]) => checkbox.checked).map(([path]) => path);
      request = {...original, ignore_review: audit.result.review_id, ignored_paths: ignored};
      if (original.files) request.files = original.files.filter((path) => !ignored.includes(path));
    }
    const commitModel = modelFor("commit");
    const promptSettings = commitPromptSettings(request.repo_id);
    const input = request.actions.includes("commit") ? await fillCommitCopy(request, commitModel, promptSettings) : request;
    if (state.revision !== revision) return;
    if (JSON.stringify(original) !== JSON.stringify(planForm(view))) throw Error("操作选项已变化，请重新预览。");
    $("preview-label").textContent = "正在准备计划…";
    const result = await call("prepare_plan", input);
    if (state.revision === revision) {
      if (audit) {
        if (!$("agent-review-dialog").open) return;
        $("agent-review-dialog").close();
      }
      review(result, input === request ? input : { ...input, commitModel: modelCaption(commitModel), commitPrompt: promptSettings });
    }
  } catch (error) {
    if (state.revision === revision) {
      const id = audit && $("agent-review-dialog").open ? "agent-review-error" : "banner";
      alertLine(id, error, { stage: "预览操作计划", branch: original.branch, actions: original.actions });
      $(id).scrollIntoView({ block: "nearest" });
    }
  } finally {
    state.planning = false;
    $("continue-agent-review").disabled = false;
    $("preview-label").textContent = "预览计划";
    updateFields();
  }
}

function showHandoff(description, { send = false, direct = false, review = false } = {}) {
  $("handoff").hidden = false;
  alertLine("handoff-text", description);
  $("send-agent").hidden = !send;
  $("start-local").hidden = !direct;
  $("review-waiting").hidden = !review;
}

async function sendAgent() {
  const approved = state.ticket;
  if (!approved || usesLocalAutomation(approved.plan.actions, approved.plan.commit?.skip_tests) || state.jobId !== approved.job_id
      || state.sendingAgent || state.dispatching) return;
  const { job_id, ticket, plan } = approved;
  const current = () => state.ticket === approved && state.jobId === job_id;
  state.sendingAgent = true;
  $("send-agent").disabled = true;
  try {
    const available = await state.comments?.canSendToClaude().catch(() => "off");
    if (!current()) return;
    if (available !== "available") {
      showHandoff("当前聊天无法接收计划。可以直接执行。", { direct: true });
      return;
    }
    const anchor = await state.comments.anchorFor($("handoff"));
    const text = [
      "执行已由用户在 Magpie Git 管理界面确认的计划。",
      "请只调用 git-dashboard-agent 的 start_job，传入下方 arguments 对象。随后可用 get_job 查看结果。",
      "仓库、动作及批准快照已由服务保存。只使用该 MCP 入口接单。",
      JSON.stringify({
        tool: "git-dashboard-agent.start_job",
        arguments: { job_id, ticket },
        plan: { repository: plan.repository, branch: plan.branch.name, actions: plan.actions },
      }),
    ].join("\n");
    if (!current()) return;
    await state.comments.sendToClaude({ anchor, text });
    if (current()) showHandoff("等待 Codex 接单。也可以直接执行同一份计划。", { send: true, direct: true });
  } catch (error) {
    const text = /didn.t send|consent_required/i.test(message(error))
      ? "发送已取消。你可以重新打开发送框，或直接执行同一份计划。"
      : "发送尚未完成。 " + message(error);
    if (current()) showHandoff(text, { send: true, direct: true });
  } finally {
    state.sendingAgent = false;
    $("send-agent").disabled = false;
  }
}

async function approve() {
  if (state.dispatching || !state.prepared || $("approve").disabled) return;
  state.dispatching = true;
  setApprove();
  alertLine("review-error");
  let launchLocally = false;
  try {
    const confirmation = {};
    for (const input of $("confirmations").querySelectorAll("input")) confirmation["confirm_" + input.dataset.confirm] = input.checked;
    const prepared = state.prepared;
    const ticket = await call("confirm_plan", { job_id: prepared.job_id, digest: prepared.digest,
      ...(prepared.resuming ? { resume: true } : {}), ...confirmation });
    state.ticket = { ...ticket, plan: prepared.plan };
    state.prepared = null;
    $("plan-dialog").close();
    if (prepared.plan.actions.includes("commit")) {
      state.selectedAuthors.clear();
      paintAuthors();
    }
    for (const field of fields) if (!savedActions.has(field.value)) field.checked = false;
    $("release-mode").value = "draft";
    updateFields();
    showApprovedJob(ticket.job_id);
    if (usesLocalAutomation(prepared.plan.actions, prepared.plan.commit?.skip_tests)) {
      showHandoff("正在启动本机 Git 任务…");
      launchLocally = true;
    } else {
      void selectJob(ticket.job_id);
      showHandoff("计划已确认，请选择执行方式。", { send: Boolean(state.comments), direct: true });
      $("start-local").focus();
    }
    void loadJobs();
  } catch (error) {
    const plan = state.prepared?.plan;
    alertLine("review-error", message(error), { stage: "确认操作计划", branch: plan?.branch.name, actions: plan?.actions });
  } finally {
    state.dispatching = false;
    setApprove();
  }
  if (launchLocally) await startLocal();
}

async function startLocal() {
  const approved = state.ticket;
  if (!approved || state.jobId !== approved.job_id || state.dispatching) return;
  state.dispatching = true;
  $("start-local").disabled = true;
  const { job_id, ticket } = approved;
  try {
    const job = await call("start_job", { job_id, ticket });
    if (state.ticket === approved) state.ticket = null;
    if (state.jobId !== job_id) return;
    paintJob(job);
    await selectJob(job_id);
    await loadJobs();
  } catch (error) {
    if (state.jobId !== job_id) return;
    const latest = await call("get_job", { job_id }, true).catch(() => null);
    if (state.jobId !== job_id) return;
    if (latest && latest.status !== "approved") paintJob(latest);
    else if (state.ticket === approved) {
      const send = Boolean(state.comments) && !usesLocalAutomation(approved.plan.actions, approved.plan.commit?.skip_tests);
      showHandoff(message(error), { send, direct: true });
      alertLine("handoff-text", message(error), { stage: "启动本机任务", branch: approved.plan.branch.name,
        actions: approved.plan.actions, jobId: job_id });
      $("start-local").focus();
    }
  } finally {
    state.dispatching = false;
    $("start-local").disabled = false;
  }
}

async function reviewWaitingJob() {
  const id = state.jobId;
  if (!id) return;
  $("review-waiting").disabled = true;
  try {
    const result = await call("review_waiting_job", { job_id: id }, true);
    if (id === state.jobId) review(result);
  } catch (error) {
    if (id === state.jobId) {
      await selectJob(id);
      if (id === state.jobId && !$("handoff").hidden) $("handoff-text").textContent = message(error);
    }
  } finally {
    $("review-waiting").disabled = false;
  }
}

function resetJobView() {
  if (activity.matches(":popover-open")) activity.hidePopover();
  $("activity-filter").value = "all";
  $("activity-feed").scrollTop = 0;
  alertLine("activity-error");
  $("refresh-job").removeAttribute("aria-busy");
  state.jobListRequest++;
  state.ticket = null;
  $("handoff").hidden = true;
  state.watching?.();
  state.watching = null;
  state.jobId = null;
  state.jobs = [];
  $("job-detail").replaceChildren();
  jobPanel.hidden = true;
  paintJobs();
}

async function loadJobs() {
  const id = state.view?.repository?.id;
  if (!id) return;
  const request = ++state.jobListRequest;
  const current = () => state.view?.repository?.id === id && request === state.jobListRequest;
  $("refresh-job").setAttribute("aria-busy", "true");
  try {
    const out = await call("list_jobs", { repo_id: id }, true);
    if (!current()) return;
    alertLine("activity-error");
    state.jobs = out.jobs;
    paintJobs();
  } catch (error) {
    if (current()) {
      alertLine("activity-error", message(error));
      $("no-jobs").hidden = true;
      activityToggle.title = "读取执行记录失败，点击查看";
      activityToggle.setAttribute("aria-label", activityToggle.title);
    }
  } finally {
    if (current()) $("refresh-job").removeAttribute("aria-busy");
  }
}

function showApprovedJob(id) {
  $("activity-filter").value = "all";
  jobPanel.hidden = false;
  setJobSelection(id);
  filterJobs();
  if ($("workspace").hidden || document.querySelector("dialog[open]")) return;
  if (!activity.matches(":popover-open")) activity.showPopover();
  $("activity-feed").scrollTop = 0;
  jobPanel.closest("li")?.scrollIntoView({block: "nearest"});
}

function filterJobs() {
  const filter = $("activity-filter").value;
  const groups = new Set();
  for (const row of $("job-list").children) {
    const status = row.dataset.status;
    const matches = filter === "all" || (filter === "active" ? ["running", "queued"].includes(status) : filter === status);
    row.hidden = !matches;
    if (!matches) continue;
    const group = activeStatuses.has(status) ? "当前任务" : "最近执行";
    const heading = row.querySelector(".activity-group");
    heading.textContent = group;
    heading.hidden = filter !== "all" || groups.has(group);
    groups.add(group);
  }
  const filtered = filter !== "all";
  $("no-jobs").hidden = groups.size > 0 || !$("activity-error").hidden ||
    (jobPanel.parentElement === $("activity-feed") && !jobPanel.hidden);
  $("empty-title").textContent = filtered ? "没有符合条件的记录" : "暂无执行记录";
  $("empty-hint").textContent = filtered ? "试试其他状态或查看全部记录。" : "确认计划后，可在这里查看进度和结果。";
}

function updateActivityCount() {
  const current = state.jobs.filter(job => activeStatuses.has(job.status));
  const waiting = current.filter(job => job.status === "approved").length;
  const count = $("activity-count");
  count.hidden = !current.length;
  count.textContent = String(current.length);
  count.dataset.waiting = String(waiting > 0);
  const summary = ["活动视图", waiting && waiting + " 项待执行",
    current.length > waiting && (current.length - waiting) + " 项进行中"].filter(Boolean).join("，");
  activityToggle.title = summary;
  activityToggle.setAttribute("aria-label", summary + "，执行记录");
  // The detail watcher follows only one job. Keep the other counts current too.
  clearTimeout(loadJobs.timer);
  if (current.some(job => job.job_id !== state.jobId || !state.watching)) {
    loadJobs.timer = setTimeout(loadJobs, 30000);
  }
}

function jobStatus(status) {
  const el = node("span", labels[status] || status, "status");
  el.dataset.state = status;
  return el;
}

function positionJobPanel() {
  const buttons = $("job-list").querySelectorAll(".job-button");
  let current;
  for (const button of buttons) {
    const selected = button.value === state.jobId;
    button.setAttribute("aria-expanded", String(selected && !jobPanel.hidden));
    if (selected) current = button;
  }
  // A newly approved job can arrive before the refreshed list.
  if (current) current.after(jobPanel);
  else $("job-list").before(jobPanel);
}

function paintJobs() {
  const focused = document.activeElement;
  const scrollTop = $("activity-feed").scrollTop;
  $("job-list").replaceChildren();
  const jobs = [...state.jobs].sort((a, b) => Number(activeStatuses.has(b.status)) - Number(activeStatuses.has(a.status)));
  for (const job of jobs) {
    const li = node("li");
    li.dataset.status = job.status;
    const button = node("button", undefined, "job-button");
    button.type = "button";
    button.value = job.job_id;
    button.setAttribute("aria-controls", "job-panel");
    const copy = node("span", undefined, "job-copy");
    copy.append(node("strong", job.actions.map((a) => actionNames[a]).join(" · ")),
      node("small", [job.branch, job.version, formatDate(job.created)].filter(Boolean).join(" · ")));
    button.append(copy, jobStatus(job.status));
    button.addEventListener("click", () => {
      if (state.jobId !== job.job_id) return void selectJob(job.job_id);
      // Keep watching a running job even while its details are collapsed.
      jobPanel.hidden = !jobPanel.hidden;
      button.setAttribute("aria-expanded", String(!jobPanel.hidden));
    });
    li.append(node("h3", undefined, "activity-group"), button);
    $("job-list").append(li);
  }
  positionJobPanel();
  filterJobs();
  updateActivityCount();
  $("activity-feed").scrollTop = scrollTop;
  if (jobPanel.contains(focused)) focused.focus({ preventScroll: true });
  if (focused?.classList.contains("job-button")) {
    Array.from($("job-list").querySelectorAll(".job-button")).find(button => button.value === focused.value)
      ?.focus({ preventScroll: true });
  }
}

function useReleaseInfo(version, channel, notes, source, mode) {
  if (activity.matches(":popover-open")) activity.hidePopover();
  for (const field of fields) field.checked = field.value === "release";
  $("release-mode").value = mode;
  if (version) {
    $("desired-version").value = version;
    $("channel").value = channel;
  }
  $("notes").value = notes;
  $("notes-source").textContent = source;
  updateFields();
  $("release-mode").focus();
}

function paintJob(job) {
  if (!job || state.jobId !== job.job_id) return;
  if (job.status === "approved") {
    if ($("handoff").hidden) {
      const automated = usesLocalAutomation(job.actions, job.skip_commit_tests);
      if (state.ticket?.job_id === job.job_id) {
        showHandoff(automated ? "计划已确认，可以直接执行。" : "计划已确认，请选择执行方式。",
          { send: !automated && Boolean(state.comments), direct: true });
      } else {
        showHandoff(automated ? "重新确认后会在本机执行。" : "重新确认后可选择直接执行或发送给 Codex。",
          { review: true });
      }
    }
  } else {
    if (state.ticket?.job_id === job.job_id) state.ticket = null;
    $("handoff").hidden = true;
  }
  const statusChanged = state.jobs.some((entry) => entry.job_id === job.job_id && entry.status !== job.status);
  const container = $("job-detail");
  const logScroll = container.querySelector("details[open] pre")?.scrollTop;
  container.replaceChildren(node("h3", (labels[job.status] || job.status) + " · " + job.branch));
  if (job.error) {
    const error = node("p", undefined, "error");
    const failed = job.steps.find((step) => step.status === "failed");
    appendRepairAction(error, job.error, { stage: failed ? "执行 " + (actionNames[failed.action] || failed.action) : "执行记录",
      branch: job.branch, actions: job.actions, jobId: job.job_id });
    container.append(error);
  }
  for (const step of job.steps) {
    const line = node("div", undefined, "step");
    line.append(node("strong", actionNames[step.action]), jobStatus(step.status));
    container.append(line);
    const result = step.result;
    if (!result) continue;
    if (result.url && /^https:\/\/github\.com\//.test(result.url)) {
      const link = node("a", result.draft ? "在 GitHub 查看草稿" : "在 GitHub 查看发布");
      link.href = result.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      container.append(link);
      if (result.draft && state.view?.can_release && state.view.selected.name === job.branch) {
        const publish = node("button", "审核并发布此草稿", "button quiet");
        publish.type = "button";
        publish.addEventListener("click", () => useReleaseInfo(result.tag.replace(/^v/, ""),
          result.prerelease ? "beta" : "stable", "", "预览时读取现有 GitHub 草稿正文", "publish"));
        container.append(publish);
      }
    } else if (result.directory) {
      container.append(node("pre", [result.directory, ...result.artifacts].join("\n"), "output"));
    } else if (result.integration) {
      container.append(node("small", `${result.branch} · ${result.sha}`, "mono"));
    } else if (result.sha) {
      container.append(node("small", result.sha, "mono"));
    } else if (typeof result.text === "string") {
      container.append(node("pre", result.text || "空草稿", "output"));
      if (step.action === "notes" && state.view?.can_release && state.view.selected.name === job.branch) {
        const useNotes = node("button", "用于 GitHub 发布", "button quiet");
        useNotes.type = "button";
        useNotes.addEventListener("click", () => useReleaseInfo(job.version,
          /^v?\d+\.\d+\.\d+-/.test(job.version) ? "beta" : "stable", result.text, result.source || "执行记录", "draft"));
        container.append(useNotes);
      }
      const copy = node("button", "复制草稿", "button quiet");
      copy.type = "button";
      copy.addEventListener("click", async () => {
        try { await navigator.clipboard.writeText(result.text); copy.textContent = "已复制"; }
        catch (_) { copy.textContent = "请选择文本复制"; }
      });
      container.append(copy);
    }
  }
  if (job.events?.length || job.log) {
    const details = node("details");
    details.append(node("summary", "查看运行日志"),
      node("pre", [...(job.events || []).map((event) => formatDate(event.at) + "  " + event.text), job.log || ""].join("\n"), "output"));
    container.append(details);
    if (logScroll !== undefined) {
      details.open = true;
      details.querySelector("pre").scrollTop = logScroll;
    }
  }
  if (statusChanged || !state.jobs.some((entry) => entry.job_id === job.job_id)) {
    void loadJobs();
    if (["completed", "failed"].includes(job.status) && job.actions.some((a) => ["commit", "push", "build", "release", "integrate"].includes(a))) {
      void loadRepo(state.view.repository.id, state.view.selected.name);
    }
  }
}

function setJobSelection(id) {
  state.watching?.();
  state.watching = null;
  if (state.jobId !== id) {
    $("handoff").hidden = true;
    state.jobId = id;
    jobPanel.hidden = false;
    $("job-detail").replaceChildren(node("small", "正在读取执行记录…"));
  }
  positionJobPanel();
  updateActivityCount();
}

async function selectJob(id) {
  setJobSelection(id);
  try {
    const result = await call("get_job", { job_id: id }, true);
    if (state.jobId !== id) return;
    paintJob(result);
    if (activeStatuses.has(result.status)) {
      state.watching = state.mcp.watchTool(server, "get_job", { job_id: id }, (event) => {
        if (state.jobId !== id) return;
        if (event.type === "data") paintJob(event.result.payload);
      }, { refetchInterval: 30000 });
    }
  } catch (error) {
    if (state.jobId === id) {
      const detail = node("p", undefined, "error");
      appendRepairAction(detail, error, { stage: "读取执行记录", jobId: id });
      $("job-detail").replaceChildren(detail);
    }
  }
}

function pickStatus(text = "", error = false) {
  $("pick-status").dataset.error = String(error);
  alertLine("pick-status", text);
}

function droppedProjects(transfer) {
  const files = Array.from(transfer.files);
  // A Finder drop in a browser generally exposes only the item names.
  if (files.length) {
    if (files.every(file => file.path?.startsWith("/"))) return {paths: files.map(file => file.path)};
    return {dropped_names: files.map(file => file.name)};
  }
  const text = transfer.getData("text/uri-list") || transfer.getData("text/plain");
  const paths = text.split(/\r?\n/).map(line => line.trim()).filter(line => line && !line.startsWith("#"));
  return {paths: paths.map(value => {
    if (!/^file:/i.test(value)) return value;
    const url = new URL(value);
    if (url.hostname && url.hostname !== "localhost") throw Error(pickerText("localItems"));
    return decodeURIComponent(url.pathname);
  })};
}

async function chooseProjects(drop = {}) {
  if (state.importing) return;
  const initializing = $("add-form").hidden;
  const count = (drop.paths || drop.dropped_names)?.length;
  if (count !== undefined && (!count || count > (initializing ? 1 : 50))) {
    pickStatus(initializing ? pickerText("dropOne") : pickerText("dropLimit"), true);
    return;
  }
  let scan = false;
  state.importing = true;
  updateImportControls();
  pickStatus(pickerText(count ? "waitDrop" : "waitChooser"));
  try {
    const {paths} = drop.paths ? drop : await call("pick_project_paths", {initializing, ...drop}, true);
    pickStatus();
    if (!paths.length) return;
    if (paths.some(path => !/^(\/|~\/)/.test(path) || /[\0\r\n]/.test(path) || path.length > 2000)) {
      throw Error(pickerText("localItems"));
    }
    if (initializing) {
      $("repo-init-path").value = paths[0];
      resetInitPreview();
    } else {
      const all = [...new Set([...importPaths(), ...paths])];
      if (all.length > 50) throw Error(pickerText("pathLimit"));
      $("repo-path").value = all.join("\n");
      resetImport();
      scan = true;
    }
  } catch (error) {
    pickStatus(pickerText("pickError", message(error)), true);
  } finally {
    state.importing = false;
    updateImportControls();
  }
  if (scan) await previewImport();
}

function importPaths() {
  return $("repo-path").value.split(/\r?\n/).map(line => line.trim()).filter(Boolean);
}

function updateImportControls() {
  const available = $("import-candidates").querySelectorAll("input:not(:disabled)");
  const selected = [...available].filter((input) => input.checked);
  $("save-repo").disabled = state.importing || !state.importPreview || !selected.length;
  $("repo-label-field").hidden = selected.length !== 1;
  $("select-import").hidden = !available.length;
  $("select-import").disabled = state.importing;
  $("select-import").textContent = available.length && selected.length === available.length ? "取消全选" : "全选可导入项目";
  $("preview-import").disabled = state.importing || !$("repo-path").value.trim();
  $("repo-path").disabled = state.importing;
  $("repo-label").disabled = state.importing;
  for (const id of ["show-import", "show-init", "pick-project", "close-add-project", "repo-init-path",
                    "repo-init-branch", "repo-init-use-import", "repo-init-submit"]) {
    $(id).disabled = state.importing;
  }
}

function resetInitPreview() {
  state.initPreview = null;
  $("repo-init-plan").hidden = true;
  $("repo-init-use-import").hidden = true;
  $("repo-init-submit").textContent = "预览初始化";
  alertLine("repo-init-error");
}

function setAddMode(initializing) {
  resetInitPreview();
  pickStatus();
  $("drop-title").textContent = pickerText(initializing ? "dropFolder" : "dropItems");
  $("pick-help").textContent = pickerText(initializing ? "initHelp" : "importHelp");
  $("browse-label").textContent = pickerText(initializing ? "browseFolder" : "browseItems");
  $("show-init").setAttribute("aria-pressed", String(initializing));
  $("show-import").setAttribute("aria-pressed", String(!initializing));
  $("add-form").hidden = initializing;
  $("repository-init-form").hidden = !initializing;
  updateImportControls();
}

async function submitRepositoryInit(event) {
  event.preventDefault();
  if (state.importing) return;
  const approved = state.initPreview;
  state.importing = true;
  updateImportControls();
  alertLine("repo-init-error");
  $("repo-init-use-import").hidden = true;
  $("repo-init-submit").textContent = approved ? "正在初始化…" : "正在检查目录…";
  try {
    if (!approved) {
      const preview = await call("preview_repository_init", {
        path: $("repo-init-path").value, branch: $("repo-init-branch").value,
      });
      state.initPreview = preview;
      $("repo-init-plan-details").textContent = preview.path + "\n初始分支 " + preview.branch;
      $("repo-init-plan").hidden = false;
    } else {
      const result = await call("initialize_repository", {review_id: approved.review_id});
      $("add-dialog").close();
      $("repository-init-form").reset();
      resetInitPreview();
      await connect(false, result.repository.id);
      if (state.view?.repository.id === result.repository.id && state.view.selected.name === result.branch) {
        alertLine("init-success", "仓库已初始化 · " + result.branch);
        const commit = fields.find((field) => field.value === "commit");
        if (selectableFiles().length) {
          commit.checked = true;
          updateFields();
          commit.focus();
        }
      }
    }
  } catch (error) {
    const details = message(error);
    resetInitPreview();
    alertLine("repo-init-error", details, { stage: "初始化仓库", repository: null, branch: $("repo-init-branch").value.trim(),
      path: $("repo-init-path").value.trim() });
    $("repo-init-use-import").hidden = !details.includes("导入");
  } finally {
    state.importing = false;
    $("repo-init-submit").textContent = state.initPreview ? "确认初始化" : "预览初始化";
    updateImportControls();
  }
}

function paintImport(data) {
  const container = $("import-candidates");
  container.replaceChildren();
  for (const item of data.candidates) {
    const row = node("label", undefined, "import-row");
    const checkbox = node("input");
    checkbox.type = "checkbox";
    checkbox.value = item.path;
    checkbox.disabled = item.existing;
    checkbox.addEventListener("change", updateImportControls);
    const details = node("span");
    details.append(node("strong", item.label + (item.existing ? " · 已添加" : "")),
      node("small", item.path + (item.worktrees.length > 1 ? ` · ${item.worktrees.length} 个工作树` : ""), "fine"));
    row.append(checkbox, details);
    container.append(row);
  }
  for (const issue of data.issues) container.append(node("p", issue.path + " · " + issue.error, "fine"));
  updateImportControls();
}

function resetImport() {
  state.importPreview = null;
  $("import-candidates").replaceChildren();
  $("repo-label").value = "";
  $("import-result").textContent = "";
  alertLine("add-error");
  updateImportControls();
}

async function previewImport() {
  if (state.importing) return;
  const paths = importPaths();
  if (!paths.length) return;
  resetImport();
  state.importing = true;
  updateImportControls();
  $("import-result").textContent = "正在扫描本机项目…";
  try {
    const data = await call("preview_project_import", {paths});
    state.importPreview = data;
    $("import-result").textContent = `发现 ${data.candidates.length} 个 Git 仓库`;
    paintImport(data);
  } catch (error) {
    $("import-result").textContent = "";
    alertLine("add-error", message(error), { stage: "扫描导入目录", repository: null });
  } finally {
    state.importing = false;
    updateImportControls();
  }
}

async function addRepo(event) {
  event.preventDefault();
  const preview = state.importPreview;
  if (!preview || state.importing) return;
  const paths = [...$("import-candidates").querySelectorAll("input:checked:not(:disabled)")].map((input) => input.value);
  if (!paths.length) return;
  state.importing = true;
  updateImportControls();
  alertLine("add-error");
  try {
    const result = await call("import_projects", {review_id: preview.review_id, paths,
      ...(paths.length === 1 && $("repo-label").value.trim() ? {label: $("repo-label").value.trim()} : {})});
    const completed = new Set(result.results.filter((item) => item.repository).map((item) => item.path));
    const failed = result.results.filter((item) => !item.repository);
    for (const item of preview.candidates) if (completed.has(item.path)) item.existing = true;
    paintImport(preview);
    const added = result.results.filter((item) => item.status === "added");
    $("import-result").textContent = `已导入 ${added.length} 个 · 重复 ${completed.size - added.length} 个 · 失败 ${failed.length} 个`;
    alertLine("add-error", failed.map((item) => item.path + " · " + item.error).join("\n"), { stage: "导入仓库", repository: null });
    if (completed.size) await connect(false, state.view?.repository.id || result.results.find((item) => item.repository).repository.id);
  } catch (error) {
    alertLine("add-error", message(error), { stage: "导入仓库", repository: null });
  } finally {
    state.importing = false;
    updateImportControls();
  }
}

async function useCapability(name, timeout = 8000) {
  try {
    return await Promise.race([
      window.claude.use(name),
      new Promise((resolve) => setTimeout(() => resolve(null), timeout)),
    ]);
  } catch (_) {
    return null;
  }
}

async function init() {
  setPickerLanguage();
  if (!window.claude?.use) {
    onConnection("请在 Magpie 的私有 Artifact 视图中打开页面。");
    return;
  }
  const [mcp, permissions] = await Promise.all([
    useCapability("mcp", 10000),
    useCapability("permissions", 10000),
  ]);
  state.mcp = mcp;
  state.permissions = permissions;
  if (!state.mcp || !state.permissions) {
    onConnection("Magpie 权限服务没有及时响应。可以点击重新连接，或重启 Magpie 后再试。", "重新连接");
    return;
  }
  // Optional capabilities must never prevent the local Git MCP from loading.
  const [comments, db, user, sample] = await Promise.all([
    useCapability("comments"), useCapability("db"), useCapability("user"), useCapability("sample"),
  ]);
  state.comments = comments;
  state.sample = sample;
  if (db && user && await user.isOwner().catch(() => false)) {
    state.dbRef = db.doc("settings/preferences");
    void Promise.allSettled([loadPrefs(), loadDashboardModelSettings(db), loadCommitPromptSettings(db)]);
  }
  await connect();
}

$("connect").addEventListener("click", async () => {
  if ($("connect").textContent === "查看权限") {
    await state.permissions.manage();
    await connect();
  } else await connect(true);
});
window.addEventListener("focus", refreshOnReturn);
document.addEventListener("visibilitychange", refreshOnReturn);
$("refresh").addEventListener("click", () => {
  if (state.view) void loadRepo(state.view.repository.id, $("branch").value);
  else void connect(false, $("repository").value);
});
$("repository").addEventListener("change", () => {
  const id = $("repository").value;
  updateRepositoryActions();
  void loadRepo(id, state.prefs.repos[id]?.branch || "", true);
});
$("repository-trigger").addEventListener("click", () => toggleRepositoryMenu($("repository-menu").hidden));
$("repository-search").addEventListener("input", () => paintRepositoryOptions($("repository-search").value));
$("repository-search").addEventListener("keydown", (event) => {
  if (event.key === "Escape") toggleRepositoryMenu(false);
});
document.addEventListener("click", (event) => {
  if (!$("repository-picker").contains(event.target)) toggleRepositoryMenu(false);
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && !$("repository-menu").hidden) {
    toggleRepositoryMenu(false);
    $("repository-trigger").focus();
  }
});
$("open-repository-web").addEventListener("click", openRepositoryWeb);
$("reveal-repository").addEventListener("click", revealRepository);
$("branch").addEventListener("change", () => void loadRepo($("repository").value, $("branch").value));
$("branch-list").addEventListener("click", event => {
  const row = event.target.closest(".branch-item");
  if (!row || state.loadPending || row.value === $("branch").value) return;
  $("branch").value = row.value;
  $("branch").dispatchEvent(new Event("change"));
  $("branch").focus({ preventScroll: true });
});
for (const id of ["add-repo", "first-repo"]) {
  $(id).addEventListener("click", () => {
    setAddMode(false);
    $("add-dialog").showModal();
  });
}
$("add-dialog").addEventListener("cancel", (event) => { if (state.importing) event.preventDefault(); });
$("pick-project").addEventListener("click", () => void chooseProjects());
$("add-dialog").addEventListener("input", () => pickStatus());
for (const type of ["dragenter", "dragover"]) {
  $("add-dialog").addEventListener(type, event => {
    event.preventDefault();
    event.dataTransfer.dropEffect = state.importing ? "none" : "copy";
    $("pick-project").classList.toggle("dragging", !state.importing);
  });
}
$("add-dialog").addEventListener("dragleave", event => {
  if (!$("add-dialog").contains(event.relatedTarget)) $("pick-project").classList.remove("dragging");
});
$("add-dialog").addEventListener("close", () => $("pick-project").classList.remove("dragging"));
$("add-dialog").addEventListener("drop", event => {
  event.preventDefault();
  $("pick-project").classList.remove("dragging");
  if (state.importing) return;
  try {
    void chooseProjects(droppedProjects(event.dataTransfer));
  } catch {
    pickStatus("无法识别拖入的路径，请使用系统选择框。", true);
  }
});
$("show-import").addEventListener("click", () => setAddMode(false));
$("show-init").addEventListener("click", () => { setAddMode(true); $("repo-init-path").focus(); });
$("repo-init-use-import").addEventListener("click", () => {
  $("repo-path").value = $("repo-init-path").value.trim();
  resetImport();
  setAddMode(false);
  void previewImport();
});
$("repo-init-path").addEventListener("input", resetInitPreview);
$("repo-init-branch").addEventListener("input", resetInitPreview);
$("repository-init-form").addEventListener("submit", submitRepositoryInit);
$("add-form").addEventListener("submit", addRepo);
$("preview-import").addEventListener("click", previewImport);
$("repo-path").addEventListener("input", resetImport);
$("select-import").addEventListener("click", () => {
  const available = [...$("import-candidates").querySelectorAll("input:not(:disabled)")];
  const select = available.some((input) => !input.checked);
  for (const input of available) input.checked = select;
  updateImportControls();
});
$("add-author").addEventListener("click", () => void addAuthor());
$("author-url").addEventListener("keydown", (event) => {
  if (event.key !== "Enter" || $("add-author").disabled) return;
  event.preventDefault();
  void addAuthor();
});
$("channel").addEventListener("change", () => { setSuggestions(); updateFields(); savePrefs(); });
$("desired-version").addEventListener("input", updateFields);
$("distribution").addEventListener("change", savePrefs);
$("generate-notes").addEventListener("click", () => void loadNotes(true));
$("choose-files").addEventListener("click", () => {
  fields.find(field => field.value === "commit").click();
  if (chosen("commit")) $("file-filter").focus();
});
$("file-filter").addEventListener("input", () => {
  $("files").scrollTop = 0;
  filterFiles();
});
$("show-all-files").addEventListener("click", () => {
  $("file-filter").value = "";
  $("file-filter").dispatchEvent(new Event("input"));
  $("file-filter").focus();
});
$("select-all-files").addEventListener("click", () => {
  const current = matchingFiles(selectableFiles(), fileQuery());
  const allSelected = current.every(item => state.selectedFiles.has(item.path));
  for (const { path } of current) {
    if (allSelected) state.selectedFiles.delete(path);
    else state.selectedFiles.add(path);
  }
  for (const checkbox of $("files").querySelectorAll("input:not(:disabled)")) {
    checkbox.checked = state.selectedFiles.has(checkbox.value);
  }
  updateFields();
});
$("preview").addEventListener("click", () => void prepare());
$("continue-agent-review").addEventListener("click", () => void prepare(true));
for (const id of ["ignore-agent-files", "agent-disclosure"]) {
  $(id).addEventListener("change", () => {
    if (id === "agent-disclosure") saveCurrentDisclosurePrompt();
    updateFields();
    savePrefs();
  });
}
$("agent-disclosure-prompt").addEventListener("input", () => { updateFields(); savePrefs(); });
$("skip-commit-tests").addEventListener("change", savePrefs);
$("approve").addEventListener("click", approve);
$("send-agent").addEventListener("click", sendAgent);
$("start-local").addEventListener("click", startLocal);
$("review-waiting").addEventListener("click", reviewWaitingJob);
activity.addEventListener("toggle", () => {
  const open = activity.matches(":popover-open");
  activityToggle.setAttribute("aria-expanded", String(open));
  if (open && document.activeElement !== $("start-local")) {
    $("activity-filter").focus({ preventScroll: true });
    void loadJobs();
  }
});
$("activity-filter").addEventListener("change", () => {
  filterJobs();
  $("activity-feed").scrollTop = 0;
});
$("refresh-job").addEventListener("click", () => {
  if (state.jobId) void selectJob(state.jobId);
  void loadJobs();
});
for (const field of fields) field.addEventListener("change", () => {
  updateFields();
  if (field.value === "notes" && field.checked) void loadNotes(false);
  savePrefs();
});
for (const button of document.querySelectorAll("[data-close]")) {
  button.addEventListener("click", () => $(button.dataset.close).close());
}
// The other deferred scripts provide model settings and error actions used during startup.
document.addEventListener("DOMContentLoaded", () => {
  void init().catch((error) => onConnection(message(error), "重新连接"));
}, { once: true });
