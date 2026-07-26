#!/usr/bin/env python3
"""
RAG 向量检索脚本
后端：PostgreSQL + pgvector

使用方法:
    # 使用配置文件 (推荐)
    python rag_query.py "你的问题" --config rag-config.yaml

    # 交互模式
    python rag_query.py --interactive

    # 分类过滤
    python rag_query.py "你的问题" --category 倪海厦

    # JSON 输出
    python rag_query.py "你的问题" --json
"""

import os
import sys
import argparse
import json
from pathlib import Path

# 确保能导入同目录下的模块
sys.path.insert(0, str(Path(__file__).parent))

# Windows 控制台 UTF-8 支持
if sys.platform == 'win32':
    sys.stdout.reconfigure(encoding='utf-8')

# 导入公共模块
from rag_common import (
    load_config, get_rag_config, create_embeddings, validate_required_config,
)


def similarity_search(vectorstore, query: str,
                      top_k: int = 5, score_threshold: float = 0.6,
                      category: str = None):
    """执行相似度搜索（pgvector 后端）"""

    print(f"\n🔍 检索问题：{query}")
    if category:
        print(f"   分类过滤：📂 {category}")
    print(f"   返回数量：top_k={top_k}, 阈值={score_threshold}")

    # PGVector 后端 (支持 category 过滤)
    results_raw = vectorstore.similarity_search(
        query=query,
        k=top_k,
        score_threshold=score_threshold,
        category=category
    )
    # results_raw: list of (Document, distance, similarity)
    filtered_results = []
    for doc, distance, similarity in results_raw:
        filtered_results.append((doc, similarity))

    print(f"\n✓ 找到 {len(filtered_results)} 个相关片段")
    return filtered_results


def format_results(results, include_metadata: bool = True):
    """格式化搜索结果"""
    output = []

    for i, (doc, score) in enumerate(results, 1):
        score_label = f"相似度：{score:.2%}"

        output.append(f"\n{'='*60}")
        output.append(f"📄 结果 #{i} ({score_label})")
        output.append(f"{'='*60}")

        if include_metadata:
            category = doc.metadata.get('category', '')
            source = doc.metadata.get('source', '未知来源')
            if category:
                output.append(f"分类：📂 {category}")
            output.append(f"来源：{source}")
            if 'page' in doc.metadata:
                output.append(f"页码：{doc.metadata['page']}")

        output.append(f"\n{doc.page_content}")

    return "\n".join(output)


def format_results_json(results, query: str) -> dict:
    """格式化为 JSON"""
    json_results = []
    for i, (doc, score) in enumerate(results, 1):
        json_results.append({
            "rank": i,
            "similarity": float(score),
            "source": doc.metadata.get('source', 'unknown'),
            "content": doc.page_content,
            "metadata": doc.metadata
        })

    return {
        "query": query,
        "backend": "pgvector",
        "results": json_results
    }


def run_interactive(vectorstore, top_k: int,
                    score_threshold: float, category: str = None):
    """交互模式"""
    print("\n💬 进入交互模式 (输入 'quit' 退出)")
    print("-" * 60)

    # 显示可用分类
    if hasattr(vectorstore, 'list_categories'):
        categories = vectorstore.list_categories()
        if categories:
            print("\n  可用分类：")
            for cat in categories:
                print(f"    📂 {cat['name']} ({cat['chunk_count']} 片段 / {cat['file_count']} 文件)")
            print(f"\n  提示：输入 /cat 分类名 切换分类过滤")
            print(f"       输入 /cat 取消过滤（搜索全部分类）")

    if category:
        print(f"\n  当前分类过滤：📂 {category}")

    print("-" * 60)

    while True:
        try:
            query = input("\n你的问题：").strip()
            if query.lower() in ['quit', 'exit', 'q']:
                print("再见！")
                break
            if not query:
                continue

            # 交互命令
            if query.startswith('/'):
                parts = query.split(maxsplit=1)
                cmd = parts[0].lower()

                if cmd in ('/cat', '/category'):
                    if len(parts) > 1 and parts[1].strip():
                        category = parts[1].strip()
                        print(f"  ✓ 已切换到分类：📂 {category}")
                    else:
                        category = None
                        print(f"  ✓ 已取消分类过滤（搜索全部）")
                    continue

                elif cmd in ('/categories', '/list'):
                    if hasattr(vectorstore, 'list_categories'):
                        cats = vectorstore.list_categories()
                        if cats:
                            print("\n  知识库分类：")
                            for cat in cats:
                                print(f"    📂 {cat['name']} ({cat['chunk_count']} 片段 / {cat['file_count']} 文件)")
                        else:
                            print("  ⚠ 暂无分类数据")
                    continue

                elif cmd == '/help':
                    print("  可用命令：")
                    print("    /cat 分类名    切换分类过滤")
                    print("    /cat           取消分类过滤")
                    print("    /list          列出所有分类")
                    print("    /help          显示帮助")
                    print("    quit           退出")
                    continue

                else:
                    print(f"  ⚠ 未知命令：{cmd}，输入 /help 查看帮助")
                    continue

            results = similarity_search(
                vectorstore, query,
                top_k=top_k,
                score_threshold=score_threshold,
                category=category
            )

            if results:
                print(format_results(results))
            else:
                print("\n⚠️  未找到足够相关的信息")
                print("   建议：尝试更具体的关键词或降低阈值")

        except KeyboardInterrupt:
            print("\n\n再见！")
            break


