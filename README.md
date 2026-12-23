# Git Management Dashboard

[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](LICENSE)

Git新手的救命工具

在 [Magpie](https://github.com/yetone/magpie) 里管理本机 Git 仓库。从初始化项目、挑选提交文件，到新建 GitHub 仓库、推送分支和发布版本，每一步都能先看计划，再确认执行。

[安装看板](#在-macos-上安装) · [试一次提交](#试一次提交) · [推送到 GitHub](#配置远程与首次推送) · [AI 设置](#设置-ai-任务) · [更新看板](#更新已有看板) · [常见问题](#常见问题)

## 能做什么

- **管理多个仓库**　从访达拖入文件夹，批量导入项目。选中分支后即可查看本地变更，远程同步状态在后台更新。
- **提交与推送**　对照暂存区和工作区，按路径筛选文件，添加共同作者。可以先在本机提交，也可以一并审核推送目标。
- **整合分支**　比较本地或远程分支，逐个处理冲突。想先验证结果时，可以新建本地审阅分支。
- **排查 Git 问题**　让 AI 解释忽略规则和报错，继续追问，或预览请求后交给 Codex 处理。
- **准备发布**　从变更日志或提交历史生成发布说明，保存 GitHub Release 草稿，再从执行记录中继续发布。

## 在 macOS 上安装

看板由两部分组成。**私有 Artifact** 显示操作界面，**本机 MCP 服务** 运行 Git 命令。每位使用者都需要在自己的电脑上配置这两部分。直接打开 `index.html` 或公开分享链接无法访问本机 Git。

准备好 [Magpie](https://github.com/yetone/magpie)、可使用 Magpie Artifacts 的 Agent（如 Codex）、Python 3.9 或更高版本和 Git。下文假设 Magpie 安装在「应用程序」目录。Python 服务只用标准库，前端无需构建。

### 1. 注册本机 Git 服务

在准备长期保留看板的目录里克隆仓库。也可以选择 **Code → Download ZIP** 并解压，然后在包含 `server.py` 的目录中打开终端，直接检查 Python 和 Git 版本。

```sh
git clone https://github.com/PetaHertZ-Studio/GitManager.git
cd GitManager
```

确认以下命令都能显示版本号。

```sh
/usr/bin/python3 --version
/usr/bin/git --version
```

阅读源码并确认信任这个项目后，运行以下命令。它会把当前目录下 `server.py` 的绝对路径写入 Magpie 的本机配置。

```sh
/Applications/magpie.app/Contents/MacOS/magpie library mcp add git-dashboard \
  /usr/bin/python3 -B "$PWD/server.py" agents=none call-timeout=240 idle=never --local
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
3. 点击「添加仓库 → 导入已有仓库」，从访达拖入项目文件夹，看板会自动扫描。也可以点「选择文件或文件夹」多选，或手动填写路径（如 `~/Projects/my-app`，每行一条）后点「扫描项目」。
4. 勾选要管理的仓库，点「导入选中项目」。看到分支和文件变更就完成了安装。

如果项目还没有 Git 仓库，选择「添加仓库 → 初始化仓库」。拖入一个已有文件夹，点「预览初始化」，核对目录与初始分支后点「确认初始化」。这一步只在本机创建并登记仓库。

点击顶部的仓库名，按名称或目录搜索，或用「有改动」筛选登记目录中有变更的仓库。右侧刷新按钮可重新读取列表状态。「目标分支」支持搜索分支名和上游。两个菜单都可以用 ↑ ↓ 移动、Enter 选择、Esc 收起。

<details>
<summary>批量扫描、修改显示名称和移除仓库</summary>

一次可以扫描最多 50 条路径。拖入上级目录会向下查找最多三层，拖入文件则从所在目录开始。浏览器无法提供完整路径时，本机服务会核对拖放信息，必要时通过 macOS 的 `osascript` 打开选择框，请你重新选择。拖放和选择文件都不会上传文件内容。

在「管理仓库」中修改显示名称只影响看板。移除前请等正在执行的任务结束。移除登记会使该仓库尚未启动的已确认计划失效。

| 操作 | 对本机仓库的影响 |
| --- | --- |
| 仅从面板移除 | 保留 Git 历史、项目文件和远程配置，随时可以重新导入。 |
| 移除本机 Git | 输入显示名称确认后，整个 `.git` 目录会移到看板的恢复目录。工作目录中的文件和 GitHub 上的仓库保留。 |

第二种操作要求 Git 元数据和恢复目录位于同一磁盘。有关联工作树、子模块或外置 Git 元数据的仓库可选择「仅从面板移除」。

**需要恢复时**，先确认原项目目录中没有新的 `.git`，再将看板给出的 `.state/removed-git/<记录编号>/git-metadata` 移回原项目根目录，改名为 `.git` 并重新导入。恢复前请保留看板的 `.state/` 目录。

</details>

## 试一次提交

假设你刚改完 `README.md`，暂存区里还有一份没写完的 `dashboard.js`。这次只想提交文档，可以这样做。

1. 选中仓库和已检出到工作树的目标分支，在「操作计划」里只勾选 **Commit**。点击「本地分支」中的分支只会切换看板的操作目标，不会执行检出。
2. 在「选择提交文件」里只勾选 `README.md`。对照「暂存区」和「工作区」两列，填好提交标题和描述，或留空让 AI 补全。
3. 点击「预览计划」，核对分支、文件列表和提交文案。只想熟悉流程的话，可以在这里关闭预览。
4. 点击「确认并执行」。提交成功后，`dashboard.js` 仍留在暂存区，这次提交也不会推送到远程。

> **看板按整个文件提交。** 如果 `README.md` 里只有部分改动已暂存，提交仍会包含它在工作树中的全部改动。预览后若所选文件或暂存区发生变化，看板会要求重新预览。

文件较多时，可以按路径筛选。「全选匹配项」只勾选当前匹配的可选文件，其他已选文件仍会进入计划。清空筛选框可以核对完整选择。

### 管理忽略规则

- 在文件列表勾选文件后点「忽略所选」，预览逐路径的精确规则，再确认保存。已跟踪的文件会单独标明，Git 会继续跟踪它们。
- 「忽略规则」可以直接编辑根目录的 `.gitignore`，支持新增、修改和移除规则。也可以逐行填写相对路径，预览添加文件或目录。
- 「检查命中规则」显示已保存规则的来源、行号和匹配结果。保存后可在同一工作树撤销最近一次看板保存，前提是文件之后没有被改动。

## 配置远程与首次推送

如果「远程同步」已经显示目标仓库，直接核对远程分支即可。看板无法确定远程目标时，点「配置远程」，根据项目情况选择一种方式。

| 你已有的资源 | 操作 |
| --- | --- |
| 已有远程仓库 | 选「关联已有远程」，填写远程名称（默认 `origin`）和 HTTPS 或 SSH 克隆地址。地址中不要包含密码或令牌。点「预览配置」，核对后点「确认添加远程」。 |
| 只有本机项目 | 先用 `gh auth status` 确认 GitHub CLI 的登录账号。选「新建 GitHub 仓库」，选择个人账号或组织，核对仓库名、可见性（默认私有）和连接协议。点「预览配置」，再点「确认创建并关联」。 |

**关联远程不会上传代码。** 新建的 GitHub 仓库此时为空。若 GitHub 已创建成功但本机关联失败，看板会填回克隆地址，重新预览并关联即可。

准备好上传时，在「操作计划」勾选 **Push**。首次提交到空仓库可以同时勾选 **Commit** 和 **Push**。预览时核对远程地址、目标分支和待推送提交，再勾选推送确认项并执行。看板只做快进推送。若远程已有本地缺少的提交，请先整合。

## 整合分支与发布版本

### 先验证合并结果

1. 在看板选好**目标分支**，打开「分支整合」，选择本地或远程的**来源分支**，点击「拉取并分析」。
2. 对照共同祖先、目标分支、来源分支和 Git 初步结果。可选择一方、手动编辑，或填写处理要求后让 AI 提出建议。
   冲突较多时，可以用「全部保留目标分支」或「全部保留来源分支」批量填入选择，再逐项调整。
   也可以直接点「交给 Codex 处理整合」。看板会把目标分支、来源分支和处理要求发送到当前 Codex 聊天，让它自动处理可判断的冲突，只在需要业务取舍时提问。
3. 在「结果保存到」选择「新建本地审阅分支」，点击「预览整合结果」，审核后执行。也可以直接应用到已检出且没有未提交改动的本地目标分支。两种方式都不会自动推送。

### 从发布说明到 GitHub Release

单独运行 **Release Notes** 可以先生成本地草稿。在「活动视图 → 执行记录」展开任务，点击「复制草稿」。当前分支支持 GitHub 发布时，还可以点「用于 GitHub 发布」。

**Release** 默认保存为 GitHub 草稿。选好正式版或预发布，填写目标版本，核对标签、提交和发布说明。若远程分支还没指向要发布的提交，先推送或在计划中同时勾选 **Push**。保存成功后，可在同一分支的执行记录中点「审核并发布此草稿」，再次确认后公开发布。

### 查看执行记录

打开「活动视图」查看当前仓库最近的任务，按状态筛选，展开查看各步骤的结果和运行日志。刷新页面后，尚未启动的「待执行」计划可以重新确认。确认后 30 分钟内没有启动的计划会过期，需要重新预览。

## 设置 AI 任务

手动填写提交标题和描述、自己解决冲突时，可以跳过 AI 设置。打开看板顶部的「模型设置」，可以为不同任务选择模型和思考档位。

| 设置项 | 用途 |
| --- | --- |
| 提交标题与描述 | 预览 Commit 时只补齐空白项，保留已经填写的文字。 |
| 命令诊断与冲突建议 | 用于「特殊处理」中的 AI 诊断和「分支整合」中的冲突建议。 |
| 文件复核的自动选型 | 按候选文件数量和大小选择模型，按整个项目的复杂度选择思考档位。三组模型须共同支持所选档位，按从低到高排列，最低为 `high`。 |

前两项可以保留「Magpie 默认」。指定模型或使用文件复核时，看板会读取 Codex 在 `~/.codex/config.toml` 中配置的本机 Magpie 网关。模型显示「当前不可用」时，点击「刷新模型」，重新选择并「保存设置」。模型选择只影响看板里的 AI 任务，转交给 Codex 的请求使用接收聊天的模型。

### 让提交文案遵循项目规范

勾选 **Commit**，在「提交信息 → 文案提示词」填写所有仓库共用的写法，例如「标题用动词开头，正文解释改动原因」。如果项目有自己的规范，在「项目规范文件」选择候选文件，或填写相对路径，例如 `docs/commits.md`。点「查看文件」核对内容，再点「保存提示词」。

看板按仓库记住文件路径，每次生成时重新读取目标分支工作树中的内容。规范文件需要是项目内不超过 12 KiB 的 UTF-8 普通文本，路径不能经过符号链接。项目规范优先于通用写法。

### 复核可能被提交的 Agent 文件

准备提交、推送或发布时，可勾选「AI 检查并忽略 Agent 文件」，然后选择完全不披露、少量痕迹、部分文档或大部分内容。每个档位都可以填写自定义提示词，空白时使用默认规则。档位和提示词按仓库保存。看板直接调用选定模型，向模型发送待审核文件的相对路径、状态和受限片段，不发送普通 Git diff。模型只返回 `ignored_paths` JSON，看板展示结果后仍可逐项调整。看板自己生成并写入 `.gitignore`，AI 不直接修改它。关闭开关时跳过 AI 复核。点「预览计划」后可逐项调整，再核对新增的 `.gitignore` 规则及其中的路径名称。已跟踪的文件还需要单独检查跟踪状态。

### 排查 Git 报错

打开「特殊处理」，选择「排查 .gitignore」「文件漏跟踪」等常见问题，或粘贴报错。点击「AI 诊断」会结合只读 Git 状态给出建议，可以继续追问。遇到看板报错时，也可以从「请 Codex 介入修复」进入，带上出错步骤和错误信息。

需要 Codex 接手时，点击「预览请求」核对将要发送的内容。默认只请求诊断。需要修改文件时，勾选「允许 Codex 修复相关本地文件」，再到 Magpie 发送框确认。若当前聊天无法接收请求，可点击「复制请求」后自行粘贴。

## 按需启用的功能

| 功能 | 需要的配置 |
| --- | --- |
| 推送到远程 | 确保本机 Git 已配置可用的 HTTPS 凭据或 SSH 密钥。服务不会弹出终端密码提示。 |
| 新建 GitHub 仓库或发布 Release | 安装 GitHub CLI，用 `gh auth status` 确认登录及账号。检查 GitHub Actions 工作流还会用到 `/usr/bin/ruby`。 |

Push 预览会列出当前分支会触发的普通 GitHub Actions 工作流，并把它们纳入 Push 确认。提交或推送可能触发发布、部署、链式 `workflow_run` 等额外副作用时，计划会停止并要求先单独处理工作流。
| 构建安装包 | 内置构建流程仅适用于指定目录下的 WhiskyMac 项目，普通仓库无需配置。 |

### 将已确认的计划交给 Codex

仅提交或推送代码时可以跳过这一步。要让 Codex 接手已确认的计划，在同一个项目目录执行以下命令，然后重启 Codex。

```sh
/Applications/magpie.app/Contents/MacOS/magpie library mcp add git-dashboard-agent \
  /usr/bin/python3 -B "$PWD/server.py" --agent agents=codex call-timeout=120 idle=never --local
```

`git-dashboard-agent` 只提供 `start_job` 和 `get_job`，用来启动已确认的计划和查询进度。两个服务应指向同一个 `server.py`，以便读取同一份任务记录。仅包含 Commit 或 Push 的计划会在点击「确认并执行」后直接在本机运行。

在「提交信息」勾选「跳过测试，直接提交」后，包含 Commit 的组合计划也会直接在本机执行。看板会按仓库记住该选项。推送和发布仍需确认，构建、文件审核和远程 CI 照常运行。看板不会自动为每个项目运行测试套件。

## 更新已有看板

先更新本机项目目录中的源码。用 Git 克隆的用户可以在工作区干净时运行 `git pull --ff-only`。保留 `.state/`，其中可能存有其他项目移出的 Git 历史。更新 Python 代码后重启对应的本机 MCP 服务。

Magpie 保存的是发布时的页面副本。把下面的指令发给能访问该项目的 Agent，更新原有私有页面。若这份 Artifact 已经公开分享，更新也会影响分享链接，请先核对分享状态。

```text
请找到我的 Git Management 私有 Artifact，用 read_artifact 读取当前版本。
若有多个同名页面或该页面已公开分享，请先让我确认。按当前 README 的
「Artifact 发布配置」更新入口、全部配套文件和 capabilities。调用
publish_artifact 时带上原 id 和刚读取的 version，保留原地址。
不要上传 .state/，不要调用 share_artifact，也不要执行 Git 操作。
```

重新打开看板，按提示核对新增的工具权限。用「刷新状态」确认仓库列表和分支可正常读取。

## Artifact 发布配置

<details>
<summary>展开查看第 2 步使用的文件清单和 MCP 工具权限</summary>

供执行第 2 步的 Agent 使用。调用 `publish_artifact` 时将 `file_path` 设为项目根目录下 `index.html` 的绝对路径。`files` 只包含以下键，每个值填写对应文件的本机绝对路径。

- `style.css`
- `dashboard.js`
- `target-picker.js`
- `file-picker-language.js`
- `integration-ui.js`
- `special-git.js`
- `model-settings.js`
- `remote-config.js`
- `commit-prompt.js`
- `repository-manager.js`
- `gitignore-ui.js`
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
        "rename_repository", "preview_repository_removal", "remove_repository", "reveal_repository",
        "preview_repository_init", "initialize_repository", "inspect_repository", "repository_sync",
        "preview_remote_add", "add_remote", "list_github_remote_owners", "preview_github_remote", "create_github_remote",
        "review_agent_files", "list_dashboard_models", "run_dashboard_model", "open_magpie", "git_diagnostic_context",
        "read_gitignore", "check_gitignore", "preview_gitignore", "apply_gitignore",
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

**显示「本机服务连接失败」或 MCP 路由红线？** 确认打开的是本机私有页面，并检查 `git-dashboard` 的名称、Python 路径和 `server.py` 路径。建议让两个本机服务都不因空闲被回收，然后重新打开 Artifact。

```sh
/Applications/magpie.app/Contents/MacOS/magpie library mcp set git-dashboard \
  call-timeout=240 idle=never
/Applications/magpie.app/Contents/MacOS/magpie library mcp set git-dashboard-agent \
  call-timeout=120 idle=never
```

如果提示 `MCP hub is off`，在 **Library → MCP** 打开 [MCP router](https://usemagpie.ai/docs/mcp-router)，再重新连接。

**显示 `mmap failed: Resource deadlock avoided`？** 这是 Git 读取本机文件失败，常见于 iCloud Drive、网盘或外置磁盘上的文件仍是占位文件。请在 Finder 中对仓库选择「始终保留在本机」，等待文件下载完成后再点「刷新状态」。看板连接仓库时不会再扫描所有已登记仓库，单个慢仓库也不会阻塞入口。

**为什么选了分支却不能提交？** 选择目标分支不会切换本机工作树。请先在本机检出该分支或为它创建工作树，再点「刷新状态」。

**更新后看不到新按钮，或者出现 `not_in_manifest`？** 先按[更新已有看板](#更新已有看板)同步页面和工具清单，再检查 Magpie 权限面板中对 `git-dashboard` 的授权。

## 数据与隐私

- **本机目录**　`.state/` 默认保存仓库路径、任务、审核记录和移出的 Git 元数据，已列入 [`.gitignore`](.gitignore)。手工打包时也请排除整个目录以及个人的 Magpie、Codex 配置。
- **Artifact 偏好**　`settings/preferences` 保存分支和操作偏好，`settings/model-routing` 保存模型选择，`settings/commit-prompts` 保存通用写法和各仓库的规范文件路径。建议保留私有页面，向他人分发源码。
- **模型请求**　提交文案会用到文件名、变更统计、已填文案和关联的规范内容。冲突建议会读取文件正文，Agent 文件复核会提取候选文本片段。诊断请求可能包含本机路径、报错、近期问答、文件状态和忽略规则。启用相应功能前，请确认允许将这些数据发送给配置的模型服务商。

## 许可证

GitManager 采用 [GNU 通用公共许可证第 3 版](LICENSE)（`GPL-3.0-only`）。

允许商用和收费分发。**分发修改版时，必须继续按 GPL v3 授权**，保留相关版权和许可声明，并注明修改及日期。分发可执行版本时，须按许可证要求向接收者提供获取完整对应源码的途径。

## 那这个仓库归谁管？

归它自己。这个项目也会用自己的看板管理 Git。

所以，哪天要是修了一个「无法提交」的 bug，我就用它来提交这次修复。

**成功了，算验收。失败了，算复现。**
