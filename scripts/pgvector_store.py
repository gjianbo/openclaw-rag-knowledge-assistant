#!/usr/bin/env python3
"""
PGVector 向量存储适配器
基于 PostgreSQL + pgvector 扩展实现向量存储与相似度检索

表结构：
  knowledge_documents: 存储文档片段（content, metadata, embedding）

支持的操作：
  - 初始化表结构（自动创建 pgvector 扩展和表）
  - 批量添加文档
  - 相似度搜索（cosine distance）
  - 按元数据过滤
  - 清空/重建索引
"""

import sys
import json
import uuid
from typing import Optional

# Windows 控制台 UTF-8 支持
if sys.platform == 'win32':
    sys.stdout.reconfigure(encoding='utf-8')

try:
    import psycopg
    from psycopg.rows import dict_row
    from pgvector.psycopg import register_vector
except ImportError as e:
    print(f"✗ 缺少 PostgreSQL 依赖：{e}")
    print("\n请安装必要的包：")
    print("  pip install psycopg[binary] pgvector")
    sys.exit(1)


class PGVectorStore:
    """PostgreSQL + pgvector 向量存储"""

    TABLE_NAME = "knowledge_documents"

    def __init__(self, connection_string: str, embeddings,
                 collection_name: str = "knowledge_base",
                 dimensions: int = 1024,
                 distance_metric: str = "cosine"):
        """
        初始化 PGVectorStore

        参数：
            connection_string: PostgreSQL 连接字符串
            embeddings: embedding 模型实例（需实现 embed_documents / embed_query）
            collection_name: 知识库名称，用于 metadata 标记
            dimensions: 向量维度（必须与 embedding 模型输出一致）
            distance_metric: 距离度量方式 (cosine / l2 / inner_product)
        """
        self.connection_string = connection_string
        self.embeddings = embeddings
        self.collection_name = collection_name
        self.dimensions = dimensions
        self.distance_metric = distance_metric
        self._conn = None

        # 连接并初始化
        self._connect()
        self._init_table()

    @classmethod
    def from_config(cls, config: dict, embeddings) -> 'PGVectorStore':
        """从配置文件创建实例"""
        from rag_common import get_rag_config

        pg_config = get_rag_config(config, 'vectorstore.pgvector', {})
        if not pg_config:
            print("✗ 配置文件中缺少 vectorstore.pgvector 配置")
            sys.exit(1)

        # 构建连接字符串
        host = pg_config.get('host', 'localhost')
        port = pg_config.get('port', 5432)
        database = pg_config.get('database', 'rag')
        user = pg_config.get('user', 'postgres')
        password = pg_config.get('password', '')

        conn_string = f"postgresql://{user}:{password}@{host}:{port}/{database}"

        collection = pg_config.get('collection', 'knowledge_base')
        dimensions = pg_config.get('dimensions', 1024)
        distance = pg_config.get('distance_metric', 'cosine')

        return cls(
            connection_string=conn_string,
            embeddings=embeddings,
            collection_name=collection,
            dimensions=dimensions,
            distance_metric=distance
        )

    def _connect(self):
        """建立数据库连接"""
        try:
            self._conn = psycopg.connect(self.connection_string, autocommit=True)
            # 注册 pgvector 类型
            register_vector(self._conn)
            print(f"✓ PostgreSQL 连接成功")
        except psycopg.OperationalError as e:
            print(f"✗ 无法连接到 PostgreSQL：{e}")
            print("  请检查连接信息和数据库状态")
            sys.exit(1)

    def _init_table(self):
        """初始化 pgvector 扩展和数据表"""
        with self._conn.cursor() as cur:
            # 启用 pgvector 扩展
            cur.execute("CREATE EXTENSION IF NOT EXISTS vector")

            # 创建分类管理表
            cur.execute("""
                CREATE TABLE IF NOT EXISTS knowledge_categories (
                    id          SERIAL PRIMARY KEY,
                    name        VARCHAR(100) NOT NULL UNIQUE,
                    description TEXT DEFAULT '',
                    source_path TEXT DEFAULT '',
                    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)

            # 创建文档表 (DDL 不能用参数化 DEFAULT，使用 f-string)
            safe_collection = self.collection_name.replace("'", "''")
            cur.execute(f"""
                CREATE TABLE IF NOT EXISTS {self.TABLE_NAME} (
                    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                    content TEXT NOT NULL,
                    metadata JSONB DEFAULT '{{}}',
                    embedding vector({self.dimensions}),
                    collection VARCHAR(100) DEFAULT '{safe_collection}',
                    category VARCHAR(100) DEFAULT '默认',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)

            # 兼容旧表：如果 category 列不存在则添加
            cur.execute("""
                SELECT column_name FROM information_schema.columns
                WHERE table_name = %s AND column_name = 'category'
            """, (self.TABLE_NAME,))
            if not cur.fetchone():
                print("  迁移：添加 category 列...")
                cur.execute(f"""
                    ALTER TABLE {self.TABLE_NAME}
                    ADD COLUMN category VARCHAR(100) DEFAULT '默认'
                """)
                # 从 metadata 中提取已有的 category
                cur.execute(f"""
                    UPDATE {self.TABLE_NAME}
                    SET category = metadata->>'category'
                    WHERE metadata->>'category' IS NOT NULL
                      AND metadata->>'category' != ''
                """)

            # 创建索引（使用 HNSW，适合中小规模数据）
            ops_map = {
                'cosine': 'vector_cosine_ops',
                'l2': 'vector_l2_ops',
                'inner_product': 'vector_ip_ops',
            }
            ops = ops_map.get(self.distance_metric, 'vector_cosine_ops')

            # 向量索引
            cur.execute(f"""
                SELECT 1 FROM pg_indexes
                WHERE tablename = %s AND indexname = %s
            """, (self.TABLE_NAME, f"{self.TABLE_NAME}_embedding_idx"))

            if not cur.fetchone():
                print(f"正在创建 HNSW 向量索引 (metric={self.distance_metric})...")
                cur.execute(f"""
                    CREATE INDEX {self.TABLE_NAME}_embedding_idx
                    ON {self.TABLE_NAME}
                    USING hnsw (embedding {ops})
                """)
                print("✓ HNSW 索引创建成功")

            # metadata 索引 (GIN)
            cur.execute(f"""
                SELECT 1 FROM pg_indexes
                WHERE tablename = %s AND indexname = %s
            """, (self.TABLE_NAME, f"{self.TABLE_NAME}_metadata_idx"))

            if not cur.fetchone():
                cur.execute(f"""
                    CREATE INDEX {self.TABLE_NAME}_metadata_idx
                    ON {self.TABLE_NAME} USING GIN (metadata)
                """)

            # collection 索引
            cur.execute(f"""
                SELECT 1 FROM pg_indexes
                WHERE tablename = %s AND indexname = %s
            """, (self.TABLE_NAME, f"{self.TABLE_NAME}_collection_idx"))

            if not cur.fetchone():
                cur.execute(f"""
                    CREATE INDEX {self.TABLE_NAME}_collection_idx
                    ON {self.TABLE_NAME} (collection)
                """)

            # category 索引
            cur.execute(f"""
                SELECT 1 FROM pg_indexes
                WHERE tablename = %s AND indexname = %s
            """, (self.TABLE_NAME, f"{self.TABLE_NAME}_category_idx"))

            if not cur.fetchone():
                cur.execute(f"""
                    CREATE INDEX {self.TABLE_NAME}_category_idx
                    ON {self.TABLE_NAME} (category)
                """)

            # 增量索引追踪表（如不存在则创建）
            cur.execute("""
                CREATE TABLE IF NOT EXISTS indexed_files (
                    id           SERIAL PRIMARY KEY,
                    file_path    TEXT NOT NULL,
                    collection   VARCHAR(100) DEFAULT 'knowledge_base',
                    category     VARCHAR(100),
                    fingerprint  VARCHAR(64) NOT NULL,
                    chunk_count  INTEGER DEFAULT 0,
                    indexed_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE (collection, file_path)
                )
            """)
            cur.execute("""
                SELECT 1 FROM pg_indexes
                WHERE indexname = 'indexed_files_category_idx'
            """)
            if not cur.fetchone():
                cur.execute("""
                    CREATE INDEX indexed_files_category_idx
                    ON indexed_files (category)
                """)

        print(f"✓ 数据表 {self.TABLE_NAME} 已就绪 (dim={self.dimensions})")

    def add_documents(self, documents, batch_size: int = 100):
        """
        批量添加文档到向量数据库

        参数：
            documents: Document 对象列表 (metadata 中需含 category)
            batch_size: 每批处理数量
        """
        total = len(documents)
        print(f"\n正在向 PostgreSQL 写入 {total} 个文档片段...")

        # 提取文本和元数据 (清洗 NUL 字节，PG 不接受 \x00)
        texts = [doc.page_content.replace('\x00', '').strip() for doc in documents]
        metadatas = [doc.metadata for doc in documents]
        categories = [doc.metadata.get('category', '默认') for doc in documents]

        # 过滤空文本
        valid_indices = [i for i, t in enumerate(texts) if t]
        if len(valid_indices) < total:
            skipped = total - len(valid_indices)
            print(f"  ⚠ 跳过 {skipped} 个空文本片段")
            texts = [texts[i] for i in valid_indices]
            metadatas = [metadatas[i] for i in valid_indices]
            categories = [categories[i] for i in valid_indices]
            total = len(texts)

        # 批量生成 embeddings
        print("生成向量 embeddings...")
        embeddings_list = self.embeddings.embed_documents(texts)

        # 统计分类
        cat_counts = {}
        for cat in categories:
            cat_counts[cat] = cat_counts.get(cat, 0) + 1

        # 批量插入
        inserted = 0
        with self._conn.cursor() as cur:
            for i in range(0, total, batch_size):
                batch_end = min(i + batch_size, total)
                batch_texts = texts[i:batch_end]
                batch_metas = metadatas[i:batch_end]
                batch_embs = embeddings_list[i:batch_end]
                batch_cats = categories[i:batch_end]

                rows = [
                    (
                        str(uuid.uuid4()),
                        text,
                        json.dumps(meta, ensure_ascii=False),
                        emb,
                        self.collection_name,
                        cat
                    )
                    for text, meta, emb, cat
                    in zip(batch_texts, batch_metas, batch_embs, batch_cats)
                ]

                cur.executemany(f"""
                    INSERT INTO {self.TABLE_NAME}
                    (id, content, metadata, embedding, collection, category)
                    VALUES (%s, %s, %s::jsonb, %s::vector, %s, %s)
                """, rows)

                inserted = batch_end
                print(f"  写入进度：{inserted}/{total}", end='\r')

            # 同步分类信息到 knowledge_categories 表
            for cat_name in cat_counts:
                cur.execute("""
                    INSERT INTO knowledge_categories (name, description)
                    VALUES (%s, '')
                    ON CONFLICT (name) DO NOTHING
                """, (cat_name,))

        print(f"✓ 成功写入 {inserted} 个文档片段到 PostgreSQL")
        print("  分类分布：")
        for cat_name, count in sorted(cat_counts.items()):
            print(f"    📂 {cat_name}: {count} 个片段")

    def similarity_search(self, query: str, k: int = 5,
                          score_threshold: float = 0.6,
                          filter_metadata: dict = None,
                          category: str = None) -> list:
        """
        执行向量相似度搜索

        参数：
            query: 查询文本
            k: 返回结果数量
            score_threshold: 相似度阈值 (0-1)，低于此值的结果会被过滤
            filter_metadata: 元数据过滤条件，如 {"source": "xxx.pdf"}
            category: 按分类过滤，如 "学习"、"哲学"、"历史"

        返回：
            list of (Document, distance, similarity) 元组
        """
        from rag_common import Document

        # 获取查询向量
        query_embedding = self.embeddings.embed_query(query)

        # 构建距离表达式
        if self.distance_metric == 'cosine':
            distance_expr = "embedding <=> %s::vector"
        elif self.distance_metric == 'l2':
            distance_expr = "embedding <-> %s::vector"
        elif self.distance_metric == 'inner_product':
            distance_expr = "embedding <#> %s::vector"
        else:
            distance_expr = "embedding <=> %s::vector"

        # 构建 SQL
        sql = f"""
            SELECT content, metadata, category, ({distance_expr}) as distance
            FROM {self.TABLE_NAME}
            WHERE collection = %s
        """
        params = [query_embedding, self.collection_name]

        # 分类过滤
        if category:
            sql += " AND category = %s"
            params.append(category)

        # 添加元数据过滤
        if filter_metadata:
            for key, value in filter_metadata.items():
                sql += " AND metadata ->> %s = %s"
                params.extend([key, str(value)])

        sql += f"""
            ORDER BY distance
            LIMIT %s
        """
        params.append(k)

        results = []
        with self._conn.cursor(row_factory=dict_row) as cur:
            cur.execute(sql, params)
            rows = cur.fetchall()

            for row in rows:
                distance = float(row['distance'])

                if self.distance_metric == 'cosine':
                    similarity = 1.0 - distance
                elif self.distance_metric == 'l2':
                    similarity = 1.0 / (1.0 + distance)
                elif self.distance_metric == 'inner_product':
                    similarity = -distance
                else:
                    similarity = 1.0 - distance

                if similarity >= score_threshold:
                    metadata = row['metadata'] if isinstance(row['metadata'], dict) else json.loads(row['metadata'])
                    metadata['category'] = row.get('category', '默认')
                    doc = Document(
                        page_content=row['content'],
                        metadata=metadata
                    )
                    results.append((doc, distance, similarity))

        return results

    def get_stats(self) -> dict:
        """获取向量库统计信息"""
        with self._conn.cursor(row_factory=dict_row) as cur:
            cur.execute(f"""
                SELECT
                    COUNT(*) as total_documents,
                    COUNT(DISTINCT metadata->>'source') as unique_sources,
                    COUNT(DISTINCT category) as category_count,
                    pg_size_pretty(pg_total_relation_size(%s)) as table_size
                FROM {self.TABLE_NAME}
                WHERE collection = %s
            """, (self.TABLE_NAME, self.collection_name))

            stats = cur.fetchone()
            return dict(stats) if stats else {}

    def list_categories(self) -> list:
        """
        列出所有分类及其文档统计。

        返回：
            list of dict: [{name, chunk_count, file_count, description}, ...]
        """
        with self._conn.cursor(row_factory=dict_row) as cur:
            cur.execute(f"""
                SELECT
                    category as name,
                    COUNT(*) as chunk_count,
                    COUNT(DISTINCT metadata->>'source') as file_count
                FROM {self.TABLE_NAME}
                WHERE collection = %s
                GROUP BY category
                ORDER BY category
            """, (self.collection_name,))
            return [dict(row) for row in cur.fetchall()]

    def search_by_category(self, query: str, category: str, k: int = 5,
                           score_threshold: float = 0.6) -> list:
        """在指定分类中执行相似度搜索（便捷方法）"""
        return self.similarity_search(
            query=query, k=k,
            score_threshold=score_threshold,
            category=category
        )

    def clear(self):
        """清空当前 collection 的所有数据"""
        with self._conn.cursor() as cur:
            cur.execute(f"""
                DELETE FROM {self.TABLE_NAME}
                WHERE collection = %s
            """, (self.collection_name,))
            print(f"✓ 已清空 collection '{self.collection_name}' 的所有数据")

    def delete_by_category(self, category: str) -> int:
        """
        删除指定分类下的所有文档片段和索引追踪记录（用于增量重建该分类的索引）。

        返回：删除的 chunks 行数
        """
        with self._conn.cursor() as cur:
            cur.execute(f"""
                DELETE FROM {self.TABLE_NAME}
                WHERE collection = %s AND category = %s
            """, (self.collection_name, category))
            deleted = cur.rowcount
            cur.execute("""
                DELETE FROM indexed_files
                WHERE collection = %s AND category = %s
            """, (self.collection_name, category))
        print(f"✓ 已删除分类 '{category}' 的 {deleted} 个旧片段及其索引记录")
        return deleted

    # ============================================================
    # 增量索引（indexed_files 表）
    # ============================================================

    def get_indexed_files(self) -> dict:
        """
        返回当前 collection 下所有已索引文件的指纹映射：
            {file_path: {"fingerprint": str, "chunk_count": int, "category": str}}
        """
        with self._conn.cursor() as cur:
            cur.execute("""
                SELECT file_path, fingerprint, chunk_count, category
                FROM indexed_files
                WHERE collection = %s
            """, (self.collection_name,))
            rows = cur.fetchall()
        return {
            r[0]: {"fingerprint": r[1], "chunk_count": r[2], "category": r[3]}
            for r in rows
        }

    def upsert_indexed_file(self, file_path: str, fingerprint: str,
                            chunk_count: int, category: str):
        """插入或更新一条 indexed_files 记录（基于 UNIQUE (collection, file_path)）"""
        with self._conn.cursor() as cur:
            cur.execute("""
                INSERT INTO indexed_files
                    (file_path, collection, category, fingerprint, chunk_count, indexed_at)
                VALUES (%s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
                ON CONFLICT (collection, file_path) DO UPDATE SET
                    fingerprint  = EXCLUDED.fingerprint,
                    chunk_count  = EXCLUDED.chunk_count,
                    category     = EXCLUDED.category,
                    indexed_at   = CURRENT_TIMESTAMP
            """, (file_path, self.collection_name, category, fingerprint, chunk_count))

    def remove_indexed_file(self, file_path: str) -> int:
        """
        删除指定文件的 chunks 与 indexed_files 记录。
        返回：被删除的 chunks 行数
        """
        with self._conn.cursor() as cur:
            cur.execute(f"""
                DELETE FROM {self.TABLE_NAME}
                WHERE collection = %s AND metadata->>'source' = %s
            """, (self.collection_name, file_path))
            deleted = cur.rowcount
            cur.execute("""
                DELETE FROM indexed_files
                WHERE collection = %s AND file_path = %s
            """, (self.collection_name, file_path))
        return deleted

    def drop_table(self):
        """删除整个表（谨慎使用）"""
        with self._conn.cursor() as cur:
            cur.execute(f"DROP TABLE IF EXISTS {self.TABLE_NAME} CASCADE")
            print(f"⚠ 已删除表 {self.TABLE_NAME}")

    def close(self):
        """关闭数据库连接"""
        if self._conn:
            self._conn.close()
            self._conn = None

    def __del__(self):
        self.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()
        return False
