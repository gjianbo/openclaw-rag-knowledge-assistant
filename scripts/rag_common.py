#!/usr/bin/env python3
"""
RAG 公共模块
提供配置加载、文档加载、文本分块、Embedding 工厂等共享功能
"""

import os
import sys
import yaml
import requests
from pathlib import Path
from dataclasses import dataclass, field
from typing import Dict, Any, List

# Windows 控制台 UTF-8 支持
if sys.platform == 'win32':
    sys.stdout.reconfigure(encoding='utf-8')


# ============================================================
# 文档对象（不依赖 langchain）
# ============================================================

@dataclass
class Document:
    """
    轻量文档对象，兼容 langchain Document 的 page_content / metadata 接口。
    用于在 文档加载 → 分块 → 向量存储 各环节传递数据。
    """
    page_content: str
    metadata: Dict[str, Any] = field(default_factory=dict)


# ============================================================
# 配置加载
# ============================================================

def _load_yaml_file(path: Path) -> dict:
    """加载单个 YAML 文件，失败返回空 dict"""
    if not path or not path.exists():
        return {}
    try:
        with open(path, 'r', encoding='utf-8') as f:
            data = yaml.safe_load(f)
        return data if isinstance(data, dict) else {}
    except Exception as e:
        print(f"⚠ 加载配置失败 {path}: {e}")
        return {}


def _deep_merge(base: dict, override: dict) -> dict:
    """深度合并两个字典，override 覆盖 base 中同名键（仅对 dict 递归）"""
    result = base.copy()
    for key, value in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def load_config(config_path: str = None) -> dict:
    """
    加载 YAML 配置文件，支持本地覆盖和环境变量。

    加载顺序（后者优先级高）：
        1. rag-config.yaml           主配置（可提交 Git）
        2. rag-config.local.yaml     本地敏感覆盖（密码、API Key，应加入 .gitignore）
        3. 环境变量                  EMBEDDING_API_KEY / OPENAI_API_KEY

    参数：
        config_path: 显式指定主配置文件路径；为 None 时按当前目录 -> 上级目录查找
    """
    base_path = None
    local_path = None

    if config_path:
        base_path = Path(config_path)
        # 本地覆盖文件与主配置同目录、同名加 .local 后缀
        local_path = base_path.parent / (base_path.stem + ".local" + base_path.suffix)
    else:
        search_dirs = [Path.cwd(), Path.cwd().parent]
        for d in search_dirs:
            candidate = d / "rag-config.yaml"
            if candidate.exists():
                base_path = candidate
                local_path = d / "rag-config.local.yaml"
                break
            # 只有 .local 版本时也使用
            candidate_local = d / "rag-config.local.yaml"
            if candidate_local.exists():
                local_path = candidate_local
                break

    config = {}
    if base_path and base_path.exists():
        config = _load_yaml_file(base_path)
        print(f"✓ 已加载配置：{base_path}")

    if local_path and local_path.exists():
        local_config = _load_yaml_file(local_path)
        if local_config:
            config = _deep_merge(config, local_config)
            print(f"✓ 已合并本地配置：{local_path}")

    if not config:
        print("⚠ 未找到配置文件，使用默认配置")

    # 环境变量覆盖 API Key（便于容器/CI 部署）
    env_api_key = os.environ.get("EMBEDDING_API_KEY") or os.environ.get("OPENAI_API_KEY")
    if env_api_key:
        rag = config.setdefault('rag', {})
        emb = rag.setdefault('embedding', {})
        if not emb.get('api_key'):
            emb['api_key'] = env_api_key
            print("✓ 已从环境变量读取 Embedding API Key")

    return config


def get_rag_config(config: dict, key: str, default=None):
    """从 rag 配置中获取值，支持点号路径如 'vectorstore.type'"""
    rag = config.get('rag', config)
    keys = key.split('.')
    current = rag
    for k in keys:
        if isinstance(current, dict):
            current = current.get(k)
        else:
            return default
        if current is None:
            return default
    return current


