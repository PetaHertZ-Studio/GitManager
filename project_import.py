"""Discover Git repositories in explicitly selected local directories."""
from pathlib import Path
import json
import os
import re
import subprocess
import sys
import unicodedata

import repository as repo

SKIP = {".git", ".build", ".codex", ".agents", "node_modules", "vendor", ".venv", "build", "dist"}


def system_language():
    if sys.platform != "darwin":
        return ""
    try:
        result = subprocess.run(["/usr/bin/defaults", "read", "-g", "AppleLanguages"], capture_output=True,
                                text=True, timeout=1, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    match = re.match(r'\(\s*"?([a-zA-Z]{2,8}(?:[-_][a-zA-Z0-9]{2,8})*)"?', result.stdout)
    return match[1] if result.returncode == 0 and match else ""


def local_directory(value, *, allow_file=False):
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise repo.Problem("需要绝对路径或以 ~/ 开头的路径。")
    if allow_file and path.is_file():
        path = path.parent
    path = path.resolve(strict=True)
    if not path.is_dir() or path in (Path(path.anchor), Path.home()) or any(
            segment in (".git", ".codex", ".ssh") for segment in path.parts):
        raise repo.Problem("请选择项目目录或更具体的上级目录。")
    return path


# Static JXA only. Paths and filenames never become executable script text.
_CHOOSE = """
ObjC.import('AppKit');
function run(argv) {
    const single = argv[0] === 'init';
    const preferred = $.NSLocale.preferredLanguages;
    const language = (argv[2] || (Number(preferred.count) ? ObjC.unwrap(preferred.objectAtIndex(0)) : 'en'))
        .toLowerCase().replace(/_/g, '-');
    const chinese = /^zh(?:-|$)/.test(language);
    const traditional = chinese && (/^zh-(?:hant|tw|hk|mo)(?:-|$)/.test(language));
    const app = $.NSApplication.sharedApplication;
    app.setActivationPolicy($.NSApplicationActivationPolicyAccessory);
    const panel = $.NSOpenPanel.openPanel;
    panel.canChooseDirectories = true;
    panel.canChooseFiles = !single;
    panel.allowsMultipleSelection = !single;
    panel.canCreateDirectories = false;
    panel.prompt = traditional ? '選擇' : chinese ? '选择' : 'Choose';
    panel.message = (argv[1] !== 'retry' ? '' : traditional ? '無法確認拖入的路徑，請在這裡重新選擇。'
        : chinese ? '未能确认拖入的路径，请在这里重新选择。' : 'Choose the dropped items again here. ') +
        (single ? (traditional ? '選擇要初始化 Git 的專案資料夾。'
            : chinese ? '选择要初始化 Git 的项目文件夹。' : 'Choose the project folder to initialize with Git.')
          : (traditional ? '選擇儲存庫、上層資料夾或專案內的檔案，可複選。'
            : chinese ? '选择仓库、上级文件夹或项目内的文件，可多选。'
              : 'Choose repositories, parent folders, or files inside projects. You can select multiple items.'));
    app.activateIgnoringOtherApps(true);
    const result = Number(panel.runModal);
    if (result === 0) return '[]';
    if (result !== 1) throw Error(traditional ? '系統選擇視窗已中止，請重試。'
        : chinese ? '系统选择框已中止，请重试。' : 'The system file chooser was interrupted. Try again.');
    const paths = [];
    for (let i = 0; i < panel.URLs.count; i++) {
        paths.push(ObjC.unwrap(panel.URLs.objectAtIndex(i).path));
    }
    return JSON.stringify(paths);
}
"""

# Browsers usually expose only basenames. Read file URLs from the drag
# pasteboard exclusively on drop, never from the general clipboard.
_DROPPED = """
ObjC.import('AppKit');
function run(argv) {
    const board = $.NSPasteboard.pasteboardWithName($.NSPasteboardNameDrag);
    const items = board.pasteboardItems;
    if (Number(items.count) !== Number(argv[0])) return '[]';
    const paths = [];
    for (let i = 0; i < items.count; i++) {
        const value = items.objectAtIndex(i).stringForType($.NSPasteboardTypeFileURL);
        if (!ObjC.unwrap(value)) return '[]';
        const url = $.NSURL.URLWithString(value);
        const host = ObjC.unwrap(url.host);
        if (!url.isFileURL || (host && host !== 'localhost')) return '[]';
        paths.push(ObjC.unwrap(url.path));
    }
    return JSON.stringify(paths);
}
"""


def _mac_paths(script, *arguments, timeout):
    raw = repo.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", script, *arguments], timeout=timeout)
    paths = json.loads(raw)
    if not isinstance(paths, list) or not all(isinstance(p, str) and p.startswith("/") for p in paths):
        raise repo.Problem("系统没有返回有效的本机路径。")
    return paths


def pick_project_paths(initializing=False, dropped_names=None):
    if sys.platform != "darwin":
        raise repo.Problem("系统选择框需要 macOS。也可以直接粘贴本机路径。")
    limit = 1 if initializing else 50
    paths = []
    if dropped_names is not None:
        if not 0 < len(dropped_names) <= limit or not all(
                isinstance(n, str) and n not in (".", "..") and 0 < len(n) <= 255 and
                not any(c in n for c in "/\0\r\n") for n in dropped_names):
            raise repo.Problem("请拖入一个项目文件夹。" if initializing else "请拖入 1 至 50 个文件夹或文件。")
        try:
            paths = _mac_paths(_DROPPED, str(len(dropped_names)), timeout=4)
        except (repo.Problem, ValueError):
            paths = []
        # Reject partial or unrelated drags, including duplicate basenames.
        expected = sorted(unicodedata.normalize("NFC", name) for name in dropped_names)
        if sorted(unicodedata.normalize("NFC", Path(p).name) for p in paths) != expected:
            paths = []
    if not paths:
        paths = _mac_paths(_CHOOSE, "init" if initializing else "import", "retry" if dropped_names else "choose",
                           system_language(), timeout=180)
    if len(paths) > limit:
        raise repo.Problem("初始化只能选择一个文件夹。" if initializing else "一次最多选择 50 项。")
    directories = []
    for path in paths:
        if initializing and not Path(path).is_dir():
            raise repo.Problem("初始化仓库需要选择一个文件夹。")
        directory = str(local_directory(path, allow_file=not initializing))
        if len(directory) > 2000 or directory != directory.strip() or any(c in directory for c in "\r\n"):
            raise repo.Problem("目录路径过长，或包含换行符、末尾空格。")
        if directory not in directories:
            directories.append(directory)
    return {"paths": directories}


def init_target(value, branch):
    if not value.strip() or len(value) > 2000:
        raise repo.Problem("请填写要初始化的本机项目目录。")
    path = local_directory(value.strip())
    if os.path.lexists(path / ".git"):
        raise repo.Problem("该目录已有 Git 元数据，请通过「导入仓库」添加。")
    location = repo.git(path, "rev-parse", "--absolute-git-dir", optional=True)
    if not location.returncode:
        raise repo.Problem("该目录已经是 Git 仓库，或位于已有仓库内。请导入已有仓库。")
    if location.returncode != 128 or "not a git repository" not in location.stderr:
        raise repo.Problem(repo.safe_error(location.stderr) or "无法检查是否已有 Git 仓库。")
    if branch.startswith("-") or repo.git(path, "check-ref-format", "refs/heads/" + branch, optional=True).returncode:
        raise repo.Problem("请输入有效的初始分支名，例如 main。")
    info = path.stat()
    return {"path": str(path), "branch": branch, "identity": [info.st_dev, info.st_ino]}


def scan(root):
    pending = [(root, 0)]
    visited = 0
    while pending:
        current, depth = pending.pop()
        visited += 1
        if visited > 1400:
            raise repo.Problem("目录范围过大，请改选更具体的项目目录。")
        if (current / ".git").exists():
            yield current
        if depth == 3:
            continue
        try:
            with os.scandir(current) as entries:
                children = [Path(item.path) for item in entries if not item.name.startswith(".") and
                            item.name not in SKIP and item.is_dir(follow_symlinks=False)]
        except PermissionError:
            continue
        pending.extend((child, depth + 1) for child in sorted(children, reverse=True))


def candidates(paths, registered):
    if not 0 < len(paths) <= 50 or not all(isinstance(path, str) and 0 < len(path.strip()) <= 2000 for path in paths):
        raise repo.Problem("请提供 1 至 50 条本机项目路径，每行一条。")
    seen = {item["common"]: item["label"] for item in registered}
    found, issues = {}, []

    def collect(path):
        worktree, common = repo.worktree(path)
        key = str(common)
        item = found.setdefault(key, {"label": seen.get(key) or worktree.name, "path": str(worktree),
                                      "common": key, "worktrees": [], "existing": key in seen})
        if str(worktree) not in item["worktrees"]:
            item["worktrees"].append(str(worktree))

    for value in dict.fromkeys(path.strip() for path in paths):
        try:
            path = local_directory(value, allow_file=True)
            detected = False
            if not (path / ".git").exists():
                direct = repo.git(path, "rev-parse", "--show-toplevel", optional=True)
                if not direct.returncode:
                    collect(path)
                    detected = True
            for root in scan(path):
                detected = True
                try:
                    collect(root)
                except (OSError, RuntimeError, ValueError) as exc:
                    issues.append({"path": str(root), "error": repo.safe_error(exc)})
            if not detected:
                raise repo.Problem("没有发现 Git 仓库。")
        except (OSError, RuntimeError, ValueError) as exc:
            issues.append({"path": value, "error": repo.safe_error(exc)})
    return {"candidates": list(found.values()), "issues": issues}