def main():
    parser = argparse.ArgumentParser(description="RAG 向量检索工具")
    parser.add_argument(
        "query",
        nargs="?",
        help="检索问题"
    )
    parser.add_argument(
        "--config", "-c",
        default=None,
        help="配置文件路径 (默认自动查找 rag-config.yaml)"
    )
    parser.add_argument(
        "--top-k", "-k",
        type=int,
        default=None,
        help="返回结果数量 (默认：5)"
    )
    parser.add_argument(
        "--score-threshold", "-t",
        type=float,
        default=None,
        help="相似度阈值 (默认：0.6)"
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="以 JSON 格式输出结果"
    )
    parser.add_argument(
        "--interactive", "-i",
        action="store_true",
        help="交互模式 (连续问答)"
    )
    parser.add_argument(
        "--category",
        default=None,
        help="按分类过滤 (如：学习、哲学、历史)"
    )
    parser.add_argument(
        "--list-categories",
        action="store_true",
        help="列出所有知识库分类"
    )

    args = parser.parse_args()

    print("=" * 60)
    print("🤖 OpenClaw RAG 智能检索")
    print("=" * 60)

    # 1. 加载配置
    config = load_config(args.config)
    validate_required_config(config, top_k_override=args.top_k)

    # 命令行参数覆盖
    top_k = args.top_k or get_rag_config(config, 'retrieval.top_k', 5)
    score_threshold = (args.score_threshold
                       if args.score_threshold is not None
                       else get_rag_config(config, 'retrieval.score_threshold', 0.6))

    print(f"\n向量存储后端：pgvector")

    try:
        # 2. 创建 Embedding 模型
        embeddings = create_embeddings(config)

        # 3. 加载向量库 (PostgreSQL + pgvector)
        from pgvector_store import PGVectorStore
        vectorstore = PGVectorStore.from_config(config, embeddings)

        # 显示统计
        stats = vectorstore.get_stats()
        print(f"  - 文档片段：{stats.get('total_documents', '?')} 个")
        print(f"  - 独立来源：{stats.get('unique_sources', '?')} 个")

        print("✓ 向量数据库加载成功")

        # 4a. 列出分类 (如果指定了 --list-categories)
        if args.list_categories:
            if hasattr(vectorstore, 'list_categories'):
                categories = vectorstore.list_categories()
                if categories:
                    print("\n📂 知识库分类列表：")
                    print(f"{'分类':<20} {'片段数':>8} {'文件数':>8}")
                    print("-" * 40)
                    for cat in categories:
                        print(f"  📂 {cat['name']:<16} {cat['chunk_count']:>8} {cat['file_count']:>8}")
                else:
                    print("\n⚠ 暂无分类数据")

            if hasattr(vectorstore, 'close'):
                vectorstore.close()
            return

        # 4b. 执行检索
        category = args.category

        if args.interactive or not args.query:
            run_interactive(vectorstore, top_k, score_threshold,
                            category=category)
        else:
            results = similarity_search(
                vectorstore, args.query,
                top_k=top_k,
                score_threshold=score_threshold,
                category=category
            )

            if args.json:
                output = format_results_json(results, args.query)
                print(json.dumps(output, ensure_ascii=False, indent=2))
            else:
                print(format_results(results))

            if not results:
                print("\n⚠️  未找到足够相关的信息")
                print("   建议：尝试更具体的关键词或降低阈值")

        # 清理 PG 连接
        if hasattr(vectorstore, 'close'):
            vectorstore.close()

    except FileNotFoundError as e:
        print(f"\n✗ 错误：{e}")
        sys.exit(1)
    except Exception as e:
        print(f"\n✗ 检索失败：{e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()
