-- ============================================================
-- RAG 知识库 PostgreSQL 数据库初始化脚本
-- 
-- 使用方法：
--   1. Docker 部署 (推荐)：
--      docker run -d --name pgvector \
--        -e POSTGRES_PASSWORD=<your-password> \
--        -e POSTGRES_DB=rag \
--        -p 5432:5432 \
--        pgvector/pgvector:pg16
--
--   2. 执行本脚本：
--      psql -h localhost -U postgres -d rag -f init_database.sql
--
--   3. 或者在 Docker 中执行：
--      docker exec -i pgvector psql -U postgres -d rag < init_database.sql
--
-- 注意：如果使用 pgvector/pgvector:pg16 镜像，pgvector 扩展已预装
-- ============================================================

-- 1. 启用 pgvector 扩展
CREATE EXTENSION IF NOT EXISTS vector;

-- 2. 创建知识库分类表（管理知识库分类信息）
CREATE TABLE IF NOT EXISTS knowledge_categories (
    id          SERIAL PRIMARY KEY,
    name        VARCHAR(100) NOT NULL UNIQUE,  -- 分类名称 (学习、哲学、历史等)
    description TEXT DEFAULT '',               -- 分类描述
    source_path TEXT DEFAULT '',               -- 来源目录路径
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE knowledge_categories IS '知识库分类管理表';
COMMENT ON COLUMN knowledge_categories.name IS '分类名称，自动从目录结构提取';
COMMENT ON COLUMN knowledge_categories.source_path IS '分类对应的原始目录路径';

-- 3. 创建文档片段表（核心表，存储向量化的文档内容）
--
-- 注意：vector 维度需要与 Embedding 模型输出一致
--   BGE-M3                    → 1024 维
--   nomic-embed-text-v2-moe   → 1024 维 (可配置)
--   text-embedding-3-small    → 1536 维
--   text-embedding-3-large    → 3072 维
--
-- 如果切换了 Embedding 模型导致维度变化，需要：
--   DROP TABLE knowledge_documents;
--   然后重新执行本脚本并重建索引

CREATE TABLE IF NOT EXISTS knowledge_documents (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    content     TEXT NOT NULL,                    -- 文档片段原文
    metadata    JSONB DEFAULT '{}',               -- 元数据 (来源、页码等)
    embedding   vector(1024),                     -- 向量 (维度根据模型调整)
    collection  VARCHAR(100) DEFAULT 'knowledge_base',  -- 知识库集合名
    category    VARCHAR(100) DEFAULT 'default',   -- 分类 (学习/哲学/历史等)
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE knowledge_documents IS 'RAG 知识库文档片段与向量存储';
COMMENT ON COLUMN knowledge_documents.content IS '文档文本片段（分块后）';
COMMENT ON COLUMN knowledge_documents.metadata IS 'JSON 元数据：source, page, chunk_index 等';
COMMENT ON COLUMN knowledge_documents.embedding IS '文档向量化表示';
COMMENT ON COLUMN knowledge_documents.collection IS '知识库集合标识';
COMMENT ON COLUMN knowledge_documents.category IS '文档分类，从目录结构自动提取';

-- 4. 创建索引

-- 4a. 向量相似度索引 (HNSW)
--     cosine 距离 → vector_cosine_ops
--     L2 距离     → vector_l2_ops
--     内积       → vector_ip_ops
CREATE INDEX IF NOT EXISTS knowledge_documents_embedding_idx
    ON knowledge_documents
    USING hnsw (embedding vector_cosine_ops);

-- 4b. JSONB 元数据索引 (GIN) — 加速 metadata 字段过滤
CREATE INDEX IF NOT EXISTS knowledge_documents_metadata_idx
    ON knowledge_documents USING GIN (metadata);

-- 4c. collection 索引 — 加速按集合过滤
CREATE INDEX IF NOT EXISTS knowledge_documents_collection_idx
    ON knowledge_documents (collection);

-- 4d. category 索引 — 加速按分类过滤
CREATE INDEX IF NOT EXISTS knowledge_documents_category_idx
    ON knowledge_documents (category);

-- 5. 创建索引配置表（记录索引构建时的参数信息）
CREATE TABLE IF NOT EXISTS index_config (
    id         SERIAL PRIMARY KEY,
    config     JSONB NOT NULL,                   -- 索引配置 JSON
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE index_config IS '记录索引构建参数（模型、分块设置等）';

-- 5b. 创建已索引文件追踪表（增量索引用）
--     fingerprint = "{size}_{mtime}_{xxh_head}"，命中则跳过
CREATE TABLE IF NOT EXISTS indexed_files (
    id           SERIAL PRIMARY KEY,
    file_path    TEXT NOT NULL,                         -- 相对知识库根目录的路径
    collection   VARCHAR(100) DEFAULT 'knowledge_base',
    category     VARCHAR(100),
    fingerprint  VARCHAR(64) NOT NULL,                  -- size_mtime_hash
    chunk_count  INTEGER DEFAULT 0,
    indexed_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (collection, file_path)
);

CREATE INDEX IF NOT EXISTS indexed_files_category_idx
    ON indexed_files (category);

COMMENT ON TABLE indexed_files IS '已索引文件追踪表，用于增量索引';
COMMENT ON COLUMN indexed_files.fingerprint IS '文件指纹 (size_mtime_hash)，用于变更检测';

-- 6. 创建常用查询视图

-- 6a. 知识库概览视图
CREATE OR REPLACE VIEW v_knowledge_overview AS
SELECT
    collection,
    category,
    COUNT(*) AS chunk_count,
    COUNT(DISTINCT metadata->>'source') AS file_count,
    pg_size_pretty(pg_total_relation_size('knowledge_documents')) AS total_size
FROM knowledge_documents
GROUP BY collection, category
ORDER BY collection, category;

COMMENT ON VIEW v_knowledge_overview IS '按集合和分类统计知识库概览';

-- 6b. 文件详情视图
CREATE OR REPLACE VIEW v_file_details AS
SELECT
    category,
    metadata->>'source' AS source_file,
    COUNT(*) AS chunk_count,
    MIN(created_at) AS first_indexed,
    MAX(created_at) AS last_indexed
FROM knowledge_documents
GROUP BY category, metadata->>'source'
ORDER BY category, source_file;

COMMENT ON VIEW v_file_details IS '按文件统计索引详情';

-- 7. 初始化完成提示
DO $$
BEGIN
    RAISE NOTICE '========================================';
    RAISE NOTICE '  RAG 知识库数据库初始化完成';
    RAISE NOTICE '========================================';
    RAISE NOTICE '';
    RAISE NOTICE '已创建：';
    RAISE NOTICE '  - knowledge_categories  (分类管理表)';
    RAISE NOTICE '  - knowledge_documents   (文档向量表, dim=1024)';
    RAISE NOTICE '  - index_config          (索引配置表)';
    RAISE NOTICE '  - v_knowledge_overview  (知识库概览视图)';
    RAISE NOTICE '  - v_file_details        (文件详情视图)';
    RAISE NOTICE '';
    RAISE NOTICE '常用查询：';
    RAISE NOTICE '  SELECT * FROM v_knowledge_overview;';
    RAISE NOTICE '  SELECT * FROM v_file_details;';
    RAISE NOTICE '  SELECT * FROM knowledge_categories;';
    RAISE NOTICE '';
END $$;
