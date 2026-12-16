"use strict";

const repositoryManager = { entry: null, plan: null, busy: false };
const manageRepositoryDialog = $("manage-repo-dialog");

function updateRepositoryManager() {
  const { entry, busy, plan } = repositoryManager;
  const deletingGit = plan?.mode === "remove_git";
  $("manage-repo-options").hidden = Boolean(plan);
  $("manage-repo-review").hidden = !plan;
  for (const id of ["manage-repo-close", "manage-repo-name", "unregister-repo", "remove-repo-git",
    "manage-repo-back", "manage-repo-confirm"]) $(id).disabled = busy;
  const name = $("manage-repo-name").value.trim();
  $("manage-repo-save").disabled = busy || !name || name === entry?.label;
  $("manage-repo-apply").disabled = busy || !plan ||
    (deletingGit && $("manage-repo-confirm").value !== plan.repository.label);
}

function openRepositoryManager() {
  const current = state.repositories.find((entry) => entry.id === $("repository").value);
  if (!current || repositoryManager.busy) return;
  repositoryManager.entry = current;
  repositoryManager.plan = null;
  $("manage-repo-path").textContent = current.path;
  $("manage-repo-name").value = current.label;
  alertLine("manage-repo-success");
  alertLine("manage-repo-error");
  updateRepositoryManager();
  manageRepositoryDialog.showModal();
}

async function runRepositoryChange(operation) {
  if (repositoryManager.busy || !repositoryManager.entry) return;
  repositoryManager.busy = true;
  alertLine("manage-repo-error");
  updateRepositoryManager();
  try {
    await operation(repositoryManager.entry);
  } catch (error) {
    alertLine("manage-repo-error", message(error));
  } finally {
    repositoryManager.busy = false;
    updateRepositoryManager();
  }
}

async function renameManagedRepository(entry) {
  const { repository } = await call("rename_repository", {repo_id: entry.id, label: $("manage-repo-name").value.trim()});
  state.repositories = state.repositories.map((item) => item.id === repository.id ? repository : item);
  if (state.view?.repository.id === repository.id) state.view.repository = repository;
  const select = $("repository");
  options(select, state.repositories, select.value);
  manageRepositoryDialog.close();
  alertLine("manage-repo-success", "显示名称已更新为「" + repository.label + "」。");
}

async function previewManagedRepositoryRemoval(entry, mode) {
  const plan = await call("preview_repository_removal", {repo_id: entry.id, mode});
  const deletingGit = plan.mode === "remove_git";
  repositoryManager.plan = plan;
  $("manage-repo-review-title").textContent = deletingGit ? "移除本机 Git" : "仅从面板移除";
  $("manage-repo-impact").textContent = deletingGit
    ? "本地提交历史、分支、暂存区和远程配置会随 .git 移入恢复目录。工作目录里的文件及远程仓库会保留。"
    : "「" + plan.repository.label + "」会从仓库列表移除。可以用原路径重新导入。";
  alertLine("manage-repo-recovery", plan.recovery_path ? "恢复路径 " + plan.recovery_path : "");
  $("manage-repo-confirm-label").hidden = !deletingGit;
  $("manage-repo-confirm-hint").textContent = deletingGit ? "输入「" + plan.repository.label + "」以确认" : "";
  $("manage-repo-confirm").value = "";
  $("manage-repo-apply").textContent = deletingGit ? "确认移除本机 Git" : "确认从面板移除";
}

async function applyManagedRepositoryRemoval(entry) {
  const plan = repositoryManager.plan;
  const result = await call("remove_repository", {review_id: plan.review_id,
    ...(plan.mode === "remove_git" ? {confirmation: $("manage-repo-confirm").value} : {})});
  const index = state.repositories.findIndex((item) => item.id === entry.id);
  state.repositories = state.repositories.filter((item) => item.id !== entry.id);
  if (state.view?.repository.id === entry.id) {
    ++state.revision;
    state.loadPending = false;
    state.view = null;
    state.prepared = null;
    resetJobView();
    renderRepo();
  }
  const next = state.repositories[Math.min(index, state.repositories.length - 1)]?.id;
  manageRepositoryDialog.close();
  await connect(false, next);
  alertLine("manage-repo-success", result.recovery_path ? "已移除本机 Git。恢复路径 " + result.recovery_path
    : "已从面板移除「" + entry.label + "」。");
  $(next ? "repository" : "first-repo").focus();
}

$("manage-repo").addEventListener("click", openRepositoryManager);
manageRepositoryDialog.addEventListener("input", updateRepositoryManager);
manageRepositoryDialog.addEventListener("cancel", (event) => { if (repositoryManager.busy) event.preventDefault(); });
$("manage-repo-rename").addEventListener("submit", (event) => {
  event.preventDefault();
  if (!$("manage-repo-save").disabled) void runRepositoryChange(renameManagedRepository);
});
for (const [id, mode] of [["unregister-repo", "unregister"], ["remove-repo-git", "remove_git"]]) {
  $(id).addEventListener("click", async () => {
    await runRepositoryChange((entry) => previewManagedRepositoryRemoval(entry, mode));
    if (repositoryManager.plan) $(mode === "remove_git" ? "manage-repo-confirm" : "manage-repo-back").focus();
  });
}
$("manage-repo-back").addEventListener("click", () => {
  const trigger = repositoryManager.plan?.mode === "remove_git" ? "remove-repo-git" : "unregister-repo";
  repositoryManager.plan = null;
  alertLine("manage-repo-error");
  updateRepositoryManager();
  $(trigger).focus();
});
$("manage-repo-review").addEventListener("submit", (event) => {
  event.preventDefault();
  if (!$("manage-repo-apply").disabled) void runRepositoryChange(applyManagedRepositoryRemoval);
});
