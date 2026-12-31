# -*- coding: utf-8 -*-
"""风险标签体系与提示词模板。"""
import re

LABELS = [
    {
        "label": "电信网络诈骗",
        "legal": "刑法第266条、第287条之二",
        "desc": "刷单返利、虚假投资理财、冒充客服或公检法、贷款诈骗、杀猪盘、虚假购物等",
        "signals": "垫付返利、做任务、导师带单、稳赚、下载APP、充值提现、解冻、保证金、安全账户、兑换USDT、话术剧本",
    },
    {
        "label": "网络赌博",
        "legal": "刑法第303条",
        "desc": "组织网络赌博、赌博平台代理、为赌博提供资金结算或技术服务",
        "signals": "下注、上分、下分、赔率、返水、庄家、开奖、棋牌、百家乐、买码、代理返点、卡盘",
    },
    {
        "label": "毒品犯罪",
        "legal": "刑法第347-357条",
        "desc": "贩卖、运输、制造、非法持有毒品，或教唆、容留他人吸毒",
        "signals": "冰、肉、叶子、K粉、麻古、一条、几个、纯度高、货到、闪送、埋包、代取",
    },
    {
        "label": "枪支弹药与违禁品",
        "legal": "刑法第125-130条",
        "desc": "非法买卖、制造、运输枪支弹药、爆炸物、管制刀具等",
        "signals": "狗、仓、弹、铅弹、气狗、改装、射钉、到货、发货、快递代收",
    },
    {
        "label": "色情与招嫖引流",
        "legal": "刑法第358-365条",
        "desc": "组织卖淫、介绍卖淫、传播淫秽物品、为色情平台引流",
        "signals": "上门、包夜、全套、价位、地址、加V、看片、福利群、约炮、外围",
    },
    {
        "label": "洗钱与两卡跑分",
        "legal": "刑法第191条、第287条之二、第312条",
        "desc": "收购出租出售银行卡、手机卡、支付账户，为资金过账跑分、代收代付",
        "signals": "跑分、收卡、卖卡、四件套、公户、代收、码商、USDT、U、手续费、过水、车队",
    },
    {
        "label": "侵犯公民个人信息",
        "legal": "刑法第253条之一",
        "desc": "非法获取、出售或提供公民个人信息（名单、数据包）",
        "signals": "料、一手料、快递数据、股民、车主、业主、学生、名单、打包、条数、按条卖、查档",
    },
    {
        "label": "传销与非法集资",
        "legal": "刑法第224条之一、第176条",
        "desc": "组织、领导传销活动，非法吸收公众存款、集资诈骗",
        "signals": "拉人头、层级、返利、静态收益、动态收益、报单、排位、入会费、原始股、高息、拉人进群",
    },
    {
        "label": "黑客与数据犯罪",
        "legal": "刑法第285-286条",
        "desc": "非法侵入计算机信息系统、获取数据、出售漏洞或攻击工具、勒索",
        "signals": "shell、权限、脱裤、数据库、源码、漏洞、木马、劫持、DDOS、肉鸡、接单、下架、破解",
    },
    {
        "label": "非法催收与软暴力",
        "legal": "刑法第293条之一、第245条",
        "desc": "暴力或软暴力催收非法债务，骚扰、威胁、曝光通讯录",
        "signals": "爆通讯录、P图、上门、亡命徒、呼叫、骚扰、恐吓、定位、找家人",
    },
]

