"use strict";

const dashboardModels = { ref: null, saved: {}, catalog: null, saving: false, loading: false };
const fileEffortOrder = ["high", "xhigh", "max", "ultra"];
const configurableModelTasks = ["command", "commit"];

async function loadDashboardModelSettings(db) {
  dashboardModels.ref = db.doc("settings/model-routing");
  try {
    const snapshot = await dashboardModels.ref.get();
    if (snapshot.exists) dashboardModels.saved = snapshot.data() || {};
  } catch (error) {
    alertLine("banner", "模型设置读取失败。 " + message(error));
  }
}

function modelFor(task) {
  return dashboardModels.saved[task] || { model: "", effort: "" };
}

function modelCaption(selection) {
  return selection.model ? [selection.model, selection.effort || "默认档位"].join(" · ") : "Magpie 默认";
}

async function askDashboardModel(task, prompt, selection = modelFor(task === "commit" ? "commit" : "command")) {
  if (selection.model) return call("run_dashboard_model", {
    task, prompt, model: selection.model, effort: selection.effort || "",
  });
  try {
    if (!state.sample?.json) throw Error("Magpie 默认模型不可用，请在「模型设置」选择一个模型。");
    return await state.sample.json(prompt);
  } catch (error) {
    throw Object.assign(Error(message(error)), {code: "magpie_request_failed"});
  }
}

function modelOptions(select, values, current) {
  const available = values.map((item) => ({...item}));
  if (current && !available.some((item) => item.id === current)) {
    available.unshift({id: current, label: current + "（当前不可用）"});
  }
  options(select, available, current);
}

function selectTaskEffort(task, current) {
  const model = $("model-" + task).value;
  const entry = dashboardModels.catalog.models.find((item) => item.id === model);
  const effort = $("effort-" + task);
  modelOptions(effort, [{id: "", label: "模型默认"}, ...(entry?.efforts || []).map((id) => ({id, label: id}))], current);
  effort.disabled = !entry?.efforts.length;
}

function fileModelChoices() {
  return dashboardModels.catalog.models.filter((item) => item.efforts.some((level) => fileEffortOrder.includes(level)));
}

function namedModels(items) {
  return items.map((item) => ({id: item.id, label: item.id === item.label ? item.id : item.id + " · " + item.label}));
}

function sharedFileEfforts() {
  const choices = fileModelChoices();
  return fileEffortOrder.filter((effort) => [0, 1, 2].every((n) =>
    choices.find((item) => item.id === $("model-files-" + n).value)?.efforts.includes(effort)));
}

function updateFileEfforts(current) {
  const allowed = sharedFileEfforts();
  for (const n of [0, 1, 2]) {
    const effort = $("effort-files-" + n);
    modelOptions(effort, [{id: "", label: "请选择档位"}, ...allowed.map((id) => ({id, label: id}))], current[n]);
  }
  $("model-settings-status").textContent = allowed.length ? "" : "所选文件模型没有共同的 high 或更高档位。";
}

function paintModelSettings(value) {
  const { models, defaults } = dashboardModels.catalog;
  for (const task of configurableModelTasks) {
    const selection = value[task] || defaults[task];
    modelOptions($("model-" + task), [{id: "", label: "Magpie 默认"}, ...namedModels(models)], selection.model);
    selectTaskEffort(task, selection.effort);
  }
  const files = value.files || defaults.files;
  const fileModels = namedModels(fileModelChoices());
  for (const n of [0, 1, 2]) modelOptions($("model-files-" + n), fileModels, files.models[n]);
  updateFileEfforts(files.efforts);
}

async function openModelSettings() {
  const dialog = $("model-settings-dialog");
  if (!dialog.open) dialog.showModal();
  if (dashboardModels.loading || dashboardModels.saving) return;
  dashboardModels.loading = true;
  $("model-settings-fields").disabled = true;
  $("save-model-settings").disabled = true;
  $("reset-model-settings").disabled = true;
  $("refresh-model-catalogue").disabled = true;
  $("model-settings-status").textContent = "正在读取 Magpie 模型…";
  alertLine("model-settings-error");
  try {
    dashboardModels.catalog = await call("list_dashboard_models", {}, true);
    paintModelSettings(dashboardModels.saved);
    $("model-settings-fields").disabled = false;
    $("save-model-settings").disabled = !dashboardModels.ref;
    $("reset-model-settings").disabled = false;
  } catch (error) {
    $("model-settings-status").textContent = "";
    alertLine("model-settings-error", error);
  } finally {
    dashboardModels.loading = false;
    $("refresh-model-catalogue").disabled = false;
  }
}

function readModelSettingsForm() {
  const settings = {};
  for (const task of configurableModelTasks) {
    const model = $("model-" + task).value;
    const effort = $("effort-" + task).value;
    const entry = dashboardModels.catalog.models.find((item) => item.id === model);
    if (model && (!entry || (effort && !entry.efforts.includes(effort)))) throw Error("请重新选择不可用的模型或思考档位。");
    settings[task] = {model, effort: model ? effort : ""};
  }
  const efforts = [0, 1, 2].map((n) => $("effort-files-" + n).value);
  const shared = sharedFileEfforts();
  if (efforts.some((id, n) => !shared.includes(id) || (n > 0 && fileEffortOrder.indexOf(id) < fileEffortOrder.indexOf(efforts[n - 1])))) {
    throw Error("请为文件复核选择模型共同支持、由低到高的三档思考深度。");
  }
  settings.files = {models: [0, 1, 2].map((n) => $("model-files-" + n).value), efforts};
  return settings;
}

$("open-model-settings").addEventListener("click", openModelSettings);
$("refresh-model-catalogue").addEventListener("click", openModelSettings);
$("reset-model-settings").addEventListener("click", () => {
  paintModelSettings(dashboardModels.catalog.defaults);
  alertLine("model-settings-error");
});
for (const task of configurableModelTasks) {
  $("model-" + task).addEventListener("change", () => selectTaskEffort(task, ""));
}
for (const n of [0, 1, 2]) {
  $("model-files-" + n).addEventListener("change", () => {
    const values = [0, 1, 2].map((i) => $("effort-files-" + i).value);
    const allowed = sharedFileEfforts();
    updateFileEfforts(values.map((id) => allowed.includes(id) ? id : ""));
  });
}
$("model-settings-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (dashboardModels.saving || dashboardModels.loading || !dashboardModels.ref) return;
  alertLine("model-settings-error");
  try {
    const value = readModelSettingsForm();
    dashboardModels.saving = true;
    $("save-model-settings").disabled = true;
    $("model-settings-fields").disabled = true;
    await dashboardModels.ref.set(value);
    dashboardModels.saved = value;
    $("model-settings-dialog").close();
  } catch (error) {
    alertLine("model-settings-error", message(error));
  } finally {
    dashboardModels.saving = false;
    $("save-model-settings").disabled = false;
    $("model-settings-fields").disabled = false;
  }
});
