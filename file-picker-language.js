"use strict";

const pickerCopy = {
  changes: ["文件变更", "檔案變更", "Changed files"],
  chooseCommit: ["选择提交文件", "選擇提交檔案", "Select files to commit"],
  ignoreRules: ["忽略规则", "忽略規則", "Ignore rules"],
  ignoreSelected: ["忽略所选", "忽略所選", "Ignore selected"],
  filter: ["筛选文件路径", "篩選檔案路徑", "Filter file paths"],
  path: ["文件路径", "檔案路徑", "File path"],
  index: ["暂存区", "暫存區", "Index"],
  worktree: ["工作区", "工作區", "Working tree"],
  selectAll: ["全选", "全選", "Select all"],
  deselectAll: ["取消全选", "取消全選", "Deselect all"],
  selectMatches: ["全选匹配项", "全選符合項目", "Select all matches"],
  deselectMatches: ["取消匹配项", "取消選取符合項目", "Deselect matches"],
  selected: ["已选 {0} / {1}", "已選 {0} / {1}", "{0} of {1} selected"],
  hiddenSelected: ["还有 {0} 个已选文件未显示，清空筛选", "還有 {0} 個已選檔案未顯示，清除篩選", "{0} selected outside this filter · Clear filter"],
  matchCount: ["{0} 项", "{0} 項", "{0} matching"],
  noMatch: ["没有匹配的文件", "沒有符合的檔案", "No matching files"],
  completeFile: ["按工作树中的完整文件提交，包含同一文件的未暂存改动。", "提交工作樹中的完整檔案，包含同一檔案尚未暫存的變更。", "Commits include the full working copy of each selected file, including unstaged changes."],
  clean: ["工作树干净", "工作樹乾淨", "Working tree is clean"],
  unchecked: ["此分支尚未检出", "此分支尚未檢出", "This branch is not checked out"],
  noChanges: ["{0} 没有待提交的改动", "{0} 沒有待提交的變更", "No changes to commit on {0}"],
  inspectBranch: ["切换到有工作树的分支以查看文件变更。", "切換到有工作樹的分支以查看檔案變更。", "Select a checked-out branch to see changed files."],
  protected: ["受保护", "受保護", "Protected"],
  modified: ["修改", "修改", "Modified"],
  added: ["新增", "新增", "Added"],
  deleted: ["删除", "刪除", "Deleted"],
  typeChanged: ["类型变化", "類型變更", "Type changed"],
  conflict: ["冲突", "衝突", "Conflict"],
  untracked: ["未跟踪", "未追蹤", "Untracked"],
  addProject: ["添加项目", "加入專案", "Add project"],
  addMode: ["添加项目方式", "加入專案的方式", "How to add a project"],
  import: ["导入已有仓库", "匯入現有儲存庫", "Import existing repositories"],
  init: ["初始化仓库", "初始化儲存庫", "Initialize repository"],
  close: ["关闭", "關閉", "Close"],
  dropFolder: ["拖入一个项目文件夹", "拖入一個專案資料夾", "Drop a project folder"],
  dropItems: ["拖入文件夹或文件", "拖入資料夾或檔案", "Drop folders or files"],
  initHelp: ["确认后才会创建 .git", "確認後才會建立 .git", "Creates .git after confirmation"],
  importHelp: ["可多选，文件按所在目录扫描", "可複選，檔案會從所在目錄開始掃描", "Select multiple items. Files are scanned from their parent folders."],
  browseFolder: ["选择文件夹", "選擇資料夾", "Choose folder"],
  browseItems: ["选择文件或文件夹", "選擇檔案或資料夾", "Choose files or folders"],
  waitDrop: ["正在读取拖入的路径…", "正在讀取拖入的路徑…", "Reading dropped paths…"],
  waitChooser: ["请在系统选择框中选择项目…", "請在系統視窗中選擇專案…", "Choose projects in the system file picker…"],
  dropOne: ["请只拖入一个项目文件夹。", "請只拖入一個專案資料夾。", "Drop one project folder."],
  dropLimit: ["请拖入 1 至 50 个文件夹或文件。", "請拖入 1 至 50 個資料夾或檔案。", "Drop 1 to 50 folders or files."],
  localItems: ["请选择本机文件夹或文件，或粘贴绝对路径。", "請選擇本機資料夾或檔案，或貼上絕對路徑。", "Choose local folders or files, or paste absolute paths."],
  pathLimit: ["每次最多扫描 50 条路径，请先移除部分路径。", "每次最多掃描 50 條路徑，請先移除部分路徑。", "You can scan up to 50 paths at a time. Remove some paths and try again."],
  pickError: ["无法选择项目。{0} 也可以手动输入路径。", "無法選擇專案。{0} 也可以手動輸入路徑。", "Could not choose projects. {0} You can also enter paths manually."],
};

let pickerLanguage = 0;

function pickerText(key, ...values) {
  return pickerCopy[key][pickerLanguage].replace(/\{(\d+)\}/g, (_, index) => values[index]);
}

function setPickerLanguage(preferred) {
  const language = (preferred || navigator.language || "en").replace(/_/g, "-").toLowerCase();
  pickerLanguage = /^zh(?:-|$)/.test(language) ? (/^zh-(?:hant|tw|hk|mo)(?:-|$)/.test(language) ? 1 : 0) : 2;
  const lang = ["zh-Hans", "zh-Hant", "en"][pickerLanguage];
  for (const id of ["files-details", "pick-project", "pick-status", "file-filter"]) document.getElementById(id).lang = lang;
  for (const element of document.querySelectorAll("[data-picker-text]")) {
    element.lang = lang;
    element.textContent = pickerText(element.dataset.pickerText);
  }
  for (const element of document.querySelectorAll("[data-picker-label]")) {
    element.lang = lang;
    const text = pickerText(element.dataset.pickerLabel);
    element.setAttribute("aria-label", text);
    if (element.hasAttribute("placeholder")) element.setAttribute("placeholder", text);
  }
}
