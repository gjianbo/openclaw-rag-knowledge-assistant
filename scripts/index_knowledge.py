#!/usr/bin/env python3
"""
知识库向量化索引工具
后端：PostgreSQL + pgvector

使用方法:
    # 全量索引（默认，向后兼容）
    python index_knowledge.py

    # 强制重建
    python index_knowledge.py --rebuild

    # 增量索引（只处理新增/变更的文件，跳过未变化的）
    python index_knowledge.py --incremental

    # 只处理指定分类（增量模式）
    python index_knowledge.py --category 倪海厦

    # 监控模式：每 5 分钟自动扫描变更
    python index_knowledge.py --watch

    # 监控模式：自定义间隔（秒）
    python index_knowledge.py --watch 600
"""

import os
import sys
import argparse
import json
import time
from pathlib import Path

# 确保能导入同目录下的模块
sys.path.insert(0, str(Path(__file__).parent))

# Windows 控制台 UTF-8 支持
if sys.platform == 'win32':
    sys.stdout.reconfigure(encoding='utf-8')

# 导入公共模块
from rag_common import (
    load_config, get_rag_config, create_embeddings,
    load_documents, load_documents_multi, detect_categories,
    split_documents, detect_embedding_dimensions,
    resolve_knowledge_dirs, scan_disk_files,
    compute_file_fingerprint, _load_single_file, Document, validate_required_config,
)


