#!/usr/bin/env python3
"""
知识库分类目录管理工具
管理知识库的目录结构：创建、改名、列表、删除、移动分类

知识库目录结构规则：
  - 第一级子目录 = 分类名
  - 根目录下直接放的文件 = "默认" 分类
  - 每个分类目录内支持多级子目录

使用方法:
    # 列出所有分类
    python manage_categories.py list

    # 创建新分类
    python manage_categories.py create 哲学
    python manage_categories.py create 学习/编程    # 创建子分类

    # 改名
    python manage_categories.py rename 哲学 西方哲学

    # 合并分类 (将 A 目录下所有文件移到 B 目录)
    python manage_categories.py merge 旧分类 新分类

    # 删除空分类
    python manage_categories.py delete 空分类

    # 查看分类详情 (包含文件列表)
    python manage_categories.py show 哲学
"""

import os
import sys
import argparse
import shutil
from pathlib import Path

# 确保能导入同目录下的模块
sys.path.insert(0, str(Path(__file__).parent))

# Windows 控制台 UTF-8 支持
if sys.platform == 'win32':
    sys.stdout.reconfigure(encoding='utf-8')

from rag_common import load_config, get_rag_config, detect_categories


def resolve_knowledge_dir(config: dict, override: str = None) -> Path:
    """从配置或命令行参数获取知识库根目录"""
    if override:
        return Path(override)

    # 尝试从配置读取
    kb_list = get_rag_config(config, 'knowledge_bases', [])
    if kb_list and isinstance(kb_list, list):
        first = kb_list[0]
        if isinstance(first, dict):
            return Path(first.get('path', './knowledge'))
        elif isinstance(first, str):
            return Path(first)

    path = get_rag_config(config, 'knowledge_bases.0.path', './knowledge')
    return Path(path)


def cmd_list(args, knowledge_dir: Path):
    """列出所有分类及文件统计"""
    print(f"📚 知识库目录：{knowledge_dir.absolute()}\n")

    if not knowledge_dir.exists():
        print("✗ 知识库目录不存在")
        print(f"  请先创建目录：mkdir {knowledge_dir}")
        return

    categories = detect_categories(str(knowledge_dir))

    if not categories:
        print("⚠ 知识库为空，没有任何分类或文件")
        print(f"\n  提示：创建分类 → python manage_categories.py create 哲学")
        return

    total_files = 0
    print(f"{'分类':<20} {'文件数':>8}   {'支持的格式'}")
    print("-" * 60)

    for cat_name, files in sorted(categories.items()):
        ext_set = set(f.suffix.lower() for f in files)
        exts = ", ".join(sorted(ext_set))
        print(f"  📂 {cat_name:<18} {len(files):>6}   {exts}")
        total_files += len(files)

    print("-" * 60)
    print(f"  共 {len(categories)} 个分类，{total_files} 个文件")


def cmd_show(args, knowledge_dir: Path):
    """显示某个分类的详细文件列表"""
    cat_name = args.name
    cat_dir = knowledge_dir / cat_name

    if not cat_dir.exists():
        print(f"✗ 分类 [{cat_name}] 不存在")
        print(f"  可用分类：")
        categories = detect_categories(str(knowledge_dir))
        for name in sorted(categories.keys()):
            print(f"    📂 {name}")
        return

    print(f"📂 分类 [{cat_name}]")
    print(f"   路径：{cat_dir.absolute()}\n")

    supported_exts = {'.pdf', '.md', '.txt', '.docx'}
    files = []
    for ext in supported_exts:
        files.extend(cat_dir.rglob(f"*{ext}"))

    if not files:
        print("  ⚠ 该分类下没有任何文档文件")
        return

    print(f"  共 {len(files)} 个文件：\n")
    for f in sorted(files):
        rel = f.relative_to(cat_dir)
        size = f.stat().st_size
        if size > 1024 * 1024:
            size_str = f"{size / (1024*1024):.1f} MB"
        elif size > 1024:
            size_str = f"{size / 1024:.1f} KB"
        else:
            size_str = f"{size} B"
        print(f"    {rel}  ({size_str})")


def cmd_create(args, knowledge_dir: Path):
    """创建新分类目录"""
    cat_name = args.name
    cat_dir = knowledge_dir / cat_name

    if cat_dir.exists():
        print(f"⚠ 分类 [{cat_name}] 已存在：{cat_dir.absolute()}")
        return

    # 确保根目录存在
    knowledge_dir.mkdir(parents=True, exist_ok=True)

    cat_dir.mkdir(parents=True, exist_ok=True)
    print(f"✓ 已创建分类 [{cat_name}]")
    print(f"  路径：{cat_dir.absolute()}")
    print(f"\n  提示：将文档文件放入此目录，然后运行索引：")
    print(f"    python index_knowledge.py --config rag-config.yaml")


