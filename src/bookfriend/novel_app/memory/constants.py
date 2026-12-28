"""记忆系统域常量登记表（Spec v2 §4.2）。

所有数字、默认值、上限、prompt 版本与模型默认路径集中在此登记；其他记忆模块不得另写魔数。
"""

from __future__ import annotations

# 数据库与结构版本
MEMORY_SCHEMA_VERSION = 1
MEMORY_DEFAULT_PG_HOST = "127.0.0.1"
MEMORY_DEFAULT_PG_PORT = 5432
MEMORY_DEFAULT_PG_DB = "bookfriend_memory"
MEMORY_DEFAULT_PG_USER = "postgres"
MEMORY_PG_CONNECT_TIMEOUT_S = 5
MEMORY_PG_STATEMENT_TIMEOUT_MS = 15000

# 运行开关与触发阈值
MEMORY_DEFAULT_TURN_THRESHOLD = 10
MEMORY_DEFAULT_ENABLED = True

# B 批量抽取与输出限制
B_BATCH_MAX_MESSAGES = 80
B_BATCH_USER_PROMPT_MAX_CHARS = 48000
B_SINGLE_MESSAGE_PROMPT_CHARS = 6000
B_RETIRE_REASON_MAX_CHARS = 300
B_MIN_CANDIDATE_FILL = 3
MEMORY_INGEST_INTERVAL_S = 5.0
SAVE_MEMORY_AUTO_TITLE_CHARS = 24
B_MAX_CANDIDATE_PAGES = 12
B_CANDIDATE_FULL_MAX_CHARS = 24000
B_SUMMARY_MAX_CHARS = 120
B_BODY_MAX_CHARS = 6000
B_TITLE_MAX_CHARS = 40
B_LLM_MAX_TOKENS = 32768
B_LLM_TIMEOUT_BUDGET_S = 120.0
B_MAX_ATTEMPTS_PER_RUN = 2
B_FAILURE_COOLDOWN_S = 300.0
B_REQUEST_TIMEOUT_S = 60.0
B_STREAM_IDLE_TIMEOUT_S = 30.0
MEMORY_PROMPT_VERSION = "memory-b-v0.1"

# wiki 目录快照上限
WIKI_INDEX_MAX_USER_ITEMS = 20
WIKI_INDEX_MAX_BOOK_ITEMS = 30
WIKI_INDEX_MAX_CHARS = 6000

# 第三层向量与重排
EMBEDDING_DIM = 1792
EMBEDDING_MAX_TOKENS = 512
EMBEDDING_BATCH_SIZE = 16
EMBEDDING_POLL_INTERVAL_S = 2.0
RERANK_MAX_TOKENS = 512
RERANK_BATCH_SIZE = 16

# 混合检索参数
RAG_VECTOR_TOP_K = 20
RAG_BM25_TOP_K = 20
RAG_BM25_MIN_SCORE = 0.0
RAG_RRF_K = 60
RAG_RERANK_TOP_N = 30
RAG_FINAL_LIMIT_DEFAULT = 5
RAG_FINAL_LIMIT_MAX = 10
RAG_ITEM_MAX_CHARS = 1200
RAG_TOOL_TIMEOUT_S = 30.0

# HTTP 分页限制
MEMORY_HTTP_LIST_DEFAULT_LIMIT = 50
MEMORY_HTTP_LIST_MAX_LIMIT = 200

# 本地模型默认目录
EMBEDDING_MODEL_DIR_DEFAULT = r"D:\Models\onnx-int8\ritrieve-zh-v1-onnx-int8"
RERANK_MODEL_DIR_DEFAULT = r"D:\Models\onnx-int8\bge-reranker-v2-m3-onnx-int8"

