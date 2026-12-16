# Git Management Dashboard

在 [Magpie](https://usemagpie.ai/) 里管理本机 Git 仓库。选好文件，核对分支和推送目标，再确认执行。你也可以让 AI 起草提交说明，或在合并前逐个审阅冲突。

[安装看板](#在-macos-上安装) · [试一次提交](#试一次提交) · [可选功能](#按需启用的功能) · [常见问题](#常见问题)

## 能做什么

- **管理多个仓库**　扫描项目目录，批量导入已有仓库，或为新项目初始化 Git。切换仓库和分支，查看工作树、远程同步状态和任务记录。
- **提交与推送**　按文件选择改动，添加共同作者。可以只在本机提交，也可以在同一份计划里确认推送到哪个远程分支。
- **整合分支**　比较本地或远程分支，逐个处理冲突。想先试跑合并结果时，可以生成独立的本地审阅分支。
- **准备发布**　从变更日志或提交历史生成发布说明，保存为 GitHub Release 草稿，或确认后公开发布。

## 在 macOS 上安装

看板由两部分组成。**私有 Artifact** 显示操作界面，**本机 MCP 服务** 运行 Git 命令。每位使用者都需要在自己的电脑上配置这两部分。直接打开 `index.html` 或公开分享链接无法访问本机 Git。

准备好 Magpie、可使用 Magpie Artifacts 的 Agent（如 Codex）、Python 3.9 或更高版本和 Git。下文假设 Magpie 安装在「应用程序」目录。Python 服务只用标准库，前端无需构建。

### 1. 注册本机 Git 服务

从 GitHub 克隆仓库，或选择 **Code → Download ZIP** 并解压。把项目放到准备长期保留的目录，在包含 `server.py` 的目录中打开终端。先确认下面两条命令能显示版本号。

```sh
/usr/bin/python3 --version
/usr/bin/git --version
```

阅读源码并确认信任这个项目后，运行以下命令。它会把当前目录下 `server.py` 的绝对路径写入 Magpie 的本机配置。

```sh
/Applications/magpie.app/Contents/MacOS/magpie library mcp add git-dashboard \
  /usr/bin/python3 -B "$PWD/server.py" agents=none call-timeout=240 --local
```

在 **Library → MCP** 中确认已出现 `git-dashboard`。保留这个名称，**不用为它勾选任何 Agent**。看板会单独请求授权。Magpie 会按需启动服务，无需在终端一直运行 Python。

### 2. 创建自己的私有 Artifact

在 **Library → MCP** 中为 Codex 或你使用的 Agent 启用 **Magpie Artifacts**（`magpie-artifacts`）。重启该 Agent，用它打开项目目录，然后发送下面的指令。它会读取本文的[发布配置](#artifact-发布配置)，你只需要复制这段话。

```text
请按照当前项目 README 的「Artifact 发布配置」，用 Magpie Artifacts 的
publish_artifact 在我的电脑上新建一个私有 Artifact。只添加清单指定的前端文件，
不要发布整个目录，不要调用 share_artifact，也不要执行任何 Git 操作。
完成后请给我本机打开地址。
```

### 3. 连接第一个仓库

1. 打开 Agent 返回的本机地址，或在 **Work → Artifacts** 中打开 **Git Management**。
2. 点击「连接」，核对并允许 `git-dashboard` 的工具权限。首次使用看到「还没有本机仓库」就说明服务已连通。
3. 点击「添加仓库 → 导入已有仓库」，从访达拖入仓库、上级文件夹或项目中的文件，也可以点「选择文件或文件夹」多选。看板会自动扫描，选中文件时从它所在的目录开始。也可手动填写路径，例如 `~/Projects/my-app`，每行一条，再点「扫描项目」。
4. 勾选要管理的仓库，再点「导入选中项目」。核对分支和文件变更即可完成验证，无需提交或推送。

「初始化仓库」一次只能选择或拖入一个文件夹。核对目录与初始分支并确认后才会创建 `.git`。

导入后可用「管理仓库」修改显示名称，或仅从面板移除登记。选择「移除本机 Git」后，需要输入仓库显示名称确认。独立仓库的 `.git` 会移到同一磁盘上的 `.state/removed-git/`，项目文件和远程仓库保留。恢复时，将页面显示的 `git-metadata` 目录移回原项目并命名为 `.git`，然后重新导入。有关联工作树、子模块或外置 Git 元数据的仓库可仅从面板移除。

选择框由本机服务通过 macOS 自带的 `osascript` 打开。浏览器只给出文件名时，服务在放下项目时核对本次拖放的文件 URL 和名称。无法匹配时会请你在系统选择框中重新选择。选择和拖放均不上传文件内容。

## 试一次提交

假设你刚改完 `README.md`，暂存区里还有一份没写完的 `dashboard.js`。这次只想提交文档，可以这样做。

1. 选中仓库和当前工作分支，在「操作计划」里只勾选 **Commit**。
2. 在「选择提交文件」里只勾选 `README.md`。对照「暂存区」和「工作区」两列，填好提交标题和描述，或留空让 AI 补全。
3. 点击「预览计划」，核对分支、文件列表和提交文案。只想熟悉流程的话，可以在这里关闭预览。
4. 点击「确认并执行」。提交成功后，`dashboard.js` 仍留在暂存区，这次提交也不会推送到远程。

> **看板按整个文件提交。** 如果 `README.md` 里只有部分改动已暂存，提交仍会包含它在工作树中的全部改动。预览后若所选文件或暂存区发生变化，看板会要求重新预览。

文件较多时，可以按路径筛选。「全选匹配项」只勾选当前匹配的可选文件，其他已选文件仍会进入计划。清空筛选框可以核对完整选择。

在 **Commit → 文案提示词** 可以设置所有仓库共用的写法，也可以关联当前仓库里的提交规范。填写项目内相对路径，点「查看文件」确认后保存。生成时读取当前分支的文件，项目规范优先于通用写法。

## 按需启用的功能

| 功能 | 需要的配置 |
| --- | --- |
| 推送到远程 | 确保本机 Git 已配置可用的 HTTPS 凭据或 SSH 密钥。服务不会弹出终端密码提示。 |
| 创建 GitHub Release | 配置 GitHub 远程仓库，安装 GitHub CLI 并用 `gh auth status` 确认登录。检查 GitHub Actions 工作流还会用到 `/usr/bin/ruby`。 |
| AI 提交文案和冲突建议 | 在 Magpie 中配置可用的模型。手动填写提交标题和描述可以跳过文案生成。 |
| AI 检查并忽略 Agent 文件 | 需要在 Codex 中配置本机 Magpie 网关，并能访问 [agent_review.py](agent_review.py) 中列出的模型。 |
| 构建安装包 | 内置构建流程仅适用于指定目录下的 WhiskyMac 项目，普通仓库无需配置。 |

### 将已确认的计划交给 Codex

仅提交或推送代码时可以跳过这一步。要让 Codex 接手已确认的计划，在同一个项目目录执行以下命令，然后重启 Codex。

```sh
/Applications/magpie.app/Contents/MacOS/magpie library mcp add git-dashboard-agent \
  /usr/bin/python3 -B "$PWD/server.py" --agent agents=codex call-timeout=120 --local
```

`git-dashboard-agent` 只提供 `start_job` 和 `get_job`，用来启动已确认的计划和查询进度。两个服务应指向同一个 `server.py`，以便读取同一份任务记录。仅包含 Commit 或 Push 的计划会在点击「确认并执行」后直接在本机运行。

在 Commit 的提交信息中勾选「跳过测试，直接提交」，组合计划也会在确认后直接交给本机服务执行，跳过额外的本地项目测试。该选项按仓库记住。计划中的构建、文件审核和远程 CI 各自照常运行。

## Artifact 发布配置

<details>
<summary>展开查看第 2 步使用的文件清单和 MCP 工具权限</summary>

供执行第 2 步的 Agent 使用。调用 `publish_artifact` 时将 `file_path` 设为项目根目录下 `index.html` 的绝对路径。`files` 只包含以下键，每个值填写对应文件的本机绝对路径。

- `style.css`
- `dashboard.js`
- `integration-ui.js`
- `special-git.js`
- `model-settings.js`
- `remote-config.js`
- `commit-prompt.js`
- `repository-manager.js`
- `icons/git-management.png`

将下列 JSON 作为 `capabilities` 参数。权限管理由 Magpie 内置提供。页面只调用 `git-dashboard`，无需给页面添加 `git-dashboard-agent`。

```json
{
  "db": { "rules": [
    { "path": "settings", "read": "owner", "write": "owner" },
    { "path": "settings/preferences", "read": "owner", "write": "owner" },
    { "path": "settings/model-routing", "read": "owner", "write": "owner" },
    { "path": "settings/commit-prompts", "read": "owner", "write": "owner" }
  ] },
  "user": {},
  "comments": {},
  "sample": {},
  "mcp": {
    "servers": [{
      "server": "git-dashboard",
      "tools": [
        "list_repositories", "register_repository", "pick_project_paths", "preview_project_import", "import_projects",
        "rename_repository", "preview_repository_removal", "remove_repository",
        "preview_repository_init", "initialize_repository", "inspect_repository", "repository_sync",
        "preview_remote_add", "add_remote", "list_github_remote_owners", "preview_github_remote", "create_github_remote",
        "review_agent_files", "list_dashboard_models", "run_dashboard_model", "git_diagnostic_context",
        "preview_notes", "describe_commit_selection", "commit_prompt_context",
        "resolve_coauthor", "integration_sources", "analyze_integration",
        "integration_file", "preview_integration", "prepare_plan", "confirm_plan",
        "review_waiting_job", "start_job", "get_job", "list_jobs"
      ]
    }]
  }
}
```

</details>

## 常见问题

**Mac 上安装的网页应用仍显示字母 G？** 在访达中选中「Git Management」应用，按 ⌘I 打开「显示简介」，把 [Git Management.icns](icons/Git%20Management.icns) 拖到窗口左上角的小图标上。

**Agent 找不到 `publish_artifact`？** 在 [Magpie Library](https://usemagpie.ai/docs/library) 中确认已把 `magpie-artifacts` 分配给当前 Agent。若列表中没有该服务，可添加同名 stdio 服务，命令为 `/Applications/magpie.app/Contents/MacOS/magpie`，参数依次为 `mcp` 和 `artifacts`。保存后重启 Agent。

**显示「本机服务连接失败」？** 确认打开的是本机私有页面，并检查 `git-dashboard` 的名称、Python 路径和 `server.py` 路径。如果提示 `MCP hub is off`，在 **Library → MCP** 打开 [MCP router](https://usemagpie.ai/docs/mcp-router)，再重新连接。

**拉取更新后界面没有变化？** Magpie 保存的是发布时的页面副本。让 Agent 先用 `read_artifact` 读取自己的私有 Artifact，再按上面的配置带上原 `id` 和当前 `version` 重新发布。Python 代码更新后需重启本机 MCP 服务。

## 数据与隐私

- 仓库路径、任务和审核记录默认保存在本项目的 `.state/`。该目录已列入 [`.gitignore`](.gitignore)。公开源码或手工打包时，请排除整个 `.state/`，也不要附带个人的 Magpie 或 Codex 配置。
- 看板将分支选择等偏好写入 Artifact 的 `settings/preferences`。建议保留私有页面，向他人分发源码。
- 使用 AI 功能时，提交文案会用到文件名、变更统计和你关联的提交规范，冲突建议会用到文件内容，Agent 文件检查会用到候选文本片段。这些数据可能发送给所配置的模型服务商。

## 那这个仓库归谁管？

归它自己。这个项目也会用自己的看板管理 Git。

所以，哪天要是修了一个「无法提交」的 bug，我就用它来提交这次修复。

**成功了，算验收。失败了，算复现。**