def cmd_rename(args, knowledge_dir: Path):
    """重命名分类"""
    old_name = args.old_name
    new_name = args.new_name

    old_dir = knowledge_dir / old_name
    new_dir = knowledge_dir / new_name

    if not old_dir.exists():
        print(f"✗ 分类 [{old_name}] 不存在")
        return

    if new_dir.exists():
        print(f"✗ 分类 [{new_name}] 已存在，无法覆盖")
        print("  如需合并，请使用 merge 命令")
        return

    old_dir.rename(new_dir)
    print(f"✓ 已将分类 [{old_name}] 改名为 [{new_name}]")
    print(f"  新路径：{new_dir.absolute()}")
    print(f"\n  ⚠ 改名后需要重新索引：")
    print(f"    python index_knowledge.py --rebuild")


def cmd_merge(args, knowledge_dir: Path):
    """合并分类：将源分类的文件全部移到目标分类"""
    src_name = args.source
    dst_name = args.target

    src_dir = knowledge_dir / src_name
    dst_dir = knowledge_dir / dst_name

    if not src_dir.exists():
        print(f"✗ 源分类 [{src_name}] 不存在")
        return

    if not dst_dir.exists():
        dst_dir.mkdir(parents=True, exist_ok=True)
        print(f"✓ 已创建目标分类 [{dst_name}]")

    # 移动所有文件（保持子目录结构）
    moved = 0
    for item in src_dir.rglob("*"):
        if item.is_file():
            rel = item.relative_to(src_dir)
            dst_file = dst_dir / rel
            dst_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(item), str(dst_file))
            moved += 1
            print(f"  → {rel}")

    # 清理空的源目录
    try:
        shutil.rmtree(src_dir)
    except Exception:
        pass

    print(f"\n✓ 已将 [{src_name}] 的 {moved} 个文件合并到 [{dst_name}]")
    print(f"\n  ⚠ 合并后需要重新索引：")
    print(f"    python index_knowledge.py --rebuild")


def cmd_delete(args, knowledge_dir: Path):
    """删除分类（仅允许删除空目录，或强制删除）"""
    cat_name = args.name
    cat_dir = knowledge_dir / cat_name

    if not cat_dir.exists():
        print(f"✗ 分类 [{cat_name}] 不存在")
        return

    # 检查是否有文件
    has_files = any(cat_dir.rglob("*.*"))

    if has_files and not args.force:
        files = list(cat_dir.rglob("*.*"))
        print(f"✗ 分类 [{cat_name}] 下还有 {len(files)} 个文件，无法删除")
        print(f"  如需强制删除，请添加 --force 参数")
        print(f"  或先将文件移到其他分类：python manage_categories.py merge {cat_name} 其他分类")
        return

    if has_files and args.force:
        print(f"⚠ 即将强制删除分类 [{cat_name}] 及其 {len(list(cat_dir.rglob('*.*')))} 个文件")

    shutil.rmtree(cat_dir)
    print(f"✓ 已删除分类 [{cat_name}]")
    print(f"\n  ⚠ 删除后需要重新索引：")
    print(f"    python index_knowledge.py --rebuild")


def main():
    parser = argparse.ArgumentParser(
        description="知识库分类目录管理工具",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  python manage_categories.py list                  # 列出所有分类
  python manage_categories.py create 哲学           # 创建"哲学"分类
  python manage_categories.py create 学习/编程      # 创建子分类
  python manage_categories.py rename 哲学 西方哲学  # 改名
  python manage_categories.py merge 旧分类 新分类   # 合并分类
  python manage_categories.py delete 空分类         # 删除空分类
  python manage_categories.py delete 分类 --force   # 强制删除
  python manage_categories.py show 哲学             # 查看分类详情
        """
    )

    parser.add_argument(
        "--config", "-c", default=None,
        help="配置文件路径"
    )
    parser.add_argument(
        "--knowledge-dir", "-k", default=None,
        help="知识库根目录 (覆盖配置文件)"
    )

    subparsers = parser.add_subparsers(dest='command', help='操作命令')

    # list
    subparsers.add_parser('list', help='列出所有分类')

    # show
    p_show = subparsers.add_parser('show', help='查看分类详情')
    p_show.add_argument('name', help='分类名称')

    # create
    p_create = subparsers.add_parser('create', help='创建新分类')
    p_create.add_argument('name', help='分类名称')

    # rename
    p_rename = subparsers.add_parser('rename', help='重命名分类')
    p_rename.add_argument('old_name', help='原分类名')
    p_rename.add_argument('new_name', help='新分类名')

    # merge
    p_merge = subparsers.add_parser('merge', help='合并分类')
    p_merge.add_argument('source', help='源分类名')
    p_merge.add_argument('target', help='目标分类名')

    # delete
    p_delete = subparsers.add_parser('delete', help='删除分类')
    p_delete.add_argument('name', help='分类名称')
    p_delete.add_argument('--force', '-f', action='store_true',
                          help='强制删除（即使有文件）')

    args = parser.parse_args()

    if not args.command:
        parser.print_help()
        return

    print("=" * 60)
    print("📂 知识库分类管理工具")
    print("=" * 60)

    # 解析知识库目录
    config = load_config(args.config)
    knowledge_dir = resolve_knowledge_dir(config, args.knowledge_dir)

    commands = {
        'list': cmd_list,
        'show': cmd_show,
        'create': cmd_create,
        'rename': cmd_rename,
        'merge': cmd_merge,
        'delete': cmd_delete,
    }

    cmd_func = commands.get(args.command)
    if cmd_func:
        cmd_func(args, knowledge_dir)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