# 候选页关键词预筛使用的中文常见虚词/停用词（jieba 分词后剔除）
CANDIDATE_STOPWORDS: frozenset[str] = frozenset(
    {
        "的",
        "了",
        "是",
        "我",
        "你",
        "他",
        "她",
        "它",
        "这",
        "那",
        "在",
        "和",
        "与",
        "就",
        "也",
        "都",
        "而",
        "及",
        "着",
        "吗",
        "呢",
        "吧",
        "啊",
        "不",
        "有",
        "之",
        "我们",
        "你们",
        "他们",
        "这个",
        "那个",
        "然后",
        "因为",
        "所以",
        "但是",
        "如果",
        "就是",
        "还是",
        "只是",
        "一个",
        "一些",
        "什么",
        "怎么",
        "可以",
        "没有",
        "自己",
        "这样",
        "那样",
        "这里",
        "那里",
        "时候",
        "已经",
        "还有",
        "或者",
        "以及",
        "而且",
        "不过",
        "虽然",
        "但",
        "又",
        "很",
        "把",
        "被",
        "让",
        "给",
        "对",
        "从",
        "到",
        "向",
        "于",
        "以",
        "为",
        "上",
        "下",
        "里",
        "中",
        "后",
        "前",
        "个",
        "们",
        "过",
        "得",
        "地",
        "嘛",
        "呀",
        "哦",
        "嗯",
    }
)

__all__ = [
    "MEMORY_SCHEMA_VERSION",
    "MEMORY_DEFAULT_PG_HOST",
    "MEMORY_DEFAULT_PG_PORT",
    "MEMORY_DEFAULT_PG_DB",
    "MEMORY_DEFAULT_PG_USER",
    "MEMORY_PG_CONNECT_TIMEOUT_S",
    "MEMORY_PG_STATEMENT_TIMEOUT_MS",
    "MEMORY_DEFAULT_TURN_THRESHOLD",
    "MEMORY_DEFAULT_ENABLED",
    "B_BATCH_MAX_MESSAGES",
    "B_BATCH_USER_PROMPT_MAX_CHARS",
    "B_SINGLE_MESSAGE_PROMPT_CHARS",
    "B_RETIRE_REASON_MAX_CHARS",
    "B_MIN_CANDIDATE_FILL",
    "MEMORY_INGEST_INTERVAL_S",
    "SAVE_MEMORY_AUTO_TITLE_CHARS",
    "B_MAX_CANDIDATE_PAGES",
    "B_CANDIDATE_FULL_MAX_CHARS",
    "B_SUMMARY_MAX_CHARS",
    "B_BODY_MAX_CHARS",
    "B_TITLE_MAX_CHARS",
    "B_LLM_MAX_TOKENS",
    "B_LLM_TIMEOUT_BUDGET_S",
    "B_MAX_ATTEMPTS_PER_RUN",
    "B_FAILURE_COOLDOWN_S",
    "B_REQUEST_TIMEOUT_S",
    "B_STREAM_IDLE_TIMEOUT_S",
    "MEMORY_PROMPT_VERSION",
    "WIKI_INDEX_MAX_USER_ITEMS",
    "WIKI_INDEX_MAX_BOOK_ITEMS",
    "WIKI_INDEX_MAX_CHARS",
    "EMBEDDING_DIM",
    "EMBEDDING_MAX_TOKENS",
    "EMBEDDING_BATCH_SIZE",
    "EMBEDDING_POLL_INTERVAL_S",
    "RERANK_MAX_TOKENS",
    "RERANK_BATCH_SIZE",
    "RAG_VECTOR_TOP_K",
    "RAG_BM25_TOP_K",
    "RAG_BM25_MIN_SCORE",
    "RAG_RRF_K",
    "RAG_RERANK_TOP_N",
    "RAG_FINAL_LIMIT_DEFAULT",
    "RAG_FINAL_LIMIT_MAX",
    "RAG_ITEM_MAX_CHARS",
    "RAG_TOOL_TIMEOUT_S",
    "MEMORY_HTTP_LIST_DEFAULT_LIMIT",
    "MEMORY_HTTP_LIST_MAX_LIMIT",
    "EMBEDDING_MODEL_DIR_DEFAULT",
    "RERANK_MODEL_DIR_DEFAULT",
    "CANDIDATE_STOPWORDS",
]
