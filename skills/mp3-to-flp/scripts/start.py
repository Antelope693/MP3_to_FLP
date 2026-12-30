"""Create a local, non-destructive workspace. No audio leaves this machine."""

import argparse
from pathlib import Path
from shutil import copyfile

ASSETS = Path(__file__).resolve().parents[1] / "assets"


def create(target: Path) -> None:
    # mkdir is the lock. A second run cannot truncate a working session.
    target.mkdir(parents=False, exist_ok=False)
    for name in ("source", "work", "renders", "delivery"):
        (target / name).mkdir()
    for name in ("session.md", "events.csv"):
        copyfile(ASSETS / name, target / name)
    (target / ".gitignore").write_text("*\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="初始化一首歌的本地工作目录，目标必须是新目录。")
    parser.add_argument("target", type=Path, help="新建目录的路径，父目录需要已存在")
    target = parser.parse_args().target
    try:
        create(target)
    except FileExistsError:
        parser.error("目标已存在，请为新工程换一个名称。原文件未改动。")
    except OSError as exc:
        parser.error(str(exc))
    print("已创建工作目录。先填 session.md，再把素材副本放入 source/。")


if __name__ == "__main__":
    main()
