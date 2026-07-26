---
name: rag-knowledge-assistant
description: 基于 PostgreSQL + pgvector 的 RAG 知识库助手。支持语义检索、分类管理和文本型 PDF、Word、Markdown、TXT 入库；不支持扫描件 OCR 或 Excel。知识库使用可配置根目录，第一级子目录自动成为分类（如 数学/、哲学/、历史/），由 manage_categories.py 统一管理。触发词："从知识库查"、"检索文档"、"RAG 查询"、"向量搜索"、"语义检索"、"知识库"等。
version: 2.0.0
---

# RAG 知识库检索助手

基于 PostgreSQL + pgvector 的智能知识库检索系统，支持语义理解、分类过滤和多格式文档处理。

## 架构概览

```
用户提问 → Embedding (硅基流动 BGE-M3) → 向量检索 (pgvector cosine) → 分类过滤 → 溯源回答
                                                                                      ↓
                                                                              知识库分类目录
                                                                              <knowledge-dir>\
                                                                              ├── 数学\
                                                                              ├── 哲学\
                                                                              └── 历史\
```

### 技术栈

| 组件 | 选型 | 说明 |
|------|------|------|
| 向量存储 | PostgreSQL 17 + pgvector 0.8.2 | <host>:<port>/<database> |
| Embedding | 硅基流动 BAAI/bge-m3 | 1024 维，OpenAI 兼容 API |
| 文档处理 | pypdf + unstructured + python-docx | 文本型 PDF / DOCX / MD / TXT |
| 向量索引 | HNSW (cosine) | 自动创建，无需手动维护 |
| 分类系统 | 第一级子目录 = 分类 | 自动识别，存入 DB category 列 |

## 核心工作流

### 执行前必须收集配置

在执行任何索引、检索或分类操作前，先确认 `rag-config.yaml` 与 `rag-config.local.yaml` 已提供：

- 知识库根目录：`rag.knowledge_bases[].path`（索引时也可用 `--knowledge-dir` 提供）。
- PostgreSQL：`host`、`port`、`database`、`user`、`password`。
- Embedding：`type`、`model`、`api_url`；API 类型另需 `api_key`，Ollama 不需要 Key。
- 检索 K：`rag.retrieval.top_k`，必须为正整数；查询时可用 `--top-k` 覆盖。

不要在对话、`SKILL.md`、`README.md` 或可提交的 `rag-config.yaml` 填写密码和 API Key。将它们写入已忽略的 `rag-config.local.yaml`，或仅将 API Key 放入 `EMBEDDING_API_KEY` 环境变量。脚本会在连接外部服务前校验这些必填项，缺失时停止执行。

### 当用户提问涉及知识库检索时

1. **判断是否需要检索**：用户问题涉及"知识库"、"文档"、"检索"、或需要查找已有资料时，触发 RAG 检索
2. **执行检索**：
   ```bash
   cd E:\flutter\rag-knowledge-assistant\scripts
   python rag_query.py "用户的问题" --config rag-config.yaml -k 5 --json
   ```
3. **按分类过滤**（如用户指定了领域）：
   ```bash
   python rag_query.py "问题" --category 数学 --json
   ```
4. **组织回答**：基于检索结果生成回答，必须标注来源文件、分类和页码

### 当用户要求管理知识库时

**创建分类目录**：
```bash
python manage_categories.py --knowledge-dir "<knowledge-dir>" create 哲学
```

**列出所有分类**：
```bash
python manage_categories.py --knowledge-dir "<knowledge-dir>" list
```

**改名**：
```bash
python manage_categories.py --knowledge-dir "<knowledge-dir>" rename 旧名 新名
```

**合并分类**：
```bash
python manage_categories.py --knowledge-dir "<knowledge-dir>" merge 源分类 目标分类
```

**查看分类详情**（文件列表）：
```bash
python manage_categories.py --knowledge-dir "<knowledge-dir>" show 数学
```

### 当用户添加新文档后需要重建索引

```bash
cd E:\flutter\rag-knowledge-assistant\scripts
python index_knowledge.py --config rag-config.yaml --rebuild
```

## 分类系统

### 目录结构规则

知识库根目录（`<knowledge-dir>`）下的**第一级子目录**自动成为分类：