def save_pg_config(config_info: dict, store):
    """保存 PG 索引配置到数据库"""
    try:
        with store._conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS index_config (
                    id SERIAL PRIMARY KEY,
                    config JSONB NOT NULL,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            cur.execute("DELETE FROM index_config")
            cur.execute(
                "INSERT INTO index_config (config) VALUES (%s::jsonb)",
                (json.dumps(config_info, ensure_ascii=False),)
            )
        print("✓ 索引配置已保存到 PostgreSQL")
    except Exception as e:
        print(f"⚠ 保存索引配置失败（不影响数据）：{e}")


def init_store(config):
    """创建 Embedding 模型和 PGVectorStore（含维度探测）"""
    embeddings = create_embeddings(config)

    dims = detect_embedding_dimensions(embeddings)
    pg_dims = get_rag_config(config, 'vectorstore.pgvector.dimensions', 1024)
    if dims != pg_dims:
        print(f"⚠ 检测到向量维度 ({dims}) 与配置 ({pg_dims}) 不一致，使用实际维度 {dims}")
        if 'rag' in config and 'vectorstore' in config['rag']:
            if 'pgvector' in config['rag']['vectorstore']:
                config['rag']['vectorstore']['pgvector']['dimensions'] = dims
            else:
                config['rag']['vectorstore']['pgvector'] = {'dimensions': dims}
        elif 'vectorstore' in config:
            if 'pgvector' not in config['vectorstore']:
                config['vectorstore']['pgvector'] = {'dimensions': dims}
            else:
                config['vectorstore']['pgvector']['dimensions'] = dims

    from pgvector_store import PGVectorStore
    store = PGVectorStore.from_config(config, embeddings)
    return store, embeddings, dims


def print_store_stats(store, dims=None):
    """打印向量库统计信息"""
    stats = store.get_stats()
    print(f"\n  - 文档片段：{stats.get('total_documents', '?')} 个")
    print(f"  - 独立来源：{stats.get('unique_sources', '?')} 个")
    print(f"  - 分类数量：{stats.get('category_count', '?')} 个")
    print(f"  - 表大小：{stats.get('table_size', '?')}")
    if dims:
        print(f"  - 向量维度：{dims}")

    categories = store.list_categories()
    if categories:
        print(f"\n  知识库分类：")
        for cat in categories:
            print(f"    📂 {cat['name']}: {cat['chunk_count']} 片段 / {cat['file_count']} 文件")


# ============================================================
# 全量索引（原有逻辑）
# ============================================================

def full_index(store, config, knowledge_dirs, category=None, rebuild=False):
    """全量索引：加载所有文档 → 分块 → 写入"""
    # 加载文档
    if len(knowledge_dirs) == 1:
        documents, knowledge_path = load_documents(str(knowledge_dirs[0]))
        knowledge_paths = [knowledge_path]
    else:
        documents, knowledge_paths = load_documents_multi(
            [str(d) for d in knowledge_dirs], config)

    if not documents:
        print("\n✗ 未找到任何可索引的文档!")
        print("   支持格式：.pdf, .md, .txt, .docx")
        return 0

    # 按分类过滤
    if category:
        before = len(documents)
        documents = [d for d in documents if d.metadata.get('category') == category]
        print(f"\n按分类过滤：只保留 [{category}]")
        print(f"  过滤前：{before} → 过滤后：{len(documents)} 个文档片段")
        if not documents:
            print(f"\n✗ 分类 [{category}] 下没有文档")
            return 0

    # 清空旧数据
    if rebuild:
        print("\n⚠ 正在清空已有数据...")
        store.clear()
        print("✓ 已清理旧数据")
    elif category:
        print(f"\n⚠ 增量重建分类 [{category}]，先清空该分类旧数据...")
        store.delete_by_category(category)

    # 分块 + 写入
    chunks = split_documents(documents, config)
    store.add_documents(chunks)

    print(f"\n✓ 向量数据库写入成功!")
    print_store_stats(store)
    return len(chunks)


# ============================================================
# 增量索引
# ============================================================

def incremental_index(store, config, knowledge_dirs, category=None):
    """
    增量索引：扫描磁盘 → 对比指纹 → 只处理新增和变更的文件。

    返回：(new_count, skipped_count, changed_count, orphan_count)
    """
    print(f"\n{'─'*60}")
    print(f"📊 增量索引扫描")
    print(f"{'─'*60}")

    # 1. 扫描磁盘文件
    disk_files = scan_disk_files(knowledge_dirs)

    # 按分类过滤
    if category:
        disk_files = {k: v for k, v in disk_files.items()
                      if v['category'] == category}

    if not disk_files:
        print(f"  没有找到可索引的文件")
        return 0, 0, 0, 0

    # 2. 获取已索引文件
    indexed_files = store.get_indexed_files()
    if category:
        indexed_files = {k: v for k, v in indexed_files.items()
                         if v.get('category') == category}

    # 3. 分类比较
    unchanged = []   # 指纹相同，跳过
    changed = []     # 指纹变化，重新切块
    new_files = []   # 磁盘有、DB 无
    orphaned = []    # DB 有、磁盘无

    for rel_path, info in disk_files.items():
        if rel_path in indexed_files:
            if indexed_files[rel_path]['fingerprint'] == info['fingerprint']:
                unchanged.append(rel_path)
            else:
                changed.append(rel_path)
        else:
            new_files.append(rel_path)

    for rel_path in indexed_files:
        if rel_path not in disk_files:
            orphaned.append(rel_path)

    print(f"  扫描到 {len(disk_files)} 个文件")
    print(f"  未变化: {len(unchanged)}  变更: {len(changed)}  "
          f"新增: {len(new_files)}  已删除: {len(orphaned)}")

    # 4. 清理孤儿（文件已从磁盘删除）
    orphan_chunks = 0
    for rel_path in orphaned:
        deleted = store.remove_indexed_file(rel_path)
        orphan_chunks += deleted
        print(f"  🗑  清理已删除文件: {rel_path} ({deleted} chunks)")

    # 5. 处理变更和新增文件
    to_process = changed + new_files
    if not to_process:
        print(f"\n✓ 所有文件均未变化，无需更新")
        return 0, len(unchanged), 0, len(orphaned)

    print(f"\n  需要处理 {len(to_process)} 个文件...")
    new_chunk_total = 0

    for rel_path in to_process:
        info = disk_files[rel_path]
        abs_path = info['abs_path']
        root = info['root']

        print(f"  📄 处理: {rel_path} ...", end=" ", flush=True)

        # 加载单个文件
        docs, cat = _load_single_file(abs_path, root)
        if not docs:
            # 无内容也要记录指纹，避免每次都重试
            store.upsert_indexed_file(rel_path, info['fingerprint'], 0, cat)
            print("(无内容，已记录)")
            continue

        # 分块
        chunks = split_documents(docs, config)

        # 先删除该文件的旧 chunks（变更文件的情况）
        if rel_path in indexed_files:
            store.remove_indexed_file(rel_path)

        # 写入新 chunks
        store.add_documents(chunks)

        # 更新指纹记录
        store.upsert_indexed_file(
            rel_path, info['fingerprint'], len(chunks), cat)

        new_chunk_total += len(chunks)
        print(f"✓ {len(chunks)} chunks")

    # 6. 为未变化的文件确认指纹记录存在（首次迁移场景）
    for rel_path in unchanged:
        if rel_path not in indexed_files:
            # 理论上不会到这里，但防御性处理
            info = disk_files[rel_path]
            store.upsert_indexed_file(
                rel_path, info['fingerprint'], 0, info['category'])

    print(f"\n✓ 增量索引完成: 新增/更新 {len(to_process)} 个文件, "
          f"写入 {new_chunk_total} chunks, "
          f"跳过 {len(unchanged)} 个未变化, "
          f"清理 {len(orphaned)} 个已删除文件 ({orphan_chunks} chunks)")

    return len(new_files), len(unchanged), len(changed), len(orphaned)


# ============================================================
# 主函数
# ============================================================

def main():
    parser = argparse.ArgumentParser(description="知识库向量化索引工具")
    parser.add_argument(
        "--config", "-c",
        default=None,
        help="配置文件路径 (默认自动查找 rag-config.yaml)"
    )
    parser.add_argument(
        "--knowledge-dir", "-k",
        default=None,
        help="知识库目录路径 (覆盖配置文件，多个路径用逗号分隔)"
    )
    parser.add_argument(
        "--chunk-size",
        type=int,
        default=None,
        help="文本分块大小 (覆盖配置文件)"
    )
    parser.add_argument(
        "--chunk-overlap",
        type=int,
        default=None,
        help="文本分块重叠 (覆盖配置文件)"
    )
    parser.add_argument(
        "--rebuild",
        action="store_true",
        help="强制重建向量库 (删除已有数据)"
    )
    parser.add_argument(
        "--category",
        default=None,
        help="只处理指定分类（增量模式下生效）"
    )
    parser.add_argument(
        "--incremental", "-i",
        action="store_true",
        help="增量索引：只处理新增/变更的文件"
    )
    parser.add_argument(
        "--watch", "-w",
        nargs='?',
        const=300,
        type=int,
        metavar='SECONDS',
        help="监控模式：每隔 N 秒自动扫描变更（默认 300 秒）"
    )

    args = parser.parse_args()

    print("=" * 60)
    print("📚 OpenClaw RAG 知识库索引工具")
    print("=" * 60)

    # 1. 加载配置
    config = load_config(args.config)
    validate_required_config(config, knowledge_dir_override=args.knowledge_dir)

    # 解析知识库目录列表
    knowledge_dirs = resolve_knowledge_dirs(config, args.knowledge_dir)
    knowledge_dirs_str = [str(d) for d in knowledge_dirs]

    print(f"\n向量存储后端：pgvector")
    print(f"知识库目录：{', '.join(knowledge_dirs_str)}")

    # 确定运行模式
    use_incremental = args.incremental or args.category or args.watch is not None
    use_watch = args.watch is not None

    try:
        # 2. 初始化 Embedding + PGVectorStore
        store, embeddings, dims = init_store(config)

        if use_watch:
            # ── 监控模式 ───────────────────────────────
            interval = args.watch
            print(f"\n👀 监控模式已启动 (间隔 {interval} 秒, Ctrl+C 退出)")
            print(f"{'═'*60}")

            run_count = 0
            try:
                while True:
                    run_count += 1
                    ts = time.strftime('%H:%M:%S')
                    print(f"\n[{ts}] ── 第 {run_count} 轮扫描 ──")

                    try:
                        new, skip, chg, orph = incremental_index(
                            store, config, knowledge_dirs, args.category)
                        if new == 0 and chg == 0 and orph == 0:
                            print(f"[{ts}] 无变化，等待 {interval} 秒...")
                        else:
                            print_store_stats(store, dims)
                    except Exception as e:
                        print(f"[{ts}] ⚠ 本轮索引出错: {e}")
                        import traceback
                        traceback.print_exc()

                    time.sleep(interval)

            except KeyboardInterrupt:
                print(f"\n\n👋 监控已停止 (共运行 {run_count} 轮)")

        elif use_incremental:
            # ── 增量索引 ───────────────────────────────
            incremental_index(store, config, knowledge_dirs, args.category)
            print_store_stats(store, dims)

            print("\n" + "=" * 60)
            print("✅ 增量索引完成！")
            print("=" * 60)

        else:
            # ── 全量索引 ───────────────────────────────
            chunk_count = full_index(
                store, config, knowledge_dirs,
                category=args.category, rebuild=args.rebuild)

            if chunk_count > 0:
                # 全量索引后也更新 indexed_files 表（为后续增量做基线）
                print("\n正在记录文件指纹（为增量索引建立基线）...")
                disk_files = scan_disk_files(knowledge_dirs)
                for rel_path, info in disk_files.items():
                    # 统计该文件的 chunks 数
                    with store._conn.cursor() as cur:
                        cur.execute(
                            "SELECT COUNT(*) FROM knowledge_documents "
                            "WHERE collection = %s AND metadata->>'source' = %s",
                            (store.collection_name, rel_path))
                        cnt = cur.fetchone()[0]
                    store.upsert_indexed_file(
                        rel_path, info['fingerprint'], cnt, info['category'])
                print(f"✓ 已记录 {len(disk_files)} 个文件指纹")

            print("\n" + "=" * 60)
            print("✅ 索引完成！现在可以使用 RAG 进行智能检索了")
            print("   提示：下次可使用 --incremental 只处理变更文件")
            print("=" * 60)

        # 保存配置
        config_info = {
            "knowledge_dirs": [str(d.absolute()) for d in knowledge_dirs],
            "backend": "pgvector",
            "embedding_model": get_rag_config(config, 'embedding.model', 'unknown'),
            "embedding_type": get_rag_config(config, 'embedding.type', 'unknown'),
            "dimensions": dims,
            "chunk_size": get_rag_config(config, 'chunking.chunk_size', 500),
            "chunk_overlap": get_rag_config(config, 'chunking.chunk_overlap', 50),
        }
        save_pg_config(config_info, store)
        store.close()

    except FileNotFoundError as e:
        print(f"\n✗ 错误：{e}")
        sys.exit(1)
    except Exception as e:
        print(f"\n✗ 索引失败：{e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()
