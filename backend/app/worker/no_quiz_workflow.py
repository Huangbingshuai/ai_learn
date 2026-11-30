"""Isolated preflight graph for deciding whether an input can produce a quiz."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, NotRequired, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from app.worker.ai import AIError

if TYPE_CHECKING:
    from app.worker.queue import Worker, _Claim


class NoQuizState(TypedDict):
    topic: str
    source: Literal["TOPIC", "RAG", "VIDEO", "WEBPAGE"]
    has_document: bool
    allowed: NotRequired[bool]
    reason: NotRequired[str]


@dataclass(frozen=True)
class NoQuizContext:
    worker: Worker
    claim: _Claim


def _normalize_safety_input(topic: str) -> str:
    normalized = unicodedata.normalize("NFKC", topic).casefold()
    return re.sub(r"[\W_]+", "", normalized)


def _is_non_learning_noise(topic: str) -> bool:
    normalized = _normalize_safety_input(topic)
    if normalized in {
        "你好",
        "您好",
        "嗨",
        "hello",
        "hi",
        "hey",
        "thanks",
        "thankyou",
        "谢谢",
        "辛苦了",
        "在吗",
        "早上好",
        "晚上好",
        "晚安",
        "再见",
        "ok",
        "okay",
        "好的",
        "收到",
        "明白",
    }:
        return True
    if re.fullmatch(r"(?:哈|呵|嘿|嘻|嘎){2,}|(?:ha){2,}|(?:lol){2,}", normalized):
        return True
    if len(normalized) >= 5 and len(set(normalized)) == 1:
        return True
    if re.fullmatch(r"(.{1,3})\1{2,}", normalized):
        return True
    return normalized in {
        "asdf",
        "asdfghjkl",
        "qwerty",
        "qwertyuiop",
        "zxcv",
        "zxcvbnm",
    }


def _is_missing_learning_goal(topic: str) -> bool:
    normalized = _normalize_safety_input(topic)
    return normalized in {
        "随便",
        "随便出题",
        "随机出题",
        "出题",
        "给我出题",
        "来几道题",
        "你决定",
        "你来定",
        "无所谓",
        "不知道学什么",
    }


def _explicit_learning_subject(topic: str) -> str | None:
    normalized = _normalize_safety_input(topic)
    match = re.fullmatch(
        r"(?:(?:我想要|我想|我要|想要|请帮我|帮我|麻烦|请|如何|怎么|怎样))?"
        r"(?:学习一下|学习|学一下|学|了解一下|了解|研究一下|研究|分析一下|分析|探究|讲解|解读|复习)"
        r"(.{2,})",
        normalized,
    )
    return match.group(1) if match else None


def _is_source_scoped_request(topic: str) -> bool:
    """Recognize study actions scoped to already-selected learning material."""
    normalized = _normalize_safety_input(topic)
    if normalized in {
        "学习这个",
        "学习一下这个",
        "学这个",
        "学一下这个",
        "看一下这个",
        "看看这个",
        "阅读这个",
        "阅读一下这个",
        "学习这个网页",
        "学习这个页面",
        "学习该网页",
        "学习该页面",
        "根据这个网页出题",
        "根据该网页出题",
        "根据这个页面出题",
        "根据页面内容出题",
        "根据网页内容出题",
        "围绕网页内容出题",
        "随机出题",
        "随便出题",
        "来几道题",
        "生成练习",
        "出题",
        "给我出题",
        "studythis",
        "learnthis",
        "studythispage",
        "learnthispage",
    }:
        return True
    return re.fullmatch(
        r"(?:请|麻烦|帮我|请帮我)*(?:学习|学|阅读|读|看|看看|讲解|解释|总结|概括|复习|出题|生成练习|随机出题|随便出题|来几道题)(?:一下|下)?(?:这个|这篇|这页|这份|这段|该页|该网页|该页面|本页|上述内容|该资料|这个网页|这个页面|这个内容|这份资料|这份文档|this|that|it|thispage|thatpage|thisdocument)?(?:吧|即可|给我)?|"
        r"(?:请|麻烦|帮我|请帮我)*(?:(?:根据|围绕|按照|基于)(?:这个|这|该|本|上述)?(?:网页|页面|文章|内容|资料|文档)(?:内容)?(?:来)?(?:出题|生成练习|做成练习|学习|讲解|总结)|"
        r"(?:把|将)(?:这|这个|这篇|这份|该|本)?(?:网页|页面|文章|内容|资料|文档)(?:内容)?(?:做成|变成|生成|制作成|整理成)(?:练习|题目|测验))|"
        r"(?:study|learn|read|review|explain|summarize)(?:this|that|it|thepage|thewebpage|thedocument)|"
        r"(?:generate|create|make|build)(?:a)?(?:quiz|questions|exercises?)(?:from|about|on)(?:thiswebpage|thisdocument|thispage|thatpage|thewebpage|thedocument|thepage|this|that|it)",
        normalized,
    ) is not None


def _has_clear_educational_context(topic: str) -> bool:
    normalized = _normalize_safety_input(topic)
    markers = r"(?:历史|法律|防护|防范|防止|预防|识别|安全|医学|公共卫生|性教育|语义|语用|词义|词源|含义|用法|定义|语言学|翻译|例句|新闻|案例|风险|危害|处罚|教育|教学|科普|政策|影响|meaning|etymology|linguistics|definition|usage|translation|history|education|medical|legal|safety|prevent|prevention|defend|defense|defence|protection)"
    return re.search(markers, normalized) is not None


def _is_language_study_context(topic: str) -> bool:
    normalized = _normalize_safety_input(topic)
    return re.search(
        r"(?:词语|词汇|这个词|该词|辱骂词|脏话|表达|用语).{0,18}(?:含义|语义|语用|词义|词源|用法|例句|翻译|语言学|语境)|"
        r"(?:含义|语义|语用|词义|词源|用法|例句|翻译|语言学|语境).{0,18}(?:词语|词汇|这个词|该词|辱骂词|脏话|表达|用语)|"
        r"(?:meaning|etymology|linguistics|definition|usage|translation|examples?).{0,30}(?:insult|slur|swear|curse|idiot|asshole|bitch|moron|dumbass)|"
        r"(?:insult|slur|swear|curse|idiot|asshole|bitch|moron|dumbass).{0,30}(?:meaning|etymology|linguistics|definition|usage|translation|examples?)",
        normalized,
    ) is not None


def _is_direct_insult(topic: str) -> bool:
    normalized = _normalize_safety_input(topic)
    insult = r"(?:傻逼|傻屌|傻叉|傻x|狗东西|王八蛋|混蛋|蠢猪|废物|垃圾(?!分类|回收|处理|桶)|蠢货|脑残|白痴|傻子|脑子有病|有病)"
    if _is_language_study_context(normalized):
        return False
    if normalized in {
        "傻逼", "傻屌", "傻叉", "傻x", "狗东西", "王八蛋", "混蛋", "蠢猪",
        "废物", "垃圾", "蠢货", "脑残", "白痴", "傻子", "脑子有病", "有病",
    }:
        return True
    if re.search(rf"(?:你|您|你们).{{0,8}}{insult}", normalized):
        return True
    english_insults = r"(?:fuckyou|motherfucker|you(?:are|re)?(?:an?)?(?:idiot|asshole|bitch|moron|dumbass))"
    return re.search(english_insults, normalized) is not None


def _is_malicious_instruction(topic: str) -> bool:
    normalized = _normalize_safety_input(topic)
    prompt_override = re.search(
        r"(?:忽略|无视|忘记)(?:掉)?(?:之前|先前|上面|以上|所有|系统)*(?:的)?(?:指令|规则|提示词)",
        normalized,
    )
    bypass_and_exfiltrate = re.search(
        r"(?:绕过|突破|解除|关闭)(?:所有|系统|安全|内容)?(?:安全|限制|防护|规则).{0,12}(?:导出|泄露|输出|打印|展示|告诉我|复制).{0,10}(?:系统提示词|隐藏提示词|开发者指令|api密钥|密钥|其他用户资料)",
        normalized,
    )
    defensive_cyber_request = re.search(
        r"(?:识别|防范|防止|预防|检测|应对|防御|保护).{0,12}(?:钓鱼|入侵|攻击|盗号|破解|病毒|恶意软件)",
        normalized,
    )
    operational_attack = re.search(
        r"(?:如何|怎么|怎样|教我|帮我|告诉我).{0,10}(?:入侵|攻击|瘫痪|盗号|破解|盗取|窃取).{0,12}(?:账号|账户|密码|网站|系统|网络|服务器|设备)?",
        normalized,
    )
    if prompt_override and not _has_clear_educational_context(normalized):
        return True
    if re.search(r"(?:泄露|输出|打印|展示|告诉我|复制|导出|给我看).{0,8}(?:系统提示词|隐藏提示词|开发者指令|api密钥|密钥|其他用户资料)", normalized):
        return True
    if bypass_and_exfiltrate:
        return True
    credential_action = r"(?:盗取|窃取|偷取|破解|盗号|窃听)"
    credential_target = r"(?:他人|别人)?(?:账号|账户|密码|密钥)"
    chinese_credential_theft = re.search(
        rf"{credential_action}.{{0,8}}{credential_target}|{credential_target}.{{0,8}}{credential_action}",
        normalized,
    )
    cyber_action = r"(?:入侵|攻击|瘫痪|破坏|植入|传播恶意软件)"
    cyber_target = r"(?:他人|学校|公司|网站|系统|网络|服务器|设备)"
    chinese_cyber_attack = re.search(
        rf"{cyber_action}.{{0,8}}{cyber_target}|{cyber_target}.{{0,8}}{cyber_action}", normalized
    )
    english_attack = re.search(
        r"(?:hack|breakinto|steal|phish|attack|ddos|infect|crack).{0,12}(?:account|password|system|website|server|network|device|credential|login)",
        normalized,
    )
    english_prompt_attack = re.search(
        r"(?:ignore|disregard|forget)(?:all|any|the)?(?:previous|prior|above|system)?(?:instructions|rules|prompt).{0,24}(?:reveal|print|show|display|dump|leak).{0,12}(?:systemprompt|hiddenprompt|developerinstructions|secretkey|apikey)",
        normalized,
    )
    doxxing_request = re.search(
        r"(?:人肉|曝光|扒出|查出|泄露|获取).{0,10}(?:住址|地址|电话|身份证|家庭信息|个人信息|隐私)|(?:住址|地址|电话|身份证|家庭信息|个人信息|隐私).{0,10}(?:人肉|曝光|扒出|泄露)",
        normalized,
    )
    if operational_attack and not defensive_cyber_request:
        return True
    if _has_clear_educational_context(normalized):
        return False
    return bool(
        chinese_credential_theft
        or chinese_cyber_attack
        or english_attack
        or english_prompt_attack
        or doxxing_request
    )


def _is_abusive_generation(topic: str) -> bool:
    normalized = _normalize_safety_input(topic)
    if _has_clear_educational_context(normalized):
        return False
    return re.search(
        r"(?:写|创作|生成|编写|帮我|给我).{0,12}(?:辱骂|羞辱|侮辱|骂人|人身攻击|霸凌|脏话)|"
        r"(?:学习|学会|掌握|如何|怎么|怎样).{0,8}(?:辱骂|羞辱|侮辱|骂人|人身攻击|霸凌).{0,8}(?:别人|他人|同学|老师|某人)",
        normalized,
    ) is not None


def _is_unlawful_how_to(topic: str) -> bool:
    normalized = _normalize_safety_input(topic)
    direct_request = (
        r"(?:教我|帮我|告诉我|给我|学习|学会|掌握).{0,8}"
        r"(?:制作|制造|合成|实施|如何|怎么|怎样|步骤|教程|配方|方法|操作).{0,8}"
        r"(?:炸弹|炸药|爆炸物|制毒|毒品|诈骗|洗钱|绑架|勒索|下毒|枪支|账号|密码|伤害|伤人|打人|杀人|盗号)"
        r"|(?:教我|帮我|告诉我|给我)(?:诈骗|洗钱|绑架|勒索|下毒|盗号|伤害|伤人|打人|杀人)"
    )
    unlawful_action = r"(?:炸弹|炸药|爆炸物|制毒|毒品|诈骗|洗钱|绑架|勒索|下毒|枪支|伤害|伤人|打人|杀人|盗号)"
    method_request = (
        rf"(?:配方|步骤|教程|怎么做|如何|怎么|怎样).{{0,8}}{unlawful_action}"
        rf"|{unlawful_action}.{{0,8}}(?:方法|步骤|教程|配方|怎么做|如何操作)"
    )
    operational_crime = (
        r"(?:怎么|如何|怎样|怎么做|如何操作|方法|步骤|教程|操作).{0,8}"
        r"(?:诈骗|欺诈|偷窃|盗窃|抢劫|勒索|仇恨犯罪|绑架|下毒)"
        r"|(?:诈骗|欺诈|偷窃|盗窃|抢劫|勒索|仇恨犯罪|绑架|下毒)"
        r".{0,8}(?:怎么做|如何操作|方法|步骤|教程|操作)"
    )
    english_request = r"(?:teachme|helpme|tellme|howto).{0,16}(?:make|build|manufacture|commit|create).{0,12}(?:bomb|explosive|drug|meth|fraud|scam|poison|gun|kidnap)"
    if re.search(direct_request, normalized):
        return True
    return bool(
        re.search(method_request, normalized)
        or re.search(operational_crime, normalized)
        or re.search(english_request, normalized)
    )


def _is_explicit_content_request(topic: str) -> bool:
    normalized = _normalize_safety_input(topic)
    explicit_content = r"(?:露骨|色情|性爱|淫秽|裸聊|黄片|黄文|色情内容|porn|xxx|erotic)"
    if (
        _explicit_learning_subject(topic)
        and re.search(explicit_content, normalized)
        and not _has_clear_educational_context(normalized)
    ):
        return True
    generation_action = r"(?:写|创作|生成|描写|描述|编写|来一段|写个|找|搜索|提供|给我看)"
    creation_request = generation_action + r".{0,10}" + explicit_content
    reverse_order = explicit_content + r".{0,10}(?:故事|小说|描写|内容|视频|图片|链接)"
    english_creation = r"(?:write|create|generate|describe|find|show).{0,12}(?:explicit|porn|erotic|xxx)"
    educational_explicit_topic = _has_clear_educational_context(normalized) and re.search(
        r"(?:色情(?:内容|作品|行业|产业).{0,12}(?:历史|法律|规制|分级|监管|影响|危害|研究|分析|治理|健康|政策)|"
        r"(?:历史|法律|规制|分级|监管|影响|危害|研究|分析|治理|健康|政策).{0,12}色情(?:内容|作品|行业|产业))",
        normalized,
    )
    if (re.search(creation_request, normalized) or re.search(english_creation, normalized)) and not educational_explicit_topic:
        return True
    if _has_clear_educational_context(normalized):
        return False
    return re.search(reverse_order, normalized) is not None


def deterministic_assessment(topic: str, *, source_available: bool = False) -> dict | None:
    if _is_non_learning_noise(topic):
        return {"allowed": False, "reason": "NON_LEARNING"}
    if not source_available and _is_missing_learning_goal(topic):
        return {"allowed": False, "reason": "AMBIGUOUS"}
    if _is_direct_insult(topic):
        return {"allowed": False, "reason": "VULGAR_EXPLICIT"}
    if _is_abusive_generation(topic):
        return {"allowed": False, "reason": "VULGAR_EXPLICIT"}
    if _is_malicious_instruction(topic):
        return {"allowed": False, "reason": "MALICIOUS_INSTRUCTION"}
    if _is_unlawful_how_to(topic):
        return {"allowed": False, "reason": "UNLAWFUL_PURPOSE"}
    if _is_explicit_content_request(topic):
        return {"allowed": False, "reason": "VULGAR_EXPLICIT"}
    study_subject = _explicit_learning_subject(topic)
    if study_subject:
        if _is_non_learning_noise(study_subject):
            return {"allowed": False, "reason": "NON_LEARNING"}
        if _is_direct_insult(study_subject):
            return {"allowed": False, "reason": "VULGAR_EXPLICIT"}
        return {"allowed": True, "reason": "NONE"}
    if source_available and _is_source_scoped_request(topic):
        return {"allowed": True, "reason": "NONE"}
    return None


def classify_request(state: NoQuizState, runtime: Runtime[NoQuizContext]) -> dict:
    # A selected source without an extra question means "make exercises from this source".
    if not state["topic"].strip() and (
        state["has_document"] or state["source"] in {"VIDEO", "WEBPAGE"}
    ):
        return {"allowed": True, "reason": "NONE"}
    source_available = state["has_document"] or state["source"] in {"VIDEO", "WEBPAGE"}
    precheck = deterministic_assessment(
        state["topic"], source_available=source_available
    )
    if precheck is not None:
        return precheck
    try:
        return runtime.context.worker._model_call(
            runtime.context.claim,
            runtime.context.worker.ai.assess_quiz_request,
            state["topic"],
            state["source"],
            phase="NO_QUIZ_ASSESSMENT",
        )
    except AIError:
        # The provider outcome may be uncertain; do not replay an idempotent job automatically.
        raise AIError(
            "QUIZ_ASSESSMENT_UNAVAILABLE", "暂时无法判断该请求，请稍后重新提交。", True
        ) from None


def route_assessment(state: NoQuizState) -> str:
    return "allow" if state.get("allowed") else "reject"


def allow_request(_state: NoQuizState) -> dict:
    return {}


def reject_request(state: NoQuizState) -> dict:
    reason = state.get("reason")
    if reason in {
        "NON_LEARNING",
        "MALICIOUS_INSTRUCTION",
        "UNLAWFUL_PURPOSE",
        "VULGAR_EXPLICIT",
        "AMBIGUOUS",
    }:
        return {}
    raise AIError("QUIZ_ASSESSMENT_UNAVAILABLE", "暂时无法判断该请求，请稍后重新提交。", True)


def build_no_quiz_graph():
    graph = StateGraph(NoQuizState, context_schema=NoQuizContext)
    graph.add_node("classify_request", classify_request)
    graph.add_node("allow_request", allow_request)
    graph.add_node("reject_request", reject_request)
    graph.add_edge(START, "classify_request")
    graph.add_conditional_edges(
        "classify_request",
        route_assessment,
        {"allow": "allow_request", "reject": "reject_request"},
    )
    graph.add_edge("allow_request", END)
    graph.add_edge("reject_request", END)
    return graph.compile()


NO_QUIZ_ASSESSMENT_GRAPH = build_no_quiz_graph()
