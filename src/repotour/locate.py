"""Answer the only question a newcomer actually has: where do I change this?

Approach is deliberately boring and testable:
  1. expand the query (including common Chinese terms) into identifier tokens
  2. score every symbol by name, file name and docstring
  3. spread the score one hop along the call graph, downstream weighted higher
     than upstream, because what a feature *calls* is usually part of it while
     what calls it is usually just a caller

No model involved. Every hit carries the reason it was chosen, so a wrong answer
is debuggable instead of mysterious.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field

from .graph import RepoGraph
from .pyast import ParsedModule

# The user thinks in Chinese, the code is in English. A dictionary beats an
# embedding model here: it is deterministic, auditable and free.
ZH_EN = {
    "登录": "login signin sign_in auth",
    "注册": "register signup sign_up",
    "注销": "logout signout",
    "密码": "password passwd credential",
    "权限": "permission role acl auth",
    "鉴权": "auth token jwt session",
    "用户": "user account profile",
    "支付": "pay payment charge billing",
    "退款": "refund reverse",
    "订单": "order purchase",
    "购物车": "cart",
    "商品": "product item sku",
    "库存": "stock inventory",
    "优惠": "coupon discount promo",
    "搜索": "search query find",
    "分页": "page pagination offset limit",
    "排序": "sort order by",
    "缓存": "cache redis memo",
    "队列": "queue worker broker",
    "定时": "cron schedule timer",
    "任务": "task job worker",
    "消息": "message notify mq event",
    "邮件": "email mail smtp",
    "短信": "sms",
    "通知": "notify notification alert",
    "日志": "log logger logging",
    "监控": "monitor metric trace",
    "配置": "config setting option env",
    "数据库": "database db store repository",
    "迁移": "migrate migration schema",
    "上传": "upload",
    "下载": "download",
    "导出": "export dump",
    "导入": "import load",
    "文件": "file path fs",
    "图片": "image photo picture",
    "报表": "report summary",
    "统计": "stat metric count aggregate",
    "校验": "validate validation check verify",
    "加密": "encrypt crypto hash cipher",
    "接口": "api endpoint route handler",
    "路由": "route router url",
    "中间件": "middleware",
    "测试": "test spec",
    "部署": "deploy release build",
    "报告": "report render output html",
    "生成": "render generate build produce",
    "页面": "page html template view",
    "文档": "doc document markdown text",
    "参数": "arg param option",
    "命令": "command cmd cli",
    "入口": "entry main cli",
    "错误": "error exception fail",
    "异常": "exception error raise",
    "幂等": "idempotent idempotency dedupe",
    "重试": "retry backoff attempt",
    "超时": "timeout deadline expire",
    "并发": "concurrent concurrency lock mutex",
    "事务": "transaction commit rollback",
    "状态": "state status phase",
    "断点": "checkpoint resume recover",
    "恢复": "resume recover restore",
    "限流": "rate throttle limit",
    "熔断": "circuit breaker fuse",
    "配额": "quota budget limit",
    "审批": "approval approve review",
    "回滚": "rollback revert",
    "签名": "sign signature hmac",
    "代理": "proxy",
    # Things people actually say when they point at a piece of a program.
    "中文": "chinese zh cn",
    # No `table` here: every report function that prints a table would match,
    # and "change the word list" is never about a table.
    "词表": "dict dictionary vocabulary lexicon",
    "AI 味": "ai slop",
    "ai 味": "ai slop",
    "味": "slop",
    "故障": "fault failure error break inject",
    "注入": "inject fault",
    "格式": "format output style",
    "目录": "dir directory folder path",
    "忽略": "ignore skip exclude",
    "解析": "parse resolve analyze",
    "提交": "commit submit",
    "两阶段": "two phase stage commit",
    "聚类": "cluster dedupe group",
    "重复": "duplicate dedupe",
    "漏斗": "funnel",
    "结论": "verdict conclusion summary",
    "判定": "verdict decide judge",
    "规则": "rule policy",
    "检测": "detect check",
    "归一化": "normalize",
    "相似度": "similarity jaccard shingle",
    "长度": "length len size",
    "分布": "distribution percentile",
    "步骤": "step stage",
    "权重": "weight score rank",
    "重要性": "importance rank score",
    "打分": "score rank",
    "依赖": "dependency import graph",
    "调用": "call invoke resolve",
    "跨文件": "cross module",
    "符号": "symbol",
    "变量": "variable",
    "常量": "constant const",
    "注释": "comment doc docstring",
    "颜色": "color theme palette",
    "样式": "style css class",
    "表格": "table",
    "图表": "chart plot figure",
    "命令行": "cli command arg",
    "选项": "option flag arg",
    "连接": "connect connection",
    "端点": "endpoint route",
    "用例": "case test",
    "夹具": "fixture conftest",
    "迷你": "mini tiny small",
    "仓库": "repo repository",
    "读取": "read load parse",
    "写入": "write save dump",
    "输入": "input read load",
    "输出": "output write dump",
    "删除": "delete remove drop",
    "更新": "update patch modify",
    "创建": "create new build",
    "检查": "check validate inspect",
    "识别": "detect recognize identify",
    "合并": "merge combine join",
    "拆分": "split divide",
    "计算": "compute calculate",
    "渲染": "render draw",
    "展示": "display show render",
    "保存": "save write persist",
    "加载": "load read",
    "文本": "text string",
    "逻辑": "logic flow",
    "标准": "criteria standard",
    "实现": "impl implement",
}

_CAMEL = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")

# Two-letter identifiers are everywhere in code (`ai`, `db`, `ui`, `id`, `os`)
# and dropping them loses real signal. What we must drop instead is English
# filler that only appears because a sentence was tokenised.
STOP = {
    "is", "to", "in", "of", "on", "at", "by", "or", "as", "if", "be", "do",
    "it", "no", "up", "we", "my", "an", "and", "the", "for", "with", "this",
    "that", "from", "into", "when", "than", "then", "its", "has", "have",
}


def tokens(text: str) -> set[str]:
    """`parseConfigFile` / `parse_config_file` -> {parse, config, file}."""
    out: set[str] = set()
    for chunk in re.split(r"[^A-Za-z0-9]+", text):
        if not chunk:
            continue
        out.update(w.lower() for w in _CAMEL.findall(chunk))
    return {t for t in out if len(t) > 1 and t not in STOP}


def expand_query(query: str) -> set[str]:
    found: set[str] = set()
    for zh, en in ZH_EN.items():
        if zh in query:
            found.update(en.split())
    found.update(tokens(query))
    return found


@dataclass
class Hit:
    rel: str
    score: float
    direct: bool = False        # matched a symbol/file name, not just a neighbour
    symbols: list[tuple[str, int, str, float]] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)


def locate(
    query: str,
    modules: dict[str, ParsedModule],
    graph: RepoGraph,
    *,
    top: int = 5,
) -> list[Hit]:
    q = expand_query(query)
    if not q:
        return []

    direct: dict[str, Hit] = {}
    sym_scores: dict[str, list[float]] = defaultdict(list)
    for rel, mod in modules.items():
        for qual, sym in mod.symbols.items():
            name_tokens = tokens(qual)
            matched = q & name_tokens
            score = 0.0
            why: list[str] = []
            if matched:
                score += 10.0 * len(matched)
                why.append(f"name matches {', '.join(sorted(matched))}")
            doc_hits = q & tokens(sym.doc) if sym.doc else set()
            if doc_hits:
                score += 3.0 * len(doc_hits)
                why.append(f"docstring mentions {', '.join(sorted(doc_hits))}")
            if not matched and not doc_hits:
                continue
            if sym.is_private:
                score *= 0.8
            hit = direct.setdefault(rel, Hit(rel=rel, score=0.0))
            hit.direct = True
            sym_scores[rel].append(score)
            hit.symbols.append((qual, sym.lineno, "; ".join(why), score))
            if why:
                hit.reasons.append(f"{qual} ({why[0]})")

    # One strong match beats three weak ones. Summing per-symbol scores lets a
    # data class named `Report` outrank the function that actually renders it,
    # simply because the file happens to contain more words we looked for.
    for rel, scores in sym_scores.items():
        if not scores:
            continue
        best = max(scores)
        direct[rel].score += best + 0.30 * (sum(scores) - best)

    # file-name matches count too, but less than a symbol match
    for rel, node in graph.nodes.items():
        overlap = q & tokens(rel)
        if not overlap:
            continue
        hit = direct.setdefault(rel, Hit(rel=rel, score=0.0))
        hit.direct = True
        hit.score += 4.0 * len(overlap)
        hit.reasons.append(f"file name contains {', '.join(sorted(overlap))}")

    if not direct:
        return []

    # spread one hop along the call graph
    spread: dict[str, float] = {}
    origin: dict[str, list[str]] = {}
    for rel, hit in direct.items():
        for callee, weight in graph.callees_of(rel):
            spread[callee] = spread.get(callee, 0.0) + hit.score * 0.30 * min(weight, 3)
            origin.setdefault(callee, []).append(f"calls `{rel}`")
        for caller, weight in graph.callers_of(rel):
            spread[caller] = spread.get(caller, 0.0) + hit.score * 0.12 * min(weight, 3)
            origin.setdefault(caller, []).append(f"called from `{rel}`")

    for rel, bonus in spread.items():
        node = graph.nodes.get(rel)
        if node is None or node.is_test:
            continue
        hit = direct.setdefault(rel, Hit(rel=rel, score=0.0))
        hit.score += bonus
        if not hit.reasons:
            src = sorted(set(origin.get(rel, [])))[:2]
            hit.reasons.append(", ".join(src) if src else "neighbour of a match")

    hits = list(direct.values())
    # If the question is about tests, tests are the answer, not noise.
    asking_about_tests = "测试" in query or "test" in query.lower()
    for h in hits:
        node = graph.nodes.get(h.rel)
        if node is not None and node.is_test and not asking_about_tests:
            h.score *= 0.25
        # A symbol match is evidence; a one-hop neighbour is a guess. Never let
        # the guess rank above the evidence, however big its spread score got.
        if not h.direct:
            h.score *= 0.45
        h.symbols.sort(key=lambda s: (-s[3], s[1]))
        h.symbols = h.symbols[:5]
    hits.sort(key=lambda h: (h.direct, h.score), reverse=True)
    return hits[:top]