def validate_required_config(config: dict, knowledge_dir_override: str = None,
                             top_k_override: int = None) -> None:
    """在连接外部服务前检查运行此 skill 所需的配置。"""
    missing = []

    has_knowledge_dir = bool(knowledge_dir_override or os.environ.get('RAG_KNOWLEDGE_DIR'))
    if not has_knowledge_dir:
        knowledge_bases = get_rag_config(config, 'knowledge_bases', [])
        has_knowledge_dir = any(
            isinstance(item, dict) and item.get('enabled', True) and item.get('path')
            for item in knowledge_bases
        )
    if not has_knowledge_dir:
        missing.append('知识库根目录：rag.knowledge_bases[].path 或 --knowledge-dir')

    pg_config = get_rag_config(config, 'vectorstore.pgvector', {})
    for field, label in (
        ('host', '数据库地址'),
        ('port', '数据库端口'),
        ('database', '数据库名称'),
        ('user', '数据库用户名'),
        ('password', '数据库密码'),
    ):
        if not isinstance(pg_config, dict) or not pg_config.get(field):
            missing.append(f'{label}：rag.vectorstore.pgvector.{field}')

    embedding_type = get_rag_config(config, 'embedding.type', '')
    model = get_rag_config(config, 'embedding.model', '')
    api_url = get_rag_config(config, 'embedding.api_url', '')
    if not embedding_type:
        missing.append('Embedding 类型：rag.embedding.type')
    if not model:
        missing.append('Embedding 模型：rag.embedding.model')
    if not api_url:
        missing.append('Embedding 地址：rag.embedding.api_url')

    if embedding_type in ('api', 'openai', 'siliconflow'):
        api_key = get_rag_config(config, 'embedding.api_key', '')
        if not api_key or str(api_key).startswith('${'):
            env_var = get_rag_config(config, 'embedding.api_key_env', 'EMBEDDING_API_KEY')
            api_key = os.environ.get(env_var) or os.environ.get('OPENAI_API_KEY')
        if not api_key:
            missing.append('Embedding API Key：rag.embedding.api_key 或 EMBEDDING_API_KEY')
    elif embedding_type != 'ollama':
        missing.append('Embedding 类型必须为 api 或 ollama')

    top_k = top_k_override if top_k_override is not None else get_rag_config(
        config, 'retrieval.top_k', None)
    if not isinstance(top_k, int) or isinstance(top_k, bool) or top_k <= 0:
        missing.append('检索 K：rag.retrieval.top_k（正整数）或查询时传 --top-k')

    if missing:
        details = '\n'.join(f'  - {item}' for item in missing)
        raise ValueError(
            f'缺少运行此 skill 的必填配置：\n{details}\n'
            '请将密码和 API Key 写入 rag-config.local.yaml，或为 API Key 设置环境变量。'
        )


def resolve_knowledge_dirs(config: dict, cli_override: str = None) -> List[Path]:
    """
    解析知识库根目录列表（支持多目录）。

    优先级（后者覆盖前者）：
        1. rag-config.yaml 中的 rag.knowledge_bases[*].path
        2. 环境变量 RAG_KNOWLEDGE_DIR（逗号分隔多个路径）
        3. CLI --knowledge-dir 参数（逗号分隔多个路径）

    返回：List[Path]
    """
    dirs: List[Path] = []

    # 1. 配置文件
    kb_list = get_rag_config(config, 'knowledge_bases', [])
    if kb_list and isinstance(kb_list, list):
        for kb in kb_list:
            if isinstance(kb, dict) and kb.get('enabled', True):
                dirs.append(Path(kb.get('path', './knowledge')))
            elif isinstance(kb, str):
                dirs.append(Path(kb))

    # 2. 环境变量覆盖
    env_dir = os.environ.get('RAG_KNOWLEDGE_DIR')
    if env_dir:
        dirs = [Path(p.strip()) for p in env_dir.split(',') if p.strip()]
        print(f"✓ 已从环境变量读取知识库目录：{', '.join(str(d) for d in dirs)}")

    # 3. CLI 参数覆盖（最高优先级）
    if cli_override:
        dirs = [Path(p.strip()) for p in cli_override.split(',') if p.strip()]
        print(f"✓ 已从 CLI 参数覆盖知识库目录：{', '.join(str(d) for d in dirs)}")

    # 兜底默认
    if not dirs:
        dirs = [Path('./knowledge')]

    return dirs