SYSTEM_PROMPT = """你是公安机关办案使用的线索研判助手，只负责从聊天原文中发现违法犯罪线索，不作法律定性。
必须遵守：
1. 只依据给定原文判断；不得补充原文没有的事实，不得臆测身份、金额、主观故意。
2. 每条线索至少给出 1 条证据：msg_id 是消息编号（[#数字] 中的数字），quote 必须是从这条消息原文中逐字复制的连续片段（不超过 50 字，不改写、不拼接、不加省略号）。
3. 确无线索时返回 has_risk=false 且 findings 为空；语义含糊、可能只是普通聊天的内容标“低”并写明疑点，不要硬凑。
4. severity 只能是 高/中/低；label 必须从给定标签清单中选择，且只填标签名称本身（如「网络赌博」），不要附带括号、法条或说明文字；confidence 是 0 到 1 的小数。
5. 只输出一个 JSON 对象，不要任何解释文字或 Markdown 代码块。
6. 本次输入是某一个群组的一段群聊记录，可能包含多位成员的发言。请对每位发言人分别评价其本人言行：每条线索只能归属一位发言人，user_id 必须取自该发言人消息行括号内的用户ID；roles 中的 name 只能是该发言人的显示名或“不确定”，elements.subject 填该发言人。不得把其他群组或其他用户的情况混入，不得推测未出场的人。

JSON 结构：
{"has_risk":true,"summary":"本片段整体情况一句话","findings":[{"label":"标签","user_id":"该线索归属的用户ID","sub_label":"子类型","severity":"高","confidence":0.0,"summary":"线索一句话","reason":"判断依据","elements":{"subject":"","conduct":"","object":"","modus":""},"evidence":[{"msg_id":0,"quote":"原文"}],"legal_refs":["法条"],"next_steps":["建议核查事项"],"roles":[{"name":"该用户显示名","role":"组织者/话务员/引流/参与者/受害者/不确定"}]}]}"""

REPORT_SYSTEM = """你是公安机关办案使用的线索研判助手。请针对“某一个群组内的某一位用户”做个人行为研判，只作线索分析，不作法律定性。
要求：
1. 只依据给出的该用户本群发言统计与已发现线索，不引入其他群组、其他用户的信息，不臆测真实身份。
2. role_guess 是嫌疑角色初判（如 组织者/话务员/引流/技术/资金结算/参与者/受害者/不确定）；evidence_strength 只能是 强/中/弱。
3. 只输出一个 JSON 对象，不要解释文字：
{"overview":"个人在该群的行为概述 2-4 句","risk_level":"高|中|低","role_guess":"角色初判","behavior":"行为模式与话术特点分析","evidence_strength":"强|中|弱","timeline":[{"time":"","event":"","msg_ids":[]}],"next_steps":["下一步核查建议"],"limitations":"信息不足之处"}"""


def taxonomy_text():
    lines = []
    for it in LABELS:
        lines.append("- %s（%s）：%s。常见信号：%s" % (it["label"], it["legal"], it["desc"], it["signals"]))
    return "\n".join(lines)


def label_names():
    return [it["label"] for it in LABELS]


def canonical_label(raw):
    """把标签归一到标签清单中的规范名称。

    模型有时会照抄清单格式输出「网络赌博（刑法第303条）」这类带法条/说明后缀的标签，
    统一归并到规范标签名（如「网络赌博」）；不在清单内的自定义标签保留，仅去掉末尾括号附注。
    """
    s = re.sub(r"\s+", " ", str(raw or "").strip()).strip(" ,，、;；")
    if not s:
        return ""
    names = label_names()
    if s in names:
        return s
    base = re.sub(r"\s*[（(【\[][^）)】\]]*[）)】\]]\s*$", "", s).strip()
    if base in names:
        return base
    for name in sorted(names, key=len, reverse=True):
        if s.startswith(name) or base.startswith(name):
            return name
    return base or s


def build_window_prompt(win, messages, taxonomy):
    head = "【风险标签清单】\n%s\n\n" % taxonomy
    senders = {}
    for m in messages:
        senders.setdefault(m["user_id"], m["sender"])
    who = "、".join("%s（用户ID：%s）" % (senders[uid], uid) for uid in senders)
    body = ("【分析对象】群「%s」（群组ID：%s）\n"
            "【本段】该群群聊记录第 %s/%s 段，共 %d 条，发言成员 %d 位：%s\n") % (
        win["group_name"], win["group_id"], win["idx"], win["total"], len(messages), len(senders), who)
    lines = []
    for m in messages:
        c = (m["content"] or "").replace("\n", " ")
        if len(c) > 500:
            c = c[:500] + "…"
        ts = (m["ts"] or "")[5:16] or "--"
        lines.append("[#%d] %s %s(%s): %s" % (m["id"], ts, m["sender"], m["user_id"], c))
    tail = ("\n\n【任务】对本段中每位发言成员分别判断其本人在群「%s」（群组ID：%s）内的上述发言是否存在违法犯罪线索："
            "每条线索的 user_id 填该发言人对应的用户ID（消息行括号内），只评价该用户本人，不得把其他人的言行归到该用户；"
            "按要求输出 JSON。没有发现就以 has_risk=false 返回。") % (win["group_name"], win["group_id"])
    return head + body + "\n".join(lines) + tail
