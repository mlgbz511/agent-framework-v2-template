#!/usr/bin/env python3
"""Build the self-contained payload for the governance-init skill."""
import hashlib
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
SKILL = os.path.join(ROOT, ".agents", "skills", "governance-init")
ASSETS = os.path.join(SKILL, "assets")

sys.path.insert(0, os.path.join(ROOT, ".agents", "scripts"))
import export_public as ep  # noqa: E402

SKIP_PREFIX = (".agents/skills/governance-init/assets", ".tmp", "assets/public-export")


def rel_files():
    out = list(ep.ALLOW_FILES)
    for base in ep.ALLOW_DIRS:
        d = os.path.join(ROOT, base)
        if os.path.isdir(d):
            for name in sorted(os.listdir(d)):
                if name.endswith(".md"):
                    out.append(base + "/" + name)
    return [r for r in out if not r.startswith(SKIP_PREFIX)]


def sha256(path):
    with open(path, "rb") as fh:
        data = fh.read()
    if b"\x00" not in data:
        data = data.replace(b"\r\n", b"\n")
    return hashlib.sha256(data).hexdigest()


def head_sha():
    res = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                         capture_output=True, text=True)
    return res.stdout.strip() or "unknown"


def check_environment():
    """Verify write/delete permissions before attempting rmtree/rebuild."""
    if os.path.exists(ASSETS):
        probe_target = os.path.join(ASSETS, ".agents") if os.path.isdir(os.path.join(ASSETS, ".agents")) else ASSETS
        probe_file = os.path.join(probe_target, ".write_probe_%d.tmp" % os.getpid())
        try:
            with open(probe_file, "w", encoding="utf-8") as fh:
                fh.write("probe\n")
            os.remove(probe_file)
        except (PermissionError, OSError) as err:
            sys.stderr.write(
                "ERROR: 当前运行环境无权在资产目录中创建或删除文件（%s）。\n"
                "需在不受限执行下重建 payload（沙箱禁止创建/删除子项），见 PROJECT_ENV.md\n" % err
            )
            return False
    return True


def main():
    if not check_environment():
        return 1
    if os.path.exists(ASSETS):
        try:
            shutil.rmtree(ASSETS)
        except (PermissionError, OSError) as err:
            sys.stderr.write(
                "ERROR: 清理旧资产目录失败（%s）。\n"
                "需在不受限执行下重建 payload（沙箱禁止创建/删除子项），见 PROJECT_ENV.md\n" % err
            )
            return 1
    try:
        os.makedirs(ASSETS)
        manifest = []
        copied = 0
        for rel in rel_files():
            src = os.path.join(ROOT, rel)
            dst = os.path.join(ASSETS, rel)
            if not os.path.exists(src):
                print("MISSING %s" % rel)
                continue
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
            manifest.append("%s  %s" % (sha256(dst), rel))
            copied += 1
        with open(os.path.join(ASSETS, "MANIFEST.sha256"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(manifest) + "\n")
        digest = hashlib.sha256("\n".join(manifest).encode("utf-8")).hexdigest()[:12]
        with open(os.path.join(ASSETS, "VERSION"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("content %s built %s\n" % (digest, time.strftime("%Y-%m-%d")))
        print("payload files=%d assets=%s" % (copied, ASSETS))
        return 0
    except (PermissionError, OSError) as err:
        sys.stderr.write(
            "ERROR: 重建 payload 失败（%s）。\n"
            "需在不受限执行下重建 payload（沙箱禁止创建/删除子项），见 PROJECT_ENV.md\n" % err
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