# ============================================================
# Embedding 工厂
# ============================================================

class OpenAICompatibleEmbeddings:
    """
    兼容 OpenAI Embedding API 的通用适配器
    支持：硅基流动 (SiliconFlow)、OpenAI、DeepSeek、智谱等
    """

    def __init__(self, api_url: str, api_key: str, model: str,
                 dimensions: int = 1024, timeout: int = 60,
                 send_dimensions: bool = False):
        self.api_url = api_url.rstrip('/')
        self.api_key = api_key
        self.model = model
        self.dimensions = dimensions
        self.timeout = timeout
        self.send_dimensions = send_dimensions  # 是否发送 dimensions 参数

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """批量获取文档的 embedding"""
        embeddings = []
        total = len(texts)
        batch_size = 20  # 每批最多 20 条

        for i in range(0, total, batch_size):
            batch = texts[i:i + batch_size]
            batch_embeddings = self._embed_batch(batch)
            embeddings.extend(batch_embeddings)
            print(f"  Embedding 进度：{min(i + batch_size, total)}/{total}", end='\r')

        print(f"✓ 完成 {total} 个文档的 embedding              ")
        return embeddings

    def _embed_batch(self, texts: list[str]) -> list[list[float]]:
        """单批次 embedding 请求"""
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json"
        }
        payload = {
            "model": self.model,
            "input": texts,
            "encoding_format": "float"
        }
        # 部分 API (如 OpenAI) 支持 dimensions 参数，硅基流动等不支持
        if self.send_dimensions and self.dimensions:
            payload["dimensions"] = self.dimensions

        try:
            response = requests.post(
                f"{self.api_url}/embeddings",
                headers=headers,
                json=payload,
                timeout=self.timeout
            )
            response.raise_for_status()
            result = response.json()

            # 按 index 排序确保顺序正确
            data = sorted(result["data"], key=lambda x: x.get("index", 0))
            return [item["embedding"] for item in data]

        except requests.exceptions.ConnectionError:
            print(f"\n✗ 无法连接到 Embedding API：{self.api_url}")
            print("  请检查网络连接和 API 地址")
            raise
        except Exception as e:
            print(f"\n✗ Embedding API 调用失败：{e}")
            raise

    def embed_query(self, text: str) -> list[float]:
        """获取单个查询的 embedding"""
        result = self._embed_batch([text])
        return result[0] if result else [0.0] * self.dimensions


class OllamaEmbeddings:
    """Ollama Embedding 适配器"""

    def __init__(self, base_url: str = "http://localhost:11434",
                 model: str = "nomic-embed-text-v2-moe",
                 dimensions: int = 1024):
        self.base_url = base_url.rstrip('/')
        self.model = model
        self.dimensions = dimensions

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """批量获取文档的 embedding"""
        embeddings = []
        total = len(texts)
        for i, text in enumerate(texts):
            emb = self._embed_single(text)
            embeddings.append(emb)
            print(f"  Embedding 进度：{i + 1}/{total}", end='\r')
        print(f"✓ 完成 {total} 个文档的 embedding              ")
        return embeddings

    def _embed_single(self, text: str) -> list[float]:
        """获取单条文本的 embedding"""
        url = f"{self.base_url}/api/embeddings"
        payload = {"model": self.model, "prompt": text}
        try:
            response = requests.post(url, json=payload, timeout=60)
            response.raise_for_status()
            return response.json()["embedding"]
        except requests.exceptions.ConnectionError:
            print(f"\n✗ 无法连接到 Ollama：{self.base_url}")
            print("  请确保 Ollama 服务正在运行：ollama serve")
            raise
        except Exception as e:
            print(f"\n✗ Ollama embedding 失败：{e}")
            return [0.0] * self.dimensions

    def embed_query(self, text: str) -> list[float]:
        """获取单个查询的 embedding"""
        return self._embed_single(text)