```
<knowledge-dir>\              ← 知识库根目录
├── 数学\                    → 分类 = "数学"
│   ├── L1一年级教材.pdf
│   └── L2二年级教材.pdf
├── 哲学\                    → 分类 = "哲学"
│   └── 理想国.pdf
├── 历史\                    → 分类 = "历史"
│   └── 明朝那些事儿.docx
└── 杂项笔记.md              → 分类 = "默认" (根目录文件)
```

- 分类名 = 文件夹名，支持中文
- 每个分类目录内支持多级子目录
- 根目录直接放的文件归为"默认"分类
- 分类由 `manage_categories.py` 统一管理，用户只负责往目录里放文件

### 检索时按分类过滤

```bash
# 只在"数学"分类中搜索
python rag_query.py "加减法" --category 数学

# 交互模式中切换分类
python rag_query.py --interactive
> /cat 数学       # 切换到数学分类
> /cat            # 取消分类过滤（搜全部）
> /list           # 列出所有分类
```

## 配置文件 (rag-config.yaml)

### 必填配置模板

```yaml
rag:
  vectorstore:
    type: pgvector
    pgvector:
      host: <your-host>
      port: 5432
      database: <your-database>
      user: <your-user>
      password: <your-password>
      collection: knowledge_base
      dimensions: 1024
      distance_metric: cosine

  embedding:
    type: api
    model: BAAI/bge-m3
    api_url: https://api.siliconflow.cn/v1
    api_key: <your-api-key>
    dimensions: 1024
    # send_dimensions: false  # 硅基流动不支持此参数，默认不发送

  retrieval:
    top_k: 5
    score_threshold: 0.6

  chunking:
    chunk_size: 500
    chunk_overlap: 50

  knowledge_bases:
    - name: default
      path: <your-knowledge-directory>
      enabled: true
```

### 切换 Embedding 后端

```yaml
# 硅基流动 API (当前使用)
embedding:
  type: api
  model: BAAI/bge-m3
  api_url: https://api.siliconflow.cn/v1
  api_key: <your-key>
  dimensions: 1024

# Ollama 本地
embedding:
  type: ollama
  model: nomic-embed-text-v2-moe
  api_url: http://localhost:11434
  dimensions: 1024
```

### 向量存储 (固定 PostgreSQL + pgvector)

```yaml
vectorstore:
  pgvector:
    host: <your-host>
    port: 5432
    database: <your-database>
    user: <your-user>
    password: <your-password>      # 建议放入 rag-config.local.yaml
    collection: knowledge_base
    dimensions: 1024
    distance_metric: cosine
```

## 命令速查

### 索引管理

```bash
# 构建/追加索引
python index_knowledge.py --config rag-config.yaml

# 强制重建 (清空后重新索引)
python index_knowledge.py --config rag-config.yaml --rebuild

# 指定后端
python index_knowledge.py --backend pgvector --rebuild
```

### 检索查询

```bash
# 单次查询
python rag_query.py "你的问题"

# 按分类检索
python rag_query.py "问题" --category 数学

# 交互模式 (支持 /cat, /list, /help 命令)
python rag_query.py --interactive

# JSON 输出 (供程序调用)
python rag_query.py "问题" --json

# 调整检索参数
python rag_query.py "问题" -k 10 -t 0.4

# 列出所有分类
python rag_query.py --list-categories
```

## 文档支持范围

- 支持：文本型 PDF、DOCX、Markdown、TXT。
- 不支持：扫描件/图片型 PDF（无 OCR）、Excel（`.xlsx`）。扫描件请先通过外部工具 OCR 为带文本层的 PDF。

### 分类管理

```bash
# 列出所有分类及文件统计
python manage_categories.py --knowledge-dir "<knowledge-dir>" list

# 创建新分类
python manage_categories.py --knowledge-dir "<knowledge-dir>" create 哲学

# 改名
python manage_categories.py --knowledge-dir "<knowledge-dir>" rename 哲学 西方哲学

# 合并分类
python manage_categories.py --knowledge-dir "<knowledge-dir>" merge 旧分类 新分类

# 查看详情
python manage_categories.py --knowledge-dir "<knowledge-dir>" show 数学

# 删除 (仅空目录)
python manage_categories.py --knowledge-dir "<knowledge-dir>" delete 空分类
```

### 数据库初始化

```bash
# Docker 部署
docker run -d --name pgvector \
  -e POSTGRES_PASSWORD=<your-password> \
  -e POSTGRES_DB=<your-database> \
  -p 5432:5432 \
  pgvector/pgvector:pg16

# 执行初始化 SQL
python -c "
import psycopg
conn = psycopg.connect('postgresql://<user>:<password>@<host>:<port>/<database>', autocommit=True)
# ... 逐条执行 init_database.sql 中的语句
"
```

