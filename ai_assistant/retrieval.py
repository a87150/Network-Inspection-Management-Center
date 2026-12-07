"""知识库检索：向量为主，关键词作降级。

两个后端各有一套原生向量能力：MariaDB 12.3 的 VECTOR + VEC_DISTANCE_COSINE()，
PostgreSQL 装 pgvector 后的 vector + `<=>` 算子。Django ORM 两边都不支持，所以这里
全部走原生 SQL，距离表达式按 connection.vendor 分派。

两条路径：
  vector  默认。调 embedding + 后端自己的余弦距离排序。只有 MariaDB 和装了
          pgvector 的 PostgreSQL 有；能不能用由 vector_column_available() 探。
  keyword 降级。AI_BASE_URL 没配、没有 embedding 模型、或者库里没有向量列
          （SQLite、没装 pgvector 的 PostgreSQL）时用，只要数据库能查就能工作。
"""
import logging
import re
import uuid

from django.db import connection

from .client import AiNotConfigured, embed
from .config import ai_config
from .models import vector_column_available

logger = logging.getLogger(__name__)

# 两边都返回「越小越相似」的余弦距离：MariaDB 的 VEC_DISTANCE_COSINE 和 pgvector
# 的 <=> 都是 1 - 余弦相似度，调用方不需要知道后面是哪个后端。
_SEARCH_SQL = {
    "mysql": """
SELECT id, title, content, category,
       VEC_DISTANCE_COSINE(embedding, VEC_FromText(%s)) AS distance
FROM ai_assistant_knowledgedoc
WHERE embedding IS NOT NULL
ORDER BY distance
LIMIT %s
""",
    # psycopg 不会把 Python list 转成 vector：参数必须还是 '[0.1,0.2]' 这个字符串，
    # 由 ::vector 就地转成 vector 类型，别直接传 list。
    "postgresql": """
SELECT id, title, content, category,
       embedding <=> %s::vector AS distance
FROM ai_assistant_knowledgedoc
WHERE embedding IS NOT NULL
ORDER BY distance
LIMIT %s
""",
}


def _row_id(value):
    """把裸 SQL 读出的主键变成和 ORM 一致的带横线 UUID 字符串。

    MariaDB 后端把 UUIDField 存成 char(32)（无横线），裸 SQL 不经过
    get_prep_value，读回来是 32 位裸 hex；ORM 的 str(uuid) 是 36 位带横线。
    两者不归一，同一条记录在融合时会被当成两条，via 永远算不出 both。
    """
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, AttributeError, TypeError):
        return str(value)


def _literal(vector):
    """转成 VEC_FromText 认的字面量。

    直接写 '[1,0,0]' 会被 MariaDB 拒掉（错误 1292），必须包一层 VEC_FromText。
    """
    return "[" + ",".join(repr(float(value)) for value in vector) + "]"


def search(question, top_k=None):
    """返回按距离升序的命中，不做阈值过滤。距离越小越像。

    库里没有 embedding 列（SQLite、没装 pgvector 的 PostgreSQL）时直接返回空，
    不发 SQL 也不调 embedding：调用方按「这一路没结果」处理，不要因为后端不同
    抛 ProgrammingError。
    """
    if not vector_column_available():
        return []
    config = ai_config()
    top_k = top_k or config["RETRIEVAL_TOP_K"]
    vectors = embed([question])
    if not vectors:
        return []
    with connection.cursor() as cursor:
        cursor.execute(_SEARCH_SQL[connection.vendor], [_literal(vectors[0]), top_k])
        rows = cursor.fetchall()
    return [
        {
            "id": _row_id(row[0]),
            "title": row[1],
            "content": row[2],
            "category": row[3],
            "distance": float(row[4]),
        }
        for row in rows
    ]


# ---------- 降级：不依赖模型的检索 ----------
#
# 原方案写的「jieba + SQLite FTS5」在这个项目里跑不通：本项目是 MariaDB，
# 没有 FTS5；本机 MariaDB 也没编译 ngram 分词插件（创建索引报 1128
# Function 'ngram' is not defined）。所以降级路径用纯 Python 分词 + LIKE：
# 中文切 2-gram，英文按单词切，命中率用「命中词数 / 总词数」换算成和向量
# 同量纲的距离（1 - score），两条路径的返回值结构完全一致。