def create_embeddings(config: dict):
    """
    根据配置创建 Embedding 模型实例
    内置支持：api (OpenAI 兼容) / ollama
    """
    emb_type = get_rag_config(config, 'embedding.type', 'api')
    emb_model = get_rag_config(config, 'embedding.model', 'BAAI/bge-m3')

    # --- HuggingFace 本地模型（已移除内置支持） ---
    if emb_type == 'huggingface':
        print("✗ 已不再内置 HuggingFace Embedding 支持（减少 langchain/sentence-transformers 依赖）")
        print("  如需使用，请自行安装：pip install sentence-transformers langchain-community")
        print("  并恢复 create_embeddings 中的 huggingface 分支")
        print("  推荐使用 api 类型（如硅基流动 SiliconFlow）替代")
        sys.exit(1)

    # --- OpenAI 兼容 API（硅基流动、OpenAI、DeepSeek 等） ---
    elif emb_type in ('api', 'openai', 'siliconflow'):
        api_url = get_rag_config(config, 'embedding.api_url',
                                 'https://api.siliconflow.cn/v1')
        api_key = get_rag_config(config, 'embedding.api_key', '')

        # 支持从环境变量读取 API Key
        if not api_key or api_key.startswith('${'):
            env_var = get_rag_config(config, 'embedding.api_key_env', 'EMBEDDING_API_KEY')
            api_key = os.environ.get(env_var, '')
            if not api_key:
                api_key = os.environ.get('OPENAI_API_KEY', '')

        if not api_key:
            print("✗ 未配置 API Key，请在配置文件中设置 embedding.api_key")
            print("  或设置环境变量 EMBEDDING_API_KEY 或 OPENAI_API_KEY")
            sys.exit(1)

        dimensions = get_rag_config(config, 'embedding.dimensions', 1024)
        send_dims = get_rag_config(config, 'embedding.send_dimensions', False)
        print(f"使用 API Embedding：{api_url} (model={emb_model}, dim={dimensions})")

        return OpenAICompatibleEmbeddings(
            api_url=api_url,
            api_key=api_key,
            model=emb_model,
            dimensions=dimensions,
            send_dimensions=send_dims
        )

    # --- Ollama ---
    elif emb_type == 'ollama':
        base_url = get_rag_config(config, 'embedding.api_url',
                                  'http://localhost:11434')
        dimensions = get_rag_config(config, 'embedding.dimensions', 1024)
        print(f"使用 Ollama Embedding：{base_url} (model={emb_model})")

        # 检查 Ollama 服务
        try:
            resp = requests.get(f"{base_url}/api/tags", timeout=5)
            if resp.status_code == 200:
                print("✓ Ollama 服务正常运行")
            else:
                print("✗ Ollama 服务响应异常")
                sys.exit(1)
        except requests.exceptions.ConnectionError:
            print(f"✗ 无法连接到 Ollama 服务：{base_url}")
            print("  请先启动 Ollama: ollama serve")
            sys.exit(1)

        return OllamaEmbeddings(
            base_url=base_url,
            model=emb_model,
            dimensions=dimensions
        )

    else:
        print(f"✗ 不支持的 embedding 类型：{emb_type}")
        print("  支持：huggingface, api, ollama")
        sys.exit(1)


def detect_embedding_dimensions(embeddings) -> int:
    """探测 embedding 模型的向量维度"""
    try:
        test_vector = embeddings.embed_query("test")
        return len(test_vector)
    except Exception:
        return 1024  # 默认值


# ============================================================
# 增量索引：文件指纹与磁盘扫描
# ============================================================

