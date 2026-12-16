"use strict";

const remoteConfig = { view: null, preview: null, pending: false, loadingOwners: false };
const remoteDialog = $("remote-config-dialog");

function creatingGitHubRemote() {
  return $("remote-config-mode").value === "create";
}

function updateRemoteControls() {
  const creating = creatingGitHubRemote();
  $("remote-config-submit").disabled = remoteConfig.pending ||
    (creating && (remoteConfig.loadingOwners || !$("remote-github-owner").value));
  $("remote-config-submit").textContent = remoteConfig.pending
    ? remoteConfig.preview ? (creating ? "正在创建并关联…" : "正在保存…") : "正在校验…"
    : remoteConfig.preview ? (creating ? "确认创建并关联" : "确认添加远程") : "预览配置";
  $("remote-config-existing").hidden = creating;
  $("remote-config-existing").disabled = creating || remoteConfig.pending;
  $("remote-config-create").hidden = !creating;
  $("remote-config-create").disabled = !creating || remoteConfig.pending;
  $("remote-github-owner").disabled = remoteConfig.loadingOwners;
  $("remote-github-refresh").disabled = remoteConfig.loadingOwners;
  for (const id of ["remote-config-mode", "remote-config-name", "close-remote-config"]) {
    $(id).disabled = remoteConfig.pending;
  }
}

function resetRemotePreview() {
  remoteConfig.preview = null;
  $("remote-config-plan").hidden = true;
  alertLine("remote-config-error");
  updateRemoteControls();
}

async function loadRemoteOwners() {
  if (remoteConfig.loadingOwners) return;
  const select = $("remote-github-owner");
  const previous = select.value;
  select.replaceChildren();
  remoteConfig.loadingOwners = true;
  $("remote-github-account").textContent = "正在读取 GitHub 登录和组织…";
  alertLine("remote-config-error");
  updateRemoteControls();
  try {
    const result = await call("list_github_remote_owners", {}, true);
    options(select, result.owners.map((item) => ({
      id: item.login, label: item.login + (item.kind === "personal" ? "（个人）" : "（组织）"),
    })), result.owners.some((item) => item.login === previous) ? previous : result.account.login);
    $("remote-github-account").textContent = "当前 GitHub 登录 " + result.account.login + (result.notice ? " · " + result.notice : "");
  } catch (error) {
    $("remote-github-account").textContent = "";
    if (remoteDialog.open && creatingGitHubRemote()) {
      alertLine("remote-config-error", message(error), {stage: "读取 GitHub 登录", repository: remoteConfig.view?.repository});
    }
  } finally {
    remoteConfig.loadingOwners = false;
    updateRemoteControls();
  }
}

function showRemotePreview(preview, creating) {
  $("remote-config-plan-title").textContent = creating ? "创建空的 GitHub 仓库并关联到本机" : "将添加到本机 Git 配置";
  const details = [preview.repository + " · " + preview.path];
  if (creating) details.push(preview.slug + (preview.visibility === "public" ? " · 公开" : " · 私有"));
  details.push(preview.name + " → " + preview.url);
  $("remote-config-detail").textContent = details.join("\n");
  $("remote-config-plan").hidden = false;
}

$("open-remote-config").addEventListener("click", () => {
  const view = state.view;
  if (!view || state.loadPending || remoteConfig.pending) return;
  remoteConfig.view = view;
  $("remote-config-form").reset();
  $("remote-github-created").hidden = true;
  $("remote-github-owner").replaceChildren();
  $("remote-github-name").value = (view.repository.path.split("/").pop() || "")
    .replace(/[^a-zA-Z0-9_.-]+/g, "-").replace(/\.git$/i, "").replace(/^[-.]+|[-.]+$/g, "").slice(0, 100);
  resetRemotePreview();
  $("remote-config-repository").textContent = view.repository.label + " · " + view.repository.path;
  remoteDialog.showModal();
});
$("remote-config-mode").addEventListener("change", () => {
  resetRemotePreview();
  if (creatingGitHubRemote()) void loadRemoteOwners();
});
$("remote-github-refresh").addEventListener("click", () => {
  resetRemotePreview();
  void loadRemoteOwners();
});
for (const id of ["remote-config-name", "remote-config-url", "remote-github-name"]) {
  $(id).addEventListener("input", resetRemotePreview);
}
for (const id of ["remote-github-owner", "remote-github-visibility", "remote-github-protocol"]) {
  $(id).addEventListener("change", resetRemotePreview);
}
remoteDialog.addEventListener("cancel", (event) => { if (remoteConfig.pending) event.preventDefault(); });

$("remote-config-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (remoteConfig.pending || !remoteConfig.view || $("remote-config-submit").disabled) return;
  const { repository, selected } = remoteConfig.view;
  if (state.view?.repository.id !== repository.id) {
    resetRemotePreview();
    alertLine("remote-config-error", "当前仓库已切换，请重新打开配置窗口。");
    return;
  }
  const creating = creatingGitHubRemote();
  const preview = remoteConfig.preview;
  remoteConfig.pending = true;
  alertLine("remote-config-error");
  updateRemoteControls();
  try {
    if (!preview) {
      const target = {repo_id: repository.id, name: $("remote-config-name").value};
      const result = creating ? await call("preview_github_remote", {
        ...target, owner: $("remote-github-owner").value, repository_name: $("remote-github-name").value,
        visibility: $("remote-github-visibility").value, protocol: $("remote-github-protocol").value,
      }) : await call("preview_remote_add", {...target, url: $("remote-config-url").value});
      remoteConfig.preview = result;
      showRemotePreview(result, creating);
      return;
    }
    const result = await call(creating ? "create_github_remote" : "add_remote", {review_id: preview.review_id});
    if (creating && !result.linked) {
      $("remote-config-mode").value = "existing";
      $("remote-config-url").value = result.url;
      resetRemotePreview();
      $("remote-github-created").href = result.html_url;
      $("remote-github-created").hidden = false;
      alertLine("remote-config-error", "GitHub 已创建 " + result.slug + "，但本机远程未关联。"
        + result.error + " 已填入克隆地址，可重新预览关联。");
      return;
    }
    remoteDialog.close();
    resetRemotePreview();
    await loadRepo(repository.id, selected.name);
    if (state.view?.repository.id === repository.id) {
      const status = creating ? "已创建 " + result.slug + " 并关联为 " + result.name + "。"
        : "已添加远程 " + result.name + "。";
      alertLine("remote-config-success", status + "可在操作计划里单独勾选 Push。");
      if (creating) {
        const link = node("a", "在 GitHub 查看");
        link.href = result.html_url;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        $("remote-config-success").append(" ", link);
      }
    }
  } catch (error) {
    resetRemotePreview();
    alertLine("remote-config-error", message(error), {
      stage: creating ? "新建 GitHub 仓库" : "配置远程", repository, branch: selected.name,
    });
  } finally {
    remoteConfig.pending = false;
    updateRemoteControls();
  }
});
