# -*- coding: utf-8 -*-
"""拉齐 Windows 免安装包所需的 bin/ 工具链（六件套）。

为什么要这个脚本：`.gitignore` 整目录忽略了 `bin/`，clone/下载源码包下来 `bin/`
是空的，`build.py` 只会打 `[warn] 缺少 bin/xxx` 然后继续产出一个跑不起来的 zip。
本脚本按固定来源把六件套补齐，并逐个校验 PE（MZ）文件头，避冕把 macOS 的
Mach-O 二进制混进 Windows 产物。

用法（在仓库根，Windows 或 CI 均可）：
  python tools/fetch_bin.py           # 缺什么补什么（已有且是 PE 就跳过）
  python tools/fetch_bin.py --force   # 全部重下
  python tools/fetch_bin.py --check   # 只体检不下载，缺什么列出来

来源：
  ffmpeg.exe / ffprobe.exe        gyan.dev  essentials 静态构建
  mpv.exe / mpv.com / d3dcompiler_43.dll
                                  shinchiro/mpv-winbuild-cmake 最新 x86_64 包
  untrunc/untrunc.exe             anthwlock/untrunc latest/untrunc_x64.zip

可选环境变量：
  GITHUB_TOKEN   调 GitHub API 查最新 release 时用（避开限流）
  SEVENZIP       7z 可执行文件路径（默认自动找 7-Zip / PATH / py7zr）
"""
from __future__ import annotations

import argparse
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "bin"

FFMPEG_URL = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
UNTRUNC_URL = ("https://github.com/anthwlock/untrunc/releases/download/"
               "latest/untrunc_x64.zip")
MPV_API = ("https://api.github.com/repos/shinchiro/mpv-winbuild-cmake/"
           "releases/latest")

# 交付必需项（缺了就一定打不出可用产物）
REQUIRED = ["ffmpeg.exe", "ffprobe.exe", "mpv.exe", "mpv.com"]
# 运行时加分项（缺了自检不拦，但硬解/修复会退化）
OPTIONAL = ["d3dcompiler_43.dll", "untrunc/untrunc.exe"]

UA = {"User-Agent": "clip-cut-fetch-bin/1.0"}

# Windows 控制台默认 cp1252，打印中文会 UnicodeEncodeError；统一走 UTF-8
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def log(msg: str) -> None:
    print(msg, flush=True)


def http_get(url: str, headers: dict | None = None) -> bytes:
    h = dict(UA)
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read()


def is_pe(path: Path) -> bool:
    """Windows PE 以 'MZ'(0x4D5A) 开头；挡住了从 macOS 拷过来的 Mach-O。"""
    try:
        with path.open("rb") as f:
            return f.read(2) == b"MZ"
    except OSError:
        return False


def seven_zip() -> str | None:
    env = os.environ.get("SEVENZIP", "")
    if env and Path(env).exists():
        return env
    for name in ("7z", "7za", "7z.exe"):
        found = shutil.which(name)
        if found:
            return found
    for cand in (r"C:\Program Files\7-Zip\7z.exe",
                 r"C:\Program Files (x86)\7-Zip\7z.exe",
                 r"C:\ProgramData\chocolatey\bin\7z.exe"):
        if Path(cand).exists():
            return cand
    return None


def un7z(blob: bytes, tmp: Path) -> Path:
    arc = tmp / "pkg.7z"
    arc.write_bytes(blob)
    out = tmp / "x"
    out.mkdir(exist_ok=True)
    exe = seven_zip()
    if exe:
        subprocess.run([exe, "x", str(arc), f"-o{out}", "-y"],
                       check=True, stdout=subprocess.DEVNULL)
        return out
    try:
        import py7zr  # type: ignore
    except ImportError:
        sys.exit("!! 解压 .7z 需要 7-Zip 或 py7zr：装 7-Zip 或 "
                 "`python -m pip install py7zr`，也可设 SEVENZIP 指向 7z.exe")
    with py7zr.SevenZipFile(arc) as z:
        z.extractall(out)
    return out


def take(tree: Path, name: str, dst: Path) -> bool:
    """在解压树的任意层级里找 name，拷到 dst。"""
    for p in tree.rglob(name):
        if p.is_file():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dst)
            return True
    return False