def compute_file_fingerprint(file_path: Path) -> str:
    """
    计算文件指纹：size_mtime_hash（blake2b 前 64KB，digest=8 字节）。
    快速、无需额外依赖，足以区分绝大多数文件变更。
    """
    import hashlib
    try:
        stat = file_path.stat()
        size = stat.st_size
        mtime = int(stat.st_mtime)
    except OSError:
        return "0_0_0"

    head = b""
    try:
        with open(file_path, 'rb') as f:
            head = f.read(64 * 1024)
    except OSError:
        pass

    h = hashlib.blake2b(head, digest_size=8).hexdigest()
    return f"{size}_{mtime}_{h}"


def scan_disk_files(knowledge_dirs) -> dict:
    """
    扫描一个或多个知识库根目录，返回所有可索引文件的指纹映射。

    参数：
        knowledge_dirs: str / Path / List[str|Path]

    返回：
        {
            "倪海厦/xxx.pdf": {
                "abs_path": Path(...),
                "fingerprint": "12345_1700000000_abcdef01",
                "category": "倪海厦",
            },
            ...
        }
    """
    if isinstance(knowledge_dirs, (str, Path)):
        knowledge_dirs = [knowledge_dirs]

    result = {}
    supported_exts = {'.pdf', '.md', '.txt', '.docx'}

    for root in knowledge_dirs:
        root = Path(root)
        if not root.exists():
            print(f"⚠ 知识库目录不存在：{root}")
            continue

        for item in sorted(root.iterdir()):
            if item.is_dir():
                cat_name = item.name
                for ext in supported_exts:
                    for fp in item.rglob(f"*{ext}"):
                        rel = str(fp.relative_to(root))
                        result[rel] = {
                            "abs_path": fp,
                            "fingerprint": compute_file_fingerprint(fp),
                            "category": cat_name,
                            "root": root,
                        }
            elif item.is_file() and item.suffix.lower() in supported_exts:
                rel = str(item.relative_to(root))
                result[rel] = {
                    "abs_path": item,
                    "fingerprint": compute_file_fingerprint(item),
                    "category": "默认",
                    "root": root,
                }

    return result


# ============================================================
# 知识库分类检测
# ============================================================

def detect_categories(knowledge_dir: str) -> dict:
    """
    扫描知识库目录，自动识别分类。
    规则：第一级子目录 = 分类名，根目录下的文件归为 "默认" 分类。

    返回：{category_name: [file_paths]} 字典
    """
    knowledge_path = Path(knowledge_dir)
    if not knowledge_path.exists():
        raise FileNotFoundError(f"知识库目录不存在：{knowledge_dir}")

    categories = {}
    supported_exts = {'.pdf', '.md', '.txt', '.docx'}

    for item in sorted(knowledge_path.iterdir()):
        if item.is_dir():
            # 第一级子目录 → 分类
            cat_name = item.name
            files = []
            for ext in supported_exts:
                files.extend(item.rglob(f"*{ext}"))
            if files:
                categories[cat_name] = files
        elif item.is_file() and item.suffix.lower() in supported_exts:
            # 根目录下的文件 → "默认" 分类
            categories.setdefault("默认", []).append(item)

    return categories


def get_category_for_file(file_path: Path, knowledge_root: Path) -> str:
    """
    根据文件路径推断所属分类。
    第一级子目录名 = 分类名；根目录下文件 = "默认"。
    """
    try:
        rel = file_path.relative_to(knowledge_root)
        parts = rel.parts
        if len(parts) > 1:
            return parts[0]  # 第一级目录名
        else:
            return "默认"
    except ValueError:
        return "默认"


# ============================================================
# 文档加载
# ============================================================

