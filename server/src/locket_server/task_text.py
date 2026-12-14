"""Presentation and conservative checks for automatically extracted tasks."""
import re

TASK_GUIDE = (
    "只收录责任明确、尚未完成、需要后续跟进的具体行动。本人明确承担的才是我的待办，"
    "他人明确答应交付的才是他人承诺。旁人转述、归属不明、猜测、日常作息、亲子现场安排、"
    "建议和已完成的动作只记在摘要。用户明确要求提醒时保留。用动词开头，保留对象、数值和期限，"
    "省略‘我需要’、背景推断和目的套话，禁止虚构负责人或时间。"
)
_UNCERTAIN = re.compile(
    r"^(?:现场|家里|对话中|录音中)?(?:有人|某人|一名\S{1,5}?)\s*(?:表示|提到|说|询问|建议|要求|打算)"
    r"|(?:说话人|责任人|负责人|执行人|由谁|谁来|具体人物).{0,10}(?:不明|不清|未明确|无法确认|不确定)"
    r"|^(?:推测|猜测|可能是|似乎|疑似|据推断|建议用户|建议我)"
    r"|^(?:我|用户|本人)?已(?:经)?(?:完成|处理完|提交了|办完|解决了)"
    r"|^(?:无需|不用|不必|不需要|已取消|取消了)"
    r"|^(?:someone (?:said|mentioned)|it seems|possibly)\b", re.I
)
_ROUTINE = re.compile(r"(?:和|跟|与)(?:爸妈|爸爸|妈妈|父母|家长|孩子).{0,8}(?:约好|说好|商量好).{0,28}(?:休息|阅读|读书|睡觉|洗漱|吃饭)")


_ASSIGNED = re.compile(
    r"^(?:负责人|开发同事|其他人|对方)(?:安排|负责|承诺|将|要|会|[：:])"
    r"|^[^：:]{1,10}[（(][^）)]{1,12}[）)]\s*[:：]"
    r"|^[\u4e00-\u9fff]{2,4}\s*[:：]\s*(?:帮忙|负责|承诺|协助|配合|跟进)"
)


def assigned_elsewhere(text: str, people=()) -> bool:
    text = text.strip()
    prefix = re.split("[:：]", text, maxsplit=1)
    if len(prefix) != 2:
        return bool(_ASSIGNED.match(text))
    name = prefix[0].strip()
    if name in {"本人", "用户", "我", "我的待办", "提醒", "今天", "明天"}:
        return False
    return name in people or bool(_ASSIGNED.match(text))


def incidental(text: str) -> bool:
    text = text.strip()
    if re.search(r"(?:提醒我|我需要|我要|我负责|请我|我得|我会|我还要|还需要)", text):
        return False
    return bool(_UNCERTAIN.search(text) or _ROUTINE.search(text))


def task_title(text: str) -> str:
    title = re.sub(r"^(?:我需要|我得|我要|用户需要|用户说要|用户需|本人需要|待我|提醒我)\s*", "", text.strip())
    title = re.sub(r"[，,]\s*(?:以便|以完成|从而)[^，,；;。]*闭环[。.]?$", "", title)
    return title.rstrip("。").strip() or text