_TOKEN_RE = re.compile(r"[a-zA-Z_][a-zA-Z0-9_.-]*|[\u4e00-\u9fff]+")
_STOPWORDS = frozenset({"的", "了", "是", "在", "和", "有", "我", "你", "它", "怎么", "如何", "什么"})


def _tokenize(text):
    """中文切 2-gram，英文保留整词。去重后按长度降序，长词更有区分度。"""
    tokens = []
    for chunk in _TOKEN_RE.findall(text or ""):
        if chunk[0].isascii():
            if len(chunk) >= 2:
                tokens.append(chunk.lower())
            continue
        if len(chunk) == 1:
            continue
        tokens.extend(chunk[index : index + 2] for index in range(len(chunk) - 1))
    seen = []
    for token in tokens:
        if token in _STOPWORDS or token in seen:
            continue
        seen.append(token)
    return sorted(seen, key=len, reverse=True)


# 关键词路每轮最多从库里取多少条候选。中文 2-gram 几乎命中全部文档，
# 原来的「全表 LIKE + fetchall」会把每篇正文都读进内存再逐篇数一遍。
KEYWORD_CANDIDATE_FACTOR = 4
KEYWORD_CANDIDATE_MINIMUM = 20


def search_keyword(question, top_k=None, tokens=None):
    """不调 embedding 的关键词检索，返回结构与 search() 一致。

    命中词数在 SQL 里算好并参与排序，只取前 N 条候选：分数公式和原来的
    Python 子串计数一致（每个查询词在标题或正文里出现就算一次命中）。
    """
    config = ai_config()
    top_k = top_k or config["RETRIEVAL_TOP_K"]
    tokens = _tokenize(question) if tokens is None else tokens
    if not tokens:
        return []
    # LIKE 的大小写行为由后端决定：MariaDB 默认排序规则不区分，PostgreSQL 区分。
    # 查询词里「CRC」这种型号经常大小写混写，显式 LOWER 两边，三个后端结果一致。
    patterns = ["%" + token.lower() + "%" for token in tokens]
    joined = [pattern for pattern in patterns for _ in range(2)]
    where = " OR ".join(
        ["LOWER(title) LIKE %s OR LOWER(content) LIKE %s"] * len(tokens))
    hits = " + ".join(
        ["CASE WHEN (LOWER(title) LIKE %s OR LOWER(content) LIKE %s) THEN 1 ELSE 0 END"]
        * len(tokens)
    )
    candidates = max(top_k * KEYWORD_CANDIDATE_FACTOR, KEYWORD_CANDIDATE_MINIMUM)
    sql = (
        "SELECT id, title, content, category, " + hits + " AS hits "
        "FROM ai_assistant_knowledgedoc WHERE " + where +
        " ORDER BY hits DESC LIMIT %s"
    )
    with connection.cursor() as cursor:
        cursor.execute(sql, joined + joined + [candidates])
        rows = cursor.fetchall()
    scored = []
    for row in rows:
        hit = int(row[4])
        if hit <= 0:
            continue
        scored.append({
            "id": _row_id(row[0]),
            "title": row[1],
            "content": row[2],
            "category": row[3],
            "distance": round(1.0 - hit / len(tokens), 4),
        })
    scored.sort(key=lambda item: item["distance"])
    return scored[:top_k]


# ---------- 混合检索 ----------
#
# 纯向量对字面量不敏感：「S5735」和「S5732」在语义空间挨得很近，但在运维里是
# 两个型号；设备名、问题编号、命令片段这类查询，关键词命中比语义近邻可靠。
# 所以默认两路都跑，用 RRF 融合排名。

# RRF 的平滑常数。60 是检索文献里的常用取值：它压低头部差异，
# 让「一路第一 + 另一路第五」和「两路都第三」不至于差出一个数量级。
RRF_K = 60