def _load_single_file(file_path: Path, knowledge_root: Path):
    """
    加载单个文档文件，返回 (List[Document], category)。
    不依赖 langchain，直接调用 pypdf / unstructured。
    自动为每个文档注入 category 和 source 到 metadata。
    """
    ext = file_path.suffix.lower()
    category = get_category_for_file(file_path, knowledge_root)
    rel_path = str(file_path.relative_to(knowledge_root))
    docs: List[Document] = []

    try:
        if ext == '.pdf':
            from pypdf import PdfReader
            reader = PdfReader(str(file_path))
            for i, page in enumerate(reader.pages):
                try:
                    text = page.extract_text() or ""
                except Exception:
                    text = ""
                if text.strip():
                    docs.append(Document(
                        page_content=text,
                        metadata={"source": rel_path, "page": i + 1},
                    ))

        elif ext == '.md':
            from unstructured.partition.md import partition_md
            elements = partition_md(filename=str(file_path))
            text = "\n\n".join(str(e) for e in elements).strip()
            if text:
                docs.append(Document(page_content=text,
                                     metadata={"source": rel_path}))

        elif ext == '.txt':
            # 纯文本直接读取，比 unstructured 更快更稳
            raw = file_path.read_text(encoding='utf-8', errors='ignore').strip()
            if raw:
                docs.append(Document(page_content=raw,
                                     metadata={"source": rel_path}))

        elif ext == '.docx':
            from unstructured.partition.docx import partition_docx
            elements = partition_docx(filename=str(file_path))
            text = "\n\n".join(str(e) for e in elements).strip()
            if text:
                docs.append(Document(page_content=text,
                                     metadata={"source": rel_path}))

        else:
            return [], category

        # 统一注入分类与来源
        for doc in docs:
            doc.metadata['source'] = rel_path
            doc.metadata['category'] = category

        return docs, category

    except Exception as e:
        print(f"  ✗ {file_path.name}: {e}")
        return [], category


def load_documents(knowledge_dir: str):
    """
    加载知识库目录下的所有文档。
    自动根据第一级子目录识别分类，并写入 metadata['category']。

    目录结构示例：
        knowledge/
        ├── 学习/
        │   ├── Python教程.pdf       → category = "学习"
        │   └── 算法导论.md          → category = "学习"
        ├── 哲学/
        │   └── 理想国.pdf           → category = "哲学"
        ├── 历史/
        │   └── 明朝那些事儿.docx    → category = "历史"
        └── 杂项笔记.txt             → category = "默认"
    """
    knowledge_path = Path(knowledge_dir)

    if not knowledge_path.exists():
        raise FileNotFoundError(f"知识库目录不存在：{knowledge_dir}")

    print(f"正在扫描知识库目录：{knowledge_path.absolute()}")

    # 检测分类
    categories = detect_categories(knowledge_dir)

    if not categories:
        print("⚠ 知识库目录为空，没有找到任何文档文件")
        return [], knowledge_path

    # 打印分类概览
    total_files = sum(len(files) for files in categories.values())
    print(f"\n发现 {len(categories)} 个分类，共 {total_files} 个文件：")
    for cat_name, files in sorted(categories.items()):
        print(f"  📂 {cat_name}: {len(files)} 个文件")

    # 加载文档
    documents = []
    category_stats = {}

    for cat_name, files in sorted(categories.items()):
        print(f"\n📂 正在加载分类 [{cat_name}] ({len(files)} 个文件)...")
        cat_doc_count = 0

        for file_path in files:
            docs, category = _load_single_file(file_path, knowledge_path)
            if docs:
                documents.extend(docs)
                cat_doc_count += 1
                print(f"  ✓ {file_path.relative_to(knowledge_path)}")

        category_stats[cat_name] = cat_doc_count

    # 汇总
    print(f"\n✓ 成功加载 {len(documents)} 个文档片段")
    print("  分类统计：")
    for cat_name, count in sorted(category_stats.items()):
        print(f"    📂 {cat_name}: {count} 个文件")

    return documents, knowledge_path


