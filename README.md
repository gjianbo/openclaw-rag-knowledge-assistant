# RAG 知识库助手 (rag-knowledge-assistant)

基于向量数据库的智能知识库检索系统，支持语义理解和多格式文档处理。

## 特性

| 特性 | 说明 |
|------|------|
| **语义检索** | 基于向量相似度，理解问题意图而非仅关键词匹配 |
| **多格式支持** | 文本型 PDF、Word(.docx)、Markdown、TXT |
| **智能分块** | 自动文本分割 (500 字/块，重叠 50 字) 保持上下文完整 |
| **溯源引用** | 回答标注来源文件和位置 |
| **向量存储** | PostgreSQL + pgvector（HNSW 索引、分类过滤） |
| **多种 Embedding** | OpenAI 兼容 API (硅基流动等) / Ollama 本地 |
| **自动分类** | 第一级子目录自动成为分类（学习/哲学/历史…） |

## 快速开始

### 1. 安装依赖

```bash
cd scripts
pip install -r requirements.txt
```

### 2. 准备知识库

将文档放入 `knowledge` 目录：

```
knowledge/
├── company-policies/
│   ├── 员工手册.pdf
│   ├── 考勤制度.docx
│   └── 报销流程.pdf
└── product-docs/
    ├── API 文档.md
    └── 产品说明.pdf
```

### 3. 配置

编辑 `rag-config.yaml`（主配置，可提交 Git）。在索引或检索前，必须提供知识库根目录、PostgreSQL 连接信息、Embedding 模型地址与 API Key，以及检索 `top_k`。敏感信息（数据库密码、API Key）写入 `rag-config.local.yaml`（已加入 `.gitignore`），程序启动时自动深度合并。

```yaml
rag:
  vectorstore:
    pgvector:
      host: <your-host>
      port: 5432
      database: <your-database>
      user: <your-user>
      password: ""           # 实际密码写在 rag-config.local.yaml

  embedding:
    type: api                # api | ollama
    model: <your-model>
    api_url: <your-embedding-api-url>
    api_key: ""              # 实际 Key 写在 rag-config.local.yaml
    dimensions: 1024

  retrieval:
    top_k: 5                  # 必填：返回结果数量 K

  knowledge_bases:
    - name: default
      path: <your-knowledge-directory>
      enabled: true

```

缺少任一必填项时，程序会在连接数据库或调用 Embedding API 前停止，并只列出缺失字段，不会输出密码或 API Key。使用 Ollama 时不需要 API Key，但仍必须提供模型名称和服务地址。

### 4. 构建索引

```bash
# 使用配置文件 (推荐)
python index_knowledge.py --config rag-config.yaml

# 强制重建
python index_knowledge.py --config rag-config.yaml --rebuild

# 按分类增量重建
python index_knowledge.py --category 倪海厦
```

### 5. 测试检索

```bash
# 交互模式
python rag_query.py --interactive

# 单次查询
python rag_query.py "公司年假是怎么规定的？"

# 分类过滤
python rag_query.py "伤寒论" --category 倪海厦
```

## 向量存储

### PostgreSQL + pgvector

适合中大规模、多客户端共享、持久化场景：

```yaml
vectorstore:
  pgvector:
    host: localhost        # Docker 本地用 localhost
    port: 5432
    database: rag
    user: postgres
    password: <your-password>  # 建议写入 rag-config.local.yaml
    collection: knowledge_base
    dimensions: 1024       # 与 embedding 模型维度一致
    distance_metric: cosine
```

**前置条件：**
- PostgreSQL 已安装 pgvector 扩展
- Docker 部署示例：
  ```bash
  docker run -d --name pgvector \
    -e POSTGRES_PASSWORD=<your-password> \
    -e POSTGRES_DB=rag \
    -p 5432:5432 \
    pgvector/pgvector:pg16
  ```

## Embedding 模型

