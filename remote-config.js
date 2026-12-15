"use strict";

const remoteConfig = { view: null, preview: null, pending: false };
const remoteDialog = $("remote-config-dialog");

function resetRemotePreview() {
  remoteConfig.preview = null;
  $("remote-config-plan").hidden = true;
  $("remote-config-submit").textContent = "预览配置";
  alertLine("remote-config-error");
}

$("open-remote-config").addEventListener("click", () => {
  const view = state.view;
  if (!view || state.loadPending || remoteConfig.pending) return;
  remoteConfig.view = view;
  $("remote-config-form").reset();
  resetRemotePreview();
  $("remote-config-repository").textContent = view.repository.label + " · " + view.repository.path;
  remoteDialog.showModal();
});
$("remote-config-name").addEventListener("input", resetRemotePreview);
$("remote-config-url").addEventListener("input", resetRemotePreview);
remoteDialog.addEventListener("cancel", (event) => { if (remoteConfig.pending) event.preventDefault(); });

$("remote-config-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (remoteConfig.pending || !remoteConfig.view) return;
  const { repository, selected } = remoteConfig.view;
  if (state.view?.repository.id !== repository.id) {
    resetRemotePreview();
    alertLine("remote-config-error", "当前仓库已切换，请重新打开配置窗口。");
    return;
  }
  const preview = remoteConfig.preview;
  remoteConfig.pending = true;
  alertLine("remote-config-error");
  const controls = ["remote-config-submit", "remote-config-name", "remote-config-url", "close-remote-config"];
  for (const id of controls) $(id).disabled = true;
  $("remote-config-submit").textContent = preview ? "正在保存…" : "正在校验…";
  try {
    if (!preview) {
      const result = await call("preview_remote_add", {
        repo_id: repository.id, name: $("remote-config-name").value, url: $("remote-config-url").value,
      });
      remoteConfig.preview = result;
      $("remote-config-detail").textContent = result.repository + " · " + result.path + "\n" + result.name + " → " + result.url;
      $("remote-config-plan").hidden = false;
    } else {
      const result = await call("add_remote", {review_id: preview.review_id});
      remoteDialog.close();
      resetRemotePreview();
      await loadRepo(repository.id, selected.name);
      if (state.view?.repository.id === repository.id) {
        alertLine("remote-config-success", "已添加远程 " + result.name + "。可在操作计划里单独勾选 Push。");
      }
    }
  } catch (error) {
    resetRemotePreview();
    alertLine("remote-config-error", message(error), {stage: "配置远程", repository, branch: selected.name});
  } finally {
    remoteConfig.pending = false;
    for (const id of controls) $(id).disabled = false;
    $("remote-config-submit").textContent = remoteConfig.preview ? "确认添加远程" : "预览配置";
  }
});