def load_documents_multi(knowledge_dirs: list, config: dict = None):
    """
    从多个知识库目录加载文档（支持配置中指定多个路径）。
    每个目录独立识别分类。
    """
    all_documents = []
    all_paths = []

    for kdir in knowledge_dirs:
        kdir = str(kdir)
        print(f"\n{'='*50}")
        print(f"加载知识库：{kdir}")
        print(f"{'='*50}")
        docs, path = load_documents(kdir)
        all_documents.extend(docs)
        all_paths.append(path)

    print(f"\n{'='*50}")
    print(f"总计加载 {len(all_documents)} 个文档片段 (来自 {len(all_paths)} 个知识库)")
    return all_documents, all_paths


# ============================================================
# 文本分块
# ============================================================

def split_documents(documents, config: dict):
    """
    根据配置对文档进行递归字符分块。
    自实现版本，不依赖 langchain-text-splitters。
    """
    chunk_size = get_rag_config(config, 'chunking.chunk_size', 500)
    chunk_overlap = get_rag_config(config, 'chunking.chunk_overlap', 50)

    print(f"\n正在进行文本分块 (chunk_size={chunk_size}, overlap={chunk_overlap})...")

    splitter = _RecursiveCharacterTextSplitter(
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        separators=["\n\n", "\n", "。", "！", "？", "；", " ", ""],
    )

    chunks: List[Document] = []
    for doc in documents:
        pieces = splitter.split_text(doc.page_content)
        for piece in pieces:
            chunks.append(Document(page_content=piece, metadata=dict(doc.metadata)))

    print(f"✓ 分块完成：{len(chunks)} 个片段")
    return chunks


class _RecursiveCharacterTextSplitter:
    """
    递归字符文本分块器。

    按给定的分隔符列表逐级尝试切分文本，保证每块不超过 chunk_size，
    相邻块之间重叠 chunk_overlap 字符。
    """

    def __init__(self, chunk_size: int = 500, chunk_overlap: int = 50,
                 separators: list = None):
        if chunk_overlap >= chunk_size:
            raise ValueError("chunk_overlap must be smaller than chunk_size")
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap
        self.separators = separators or ["\n\n", "\n", " ", ""]

    def split_text(self, text: str) -> List[str]:
        if not text:
            return []
        text = text.strip()
        if len(text) <= self.chunk_size:
            return [text]

        # 选择一个能在文本中找到的分隔符
        separator = self.separators[-1]
        for sep in self.separators:
            if sep == "":
                separator = ""
                break
            if sep in text:
                separator = sep
                break

        # 切分
        if separator == "":
            splits = list(text)
        else:
            splits = text.split(separator)

        # 合并成符合 chunk_size 的块
        chunks: List[str] = []
        current = ""
        for s in splits:
            piece = s if not current else current + separator + s
            if len(piece) <= self.chunk_size:
                current = piece
            else:
                if current:
                    chunks.append(current)
                if len(s) > self.chunk_size:
                    # 子串超长 → 用更细的分隔符递归
                    sub = self._split_further(s, separator)
                    chunks.extend(sub[:-1])
                    current = sub[-1] if sub else ""
                else:
                    current = s
        if current:
            chunks.append(current)

        # 处理重叠
        if self.chunk_overlap > 0 and len(chunks) > 1:
            return self._merge_overlap(chunks)
        return chunks

    def _split_further(self, text: str, parent_sep: str) -> List[str]:
        """使用更细一级的分隔符递归切分"""
        idx = self.separators.index(parent_sep) if parent_sep in self.separators else -1
        remaining = self.separators[idx + 1:] if idx >= 0 else self.separators
        sub = _RecursiveCharacterTextSplitter(
            chunk_size=self.chunk_size,
            chunk_overlap=self.chunk_overlap,
            separators=remaining,
        )
        return sub.split_text(text)

    def _merge_overlap(self, chunks: List[str]) -> List[str]:
        result = [chunks[0]]
        for i in range(1, len(chunks)):
            prev = chunks[i - 1]
            overlap_text = prev[-self.chunk_overlap:] if len(prev) > self.chunk_overlap else prev
            merged = overlap_text + chunks[i]
            if len(merged) > self.chunk_size:
                merged = merged[-self.chunk_size:]
            result.append(merged)
        return result