### OpenAI 兼容 API (硅基流动等)

```yaml
embedding:
  type: api
  model: BAAI/bge-m3
  api_url: https://api.siliconflow.cn/v1
  api_key: ""              # 留空则从 EMBEDDING_API_KEY 环境变量读取
  dimensions: 1024
```

**支持的 API 服务：**
- 硅基流动 (SiliconFlow)：`https://api.siliconflow.cn/v1`
- OpenAI：`https://api.openai.com/v1`
- DeepSeek：`https://api.deepseek.com/v1`
- 智谱 AI：`https://open.bigmodel.cn/api/paas/v4`

### Ollama 本地

```yaml
embedding:
  type: ollama
  model: nomic-embed-text-v2-moe
  api_url: http://localhost:11434
  dimensions: 1024
```

## 目录结构

```
rag-knowledge-assistant/
├── scripts/
│   ├── rag_common.py         # 公共模块 (配置/文档/Embedding 工厂)
│   ├── pgvector_store.py     # PGVector 适配器
│   ├── index_knowledge.py    # 索引构建 (支持多目录、按分类增量重建)
│   ├── rag_query.py          # 检索 (--category 过滤、交互模式、JSON)
│   ├── manage_categories.py  # 分类目录管理
│   ├── requirements.txt      # Python 依赖
│   └── setup.bat             # Windows 安装脚本
├── rag-config.yaml           # 主配置 (可提交 Git)
├── rag-config.local.yaml     # 本地敏感覆盖 (已在 .gitignore)
├── SKILL.md                  # 技能定义
└── README.md                 # 本文件
```

## 使用示例

### 企业制度问答

```bash
python rag_query.py "上班时间是几点？"
python rag_query.py "出差报销需要什么材料？"
```

### JSON 输出 (供程序调用)

```bash
python rag_query.py "API 认证方式" --json
```

### 调整检索精度

```bash
# 更精确 (减少误匹配)
python rag_query.py "问题" -k 3 -t 0.75

# 更宽泛 (减少遗漏)
python rag_query.py "问题" -k 10 -t 0.4
```

## 故障排查

### PostgreSQL 连接失败

1. 检查 PG 服务是否运行：`docker ps` 或 `pg_isready`
2. 确认 pgvector 扩展：`CREATE EXTENSION IF NOT EXISTS vector;`
3. 检查连接信息和防火墙

### 向量维度不匹配

确保 `rag-config.yaml` 中 `pgvector.dimensions` 与 Embedding 模型输出一致：
- BGE-M3 → 1024
- text-embedding-3-small → 1536
- nomic-embed-text-v2-moe → 1024 (可配置)

### 检索结果为空

1. 检查向量库是否已创建：`python rag_query.py --interactive`
2. 降低阈值重试：`python rag_query.py "问题" -t 0.4`
3. 重新构建索引：`python index_knowledge.py --rebuild`

## 最佳实践

### 推荐

1. 文档按主题分类存放，添加 data_structure.md 索引
2. 使用中文 Embedding 模型（BGE-M3 对中文理解更好）
3. 定期更新索引（新增文档后及时重建）
4. 生产环境使用 pgvector 后端，便于多客户端共享
5. API Key 等敏感信息通过环境变量管理

### 避免

1. 索引超大单文件（建议拆分为主题文档）
2. 忽略阈值设置（导致低质量匹配）
3. 直接索引扫描件 PDF 或 Excel 文件（均不支持；扫描件需先 OCR）
4. 在配置文件中硬编码密码（使用环境变量）

## 许可证

MIT License

## 致谢

- [pgvector](https://github.com/pgvector/pgvector)
- [Ollama](https://github.com/ollama/ollama)
- [BGE-M3](https://huggingface.co/BAAI/bge-m3)
- [pypdf](https://github.com/py-pdf/pypdf)
- [Unstructured](https://github.com/Unstructured-IO/unstructured)
