"""WhiskyMac packaging and a guarded GitHub draft, verify, publish workflow."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from repository import (
    GIT, SHA, VERSION, Problem, file_data, fingerprint, git, git_env, relative,
    run, safe_error,
)

VERSION_INPUT = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:-beta\.[0-9]+)?")
GH = next((p for p in ("/opt/homebrew/bin/gh", "/usr/local/bin/gh") if Path(p).is_file()), "gh")


def whisky_dist(repo):
    base = Path(repo["path"]).parent
    dist = base / "dist"
    if dist.resolve() != dist:
        raise Problem("WhiskyMac 的 dist 需要是项目里的实际目录。")
    return dist


def versions(repo):
    if repo["profile"] != "whiskymac":
        return {"latest_build": 0}
    dist = whisky_dist(repo)
    record = {"latest_build": 0}
    for manifest in dist.glob("*/BUILD_MANIFEST.json"):
        if manifest.is_symlink() or manifest.parent.is_symlink() or not VERSION_INPUT.fullmatch(manifest.parent.name):
            continue
        try:
            data = json.loads(manifest.read_text())
            build = int(data["build"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if data.get("version") != manifest.parent.name:
            continue
        record["latest_build"] = max(record["latest_build"], build)
        group = "beta" if "-beta." in manifest.parent.name else "stable"
        version_key = tuple(map(int, re.findall(r"\d+", manifest.parent.name)))
        if group not in record or version_key > record[group]["key"]:
            record[group] = {"version": manifest.parent.name, "build": build, "key": version_key}
    base = record.get("stable", {}).get("version")
    if base:
        major, minor, patch = map(int, base.split("."))
        following = f"{major}.{minor}.{patch+1}"
        beta = record.get("beta", {}).get("version", "")
        prefix, sep, suffix = beta.partition("-beta.")
        record["suggestions"] = {"stable": following, "beta": f"{following}-beta.{int(suffix)+1 if sep and prefix == following else 1}"}
    return record


def validate_version(value, channel):
    if not isinstance(value, str) or len(value) > 48 or not VERSION_INPUT.fullmatch(value):
        raise Problem("请输入版本号，例如 0.1.20 或 0.1.20-beta.1。")
    if ("-beta." in value) != (channel == "beta"):
        raise Problem("版本号与选择的发布类型不一致。")
    return value


def asset_names(version):
    return [f"WhiskyMac {version}.zip", f"WhiskyMac {version}.dmg", f"WhiskyMac {version}-source.tar.gz", "SHA256SUMS.txt"]


def asset_hash(path):
    if not path.is_file() or path.is_symlink():
        raise Problem(f"缺少可验证的文件：{path.name}。")
    with path.open("rb") as handle:
        digest = hashlib.sha256()
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def working_files(path):
    items = set(git(path, "ls-files", "--cached", "--others", "--exclude-standard", "-z").split("\0")) - {""}
    snapshot = {}
    for item in sorted(items):
        entry = file_data(path, item)
        if entry[0] != "missing":
            snapshot[item] = entry
    return snapshot


def snapshot_digest(path):
    return fingerprint(working_files(path))


def copy_snapshot(path, destination, snapshot):
    source = Path(path)
    for name, info in snapshot.items():
        parts = relative(name).parts
        src, dst = source.joinpath(*parts), destination.joinpath(*parts)
        dst.parent.mkdir(parents=True, exist_ok=True)
        if info[0] == "link":
            link = Path(info[1])
            if link.is_absolute() or not src.resolve().is_relative_to(source) or ".." in link.parts:
                raise Problem(f"源码包含越界符号链接：{name}")
            dst.symlink_to(info[1])
        else:
            shutil.copy2(src, dst)
        if file_data(destination, name) != info:
            raise Problem(f"源码在复制时发生变化：{name}")


def build_command(work, env, argv, log, scratch):
    sandbox = Path("/usr/bin/sandbox-exec")
    if not sandbox.is_file():
        raise Problem("此 Mac 无法启动受限本机构建进程。")
    escaped = json.dumps(str(scratch), ensure_ascii=False)
    profile = '(version 1) (allow default) (deny network*) (deny file-write*) ' + \
        f'(allow file-write* (subpath {escaped}) (literal "/dev/null"))'
    with log.open("a", encoding="utf-8") as output:
        try:
            result = subprocess.run(
                [str(sandbox), "-p", profile, *argv],
                cwd=work, env=env, stdout=output, stderr=subprocess.STDOUT, timeout=2700,
            )
        except subprocess.TimeoutExpired as exc:
            raise Problem("打包命令超时。") from exc
    if result.returncode:
        excerpt = "\n".join(log.read_text(errors="replace").splitlines()[-14:])
        raise Problem(safe_error(excerpt or f"打包命令退出 {result.returncode}"))


def package_disk_image(app, target, env, log):
    # DiskImages requires the system disk image service. Run only Apple's fixed
    # command outside the project-script sandbox, with a private staging folder.
    stage = target.parent.parent / "dmg-stage"
    stage.mkdir()
    shutil.copytree(app, stage / "WhiskyMac.app", symlinks=True)
    (stage / "Applications").symlink_to("/Applications")
    made = run(["/usr/bin/hdiutil", "create", "-volname", "WhiskyMac",
                "-srcfolder", str(stage), "-format", "UDZO", str(target)],
               cwd=target.parent, env=env, timeout=600)
    checked = run(["/usr/bin/hdiutil", "verify", str(target)], cwd=target.parent, env=env, timeout=180)
    with log.open("a", encoding="utf-8") as handle:
        handle.write(made + checked)


def build_whisky(repo, branch, plan, sha, log, progress):
    spec, source = plan["build"], Path(branch["path"])
    dist = whisky_dist(repo)
    target = dist / spec["version"]
    if target.exists() or target.is_symlink():
        raise Problem(f"产物目录已存在：{target}")
    if spec["number"] <= versions(repo)["latest_build"]:
        raise Problem("已生成更新的 Build 号。请重新审核。")
    snapshot = working_files(source)
    if fingerprint(snapshot) != spec["snapshot"]:
        raise Problem("工作树源码已变化，需重新审核构建快照。")
    dist.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="whisky-dashboard-", dir="/private/tmp") as temporary:
        scratch = Path(temporary)
        work, output = scratch / "source", scratch / "products"
        work.mkdir()
        output.mkdir()
        copy_snapshot(source, work, snapshot)
        progress("源码快照已复制，开始构建 Universal 安装包。")
        env = {
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin",
            "HOME": str(scratch), "TMPDIR": str(scratch), "LC_ALL": "en_US.UTF-8",
            "APP_STORE": "0", "CODESIGN_IDENTITY": "-", "BUILD_NUMBER": str(spec["number"]),
            "CLANG_MODULE_CACHE_PATH": str(scratch / "clang-cache"),
            "SWIFTPM_MODULECACHE_OVERRIDE": str(scratch / "swift-cache"),
        }
        version = spec["version"]
        build_command(work, env, ["/bin/bash", "scripts/build-app.sh", version, "universal"], log, scratch)
        product_dir = work / "dist"
        app = product_dir / "WhiskyMac.app"
        build_command(work, env, ["/usr/bin/codesign", "--verify", "--deep", "--strict", str(app)], log, scratch)
        names = asset_names(version)
        shutil.copy2(product_dir / "WhiskyMac.zip", output / names[0])
        build_command(work, env, ["/usr/bin/unzip", "-tq", str(output / names[0])], log, scratch)
        if spec["distribution"]:
            progress("ZIP 已验证，准备 DMG 和源码归档。")
            package_disk_image(app, output / names[1], env, log)
            run([GIT, "-C", str(source), "archive", "--format=tar.gz", "--prefix=WhiskyMac/",
                 "-o", str(output / names[2]), sha], env=git_env(), timeout=120)
        payloads = {p.name: asset_hash(p) for p in sorted(output.iterdir())}
        sums = output / "SHA256SUMS.txt"
        sums.write_text("".join(f"{digest}  {name}\n" for name, digest in payloads.items()))
        payloads[sums.name] = asset_hash(sums)
        clean = not git(source, "status", "--porcelain=v1", "-z", "--untracked-files=all") and \
            git(source, "rev-parse", "HEAD").strip() == sha
        if spec["distribution"] and not clean:
            raise Problem("公开分发源码与提交不一致。未交付产物。")
        manifest = {
            "version": version, "build": spec["number"], "source_commit": sha if clean else None,
            "base_head": sha, "branch": branch["name"], "snapshot_digest": spec["snapshot"],
            "signing": "ad-hoc", "notarized": False, "signature_verified": True,
            "prerelease": plan["channel"] == "beta", "distribution": spec["distribution"],
            "assets": payloads,
        }
        (output / "BUILD_MANIFEST.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
        shutil.copy2(log, output / "BUILD.log")
        # Prepare the complete directory on the target volume and publish it as one unit.
        staging = Path(tempfile.mkdtemp(prefix=".dashboard-delivery-", dir=dist))
        try:
            for product in output.iterdir():
                shutil.copy2(product, staging / product.name)
            if target.exists() or target.is_symlink():
                raise Problem(f"产物目录已存在：{target}")
            staging.rename(target)
        finally:
            if staging.exists():
                shutil.rmtree(staging)
    return {"directory": str(target), "artifacts": list(payloads), "version": spec["version"], "build": spec["number"]}


def verified_assets(repo, version, sha):
    directory = whisky_dist(repo) / version
    path = directory / "BUILD_MANIFEST.json"
    if directory.is_symlink() or path.is_symlink():
        raise Problem("产物目录或清单不能是符号链接。")
    try:
        manifest = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise Problem("未找到公开分发包的构建清单。") from exc
    if not isinstance(manifest, dict) or manifest.get("version") != version or manifest.get("source_commit") != sha or not manifest.get("signature_verified"):
        raise Problem("现有产物缺少签名验证，或与发布提交不一致。")
    names = asset_names(version)
    declared = {}
    sums = directory / "SHA256SUMS.txt"
    actual_sums_hash = asset_hash(sums)
    for line in sums.read_text().splitlines():
        if match := re.fullmatch(r"([0-9a-f]{64}) [ *](.+)", line):
            declared[match[2]] = match[1]
    assets = []
    for name in names:
        asset = directory / name
        actual = asset_hash(asset)
        expected = actual_sums_hash if name == sums.name else declared.get(name)
        if actual != expected:
            raise Problem(f"产物摘要不符：{name}。")
        assets.append({"name": name, "path": str(asset), "sha256": actual, "size": asset.stat().st_size})
    return {"assets": assets, "signing": manifest.get("signing", "unknown"), "notarized": manifest.get("notarized", False)}


def gh_json(*args, data=None, optional=False, timeout=180):
    command = [GH, *args]
    env = dict(os.environ, GH_PROMPT_DISABLED="1", GH_HOST="github.com", NO_COLOR="1")
    if data is not None:
        command += ["--input", "-"]
    result = run(command, env=env, input_text=json.dumps(data) if data is not None else None,
                 timeout=timeout, optional=True)
    if result.returncode:
        if optional and re.search(r"\bHTTP 404\b", result.stderr):
            return None
        raise Problem(safe_error(result.stderr or result.stdout or "GitHub 请求失败。"))
    try:
        return json.loads(result.stdout)
    except ValueError as exc:
        raise Problem("GitHub 返回了无法读取的结果。") from exc


def find_release(slug, tag):
    matches = []
    for page in range(1, 11):
        items = gh_json("api", f"repos/{slug}/releases?per_page=100&page={page}")
        matches.extend(item for item in items if item.get("tag_name") == tag)
        if len(items) < 100:
            if len(matches) > 1:
                raise Problem(f"GitHub 上有多条同名发布记录：{tag}。请先在 GitHub 核对。")
            return matches[0] if matches else None
    raise Problem("发布列表过长，无法确认标签是否已使用。")


def draft_snapshot(item):
    if item is None:
        return None
    if item.get("draft") is not True:
        raise Problem(f"GitHub 已公开发布 {item['tag_name']}。")
    snapshot = {key: item.get(key) for key in ("id", "tag_name", "target_commitish", "name", "body", "prerelease", "html_url")}
    snapshot["assets"] = sorted(([asset["id"], asset["name"], asset["size"], asset.get("digest"), asset.get("state")]
                                   for asset in item.get("assets", [])), key=lambda asset: asset[0])
    return snapshot


def check_draft_target(draft, release):
    if not draft:
        return
    target = draft["target_commitish"]
    if release.get("tag_sha") != release["sha"] and target not in (release["sha"], release.get("branch"), release.get("ref")):
        raise Problem("现有 GitHub 草稿指向其他分支或提交。请核对标签和目标。")
    if any(asset[4] != "uploaded" for asset in draft["assets"]):
        raise Problem("现有 GitHub 草稿有未完成的附件上传，请先在 GitHub 核对。")


def publish_release(release, notes, assets, progress):
    slug, tag, sha = release["slug"], release["tag"], release["sha"]
    existing = draft_snapshot(find_release(slug, tag))
    if existing != release.get("draft"):
        raise Problem("GitHub 草稿在审核后发生变化，请重新预览。")
    check_draft_target(existing, release)
    mode = release.get("mode", "publish")
    if existing and mode == "publish" and existing["assets"] and not assets and release.get("require_bundle"):
        raise Problem("请先提供与发布提交一致的 WhiskyMac 分发产物。")
    prior_sizes = [(asset[2], asset[3]) for asset in existing["assets"]] if existing else []
    pending = list(assets)
    for size, digest in prior_sizes:
        matched = next((item for item in pending if item["size"] == size and "sha256:" + item["sha256"] == digest), None)
        if matched:
            pending.remove(matched)
        elif assets:
            raise Problem("现有 GitHub 草稿的附件与审核产物不一致，请先在 GitHub 核对。")
    payload = {"tag_name": tag, "target_commitish": sha, "name": (existing or {}).get("name") or tag, "body": notes,
               "draft": True, "prerelease": release["prerelease"], "generate_release_notes": False,
               "make_latest": "false" if release["prerelease"] else "true"}
    if existing:
        draft = {"id": existing["id"], "html_url": existing["html_url"]}
        updates = {key: payload[key] for key in ("target_commitish", "body", "prerelease") if payload[key] != existing.get(key)}
        if updates:
            gh_json("api", "--method", "PATCH", f"repos/{slug}/releases/{draft['id']}", data=updates)
    else:
        draft = gh_json("api", "--method", "POST", f"repos/{slug}/releases", data=payload)
    progress(f"GitHub 草稿：{draft['html_url']}")
    draft_id = int(draft["id"])
    try:
        env = dict(os.environ, GH_PROMPT_DISABLED="1", GH_HOST="github.com")
        for item in pending:
            if asset_hash(Path(item["path"])) != item["sha256"]:
                raise Problem(f"上传前检测到产物变化：{item['name']}")
            run([GH, "release", "upload", tag, item["path"], "--repo", f"github.com/{slug}"], env=env, timeout=600)
            progress(f"已上传：{item['name']}")
        received = gh_json("api", f"repos/{slug}/releases/{draft_id}")
        entries = received.get("assets", [])
        # GitHub may canonicalize spaces in asset names. Compare the exact size and digest multiset.
        expected = sorted([(size, digest or "") for size, digest in prior_sizes] +
                          [(item["size"], "sha256:" + item["sha256"]) for item in pending])
        attached = sorted((entry["size"], entry.get("digest") or "") for entry in entries if entry.get("state") == "uploaded")
        if len(entries) != len(expected) or attached != expected or not received.get("draft") or received.get("tag_name") != tag or (received.get("body") or "") != notes or received.get("target_commitish") != sha or bool(received.get("prerelease")) != release["prerelease"]:
            raise Problem("GitHub 草稿的内容或附件摘要与计划不一致。")
        if mode == "draft":
            return {"url": draft["html_url"], "tag": tag, "prerelease": release["prerelease"], "draft": True}
        from repository import remote_refs
        ref = "refs/tags/" + tag
        refs = remote_refs(release["root"], release["url"], ref, ref + "^{}", release["branch_ref"])
        tag_commit = refs.get(ref + "^{}", refs.get(ref))
        if tag_commit not in (None, sha) or refs.get(release["branch_ref"]) != sha:
            raise Problem("草稿附件上传期间，远程源分支或标签已变化。")
        published = gh_json("api", "--method", "PATCH", f"repos/{slug}/releases/{draft_id}",
                            data={"draft": False, "make_latest": payload["make_latest"]})
        if published.get("draft") or bool(published.get("prerelease")) != release["prerelease"]:
            raise Problem("GitHub 返回的发布状态需要人工核对。")
        return {"url": published["html_url"], "tag": tag, "prerelease": release["prerelease"], "draft": False}
    except Problem as exc:
        raise Problem(f"{exc}\nGitHub 草稿或发布记录：{draft['html_url']}") from exc
