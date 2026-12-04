"""把内置课程的骨架数据打成 builtin/poses.zip（仓库自带，别人 clone 下来即有骨架）。

内置课程（古风燃脂 + 6 个舞种）的视频本体就在 assets/media/ 里，仓库已经带了；
缺的只有「骨架 + 掩码 + 分段缩略图」这些分析结果，它们平时在 backend/data/videos/
（不进 git）。这个脚本把它们抽出来打成一个压缩包，后端首次启动时自动解包。

用法（本机先跑过 backend/import_builtin.py，确保数据齐全）：

    python tools/make_builtin_bundle.py

打包结果约 10~15MB，包含每个课程的：
    meta.json   元数据（额外写入 source_rel，指向 assets/media 里的视频）
    pose.json   教学骨架关键帧
    masks.bin   人物掩码
    thumbs/     分段缩略图

包里的 source.mp4 会被故意排除：视频本体用仓库里的 assets/media 版本，
避免同一段视频在仓库里存两份。
"""

from __future__ import annotations

import json
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VIDEO_DIR = ROOT / "backend" / "data" / "videos"
MEDIA_DIR = ROOT / "assets" / "media"
CATALOG = ROOT / "js" / "catalog.js"
OUT = ROOT / "builtin" / "poses.zip"

# 后端里的视频名 → assets/media 里实际随包的 H.264 版本
# （using_total.mp4 是 HEVC 原片，浏览器放不了，仓库里放的是同长同画幅的 gufeng-full.mp4）
ASSET_ALIASES = {"using_total.mp4": "gufeng-full.mp4"}

KEEP_FILES = ("pose.json", "masks.bin")


def builtin_ids() -> list[str]:
    text = CATALOG.read_text(encoding="utf-8")
    seen: list[str] = []
    for video_id in re.findall(r"backendId:\s*'([0-9a-zA-Z_-]+)'", text):
        if video_id not in seen:
            seen.append(video_id)
    return seen


def asset_for(original_name: str) -> str | None:
    name = ASSET_ALIASES.get(original_name, original_name)
    return f"assets/media/{name}" if (MEDIA_DIR / name).exists() else None


def main() -> int:
    ids = builtin_ids()
    if not ids:
        print("catalog.js 里没有 backendId，先跑 python backend/import_builtin.py")
        return 1

    missing = [video_id for video_id in ids if not (VIDEO_DIR / video_id).is_dir()]
    if missing:
        print(f"这些课程在本机没有数据：{missing}")
        print("先在项目根目录跑 python backend/import_builtin.py")
        return 1

    OUT.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for video_id in ids:
            folder = VIDEO_DIR / video_id
            meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
            rel = asset_for(str(meta.get("original_name") or ""))
            if rel:
                meta["source_rel"] = rel
            # 视频数据目录里可能有更准的时长；保持原样，只补 source_rel
            meta.pop("analyzed_at", None)
            zf.writestr(f"{video_id}/meta.json", json.dumps(meta, ensure_ascii=False, indent=2))
            for name in KEEP_FILES:
                path = folder / name
                if path.exists():
                    zf.write(path, f"{video_id}/{name}")
            for thumb in sorted((folder / "thumbs").glob("*.jpg")):
                zf.write(thumb, f"{video_id}/thumbs/{thumb.name}")
            count += 1

    size_mb = OUT.stat().st_size / 1024 / 1024
    print(f"已生成 {OUT.relative_to(ROOT)}：{count} 个课程，{size_mb:.1f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