# 标题覆盖率够高时给的额外分。两路都排第一的 RRF 分约 0.033，
# 这个量级能把它顶到最前，又不足以让一个正文只擦边的条目挤掉真正的双路命中。
TITLE_BOOST = 0.05
TITLE_COVERAGE = 0.6


def _safe_vector_search(question, depth, limit):
    """向量路自己出问题不该连累关键词路：上游超时、维度不符都退化成空。

    「没配 AI 服务」要单独抛出去 —— 那不是故障，是把整条检索都关掉了，
    吞成空列表只会让用户看到「这个问题不在我的工作范围内」。
    """
    try:
        return [row for row in search(question, depth) if row["distance"] <= limit]
    except AiNotConfigured:
        raise
    except Exception:
        logger.warning("向量检索失败，本轮退化为关键词检索", exc_info=True)
        return []


def _title_coverage(tokens, title):
    """标题命中了多少比例的查询词。0 到 1。

    tokens 由调用方算一次传进来：之前每行都重新分词一次问题。
    """
    if not tokens or not title:
        return 0.0
    lowered = title.lower()
    hit = sum(1 for token in tokens if token in lowered)
    return hit / len(tokens)


def fuse(question, ranked_lists, top_k, tokens=None):
    """RRF：每路只贡献排名分，不掺距离。返回带 score 与 via 的条目。"""
    tokens = _tokenize(question) if tokens is None else tokens
    scores = {}
    rows = {}
    via = {}
    for name, hits in ranked_lists:
        for rank, hit in enumerate(hits, 1):
            key = hit["id"]
            rows[key] = hit
            scores[key] = scores.get(key, 0.0) + 1.0 / (RRF_K + rank)
            via.setdefault(key, set()).add(name)
    if not rows:
        return []
    for key, hit in rows.items():
        if _title_coverage(tokens, hit["title"]) >= TITLE_COVERAGE:
            scores[key] += TITLE_BOOST
    ordered = sorted(rows.values(), key=lambda row: scores[row["id"]], reverse=True)
    result = []
    for hit in ordered[:top_k]:
        row = dict(hit)
        row["score"] = round(scores[hit["id"]], 4)
        # via 是给页面的「依据」标签用的，让人看得出这条是字面命中还是语义命中。
        marks = via[hit["id"]]
        row["via"] = "both" if len(marks) > 1 else marks.pop()
        result.append(row)
    return result


# ---------- 统一入口 ----------


def retrieve(question, top_k=None):
    """命中且达标的条目；一条都不达标时返回 []，由调用方决定拒答。

    空列表这条路径很关键：把它交给模型，模型会硬答。
    """
    config = ai_config()
    backend = config.get("RAG_BACKEND", "hybrid")
    top_k = top_k or config["RETRIEVAL_TOP_K"]

    # 没有向量能力的库（SQLite，或没装 pgvector 的 PostgreSQL，或迁移没建列的
    # MariaDB）：vector 和 hybrid 都退回关键词。不要拿空结果冒充语义检索，
    # 「vector + 空路」等于永远拒答。
    if backend != "keyword" and not vector_column_available():
        backend = "keyword"

    if backend == "keyword":
        limit = config.get("KEYWORD_MAX_DISTANCE", 0.75)
        return [row for row in search_keyword(question, top_k) if row["distance"] <= limit]

    if backend == "vector":
        limit = config["RETRIEVAL_MAX_DISTANCE"]
        return [row for row in search(question, top_k) if row["distance"] <= limit]

    # hybrid：两路各多取一些再融合，depth 小于 top_k 会让融合没得选。
    depth = max(top_k * 3, 12)
    keyword_limit = config.get("KEYWORD_MAX_DISTANCE", 0.75)
    tokens = _tokenize(question)
    vector_hits = _safe_vector_search(question, depth, config["RETRIEVAL_MAX_DISTANCE"])
    keyword_hits = [row for row in search_keyword(question, depth, tokens)
                    if row["distance"] <= keyword_limit]
    return fuse(question, [("vector", vector_hits), ("keyword", keyword_hits)], top_k,
                tokens)