## 文件清单

| 文件 | 说明 |
|------|------|
| **核心脚本** | |
| `scripts/rag_common.py` | 公共模块：配置加载、Embedding 工厂、文本型文档加载、文本分块 |
| `scripts/pgvector_store.py` | PostgreSQL + pgvector 适配器：建表、写入、分类搜索、统计 |
| `scripts/index_knowledge.py` | 索引构建脚本 (支持多目录、按分类增量重建) |
| `scripts/rag_query.py` | 检索脚本 (--category 过滤，交互模式，JSON 输出) |
| `scripts/manage_categories.py` | 分类目录管理工具 (create/rename/merge/delete/list/show) |
| **数据库** | |
| `scripts/init_database.sql` | PostgreSQL 初始化脚本 (表/索引/视图) |
| **配置** | |
| `rag-config.yaml` | 主配置文件 (向量库/Embedding/检索参数/知识库路径) |
| `scripts/requirements.txt` | Python 依赖清单 |
| **辅助** | |
| `scripts/convert_pdf_to_images.py` | PDF 转图片辅助工具（不含 OCR） |
| `scripts/setup.bat` | Windows 依赖安装脚本 |

## 数据库表结构

### knowledge_documents (核心表)

| 列 | 类型 | 说明 |
|---|---|---|
| id | UUID | 主键，自动生成 |
| content | TEXT | 文档片段原文 |
| metadata | JSONB | 元数据 {source, page, category, ...} |
| embedding | vector(1024) | 文档向量 |
| collection | VARCHAR(100) | 知识库集合名 |
| category | VARCHAR(100) | 分类 (从目录结构自动提取) |
| created_at | TIMESTAMP | 创建时间 |

### knowledge_categories (分类管理)

| 列 | 类型 | 说明 |
|---|---|---|
| id | SERIAL | 主键 |
| name | VARCHAR(100) | 分类名 (唯一) |
| description | TEXT | 分类描述 |
| source_path | TEXT | 来源目录路径 |

### 视图

- `v_knowledge_overview` — 按集合和分类统计概览
- `v_file_details` — 按文件统计索引详情

## 已知问题与注意事项

1. **硅基流动 BGE-M3 不支持 `dimensions` 参数**：请求中不要发送 `dimensions` 字段，代码已通过 `send_dimensions: false` 处理
2. **PDF 提取可能含 NUL 字节**：`pgvector_store.add_documents()` 已自动清洗 `\x00`
3. **DDL 语句不能用参数化 DEFAULT**：`pgvector_store._init_table()` 使用 f-string 格式化集合名
4. **切换 Embedding 模型需重建索引**：不同模型的向量维度不同，需 `--rebuild`
5. **分类改名后需重建索引**：目录名变了，metadata 中的 category 需要更新
6. **扫描件 PDF 与 Excel 不支持**：扫描件请先 OCR 为带文本层的 PDF，Excel 请转换为 Markdown、TXT 或 CSV 后再入库

## AI Agent 操作指南

当用户要求你操作知识库时，遵循以下流程：

### 检索类请求

```
用户: "从知识库查一下勾股定理"
→ python rag_query.py "勾股定理" --config rag-config.yaml --json
→ 解析 JSON 结果，组织回答并标注来源
```

```
用户: "数学知识库里有没有关于分数的内容"
→ python rag_query.py "分数" --category 数学 --config rag-config.yaml --json
```

### 管理类请求

```
用户: "帮我创建一个'物理'分类"
→ python manage_categories.py --knowledge-dir "E:\知识库" create 物理
```

```
用户: "看看知识库里现在有哪些分类"
→ python manage_categories.py --knowledge-dir "E:\知识库" list
```

```
用户: "把'西方哲学'改名为'哲学'"
→ python manage_categories.py --knowledge-dir "E:\知识库" rename 西方哲学 哲学
→ python index_knowledge.py --config rag-config.yaml --rebuild  (提醒用户需要重建索引)
```

### 索引类请求

```
用户: "我刚往知识库里加了新书，重新索引一下"
→ python index_knowledge.py --config rag-config.yaml --rebuild
```

```
用户: "看看索引状态"
→ python rag_query.py --list-categories --config rag-config.yaml
```