def report() -> int:
    log("\n== bin/ 现状 ==")
    missing_req = 0
    for name in REQUIRED + OPTIONAL:
        p = BIN / name
        if not p.exists():
            tag = "缺失"
            missing_req += 0 if name in OPTIONAL else 1
            log(f"  [--] {name:<24} {tag}")
        elif not is_pe(p):
            tag = "不是 Windows PE（可能是 mac/Linux 二进制）"
            missing_req += 0 if name in OPTIONAL else 1
            log(f"  [!!] {name:<24} {tag}")
        else:
            log(f"  [OK] {name:<24} {p.stat().st_size / 1048576:.1f} MB")
    return missing_req


def fetch_ffmpeg(force: bool) -> None:
    names = ["ffmpeg.exe", "ffprobe.exe"]
    if not force and all((BIN / n).exists() and is_pe(BIN / n) for n in names):
        log("ffmpeg/ffprobe 已就位，跳过")
        return
    log("下载 ffmpeg essentials（gyan.dev）…")
    blob = http_get(FFMPEG_URL)
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            z.extractall(tmp / "x")
        for n in names:
            if not take(tmp / "x", n, BIN / n):
                log(f"  [warn] ffmpeg 包内未找到 {n}")
            else:
                log(f"  -> bin/{n}")


def mpv_asset_url() -> str:
    headers = {}
    tok = os.environ.get("GITHUB_TOKEN", "")
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
    rel = json.loads(http_get(MPV_API, headers))
    for a in rel.get("assets", []):
        n = a.get("name", "")
        if n.startswith("mpv-x86_64-") and n.endswith(".7z"):
            return a["browser_download_url"]
    sys.exit("!! shinchiro 最新 release 里没找到 mpv-x86_64-*.7z")


def fetch_mpv(force: bool) -> None:
    names = ["mpv.exe", "mpv.com"]
    if not force and all((BIN / n).exists() and is_pe(BIN / n) for n in names):
        log("mpv.exe/mpv.com 已就位，跳过")
        return
    url = mpv_asset_url()
    log(f"下载 mpv：{url.rsplit('/', 1)[-1]} …")
    blob = http_get(url)
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        tree = un7z(blob, tmp)
        for n in names + ["d3dcompiler_43.dll"]:
            if take(tree, n, BIN / n):
                log(f"  -> bin/{n}")
            elif n in names:
                log(f"  [warn] mpv 包内未找到 {n}")
            else:
                log(f"  [info] mpv 包内没有 {n}（硬解路径可能要它）")


def fetch_untrunc(force: bool) -> None:
    dst = BIN / "untrunc" / "untrunc.exe"
    if not force and dst.exists() and is_pe(dst):
        log("untrunc 已就位，跳过")
        return
    log("下载 untrunc（anthwlock/untrunc latest）…")
    blob = http_get(UNTRUNC_URL)
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            z.extractall(tmp / "x")
        src = next((p for p in (tmp / "x").rglob("untrunc.exe")), None)
        if not src:
            log("  [warn] untrunc 包内未找到 untrunc.exe")
            return
        out = BIN / "untrunc"
        if out.exists():
            shutil.rmtree(out)
        # 同目录的 dll 一起带走（untrunc 依赖 ffmpeg dll）
        shutil.copytree(src.parent, out)
        log(f"  -> bin/untrunc/（{len(list(out.iterdir()))} 个文件）")


def main() -> int:
    ap = argparse.ArgumentParser(description="补齐 Windows bin/ 工具链")
    ap.add_argument("--force", action="store_true", help="全部重下")
    ap.add_argument("--check", action="store_true", help="只体检不下载")
    args = ap.parse_args()

    BIN.mkdir(parents=True, exist_ok=True)
    if args.check:
        missing = report()
        log("\n体检结束：缺必需项 %d 个" % missing)
        return 1 if missing else 0

    fetch_ffmpeg(args.force)
    fetch_mpv(args.force)
    fetch_untrunc(args.force)
    missing = report()
    if missing:
        log("\n!! 仍有 %d 个必需项缺失，别急着打包" % missing)
        return 1
    log("\nbin/ 六件套齐了，可以 python build.py --zip")
    return 0


if __name__ == "__main__":
    sys.exit(main())
