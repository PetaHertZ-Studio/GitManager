"use strict";

const gitignoreDialog = $("gitignore-dialog");
let gitignoreSession = null;

function gitignorePaths() {
  return $("gitignore-paths").value.split("\n").filter(Boolean);
}

function gitignoreEdited() {
  return $("gitignore-content").value !== (gitignoreSession?.current?.content || "").replace(/\r\n?/g, "\n");
}

function updateGitignoreDialog() {
  const session = gitignoreSession;
  if (!session) return;
  const { busy, current, preview } = session;
  const editing = Boolean(current && !preview);
  const hasPaths = gitignorePaths().length > 0;
  $("gitignore-editor").hidden = !editing;
  $("gitignore-preview").hidden = !preview;
  $("gitignore-review").hidden = !editing;
  $("gitignore-undo").hidden = !editing || !current.can_undo;
  $("gitignore-back").hidden = $("gitignore-apply").hidden = !preview;
  $("gitignore-review").disabled = busy || !gitignoreEdited();
  $("gitignore-undo").disabled = busy || gitignoreEdited();
  $("gitignore-add").disabled = $("gitignore-check").disabled = busy || !hasPaths;
  for (const id of ["gitignore-content", "gitignore-paths", "gitignore-back", "gitignore-apply", "gitignore-close"]) {
    $(id).disabled = busy;
  }
}

function paintGitignoreMatches(items) {
  const list = $("gitignore-matches");
  const results = {
    added: "将加入忽略规则",
    tracked: "已跟踪，跳过",
    rule_file: "根目录规则文件，跳过",
    already_ignored: "已被忽略，跳过",
    present: "已有相同规则，跳过",
  };
  list.replaceChildren(...items.map((item) => {
    const row = node("li");
    const status = item.result ? results[item.result] : item.ignored ? "命中忽略规则"
      : item.pattern ? "命中取消忽略规则" : "未命中忽略规则";
    const tracked = item.tracked ? "Git 仍在跟踪此路径" : item.tracked_children
      ? item.tracked_children + " 个子文件已跟踪" : "未跟踪";
    row.append(node("code", item.path), node("small", status + " · " + tracked, "fine"));
    if (item.source) row.append(node("small", item.source + ":" + item.line + "  " + item.pattern, "mono fine"));
    return row;
  }));
  list.hidden = !items.length;
}

async function gitignoreRequest(status, action) {
  const session = gitignoreSession;
  if (!session || session.busy || !gitignoreDialog.open) return;
  session.busy = true;
  alertLine("gitignore-error");
  $("gitignore-status").textContent = status;
  updateGitignoreDialog();
  try {
    await action(session);
  } catch (error) {
    if (gitignoreSession === session) {
      $("gitignore-status").textContent = "";
      alertLine("gitignore-error", message(error));
    }
  } finally {
    session.busy = false;
    if (gitignoreSession === session) {
      updateGitignoreDialog();
      if (session.preview) $("gitignore-diff").focus();
    }
  }
}

async function loadGitignorePreview(session, changes) {
  const result = await call("preview_gitignore", { ...session.target, revision: session.current.revision, ...changes });
  if (gitignoreSession !== session) return;
  session.preview = result.review_id ? result : null;
  paintGitignoreMatches(result.checks);
  $("gitignore-diff").textContent = result.diff;
  $("gitignore-preview-title").textContent = result.undo ? "确认撤销上次保存" : "确认规则变更";
  $("gitignore-apply").textContent = result.undo ? "确认撤销" : "确认保存";
  $("gitignore-status").textContent = result.review_id ? "" : "没有需要写入的变更。";
}

async function openGitignore(paths = []) {
  const view = state.view;
  if (!view?.selected.path || $("open-gitignore").disabled || gitignoreDialog.open) return;
  gitignoreSession = { target: { repo_id: view.repository.id, branch: view.selected.name }, current: null, preview: null, busy: false };
  $("gitignore-target").textContent = view.repository.label + " · " + view.selected.name + " · " + view.selected.path;
  $("gitignore-content").value = "";
  $("gitignore-paths").value = paths.join("\n");
  paintGitignoreMatches([]);
  updateGitignoreDialog();
  gitignoreDialog.showModal();
  await gitignoreRequest("正在读取 .gitignore…", async (session) => {
    session.current = await call("read_gitignore", session.target, true);
    $("gitignore-content").value = session.current.content || "";
    $("gitignore-status").textContent = session.current.content === null ? "工作树根目录尚无 .gitignore。" : "";
    if (paths.length) await loadGitignorePreview(session, { paths });
  });
}

$("open-gitignore").addEventListener("click", () => void openGitignore());
$("ignore-selected-files").addEventListener("click", () => void openGitignore([...state.selectedFiles]));
gitignoreDialog.addEventListener("cancel", (event) => { if (gitignoreSession?.busy) event.preventDefault(); });
gitignoreDialog.addEventListener("close", () => { gitignoreSession = null; });
for (const id of ["gitignore-content", "gitignore-paths"]) {
  $(id).addEventListener("input", updateGitignoreDialog);
}
$("gitignore-check").addEventListener("click", () => void gitignoreRequest("正在检查当前规则…", async (session) => {
  const { matches } = await call("check_gitignore", { ...session.target, paths: gitignorePaths() }, true);
  paintGitignoreMatches(matches);
  $("gitignore-status").textContent = "以上结果基于已保存的 Git 规则。";
}));
$("gitignore-add").addEventListener("click", () => void gitignoreRequest("正在生成预览…", (session) => loadGitignorePreview(session, {
  paths: gitignorePaths(), ...(gitignoreEdited() ? { content: $("gitignore-content").value } : {}),
})));
$("gitignore-review").addEventListener("click", () => void gitignoreRequest("正在生成预览…",
  (session) => loadGitignorePreview(session, { content: $("gitignore-content").value })));
$("gitignore-undo").addEventListener("click", () => void gitignoreRequest("正在生成撤销预览…",
  (session) => loadGitignorePreview(session, { undo: true })));
$("gitignore-back").addEventListener("click", () => {
  gitignoreSession.preview = null;
  alertLine("gitignore-error");
  paintGitignoreMatches([]);
  updateGitignoreDialog();
  $("gitignore-content").focus();
});
$("gitignore-apply").addEventListener("click", () => void gitignoreRequest("正在保存…", async (session) => {
  const preview = session.preview;
  if (!preview) return;
  session.current = await call("apply_gitignore", { review_id: preview.review_id });
  session.preview = null;
  $("gitignore-content").value = session.current.content || "";
  paintGitignoreMatches([]);
  $("gitignore-status").textContent = preview.undo ? "已撤销上一次保存。" : "已保存 .gitignore。";
  const { repo_id, branch } = session.target;
  if (state.view?.repository.id === repo_id && state.view.selected.name === branch) void loadRepo(repo_id, branch);
}));
